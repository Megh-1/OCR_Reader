"""
End-to-end orchestrator: chains Modules 1 -> 2 -> 5 -> 6 -> 7 -> 8 via their
existing, already-tested public functions only. Nothing here reimplements
any module's own logic - this file's only job is the wiring between them,
plus routing both of Module 9's entry points exactly as the reference
doc's architecture diagram describes:
  - Module 5 rejects (any reason) -> enqueue_new_template_needed
  - Module 7/8 flags a field       -> one enqueue_field_review call per field
  - Module 7 accepts a field but gives it approval_tier spot_check -> one enqueue_spot_check
    call per field, so the human-in-the-loop sees the "probably right" tier too
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field as dc_field
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from PIL import Image
from pydantic import BaseModel

from app import config
from app.schemas.page_routing import PageRoute
from app.modules import audit
from app.models.text_layer import TextLayer
from app.modules.alignment import Alignment, align_page
from app.modules.auth import Principal, caller
from app.modules import layer_registration
from app.modules.field_extraction import FieldExtractionResult, _fields_on_page, extract_fields, extract_fields_from_text_layer, template_scan
from app.modules.ingestion import IngestionError, IngestionMetadata, extract_text_layers, ingest_file
from app.modules.output_compiler import compile_output, make_original_record, make_review_render, persist_result
from app.modules.preprocessing import ProcessedImage, preprocess_image
from app.modules import eligibility, evidence, page_pipeline, page_prep, trust
from app.modules.engine_selection.probe import probe_page
from app.modules.engine_selection.selector import ChainDecision, select_chain_for
from app.modules.vlm_reader import reader as vlm
from app.modules.vlm_reader.client import ReaderUnavailable
from app.modules.vlm_reader.engines import load_registry
from app.modules.review_queue import enqueue_field_review, enqueue_new_template_needed, enqueue_spot_check
from app.modules.template_store import get_latest_template, get_template_version
from app.modules.type_identification import frame_fits, identify_document_type, reference_aspect
from app.modules.validation import FieldValidationResult, ValidationSummary, demote_auto, demote_fields, has_validator, validate_fields
from app.schemas.extraction_result import CompiledResult
from app.schemas.template import TemplateOut

router = APIRouter()
log = logging.getLogger(__name__)


class PageResult(BaseModel):
    page_index: int
    routing: Optional[PageRoute] = None
    confirmed: bool
    reason: Optional[str] = None  # Module 5's rejection reason, set only when confirmed is False
    review_queue_id: Optional[int] = None  # new_template_needed id, set only when confirmed is False
    extraction_result_id: Optional[int] = None  # set only when confirmed is True
    result: Optional[CompiledResult] = None  # set only when confirmed is True
    field_review_queue_ids: list[int] = []  # one id per field Module 7 flagged, may be empty
    spot_check_queue_ids: list[int] = []  # one id per accepted field that is spot_check rather than auto
    text_native: bool = False  # True when fields were read from the PDF's embedded text, with no OCR
    # Who read the page's fields: "text_layer", "vlm" (the vision-model reader), "ocr" (Tesseract), or "ocr_fallback" (the
    # template asks for the vision reader and it could not be used for this page, so Tesseract read it).
    reader: str = "ocr"
    # How the template's boxes were moved to fit this page (landmarks matched, scale, shift, rms);
    # None when they were read exactly where the template stored them.
    alignment: Optional[dict] = None
    # Page engines that were configured and gave no answer for this page (the batch status flags them; the other engines and the template path read it)
    engines_down: list[str] = []


class ProcessDocumentResponse(BaseModel):
    filename: str
    page_count: int
    pages: list[PageResult]
    batch_timing: Optional[dict[str, float]] = None


def preprocess_for_template(
    page_bytes: bytes, template: TemplateOut, generic: ProcessedImage, deskew: bool = True
) -> ProcessedImage:
    """
    Pass 2 of preprocessing: now that the type is known, redo it with this
    document type's own parameters. Anchor verification only needed the page
    to be findable and legible, which the generic pass 1 delivers; field
    extraction needs the page's true proportions (so percentage bboxes land on
    the right cells) and, on a grid form, its printed rules erased. Both are
    per-document-type facts pass 1 could not have known.

    Returns `generic` unchanged when the template asks for nothing, so a
    template without hints costs no second pass. Public because
    scripts/evaluate_accuracy.py must measure exactly this path - a copy of
    it there would drift from what actually ships.
    """
    hints = template.hints
    if hints.page_aspect_ratio is None and not hints.ruled_form:
        return generic
    return preprocess_image(
        page_bytes, target_aspect=hints.page_aspect_ratio, remove_rules=hints.ruled_form, deskew=deskew
    )


@dataclass
class PageExtraction:
    fields: dict[str, FieldExtractionResult]
    review_image_bytes: bytes  # the rendering a human reviewer should see for this page
    text_native: bool
    alignment: Optional[Alignment] = None  # the boxes were moved by this; None = read at the stored positions
    reader: str = "ocr"  # "text_layer" | "vlm" | "ocr" | "ocr_fallback"
    engine: Optional[str] = None  # the registry engine whose model read the page (reader == "vlm")
    force_review: bool = False  # engine selection is in cold-start mode for this template: nothing on the page may reach auto
    registered: frozenset = frozenset()  # fields read through a text-layer registration shift: at most a spot check
    scan: object = None  # box_assign.TemplateScan of the page (TEMPLATE_ASSIGN=grow), for the page-first readers to compare with
    field_boxes: dict = dc_field(default_factory=dict)  # field id -> the box it was read from, on review_image_bytes (the review evidence)


def _field_boxes(template: TemplateOut, alignment: Optional[Alignment], shifts: Optional[dict] = None) -> dict:
    """Where each of the template's boxes sits on THIS page: moved by the alignment, and by the registration shift of a text-layer read."""
    shifts = shifts or {}
    return {f.id: list(layer_registration.shifted(f.bbox, shifts[f.id]) if f.id in shifts else f.bbox) for f in _fields_on_page(template, alignment)}


