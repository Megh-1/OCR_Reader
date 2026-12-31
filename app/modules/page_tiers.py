"""
Tiers for a page read by page engines (sprint Step 4). Approval itself is decided by the shared policy (app/modules/eligibility.py).

For every field of the PRIMARY page engine's read:

  grounded    the value is on the page: in the text layer (a digital page) or fuzzy >= 90 against the whole-page Tesseract words (grounding.py)
  associated  the value is printed under the field's own heading, not merely somewhere on the page (field_grounding.py)
  rules       the field's own regex, the AWB mod-7 check digit and the template's cross-field checks, run by validation.validate_fields (a
              confidence of 100 is passed in so only the format, check-digit and cross-check findings decide; page engines report none)
  agreement   a second independent reader gives the same value, normalised as the scorer does (app/utils/compare.py): the other page engine,
              or a crop engine (our own adapter or Tesseract / the text layer) when a template matched

  auto        = no blocker: not blank, rules pass, agreed, grounded, associated and a suitable validator (eligibility.py)
  review      = a rule fails, or the readers that did read something disagree (none of them equals the primary value)
  spot_check  = everything else, with every missing piece named in `reasons`

A blank value is never auto. With no second reader at all (one page engine and no crop engine) nothing is auto and every field says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field, replace
from typing import Mapping, Optional, Sequence

from app import config
from app.modules import candidate_selector, eligibility, label_rules, read_trace, validators
from app.modules.field_extraction import FieldExtractionResult
from app.modules.field_grounding import Association, PageLayout
from app.modules.grounding import PageText
from app.modules.validation import validate_fields
from app.utils.compare import values_agree


@dataclass
class TieredField:
    field_id: str
    value: str
    source_text: str
    engines: list[str]  # the engines that gave this value (the primary first, then those that agreed with it)
    grounded: bool
    agreed: Optional[bool]  # True: a second reader gave the same value; False: readers disagree; None: no second reader read the field
    tier: str
    reasons: list[str] = dc_field(default_factory=list)
    association: Optional[Association] = None  # None: not assessed (blank value, or no page layout was given)
    # The template scan's region for this field (TEMPLATE_COMBINE): drawn and grown box, its words' boxes and box_assign's flags.
    template_box: Optional[dict] = None

    @property
    def field_associated(self) -> Optional[bool]:
        return None if self.association is None else self.association.confirmed


# A label association that failed only because the heading was not found, or the value was not under it, may be replaced by a template box
# association. One that found the value under another field's heading, or in an ambiguous place, is never overruled.
TEMPLATE_BOX_MAY_REPLACE = frozenset({"label_not_found", "value_not_under_label", "no_page_words"})


def _validate(template, values: Mapping[str, str]):
    return validate_fields(template, {
        f.id: FieldExtractionResult(field_id=f.id, raw_text=values.get(f.id, "") or "", word_confidences=[], aggregate_confidence=100.0, psm_used=0, source="page")
        for f in template.fields})


def _fails_own_rule(summary) -> set[str]:
    """Fields whose value fails a rule about that field alone: its format, check digit or validator type, or a check that reads only it (the
    ISO 4217 list). A failed check between fields does not say which of them is wrong, so it counts for none."""
    out = {fid for fid, r in summary.flagged.items() if any(not x.startswith("cross_check_failed") for x in r.reasons)}
    return out | {o.fields[0] for o in summary.checks if o.status == "failed" and len(set(o.fields)) == 1}


def _take_second_reader(template, values: dict[str, str], others: Mapping[str, Mapping[str, str]], page_engines) -> dict[str, str]:
    """SECOND_READER_FALLBACK: {field id: engine} for the values replaced in `values` (in place). Only a non-blank primary value that fails its
    own rule is replaced, by the first page engine with a non-blank value that passes it."""
    taken: dict[str, str] = {}
    failing = {fid for fid in _fails_own_rule(_validate(template, values)) if values.get(fid, "").strip()}
    for name in page_engines if failing else ():
        read = others[name]
        bad = _fails_own_rule(_validate(template, read))
        for fid in sorted(failing - set(taken)):
            if (read.get(fid) or "").strip() and fid not in bad:
                values[fid], taken[fid] = read[fid], name
    return taken


def _equal(f, a: str, b: str) -> bool:
    """The same value as tier_fields compares two readers: the scorer's comparison, or the same after normalising for this kind of value."""
    compare_as = getattr(f, "compare_as", "text")
    return values_agree(f.id, a, b, compare_as) or validators.same_after_normalising(validators.comparison_kind(getattr(f, "validator", None), compare_as), a, b)


def _reliably_placed(scan, fid: str) -> bool:
    """The matched template places this field: its anchors were found, the alignment fitted, and the field's box is its own."""
    return scan is not None and scan.anchors_passed and scan.aligned and fid in scan.assignments and not scan.contested(fid)


