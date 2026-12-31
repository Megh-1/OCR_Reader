"""
Candidate selector (CANDIDATE_SELECTOR, V14 Day 2): choose between the page engines' values for a field on evidence about that field alone.
Off by default. In shadow mode the choice is only recorded in the read trace; nothing a response carries changes.

The candidates for a field are the distinct non-blank values the page engines gave it: the primary's value as tier_fields holds it (after
label rules, the second-reader fallback and template formatting) and each other page engine's value after label rules. A crop engine is not
a candidate; its box only counts as evidence. Each candidate is weighed on:

  rule        it passes the field's own rule (format, check digit, validator type, or a check that reads only this field)
  grounded    it is on the page (every item of a list)
  associated  it is printed under the field's own heading, or it is what the matched template's own box for the field holds

A candidate with all three is *supported*. Another engine's value replaces the primary's only when the primary's is not supported and exactly
one distinct value is. Two supported values are ambiguous and change nothing. A blank or missing reply is never a candidate, so blank votes
never erase a printed value. A blank primary may be filled by the one supported value (the trace report counts each fill, and a false fill
when the label is blank). There are no field-name exceptions and no constants per field. The selector never makes anything auto: tier_fields
sends every changed value to review.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

# Why a field kept or changed its value. Counted by scripts/trace_report.py.
REASONS = ("no_candidates", "single_candidate", "primary_supported", "only_supported", "ambiguous", "none_supported")


@dataclass(frozen=True)
class Candidate:
    value: str
    engines: tuple[str, ...]  # every page engine that gave this value (the same after normalising), the primary first when it is one
    rule: bool
    grounded: bool
    associated: bool

    @property
    def supported(self) -> bool:
        return self.rule and self.grounded and self.associated


@dataclass(frozen=True)
class Selection:
    field_id: str
    primary: str  # the primary's value as tier_fields holds it ("" when blank)
    candidates: tuple[Candidate, ...]
    value: str  # what the selector chooses
    engine: str | None  # the engine whose value replaces the primary's; None when the primary's value is kept
    reason: str

    @property
    def changed(self) -> bool:
        return self.engine is not None


def select(
    field_ids: Sequence[str],
    primary_engine: str,
    values: Mapping[str, str],
    page_engines: Mapping[str, Mapping[str, str]],
    *,
    rule_fails: Callable[[Mapping[str, str]], set[str]],
    grounded: Callable[[str, str], bool],
    associated: Callable[[str, str], bool],
    equal: Callable[[str, str, str], bool],
) -> dict[str, Selection]:
    """`values`: the primary's values; `page_engines`: {engine: {field id: value}} for the other page engines, in their configured order.
    `rule_fails(values)`: the fields whose value fails its own rule; `grounded(field id, value)`, `associated(field id, value)`;
    `equal(field id, a, b)`: the same value as tier_fields compares them."""
    # A field's own rule depends on that field's value only, so one validation per reader covers every field it read.
    fails = {primary_engine: rule_fails(values), **{name: rule_fails(read) for name, read in page_engines.items()}}
    reads = {primary_engine: values, **page_engines}
    out: dict[str, Selection] = {}
    for fid in field_ids:
        groups: list[tuple[str, list[str], bool]] = []  # (value, engines, passes its rule) in reading order, primary first
        for name, read in reads.items():
            v = (read.get(fid) or "").strip()
            if not v:
                continue  # absent and explicit blank alike are no vote
            group = next((g for g in groups if equal(fid, g[0], v)), None)
            if group is None:
                groups.append((v, [name], fid not in fails[name]))
            else:
                group[1].append(name)
        candidates = tuple(Candidate(value=v, engines=tuple(engines), rule=passes, grounded=grounded(fid, v), associated=associated(fid, v))
                           for v, engines, passes in groups)
        own = next((c for c in candidates if primary_engine in c.engines), None)
        supported = [c for c in candidates if c.supported]
        keep = values.get(fid) or ""
        if not candidates:
            out[fid] = Selection(fid, keep, candidates, keep, None, "no_candidates")
        elif len(candidates) == 1 and own is not None:
            out[fid] = Selection(fid, keep, candidates, keep, None, "single_candidate")
        elif own is not None and own.supported:
            out[fid] = Selection(fid, keep, candidates, keep, None, "primary_supported")
        elif len(supported) == 1:
            pick = supported[0]
            out[fid] = Selection(fid, keep, candidates, pick.value, pick.engines[0], "only_supported")
        else:
            out[fid] = Selection(fid, keep, candidates, keep, None, "ambiguous" if supported else "none_supported")
    return out