def _image_size(image_bytes: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(image_bytes)) as im:
        return im.size


def _plan(template: TemplateOut, page_bytes: bytes, text_layer: Optional[TextLayer]) -> Optional[ChainDecision]:
    """Which engines read this page, when engine selection is on and the template asks for a reader at all. A selector that fails
    (the database is down) must not stop the page being read, but nothing it would have chosen is known, so the page is held at
    spot_check or below (cold start) and read by the one engine the registry names."""
    if not (config.ENGINE_SELECTOR_ENABLED and vlm.enabled(template)):
        return None
    try:
        return select_chain_for(template.template_id, probe_page(page_bytes, text_layer))
    except Exception:
        log.exception("template %s: engine selection failed; reading with the default engine, nothing may reach auto", template.template_id)
        return ChainDecision(template.template_id, [], [], "cold_start", force_review=True, agreement="off", notes=["the selector failed"])


def extract_page_fields(
    template: TemplateOut,
    page_bytes: bytes,
    generic: ProcessedImage,
    text_layer: Optional[TextLayer],
    alignment: Optional[Alignment] = None,
) -> PageExtraction:
    """
    Module 6 for one page, choosing its path.

    `alignment` is the one Module 5 verified the page with. Boxes are read where it puts them, so
    the boxes that confirmed the document are the boxes that read it. Pass 2 can change the page's
    frame (a photographed page warped to the template's aspect ratio): then the alignment found
    in pass 1 no longer describes the pixels, so it is fitted again on the pass-2 page. If that
    fails the page is read at the stored positions and Module 7 is left to flag what it cannot
    validate - logged, since it means the two passes disagreed about the page.

    A page with an embedded text layer is read straight from it: no second
    preprocessing pass and no OCR, since the second pass exists only to make a
    raster legible to Tesseract. Every other page falls through unchanged to
    the raster path. Module 5's anchor check has already run on the raster
    either way - form labels are typically drawn as vector artwork rather than
    stored as text, so the text layer could not verify them.

    Public for the same reason as preprocess_for_template: the accuracy harness
    must measure this exact choice, not a copy of it.
    """
    plan = _plan(template, page_bytes, text_layer)
    forced = bool(plan and plan.force_review)
    names = (plan.readers or None) if plan is not None and plan.chain else None  # None: the registry's own choice
    skip_reader = plan is not None and bool(plan.chain) and not plan.readers  # the chain has no model engine in it
    agreement = plan.agreement if plan is not None else "off"
    if text_layer is not None:
        shifts = layer_registration.register_boxes(text_layer, _fields_on_page(template, alignment)) if config.TEXT_LAYER_REGISTRATION else {}
        text_fields = extract_fields_from_text_layer(template.template_id, template.version, text_layer, alignment, shifts,
                                                     image_bytes=generic.field_image_bytes)
        # The text layer is exact, but a template's boxes read it at fixed positions: a page whose typed values sit off their cells
        # (another print of the form, a form fed through the printer off-centre) reads a neighbour's words, and the alignment cannot
        # see it because it is fitted on the printed labels. Module 7 rejecting anything - a format, a check digit, a cross-field
        # rule, a blank - is the evidence that the boxes missed, so such a page goes to the vision reader, with the layer's words as
        # its second reader. Measured on 24 hard digital pages of the two forms: 3-26 rejected fields each, every wrong value Module 7
        # accepted was a spot check. A clean page stays on the exact read, and a reader that is unavailable leaves the page as it was.
        if vlm.enabled(template) and not skip_reader and validate_fields(template, text_fields).flagged:
            try:
                page = vlm.read_page(template, page_bytes, generic, text_layer=text_layer, verified=alignment, engine_names=names, agreement=agreement)
                return PageExtraction(fields=page.fields, review_image_bytes=generic.field_image_bytes, text_native=False, alignment=page.alignment, reader="vlm",
                                      engine=page.engine, force_review=forced, field_boxes=_field_boxes(template, page.alignment))
            except ReaderUnavailable as exc:
                log.warning("template %s: the text layer read was doubtful but the vision reader could not be used (%s); keeping the text layer", template.template_id, exc)
        return PageExtraction(
            fields=text_fields,
            review_image_bytes=generic.field_image_bytes,
            text_native=True,
            alignment=alignment,
            reader="text_layer",
            force_review=forced,
            registered=frozenset(shifts),
            field_boxes=_field_boxes(template, alignment, shifts),
            scan=_scan(template, generic.field_image_bytes, text_layer, alignment, shifts),
        )
    reader = "ocr"
    if vlm.enabled(template):
        # A scanned or photographed page of a template that names a reader profile goes to the vision model. Anything that stops it
        # (service down, profile missing, page not aligned) is not an error: the page is read the ordinary way, and says so.
        try:
            if skip_reader:
                raise ReaderUnavailable("engine selection put no model engine in this template's chain")
            page = vlm.read_page(template, page_bytes, generic, verified=alignment, engine_names=names, agreement=agreement)
            return PageExtraction(fields=page.fields, review_image_bytes=generic.field_image_bytes, text_native=False, alignment=page.alignment, reader="vlm",
                                  engine=page.engine, force_review=forced, field_boxes=_field_boxes(template, page.alignment))
        except ReaderUnavailable as exc:
            log.warning("template %s: the vision reader could not be used (%s); reading the page with Tesseract", template.template_id, exc)
            reader = "ocr_fallback"
    processed = preprocess_for_template(page_bytes, template, generic)
    if alignment is not None and _image_size(processed.image_bytes) != _image_size(generic.image_bytes):
        with Image.open(io.BytesIO(processed.image_bytes)) as pass2_page:
            pass2_page.load()
            alignment = align_page(pass2_page, template.landmarks)
        if alignment is None:
            log.warning("template %s: alignment found in pass 1 could not be refitted on the pass-2 page", template.template_id)
    return PageExtraction(
        fields=extract_fields(template.template_id, template.version, processed.field_image_bytes, alignment),
        review_image_bytes=processed.field_image_bytes,
        text_native=False,
        alignment=alignment,
        reader=reader,
        force_review=forced,
        field_boxes=_field_boxes(template, alignment),
        scan=_scan(template, processed.field_image_bytes, None, alignment),
    )