def _evidence(template, page: PageText, layout, boxes, scan, others, template_reader):
    """(grounded, associated) for a field's candidate value, on evidence about that field alone (CANDIDATE_SELECTOR, CROP_REREAD)."""
    by_id = {f.id: f for f in template.fields}
    box_reads = others.get(template_reader or "", {}) if scan is not None and scan.anchors_passed and scan.aligned else {}

    def grounded(fid: str, v: str) -> bool:
        return all(page.grounded(i) for i in label_rules.items(template, fid, v))

    def associated(fid: str, v: str) -> bool:
        found = [] if layout is None else [layout.associate(fid, i, (boxes or {}).get(fid)) for i in label_rules.items(template, fid, v)]
        failed = next((a for a in found if not a.confirmed), None)
        if found and failed is None:
            return True
        # The template box stands in only where it may for a tier: never against another heading or an ambiguous place
        if not config.TEMPLATE_BOX_ASSOCIATION or (failed is not None and failed.reason not in TEMPLATE_BOX_MAY_REPLACE):
            return False
        return (fid in box_reads and fid in scan.assignments and fid not in scan.registered and not scan.contested(fid)
                and _equal(by_id[fid], box_reads.get(fid) or "", v))

    return grounded, associated


def _select(template, values, primary_engine, others, page_engines, page: PageText, layout, boxes, scan, template_reader):
    """CANDIDATE_SELECTOR: the selector's choice per field, on evidence about that field alone (candidate_selector.py)."""
    by_id = {f.id: f for f in template.fields}
    grounded, associated = _evidence(template, page, layout, boxes, scan, others, template_reader)
    return candidate_selector.select(
        [f.id for f in template.fields], primary_engine, values, {n: others[n] for n in page_engines},
        rule_fails=lambda vals: _fails_own_rule(_validate(template, vals)), grounded=grounded, associated=associated,
        equal=lambda fid, a, b: _equal(by_id[fid], a, b))


def _reread(template, values, others, page_engines, page: PageText, layout, boxes, scan, template_reader, skip, read):
    """CROP_REREAD: one reread of each reliably placed field the readers are unsure of (crop_reread.py). Returns ({field id: Reread},
    {field id: value to keep}); a value is kept only where the current one is not supported and the reread's is."""
    by_id = {f.id: f for f in template.fields}
    grounded, associated = _evidence(template, page, layout, boxes, scan, others, template_reader)

    def supported(fid: str, v: str) -> bool:
        return bool(v.strip()) and fid not in _fails_own_rule(_validate(template, {**values, fid: v})) and grounded(fid, v) and associated(fid, v)

    reads, keep = {}, {}
    for f in template.fields:
        current = values.get(f.id, "")
        if f.id in skip or not _reliably_placed(scan, f.id):
            continue  # without reliable alignment the field takes its normal review
        votes = [others[n].get(f.id) or "" for n in page_engines]
        if any(v.strip() and not _equal(f, v, current) for v in votes):
            trigger = "disagreement"
        elif current.strip() and not grounded(f.id, current):
            trigger = "ungrounded"
        else:
            continue
        headings = [label.box for label in (layout.labels if layout is not None else []) if f.id in label.fields]
        r = reads[f.id] = read(f.id, trigger, scan.assignments[f.id].drawn_box, headings)
        if r.value is None or not r.value.strip():
            continue  # failed or blank: never erases
        new = label_rules.apply(template, {f.id: r.value})[f.id] if config.LABEL_RULES else r.value
        reads[f.id] = replace(r, value=new)  # the trace scores what would be kept, not the text before the label rules
        if _equal(by_id[f.id], new, current):
            continue  # the same value: a correlated read confirms nothing
        if supported(f.id, new) and not supported(f.id, current):
            keep[f.id] = new
    return reads, keep


