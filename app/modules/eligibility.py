"""
The one policy for automatic approval, used by every path that can produce an `auto` field (page engines: page_tiers.py; template read:
pipeline.process_page; audited trust promotion). A field is `auto` only when NONE of these holds:

  blank                     nothing was read
  <rule findings>           format, check digit, confidence floor or a cross-field check failed
  single_reader / no_second_reader_value / readers_disagree
                            no independent second reader gave the same value
  not_grounded              the value is not on the page (grounding_not_checked: nobody looked)
  <field association>       the value was not found under the field's own heading (field_grounding.py)
  no_validator              no check digit, format rule or passed cross-field check that can judge this field

Readers agreeing is never enough on its own: two models can read the same wrong cell. Free text has no format that can tell a right value
from a wrong one, so it needs a check digit or a passed cross-field check - except a field whose risk is "free_text" (names, addresses,
descriptions), which may go without one when every reader that read them gave exactly the same value, it is on the page and it sits
under the field's own heading (blockers). A "critical" field never goes without a validator. Both are settings on the template field.

Every path calls blockers(); nothing may mark a field auto while it returns a reason.
"""

from __future__ import annotations

from typing import Iterable, Optional

from app.modules.checks import CheckOutcome
from app.modules.field_grounding import Association

# Each field's risk level and whether it is free text are settings on the template field (TemplateField.risk / .free_text), filled in from
# its document type (app/schemas/document_types.py). "critical": a wrong value moves cargo or money - always needs a deterministic validator.
# "free_text": names, addresses and descriptions, which no format can check - may be approved without a validator, but only on the
# strongest evidence a page-first read has (see blockers). "standard" keeps the validator rule. A `free_text` field is not validated by a
# character-class regex: only a check digit, a validator type or a passed cross-field check counts for it.


def risk_level(field) -> str:
    return getattr(field, "risk", "standard")


ASSOCIATION_REASONS = {  # Association.reason -> the reason stored on the field
    "label_not_found": "field_label_not_found",
    "value_in_another_field": "value_in_another_field",
    "value_not_under_label": "value_not_under_label",
    "ambiguous_field_position": "ambiguous_field_position",
    "outside_template_box": "outside_template_box",
    "no_page_words": "page_words_unreadable",
    "blank": "blank",
}
# The value itself could not be tied to the page or to its field. A spot check carrying one of these is never accepted in bulk.
EVIDENCE_REASONS = frozenset({"not_grounded", *ASSOCIATION_REASONS.values()} - {"blank"})


def confirmed_by_checks(outcomes: Iterable[CheckOutcome], rule_findings: dict[str, list[str]]) -> frozenset[str]:
    """Fields named by a cross-field check that passed, provided no field the check relies on failed a rule of its own."""
    return frozenset(
        fid for o in outcomes if o.status == "passed" and not any(rule_findings.get(other) for other in o.fields) for fid in o.fields
    )


def has_suitable_validator(field, check_confirmed: frozenset[str]) -> bool:
    if field.checksum is not None or getattr(field, "validator", None) is not None:
        return True
    if getattr(field, "free_text", False):
        return field.id in check_confirmed
    return field.validation_regex is not None


def blockers(
    *,
    value: str,
    rule_findings: Iterable[str],
    agreed: Optional[bool],
    second_reader: bool,
    grounded: Optional[bool],
    association: Optional[Association],
    validator: bool,
    risk: str = "standard",
    unanimous: bool = False,
) -> list[str]:
    """Every reason this field may not be approved without a person; [] means it may.

    A "free_text" field with no validator is let through only when, besides everything else here, it is not blank, a second reader gave
    exactly the same value after normalisation and no reader gave a different one (`unanimous`), it is on the page, and it was found under its
    own heading with nothing ambiguous. Critical and standard fields always need a validator."""
    reasons = list(rule_findings)
    if not value.strip():
        reasons.append("blank")
    if not second_reader:
        reasons.append("single_reader")
    elif agreed is False:
        reasons.append("readers_disagree")
    elif agreed is None:
        reasons.append("no_second_reader_value")
    if value.strip():
        if grounded is None:
            reasons.append("grounding_not_checked")
        elif not grounded:
            reasons.append("not_grounded")
        if association is None:
            reasons.append("association_not_checked")
        elif not association.confirmed:
            reasons.append(ASSOCIATION_REASONS.get(association.reason or "", "value_not_under_label"))
    free_text_proven = (
        risk == "free_text" and not reasons and value.strip() != "" and second_reader and agreed is True and unanimous
        and grounded is True and association is not None and association.confirmed
    )
    if not validator and not free_text_proven:
        reasons.append("no_validator")
    return reasons


def cap_single_read(template, summary) -> dict[str, list[str]]:
    """The policy for a page read by the template path alone: one reader, so nothing there was confirmed by another and no field stays auto.
    `summary` is validation.validate_fields' result; only ever demotes. Returns {field id: blockers} for every accepted field, which
    anything that would promote a field afterwards (trust.py) must find empty."""
    rule_findings = {fid: r.reasons for fid, r in summary.flagged.items()}
    check_confirmed = confirmed_by_checks(summary.checks, rule_findings)
    fields = {f.id: f for f in template.fields}
    found: dict[str, list[str]] = {}
    for fid, result in summary.accepted.items():
        found[fid] = blockers(
            value=result.value, rule_findings=[], agreed=None, second_reader=False, grounded=None, association=None,
            validator=has_suitable_validator(fields[fid], check_confirmed),
        )
        if result.approval_tier == "auto" and found[fid]:
            result.approval_tier = "spot_check"
            result.reasons = [*result.reasons, *found[fid]]
    return found