def _scan_regions(extraction: PageExtraction, page_first) -> dict:
    """Each field's template-scan region (drawn box, grown box, box_assign's flags) for the review evidence: from the page-first tiers when
    the page engines read the page, else from the template reader. Empty when the template scan did not run (TEMPLATE_ASSIGN=crop)."""
    regions = {}
    if page_first is not None:
        for fid, t in page_first.tiers.items():
            if t.template_box and t.template_box.get("grown_box"):
                regions[fid] = {"drawn_box": t.template_box["drawn_box"], "grown_box": t.template_box["grown_box"], "flags": t.template_box["flags"]}
        return regions
    for fid, e in extraction.fields.items():
        a = getattr(e, "assignment", None)
        if a and a.get("grown_box") and a.get("source") == "page_words":
            regions[fid] = {"drawn_box": a["drawn_box"], "grown_box": a["grown_box"], "flags": a["flags"]}
    return regions


def _scan(template: TemplateOut, image_bytes: bytes, text_layer: Optional[TextLayer], alignment: Optional[Alignment], shifts=None):
    """The page's template scan when TEMPLATE_ASSIGN=grow (else None). Never stops the page: without it the boxes are simply not compared."""
    if not config.template_grows(text_layer=text_layer is not None):
        return None
    try:
        return template_scan(template, image_bytes, text_layer, alignment, shifts)
    except Exception:  # noqa: BLE001
        log.exception("template %s: the template scan failed; the page-first readers are not compared with its boxes", template.template_id)
        return None


