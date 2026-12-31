"""
Page-first reading for the pipeline (sprint Step 4): the page engines read the whole page with no template, a matching template adds its own
read as a second reader, and page_tiers decides each field's tier. process_page calls `read_page_first`; everything after it (compile, store,
review queue, export) is the existing code.

Fallbacks, in order: an engine that is down is dropped (the remaining engines still read the page); no page engine answers -> None, and the page
goes down the ordinary template path with its auto values capped at spot_check (it was meant to be read by page engines); a page whose
template does not carry its document type's full field set is read here only for an explicit selection. The selection
sets the output schema independently of whether the page matched its boxes.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field as dc_field
from typing import Optional

import httpx

from app import config
from app.models.text_layer import TextLayer
from app.modules import crop_reread, locate, page_reader, read_trace
from app.modules.field_extraction import FieldExtractionResult
from app.modules.field_grounding import PageLayout, Word
from app.modules.grounding import page_text
from app.modules.page_tiers import TieredField, tier_fields
from app.modules.template_store import get_latest_template
from app.modules.validation import FieldValidationResult, ValidationSummary
from app.modules.vlm_reader.client import ReaderUnavailable
from app.modules.vlm_reader.engines import EngineSpec, load_registry
from app.schemas import document_types
from app.schemas.document_types import DocumentType
from app.schemas.template import TemplateFieldReader, TemplateOut

log = logging.getLogger(__name__)



@dataclass
class PageFirstRead:
    template: TemplateOut  # the schema the fields were judged against
    matched: bool  # a template matched the page (its own read was available as a second reader)
    tiers: dict[str, TieredField]
    summary: ValidationSummary
    primary_engine: str
    engines_used: list[str]
    crop_fields: Optional[dict[str, FieldExtractionResult]]  # the template path's read, when it ran
    crop_review_image: Optional[bytes] = None
    crop_reader: Optional[str] = None
    engines_down: list[str] = dc_field(default_factory=list)  # configured page engines that gave no answer for this page
    words: Optional[list[Word]] = None  # the page's words, read once: field association here and the Review screen's evidence


def enabled() -> bool:
    return config.READER_MODE == "page_first" and bool(config.READER_PAGE_ENGINES)


def configured_specs() -> list[EngineSpec]:
    """The configured page engines in READER_PAGE_ENGINES order; those the registry does not know are skipped with a warning."""
    try:
        registry = load_registry()
    except ReaderUnavailable as exc:
        log.warning("page engines unavailable: %s", exc)
        return []
    by_name = {e.name: e for e in registry.engines if e.role == "page" and e.kind == "openai_compatible"}
    specs = []
    for name in config.READER_PAGE_ENGINES:
        if name in by_name:
            specs.append(by_name[name])
        else:
            log.warning("READER_PAGE_ENGINES names %r, which is not a page engine in the engines file", name)
    return specs


PROBE_TIMEOUT_S = 5.0


def engines_reachable(specs: list[EngineSpec], transport: Optional[httpx.BaseTransport] = None) -> bool:
    """
    Whether at least one configured page engine answers at all: GET {url}/models, which Ollama and every OpenAI-compatible server serve.
    Cheap and side-effect free, so the batch worker asks it BEFORE reading a page (batch.py): with no engine up it retries the job later
    instead of writing a degraded read. Says nothing about whether a read will succeed; a read that fails mid-page is still capped
    (pipeline.py: nothing a page engine was meant to read reaches auto without it).
    """
    for spec in specs:
        token = os.environ.get(spec.token_env, "") if spec.token_env else ""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        timeout = httpx.Timeout(PROBE_TIMEOUT_S, connect=min(PROBE_TIMEOUT_S, spec.connect_timeout_s or PROBE_TIMEOUT_S))
        try:
            with httpx.Client(timeout=timeout, transport=transport, headers=headers) as http:
                if http.get(f"{spec.url}/models").is_success:
                    return True
        except httpx.HTTPError as exc:
            log.warning("page engine %s at %s does not answer: %s", spec.name, spec.url, type(exc).__name__)
    return False


def document_type_of(template: Optional[TemplateOut]) -> DocumentType:
    return document_types.get(template.hints.base_schema if template is not None else None)


def base_template(template: Optional[TemplateOut]) -> Optional[TemplateOut]:
    """The template that defines `template`'s document type (its hints.base_schema), or the default document type's for a page no template
    matched: its fields are the page read's fields, and it judges a page no template matched (field rules, check digit, cross-field checks)."""
    name = template.hints.base_schema if template is not None else document_types.DEFAULT_BASE_SCHEMA
    if template is not None and template.template_id == name:
        return template
    return get_latest_template(name)