def tier_fields(
    template, primary: Mapping[str, tuple[str, str]], primary_engine: str, others: Mapping[str, Mapping[str, str]], page: PageText,
    layout: Optional[PageLayout] = None, boxes: Optional[Mapping[str, list]] = None, scan=None, template_reader: Optional[str] = None,
    page_engines: Sequence[str] = (), reread=None,
) -> dict[str, TieredField]:
    """`primary`: {field id: (value, source_text)}; `others`: {engine name: {field id: value}} for the second readers (page engines and/or a
    crop engine). `template` is anything with .fields and .checks (a TemplateOut or the seed's TemplateIn). `layout` is the page's words with
    their headings (without it nothing can be auto); `boxes` the matched template's field boxes on the same image. `scan` is the matched
    template's box_assign.TemplateScan of the page and `template_reader` the name its read has in `others` (TEMPLATE_COMBINE and
    TEMPLATE_BOX_ASSOCIATION, config.py). `page_engines` names the other page engines in `others` (SECOND_READER_FALLBACK). `reread` is
    crop_reread.reader(...) when CROP_REREAD is not off: it is called at most once per field."""
    values = {f.id: primary.get(f.id, ("", ""))[0] or "" for f in template.fields}
    completed: frozenset[str] = frozenset()
    if config.LABEL_RULES:  # every reader's values say the same thing about a field before they are compared (docs/label-rules.md)
        printed = others.get(template_reader or "", {}) if scan is not None and scan.layer.source == "text_layer" else {}
        values, completed = label_rules.complete(template, values, printed)
        others = {name: label_rules.apply(template, vals) for name, vals in others.items()}
    read_trace.stage("post_label_rules", values)
    selector_on = config.CANDIDATE_SELECTOR == "on"
    reread_on = reread is not None and config.CROP_REREAD == "on"
    before = _validate(template, values) if config.SECOND_READER_FALLBACK else None
    taken = _take_second_reader(template, values, others, [n for n in page_engines if n in others]) if config.SECOND_READER_FALLBACK else {}
    read_trace.stage("post_fallback", values)
    if config.TEXT_LAYER_FORMATTING and scan is not None and scan.layer.source == "text_layer" and template_reader in others:
        box_text = {f.id: (others[template_reader].get(f.id) or "").strip() for f in template.fields}
        box_fails = _fails_own_rule(_validate(template, box_text))
        for f in template.fields:
            kind = validators.comparison_kind(getattr(f, "validator", None), getattr(f, "compare_as", "text"))
            if box_text[f.id] and box_text[f.id] != values[f.id] and f.id not in box_fails and validators.same_after_normalising(kind, box_text[f.id], values[f.id]):
                values[f.id] = box_text[f.id]
    read_trace.stage("post_template", values)
    selected: dict[str, str] = {}  # CANDIDATE_SELECTOR=on: {field id: engine} for the values the selector replaced
    fallback, unselected = taken, None  # `unselected`: the findings on the values as they stood before the selector replaced any
    if config.CANDIDATE_SELECTOR != "off":
        selections = _select(template, values, primary_engine, others, [n for n in page_engines if n in others], page, layout, boxes, scan, template_reader)
        read_trace.selection(selections)
        if selector_on:
            unselected = _validate(template, values)
            for fid, s in selections.items():
                if s.changed:
                    values[fid], selected[fid] = s.value, s.engine
            taken = {**taken, **selected}  # handled as a fallback: the readers disagree, so it is review and confirms no other field
    reread_kept: dict[str, str] = {}  # CROP_REREAD=on: the fields whose value the reread replaced
    unreread = None  # the findings on the values as they stood before a reread replaced any
    if reread is not None and config.CROP_REREAD != "off":
        reads, keep = _reread(template, values, others, [n for n in page_engines if n in others], page, layout, boxes, scan, template_reader,
                              set(taken), reread)
        read_trace.rereads(reads, keep, dict(values))
        if reread_on:
            unreread = _validate(template, values)
            for fid, v in keep.items():
                values[fid], reread_kept[fid] = v, f"{primary_engine}_reread"
            taken = {**taken, **reread_kept}  # the same model read it again: review, and it confirms no other field
    contract_review = label_rules.review_reasons(template, values, page.layer or page.ocr)
    summary = _validate(template, values)
    rule_findings = {fid: list(r.reasons) for fid, r in summary.flagged.items()}
    # A value taken from the second reader clears no finding on another field, and its passing a check confirms no other field
    for prior, replaced in ((before, fallback), (unselected, selected), (unreread, reread_kept)):
        for fid, r in prior.flagged.items() if replaced else ():
            if fid not in taken:
                rule_findings[fid] = list(dict.fromkeys([*rule_findings.get(fid, []), *r.reasons]))
    check_confirmed = eligibility.confirmed_by_checks([o for o in summary.checks if not set(o.fields) & set(taken)], rule_findings)
    out: dict[str, TieredField] = {}
    use_scan = scan is not None and config.TEMPLATE_COMBINE and template_reader is not None and template_reader in others
    template_findings: dict[str, list[str]] = {}
    if use_scan:
        others = {name: dict(vals) for name, vals in others.items()}  # an extended box replaces the template reader's value
        # The field's own rules on what the template read: a box that read a caption or a neighbour's text fails them and never overrules
        template_findings = {fid: r.reasons for fid, r in validate_fields(template, {
            f.id: FieldExtractionResult(field_id=f.id, raw_text=others[template_reader].get(f.id, ""), word_confidences=[], aggregate_confidence=100.0,
                                        psm_used=0, source="page") for f in template.fields}).flagged.items()}
    for f in template.fields:
        value, source = values[f.id], primary.get(f.id, ("", ""))[1]
        items = label_rules.items(template, f.id, value)  # a list (every HS code) is on the page when each item is
        grounded = bool(value.strip()) and all(page.grounded(i) for i in items)
        # Same value: the scorer's comparison, or the same after normalising formatting for this kind of value (validators.comparable).
        compare_as = getattr(f, "compare_as", "text")
        kind = validators.comparison_kind(getattr(f, "validator", None), compare_as)

        def equal(a: str, b: str, fid=f.id, kind=kind, compare_as=compare_as) -> bool:
            return values_agree(fid, a, b, compare_as) or validators.same_after_normalising(kind, a, b)

        in_box, text_wins, region = False, None, None
        if use_scan and f.id in scan.assignments:
            region = scan.assignments[f.id]
            box_text = others[template_reader].get(f.id, "") or ""
            if value.strip() and box_text.strip() and not equal(box_text, value) and getattr(f, "from_field", None) is None:
                def key(t: str) -> str:
                    return validators.comparable("text", t).replace(" ", "")
                if len(key(value)) > len(key(box_text)):  # the engine read more: the box's region may continue on the page
                    extended = scan.extend_to(f.id, value, key, equal)
                    if extended is not None:
                        region, box_text = extended, extended.value
                        others[template_reader][f.id] = extended.value
            in_box = bool(value.strip()) and not scan.contested(f.id) and equal(box_text, value)
            if (scan.layer.source == "text_layer" and box_text.strip() and value.strip() and not equal(box_text, value)
                    and not scan.contested(f.id) and not template_findings.get(f.id)):
                text_wins = box_text  # the printed characters of a text layer are kept; disagreeing is never auto
        same = [
            name for name, vals in others.items()
            if value.strip() and (values_agree(f.id, vals.get(f.id, ""), value, compare_as) or validators.same_after_normalising(kind, vals.get(f.id, ""), value))
        ]
        read_something = [name for name, vals in others.items() if (vals.get(f.id) or "").strip()]
        if not others:
            agreed = None
        elif same:
            agreed = True
        elif read_something:
            agreed = False
        else:
            agreed = None
        association = None
        if layout is not None and value.strip():
            found = [layout.associate(f.id, i, (boxes or {}).get(f.id)) for i in items]
            association = next((a for a in found if not a.confirmed), found[0])
        if (config.TEMPLATE_BOX_ASSOCIATION and in_box and scan.anchors_passed and scan.aligned and f.id not in scan.registered
                and (association is None or (not association.confirmed and association.reason in TEMPLATE_BOX_MAY_REPLACE))):
            association = Association("confirmed", None, label="template box", label_box=list(region.drawn_box),
                                      value_boxes=[list(b) for b in region.word_boxes], source="template_box")
        rules = list(rule_findings.get(f.id, []))
        reasons = eligibility.blockers(
            value=value, rule_findings=rules, agreed=agreed, second_reader=bool(others), grounded=grounded, association=association,
            validator=eligibility.has_suitable_validator(f, check_confirmed), risk=eligibility.risk_level(f),
            unanimous=agreed is True and set(read_something) <= set(same),
        )
        if rules:
            tier, reasons = "review", rules
        elif value.strip() and agreed is False:
            tier, reasons = "review", ["readers_disagree"]
        elif reasons:
            tier = "spot_check"
        else:
            tier = "auto"
        engines = [primary_engine, *same]
        if f.id in taken:  # the primary engine read something else, so the readers disagree whoever else gave this value
            agreed, tier, engines = False, "review", [taken[f.id], *(n for n in same if n != taken[f.id])]
            why = "crop_reread" if f.id in reread_kept else "candidate_selected" if f.id in selected else "second_reader_used"
            reasons = [*dict.fromkeys([*rules, why])]
        if f.id in completed and tier == "auto":  # put together from another field's text: no reader gave this value for this field
            tier, reasons = "spot_check", ["completed_by_label_rule"]
        if f.id in contract_review and tier == "auto":
            # Even unanimous readers may answer a different question from the approved labels.
            tier, reasons = "spot_check", [contract_review[f.id]]
        if text_wins is not None:
            value, tier = text_wins, "review"
            grounded = page.grounded(value)
            replaced_by = ["crop_reread"] if f.id in reread_kept else ["candidate_selected"] if f.id in selected else []
            reasons = [*dict.fromkeys([*rules, *replaced_by, "template_text_disagrees"])]
        template_box = None
        if region is not None:
            template_box = {"drawn_box": list(region.drawn_box), "grown_box": list(region.grown_box) if region.grown_box else None,
                            "word_boxes": [list(b) for b in region.word_boxes], "flags": sorted(region.flags), "in_box": in_box}
        out[f.id] = TieredField(
            field_id=f.id, value=value, source_text=source, engines=engines, grounded=grounded, agreed=agreed, tier=tier,
            reasons=reasons, association=association, template_box=template_box,
        )
    return out