def _original_record(original_page: bytes) -> Optional[dict]:
    """The untouched page, for audit, in the form the output compiler stores; None when storing it is off or it cannot be encoded."""
    if not config.STORE_ORIGINAL_PAGE:
        return None
    try:
        return make_original_record(original_page)
    except Exception:  # noqa: BLE001 - the audit copy must never stop a page being stored
        log.exception("could not prepare the original page for storage")
        return None


def prepare_document(
    buffer: bytes, filename: Optional[str], type_hint: Optional[str]
) -> tuple[list[bytes], IngestionMetadata, list[Optional[TextLayer]]]:
    """
    Module 1 for a whole upload: the pages, the ingestion metadata, and each
    page's text layer (None where a page has none). Raises IngestionError for a
    file that cannot be ingested. Shared by the synchronous endpoint and the
    batch worker so the two cannot ingest differently.
    """
    pages, metadata = ingest_file(buffer, filename=filename, type_hint=type_hint)

    # The text layers are only worth extracting when ingestion found at least
    # one text-native page; everything else keeps the raster path untouched.
    if any(metadata.text_native_pages):
        text_layers = extract_text_layers(buffer)
    else:
        text_layers = [None] * len(pages)
    return pages, metadata, text_layers


def _retry_sample_orientation(original: bytes, applied: int, template: TemplateOut):
    """Sparse samples confuse OSD. Accept only a unique turn verified by the saved anchors."""
    with Image.open(io.BytesIO(original)) as image:
        ratio = image.width / image.height
    match = None
    for turn in (0, 90, 180, 270):
        if turn == applied or not frame_fits(template.hints.sample_aspect_ratio, ratio if turn % 180 == 0 else 1 / ratio):
            continue
        candidate = page_prep.prepare_page(original, None, anchor_turn=turn)
        if candidate.turned_cw != turn:
            continue
        processed = preprocess_image(candidate.image_bytes, deskew=True)
        result = identify_document_type(processed.image_bytes, template.template_id, requested=template)
        if result.confirmed:
            if match is not None:
                return None
            match = candidate, processed, result
    return match