def reader_fields(template: Optional[TemplateOut], base: Optional[TemplateOut] = None) -> Optional[page_reader.ReaderFields]:
    """What the page engines are asked for on a page of `template` (None: a page no template matched): the fields of its document type's
    base template that carry a `reader` setting, in that template's order; when no base template is stored, the document type's own table.
    None when the type asks for no field, or when `template` lacks one of them (it is not that document type's full schema - an ID card
    template on the default base schema): such a page is never read here."""
    base = base if base is not None else base_template(template)
    doc_type = document_type_of(template if template is not None else base)
    source = base.fields if base is not None else [_TypeField(fid, s) for fid, s in doc_type.fields.items()]
    reader = page_reader.reader_fields(source, doc_type, label_rules=config.LABEL_RULES)
    schema = template if template is not None else base
    if not reader.ids or schema is None or not set(reader.ids) <= {f.id for f in schema.fields}:
        return None
    return reader


class _TypeField:
    def __init__(self, fid, settings):
        self.id, self.reader, self.compare_as = fid, settings.reader, settings.compare_as


def selected_reader(template: TemplateOut) -> page_reader.ReaderFields:
    """A chosen template controls the request, even when its coordinates cannot be used."""
    base = base_template(template)
    definitions = {f.id: f.reader for f in base.fields} if base else {}
    fields = []
    for field in template.fields:
        # Newly drawn fields need not exist in the base schema.
        wording = field.reader or definitions.get(field.id) or TemplateFieldReader(
            label=field.label or field.id, description="Copy the printed value under this heading."
        )
        fields.append(field.model_copy(update={"reader": wording}))
    return page_reader.reader_fields(fields, document_type_of(template), label_rules=config.LABEL_RULES)


def reads_page_first(template: TemplateOut) -> bool:
    """Whether a page of `template` is meant to be read by the page engines (its document type's page read covers it)."""
    return reader_fields(template) is not None


def _options(text_layer: Optional[TextLayer]) -> dict:
    layer_text = " ".join(w.text for w in text_layer.words) if text_layer is not None and config.READER_PAGE_LAYER else None
    return dict(layer_text=layer_text, normalise=config.READER_PAGE_NORMALISE, sharper=config.READER_PAGE_SHARPER, halves=config.READER_PAGE_HALVES)


def read_pages(specs: list[EngineSpec], page_bytes: bytes, text_layer: Optional[TextLayer],
               reader: page_reader.ReaderFields = page_reader.AWB_READER) -> list[page_reader.PageRead]:
    """Every engine reads the page (in parallel; they are separate model servers or one server taking requests in turn). Never raises."""
    opts = dict(_options(text_layer), reader=reader)

    def one(spec: EngineSpec) -> page_reader.PageRead:
        # OCR parsers (GLM-OCR) are asked in their own wording (a field skeleton); the others get the schema prompt.
        skeleton = spec.prompt_style == "skeleton"
        o = dict(opts, halves=False, layer_text=None) if skeleton else opts
        return page_reader.read_page(page_bytes, spec, skeleton=skeleton, **o)

    with ThreadPoolExecutor(max_workers=max(1, len(specs))) as pool:
        return list(pool.map(one, specs))


def page_words(image_bytes: bytes, text_layer: Optional[TextLayer]) -> Optional[list[Word]]:
    """The words field association works on: the PDF's own, or one Tesseract pass over `image_bytes`. None when the page cannot be read."""
    if text_layer is not None:
        return [(w.text, w.bbox) for w in text_layer.words]
    try:
        return list(locate.page_words(image_bytes))
    except Exception:  # noqa: BLE001 - without words nothing is associated, so nothing is auto
        log.exception("page mode: could not read the page's words; no field can be auto-approved")
        return None


def reread_headings(layout: PageLayout, values: dict[str, str], image_bytes: bytes) -> PageLayout:
    """PageLayout.reread with a higher-resolution Tesseract read of each area of `image_bytes`. A failure keeps the layout as it was."""
    try:
        return layout.reread(values, lambda area: locate.region_words(image_bytes, area))
    except Exception:  # noqa: BLE001 - without the re-read a missing heading stays missing, which only holds fields back
        log.exception("page mode: re-reading missed headings failed; the page's own words are used")
        return layout


def _confidence(t: TieredField) -> float:
    """What the UI shows as confidence for a page-engine value: the share of the three pieces of evidence it has (rules passed, on the page, a
    second reader agrees). 100 = all three; the tier, not this number, is the decision."""
    rules_ok = t.tier != "review" or "readers_disagree" in t.reasons
    return round(100.0 * (bool(rules_ok) + t.grounded + (t.agreed is True)) / 3, 1)


def build_summary(tiers: dict[str, TieredField]) -> ValidationSummary:
    accepted, flagged = {}, {}
    for fid, t in tiers.items():
        res = FieldValidationResult(field_id=fid, value=t.value, confidence=_confidence(t), accepted=t.tier != "review", reasons=list(t.reasons), approval_tier=t.tier)
        (accepted if res.accepted else flagged)[fid] = res
    return ValidationSummary(accepted=accepted, flagged=flagged)


