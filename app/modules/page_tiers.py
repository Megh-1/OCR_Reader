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

from dataclasses import dataclass, field as dc_field
from typing import Mapping, Optional

from app.modules import eligibility, validators
from app.modules.field_extraction import FieldExtractionResult
from app.modules.field_grounding import Association, PageLayout
from app.modules.grounding import PageText
from app.modules.validation import validate_fields
from app.utils.compare import NUMERIC_FIELDS, values_agree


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

    @property
    def field_associated(self) -> Optional[bool]:
        return None if self.association is None else self.association.confirmed


def tier_fields(
    template, primary: Mapping[str, tuple[str, str]], primary_engine: str, others: Mapping[str, Mapping[str, str]], page: PageText,
    layout: Optional[PageLayout] = None, boxes: Optional[Mapping[str, list]] = None,
) -> dict[str, TieredField]:
    """`primary`: {field id: (value, source_text)}; `others`: {engine name: {field id: value}} for the second readers (page engines and/or a
    crop engine). `template` is anything with .fields and .checks (a TemplateOut or the seed's TemplateIn). `layout` is the page's words with
    their headings (without it nothing can be auto); `boxes` the matched template's field boxes on the same image."""
    extractions = {
        f.id: FieldExtractionResult(field_id=f.id, raw_text=primary.get(f.id, ("", ""))[0], word_confidences=[], aggregate_confidence=100.0, psm_used=0, source="page")
        for f in template.fields
    }
    summary = validate_fields(template, extractions)
    rule_findings = {fid: r.reasons for fid, r in summary.flagged.items()}
    check_confirmed = eligibility.confirmed_by_checks(summary.checks, rule_findings)
    out: dict[str, TieredField] = {}
    for f in template.fields:
        value, source = primary.get(f.id, ("", ""))
        grounded = bool(value.strip()) and page.grounded(value)
        # Same value: the scorer's comparison, or the same after normalising formatting for this kind of value (validators.comparable).
        kind = validators.comparison_kind(getattr(f, "validator", None), f.id in NUMERIC_FIELDS)
        same = [
            name for name, vals in others.items()
            if value.strip() and (values_agree(f.id, vals.get(f.id, ""), value) or validators.same_after_normalising(kind, vals.get(f.id, ""), value))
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
        association = layout.associate(f.id, value, (boxes or {}).get(f.id)) if layout is not None and value.strip() else None
        rules = list(rule_findings.get(f.id, []))
        reasons = eligibility.blockers(
            value=value, rule_findings=rules, agreed=agreed, second_reader=bool(others), grounded=grounded, association=association,
            validator=eligibility.has_suitable_validator(f, check_confirmed), risk=eligibility.risk_level(f.id),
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
        out[f.id] = TieredField(
            field_id=f.id, value=value, source_text=source, engines=[primary_engine, *same], grounded=grounded, agreed=agreed, tier=tier,
            reasons=reasons, association=association,
        )
    return out