def process_page(
    page_bytes: bytes, page_index: int, type_hint: Optional[str], text_layer: Optional[TextLayer] = None, owner: Optional[str] = None,
    template_version: Optional[int] = None,
) -> PageResult:
    """
    Modules 2 -> 8 for one page, persisting its result and enqueueing whatever
    Module 9 needs. Public so the batch worker can run it a page at a time and
    record progress between pages.
    """
    # Before anything branches: the page is turned upright when OSD is confident it is turned by 90/180/270 degrees (a text-native page never is),
    # and measured. `original_page` stays as ingested; `page_bytes` from here on is the upright page that the template path, the page engines and
    # the stored review image all share, so the highlight is located in the same coordinate system the reviewer sees.
    prep = page_prep.prepare_page(page_bytes, text_layer)
    original_page = page_bytes
    page_bytes = prep.image_bytes
    if prep.turned_cw:
        log.info("page %d: turned %d degrees clockwise to upright (OSD confidence %.1f)", page_index, prep.turned_cw, prep.orientation.estimate.confidence)

    # Pass 1 - generic. Module 2 has no idea what this document is yet, which
    # is the whole reason a second pass exists.
    #
    # A text-native page is a PDF render, upright by construction, so deskew is
    # skipped for it entirely: estimating skew on a page that has none can only
    # ever introduce error.
    processed = preprocess_image(page_bytes, deskew=text_layer is None)
    if text_layer is not None:
        log.info("page %d deskew: skipped (text-native)", page_index)
    else:
        log.info(
            "page %d deskew: detected=%+.2f deg method=%s applied=%s",
            page_index, processed.skew_angle_detected, processed.deskew_method, processed.deskew_applied,
        )

    requested = None
    if type_hint and template_version is not None:
        requested = get_template_version(type_hint, template_version)
        if requested is None:
            raise RuntimeError("The selected template version is no longer available")
        identification = identify_document_type(processed.image_bytes, type_hint, requested=requested)
    else:
        identification = identify_document_type(processed.image_bytes, type_hint)

    if type_hint and identification.reason == "no_match" and text_layer is None and config.ORIENTATION_CORRECTION:
        requested = requested or get_latest_template(type_hint)
        if requested and requested.hints.sample_layout:
            recovered = _retry_sample_orientation(original_page, prep.turned_cw, requested)
            if recovered:
                prep, processed, identification = recovered
                page_bytes = prep.image_bytes

    # Page-first mode (READER_PAGE_ENGINES set): pretrained page engines read the whole page with no template, and a matching template adds
    # its own read as a second reader. None = not usable for this page (no engine answered, or the page is not an air waybill schema), and the
    # page goes down the ordinary template path below - capped at spot_check when it was meant to be read by the page engines.
    page_first = None
    blocked: dict[str, list[str]] = {}  # template path: why each accepted field may not be approved unseen
    vlm_info: Optional[dict] = None
    engines_down: list[str] = []
    matched_template = (requested or get_template_version(identification.template_id, identification.version)) if identification.confirmed else None
    selection = None
    if type_hint and identification.reason != "unknown_type_hint":
        requested = requested or matched_template or get_latest_template(type_hint)
        if requested and requested.fields and (
            (not identification.confirmed and reference_aspect(requested) is not None)
            or requested.hints.is_part or len(requested.fields) == 1 or not page_pipeline.reads_page_first(requested)
        ):
            selection = requested
    if (page_pipeline.enabled() and identification.reason != "unknown_type_hint"
            and (selection is None or matched_template is None or config.SELECTIVE_PAGE_READER)):
        vlm_bytes, vlm_info = page_prep.vlm_image(prep)
        crop_runs: list[PageExtraction] = []

        def run_crop() -> PageExtraction:
            crop_runs.append(extract_page_fields(matched_template, page_bytes, processed, text_layer, identification.alignment))
            return crop_runs[-1]

        page_first = page_pipeline.read_page_first(
            page_bytes, text_layer, matched_template,
            run_crop,
            processed.field_image_bytes,
            vlm_bytes=vlm_bytes,
            template_boxes=_field_boxes(matched_template, identification.alignment) if matched_template is not None else None,
            selection=selection,
        )

    # A chosen template the page does not match is recorded on the result, whichever way the page is then read.
    hint = {"requested": type_hint, "status": "matched" if identification.confirmed else (identification.reason or "no_match")} if type_hint else None
    if hint and requested and reference_aspect(requested) is not None:
        hint["layout"] = requested.hints.sample_layout or "full"
        if not identification.confirmed:
            scores = identification.per_anchor_scores.get(type_hint)
            hint["reason"] = "page_shape" if scores == {} else "anchors"
        log.info("page %d layout=%s status=%s reason=%s", page_index, hint["layout"], hint["status"], hint.get("reason"))
    # The fallback is for a chosen template that exists and that the page does not match. A hint naming no template at all is refused as
    # "unknown_type_hint", whatever the switch: it is a mistake to report, not a page to place.
    if (page_first is None and selection is None and not identification.confirmed and type_hint and config.TEMPLATE_HINT_FALLBACK
            and identification.reason != "unknown_type_hint"):
        log.info("page %d: does not match the chosen template %s (%s); identifying it as if none had been chosen", page_index, type_hint, identification.reason)
        identification = identify_document_type(processed.image_bytes, None)

    if page_first is None and selection is None and not identification.confirmed:
        queue_id = enqueue_new_template_needed(type_hint, identification.reason)
        audit.record_now("extraction.unrecognised", audit.SYSTEM, requested_by=owner, queue_id=queue_id, reason=identification.reason)
        return PageResult(page_index=page_index, confirmed=False, reason=identification.reason, review_queue_id=queue_id)

    manual = page_first is None and selection is not None and not identification.confirmed
    if manual:
        # No safe coordinates or AI answer. Keep the page reviewable without trying a broader template.
        template = selection
        field_boxes = {}
        extraction = PageExtraction(fields={}, review_image_bytes=processed.field_image_bytes, text_native=False, reader="manual")
        summary = ValidationSummary(accepted={}, flagged={
            f.id: FieldValidationResult(f.id, "", 0.0, False, ["template_no_match"], "review") for f in template.fields
        })
    elif page_first is not None:
        template = page_first.template
        extraction = PageExtraction(
            fields=page_first.crop_fields or {}, review_image_bytes=page_first.crop_review_image or processed.field_image_bytes,
            text_native=text_layer is not None, reader="page", engine=page_first.primary_engine,
        )
        summary = page_first.summary
        engines_down = page_first.engines_down
        # Template boxes are evidence only where a template matched this page: the crop path's own boxes on its own review image, or, with no
        # crop engine, the boxes Module 5 verified on the pass-1 page. A page no template matched records none.
        if not page_first.matched:
            field_boxes = {}
        elif crop_runs and page_first.crop_review_image is not None:
            field_boxes = crop_runs[-1].field_boxes
        else:
            field_boxes = _field_boxes(template, identification.alignment)
        log.info("page %d read by page engines %s (template %s)", page_index, page_first.engines_used, template.template_id if page_first.matched else "none matched")
    else:
        # get_template_version, not get_latest_template - extract_fields/validate_fields
        # both need the EXACT version Module 5 just confirmed against.
        template = matched_template or get_template_version(identification.template_id, identification.version)

        # Reads from field_image_bytes, never image_bytes, on the raster path: the
        # binarized rendering that makes anchors detectable destroys the stroke
        # detail character recognition needs (see ProcessedImage).
        extraction = extract_page_fields(template, page_bytes, processed, text_layer, identification.alignment)
        if extraction.alignment is not None:
            log.info("page %d aligned: %s", page_index, extraction.alignment.summary())
        summary = validate_fields(template, extraction.fields)
        field_boxes = extraction.field_boxes
        if page_pipeline.enabled() and page_pipeline.reads_page_first(template):
            # Meant to be read by page engines and none could be: whatever the template path read is at most a spot check.
            engines_down = [s.name for s in page_pipeline.configured_specs()]
            log.info("page %d: no page engine answered; %d auto value(s) capped at spot_check", page_index, demote_auto(summary))
        if extraction.reader == "ocr_fallback":
            # The template asks for the vision reader and could not get it: whatever Tesseract read here is at most a spot check.
            demoted = demote_auto(summary)
            log.info("page %d: read by Tesseract because the vision reader could not be used; %d auto value(s) capped at spot_check", page_index, demoted)

        if config.OCR_BACKEND == "paddleocr" and text_layer is None:
            extraction.force_review = True
        if extraction.force_review:
            # Engine selection has no measurement behind this template yet (cold start): whatever read the page, nothing is auto.
            forced_down = demote_auto(summary)
            log.info("page %d: cold-start engine chain; %d auto value(s) capped at spot_check", page_index, forced_down)

        if extraction.registered:
            shifted_down = demote_fields(summary, extraction.registered)
            log.info("page %d: %d field(s) read through a text-layer registration shift; %d auto value(s) capped at spot_check", page_index, len(extraction.registered), shifted_down)

        # The shared approval policy (eligibility.py): one reader is never enough, whatever its confidence.
        blocked = eligibility.cap_single_read(template, summary)

    compiled = compile_output(template.template_id, template.version, summary)
    if manual:
        compiled.template_matched = False
    if page_first is not None:
        compiled.template_matched = page_first.matched
        for fid, t in page_first.tiers.items():
            cf = compiled.fields[fid]
            cf.engines, cf.source_text, cf.grounded, cf.agreed = t.engines, t.source_text, t.grounded, t.agreed
            cf.field_associated, cf.association = t.field_associated, t.association.record() if t.association else None

    # Audited auto-approval: a spot check on a field whose values a person has checked enough (trust.py) is approved
    # as auto, bar a random few that still go to a person. Decided BEFORE the result is stored so the stored tier is
    # the final one, and recorded in auto_basis so it is never mistaken for a Module 7 auto.
    template_fields = {f.id: f for f in template.fields}

    def spot_why(field_id: str, accepted) -> str:
        if template_fields[field_id].optional and not accepted.value.strip():
            return "blank_optional"
        if eligibility.EVIDENCE_REASONS.intersection(accepted.reasons):
            return "unconfirmed"  # not tied to the page or to its field: resolved one at a time
        if "no_validator" in accepted.reasons or not has_validator(template_fields[field_id]):
            return "no_validator"
        if page_first is None and accepted.confidence < config.CONFIDENCE_AUTO_APPROVE_THRESHOLD * 100:
            return "below_auto_threshold"
        return "needs_second_reader"

    spot_checks = {fid: acc for fid, acc in summary.accepted.items() if acc.approval_tier == "spot_check"}
    # Audited auto-approval counts what people found when they checked a field, whoever read it. A vision-read value is a different
    # reader with a different error profile, so its spot checks stay spot checks until evidence has been gathered on ITS reads.
    trusted = trust.trusted_fields(template.template_id, template.version) if spot_checks and extraction.reader not in ("vlm", "ocr_fallback", "page") and not extraction.force_review else frozenset()
    trusted = trusted - extraction.registered  # a shifted read is not the read people checked
    audited: set[str] = set()
    for field_id, accepted in spot_checks.items():
        # Human evidence may stand in for confidence only: a field with any other blocker stays a spot check.
        if field_id in trusted and not blocked.get(field_id) and spot_why(field_id, accepted) in trust.TRUSTABLE_WHY and accepted.value.strip():
            if trust.audit_this():
                audited.add(field_id)
            else:
                compiled.fields[field_id].approval_tier = "auto"
                compiled.fields[field_id].auto_basis = "trusted_field"

    # Store the grayscale rendering, not the binarized one - this is what a
    # human reviewer will look at.
    review_image = make_review_render(extraction.review_image_bytes)
    page_meta = page_prep.page_meta(prep, vlm_info, read_by_page_engines=page_first is not None)
    if field_boxes:
        page_meta["field_boxes"] = field_boxes
    if hint is not None:
        page_meta["template_hint"] = hint
    scan_regions = _scan_regions(extraction, page_first)
    if scan_regions:
        page_meta["template_scan"] = scan_regions
    result_id = persist_result(
        compiled,
        page_image=review_image,
        page_meta=page_meta,
        original_page=_original_record(original_page),
        owner=owner,
        engine_config=_engine_config(extraction, page_first),
        # Values without a template box of their own are located among the page's words at review time: read those words once, here, so
        # opening the review queue does not start a Tesseract pass per document.
        page_words=evidence.words_record(review_image, page_first.words if page_first is not None else None) if page_first is not None or not field_boxes else None,
    )

    field_review_ids = [
        enqueue_field_review(result_id, field_id, flagged.value, flagged.reasons, flagged.confidence, engine=extraction.engine)
        for field_id, flagged in summary.flagged.items()
    ]
    spot_check_ids = [
        enqueue_spot_check(result_id, field_id, accepted.value, accepted.confidence, spot_why(field_id, accepted), audit=field_id in audited, reader=extraction.reader, engine=extraction.engine)
        for field_id, accepted in spot_checks.items()
        if compiled.fields[field_id].approval_tier == "spot_check"
    ]

    return PageResult(
        page_index=page_index,
        confirmed=True,
        extraction_result_id=result_id,
        result=compiled,
        field_review_queue_ids=field_review_ids,
        spot_check_queue_ids=spot_check_ids,
        text_native=extraction.text_native,
        reader=extraction.reader,
        alignment=extraction.alignment.summary() if extraction.alignment is not None else None,
        engines_down=engines_down,
    )