def read_page_first(page_bytes: bytes, text_layer: Optional[TextLayer], matched_template: Optional[TemplateOut], crop_runner, field_image_bytes: bytes,
                    vlm_bytes: Optional[bytes] = None, template_boxes: Optional[dict] = None,
                    selection: Optional[TemplateOut] = None) -> Optional[PageFirstRead]:
    """Read the page with the page engines. `crop_runner()` -> PageExtraction of the template path (called only when a template matched and the
    crop engine is on). `vlm_bytes` is the image every page engine is shown (page_prep.vlm_image); `page_bytes` when None. `template_boxes` are
    the matched template's field boxes on `field_image_bytes`, used when the crop engine did not run. Returns None when page mode cannot be used
    for this page (see the module doc)."""
    if selection is not None:
        schema = selection
        reader = selected_reader(selection)
    else:
        base = base_template(matched_template)
        reader = reader_fields(matched_template, base)
        schema = matched_template or base
    if schema is None or reader is None:
        log.warning("page mode: no %s schema is available to judge the page", document_types.DEFAULT_BASE_SCHEMA)
        return None
    specs = configured_specs()
    if not specs:
        return None
    read_trace.expected([s.name for s in specs])
    all_reads = read_pages(specs, vlm_bytes if vlm_bytes is not None else page_bytes, text_layer, reader)
    read_trace.reads(all_reads)
    reads = [r for r in all_reads if r.ok]
    if not reads:
        log.warning("page mode: no page engine answered; the page goes down the template path")
        return None
    primary = reads[0]
    others: dict[str, dict[str, str]] = {r.engine: {fid: f.value for fid, f in r.fields.items()} for r in reads[1:]}
    crop = None
    if matched_template is not None and config.READER_CROP_ENGINE == "template_path":
        crop = crop_runner()
        others[f"template_{crop.reader}"] = {fid: e.raw_text for fid, e in crop.fields.items()}
        read_trace.template_read(f"template_{crop.reader}", others[f"template_{crop.reader}"])
    page = page_text(field_image_bytes, text_layer, ocr=text_layer is None)
    # Words and template boxes must describe the same image: the crop path's own review image when it made one.
    source = crop.review_image_bytes if crop else field_image_bytes
    boxes = (crop.field_boxes if crop else template_boxes) if matched_template is not None else None
    words = page_words(source, text_layer)
    layout = PageLayout(words, schema.fields, document_type_of(schema)) if words is not None else None
    if layout is not None:  # headings OCR missed are looked for again around the primary reader's values, on the same image
        layout = reread_headings(layout, {fid: f.value for fid, f in primary.fields.items()}, source)
    # CROP_REREAD: the primary engine reads a field's own cell again, cut from the image the template boxes are on (crop_reread.py)
    primary_spec = next(s for s in specs if s.name == primary.engine)
    reread = crop_reread.reader(source, primary_spec, reader) if config.CROP_REREAD != "off" and matched_template is not None else None
    tiers = tier_fields(schema, {fid: (f.value, f.source_text) for fid, f in primary.fields.items()}, primary.engine, others, page, layout, boxes,
                        scan=crop.scan if crop else None, template_reader=f"template_{crop.reader}" if crop else None,
                        page_engines=[r.engine for r in reads[1:]], reread=reread)
    # A smaller schema lacks neighbouring checks. Keep these new reads human-verified until measured.
    if selection is not None:
        for field in tiers.values():
            field.tier = "review"
            if matched_template is None and schema.hints.sample_layout and not field.grounded:
                # Agreement alone cannot recover a value outside the uploaded frame.
                field.value = field.source_text = ""
                field.engines = []
                field.agreed = field.association = None
                field.reasons.append("missing_source")
            field.reasons.append("template_no_match" if matched_template is None else "selected_field")
    elif schema.hints.sample_layout in ("upper", "lower", "crop"):
        for field in tiers.values():
            if field.tier == "auto":
                field.tier = "spot_check"
                field.reasons.append("cropped_layout")
    if config.OCR_BACKEND == "paddleocr" and text_layer is None:
        for field in tiers.values():
            if field.tier == "auto":
                field.tier = "spot_check"
                field.reasons.append("experimental_ocr")
    read_trace.path("page_first")
    return PageFirstRead(
        template=schema, matched=matched_template is not None, tiers=tiers, summary=build_summary(tiers), primary_engine=primary.engine,
        engines_used=[r.engine for r in reads], crop_fields=crop.fields if crop else None,
        crop_review_image=crop.review_image_bytes if crop else None, crop_reader=crop.reader if crop else None,
        engines_down=[s.name for s in specs if s.name not in {r.engine for r in reads}],
        words=words,
    )