def _engine_config(extraction: PageExtraction, page_first) -> dict:
    """The engines behind one stored result, for the audit trail: names, kinds and served models. Never their URLs or tokens."""
    names = page_first.engines_used if page_first is not None else [extraction.engine] if extraction.engine else []
    try:
        specs = {s.name: s for s in load_registry().engines}
    except ReaderUnavailable:
        specs = {}
    engines = [{"name": n, **({"kind": specs[n].kind, "model": specs[n].model, "role": specs[n].role} if n in specs else {})} for n in names]
    return {
        "ocr_backend": config.OCR_BACKEND,
        "reader": extraction.reader, "reader_mode": config.READER_MODE, "engines": engines,
        "engines_down": page_first.engines_down if page_first is not None else [], "vlm_input": config.READER_VLM_INPUT,
    }


@router.post("/documents/process", response_model=ProcessDocumentResponse)
async def process_document(
    file: UploadFile = File(...), type_hint: Optional[str] = Form(None), principal: Principal = Depends(caller),
) -> ProcessDocumentResponse:
    buffer = await file.read()
    try:
        pages, metadata, text_layers = prepare_document(buffer, file.filename, type_hint)
    except IngestionError as exc:
        raise HTTPException(status_code=422, detail={"reason_code": exc.reason_code, "message": str(exc)})
    audit.record_now("document.upload", principal.owner, route="/documents/process", files=[audit.file_facts(buffer)], pages=metadata.page_count)

    page_results = [process_page(page_bytes, i, type_hint, text_layers[i], owner=principal.owner) for i, page_bytes in enumerate(pages)]

    return ProcessDocumentResponse(filename=metadata.filename, page_count=metadata.page_count, pages=page_results)
