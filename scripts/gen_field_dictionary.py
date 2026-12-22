#!/usr/bin/env python
"""
Generate docs/field-dictionary.md: one row per air waybill field id, built from the code so the document cannot drift from it.

    python scripts/gen_field_dictionary.py                      # write docs/field-dictionary.md
    python scripts/gen_field_dictionary.py --check              # exit 1 when the file on disk differs from what would be written
    python scripts/gen_field_dictionary.py --label-rules-ref <git ref>   # default: f512baa, PR #17's head

Sources:
  * app/schemas/document_types.py   printed label, aliases, risk, compare_as, free text (the document type's per-field settings)
  * scripts/seed_templates.py       data type, format rule, named validator, check digit, cross-field checks, derived/optional fields
  * docs/label-rules.md             the label rules. Read from the working tree when the file is there; otherwise from --label-rules-ref (a
                                    git ref, by default PR #17's head). With neither, the label-rule column says "none recorded" and the
                                    file says so at the top. The goods fields have two contracts there: by default nature_of_goods is the
                                    description only and hs_code a single code; the whole goods cell and every code are experimental
                                    (EXPAND_GOODS_CELL=1). Both are taken from that file; the script stops when its structure changes.

Every example is invented, and the script refuses to write a dictionary whose example fails the field's own format rule, named validator or
check digit. Airport and airline codes in the examples are public vocabulary; the shipment around them is made up.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.modules import validation, validators  # noqa: E402
from app.schemas import document_types  # noqa: E402
from scripts import seed_templates  # noqa: E402

OUT = ROOT / "docs" / "field-dictionary.md"
# PR #17's head, pinned by commit so the dictionary does not change when the branch moves. Pass another ref to read newer rules.
DEFAULT_LABEL_RULES_REF = "f512baae05c368fe128468eea27314c11ac70043"
GOODS_FIELDS = ("nature_of_goods", "hs_code")  # the two fields with a default contract and an experimental (EXPAND_GOODS_CELL=1) one
LABEL_RULES_PATH = "docs/label-rules.md"

# One invented example per field id. Nothing here is taken from a document.
EXAMPLES: dict[str, str] = {
    "awb_number": "999-12345675",
    "carrier": "EXAMPLE AIRLINES",
    "shipper_name": "NORTHGATE TRADING CO",
    "shipper_address": "1 SAMPLE ROAD SPRINGFIELD 000000",
    "consignee_name": "HARBOUR IMPORTS LTD",
    "consignee_address": "2 EXAMPLE STREET TESTVILLE 111111",
    "agent_name": "SAMPLE FREIGHT AGENTS",
    "agent_iata_code": "14-3 4567",
    "airport_of_departure": "SINGAPORE",
    "airport_of_destination": "LONDON",
    "destination_code": "LHR",
    "first_carrier_code": "XY",
    "flight_date": "XY0123/14MAR",
    "currency": "USD",
    "charges_code": "PP",
    "declared_value_carriage": "NVD",
    "declared_value_customs": "NCV",
    "accounting_information": "FREIGHT PREPAID",
    "pieces_rcp": "12",
    "gross_weight": "345.5",
    "rate_class": "Q",
    "chargeable_weight": "350.0",
    "rate_charge": "2.50",
    "total_charge": "875.00",
    "nature_of_goods": "WIDGETS",  # description only; the experimental whole-cell example comes from the label rules
    "hs_code": "1234.56",
    "invoice_reference": "INV 000123",
    "prepaid_weight_charge": "875.00",
    "total_other_charges_agent": "20.00",
    "total_other_charges_carrier": "15.00",
    "total_prepaid": "910.00",
    "executed_date": "14 MAR 2026",
    "executed_place": "SINGAPORE",
}

DATA_TYPE_WORDS = {"string": "text", "enum": "one of a list"}


def read_label_rules(ref: str | None) -> tuple[str | None, str]:
    """(text of docs/label-rules.md, where it came from). None when it exists nowhere we can read."""
    path = ROOT / LABEL_RULES_PATH
    if path.is_file():
        return path.read_text(encoding="utf8"), "the working tree"
    if ref:
        done = subprocess.run(["git", "show", f"{ref}:{LABEL_RULES_PATH}"], cwd=ROOT, capture_output=True, text=True, encoding="utf8")
        if done.returncode == 0:
            return done.stdout, f"git ref {ref}"
    return None, "nowhere"


def parse_label_rules(text: str | None) -> tuple[dict[str, str], str, str]:
    """(field id -> rule, the rule that holds for every field, the open question), all as written in docs/label-rules.md."""
    per_field: dict[str, str] = {}
    general = ""
    open_question = ""
    if not text:
        return per_field, general, open_question
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else []
        if len(cells) < 2 or set(cells[0]) <= set("-: ") or cells[0].lower() == "field":
            continue
        name = cells[0].strip("`")
        if name == "every field":
            general = cells[1]
        elif re.fullmatch(r"[a-z0-9_]+", name):
            per_field[name] = cells[1]
    m = re.search(r"\*\*Open question\.\*\*(.*?)(?:\n\s*\n|\Z)", text, re.S)
    if m:
        open_question = " ".join(m.group(1).split())
    return per_field, general, open_question


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", " ".join(text.split()))


def _paragraphs(text: str) -> list[str]:
    return [" ".join(p.split()) for p in re.split(r"\n\s*\n", text)]


def parse_goods_contract(text: str | None) -> dict | None:
    """The two contracts of nature_of_goods and hs_code, as written in docs/label-rules.md: the default ones (in its introduction), the experimental
    ones (rows of its table, switched on by EXPAND_GOODS_CELL=1) and the two paragraphs on how the app treats them. None for a file that predates
    EXPAND_GOODS_CELL. A file that mentions it but no longer has this structure stops the script: the dictionary must not state a stale rule."""
    if not text or "EXPAND_GOODS_CELL" not in text:
        return None
    lines = text.splitlines()
    first_row = next((i for i, line in enumerate(lines) if line.lstrip().startswith("|")), len(lines))
    sentences = _sentences("\n".join(lines[:first_row]))
    description = next((x for x in sentences if "description separately" in x), "")
    single = next((i for i, x in enumerate(sentences) if "single HS code" in x), None)
    hs = ""
    if single is not None:
        hs = sentences[single] + (" " + sentences[single + 1] if single + 1 < len(sentences) and sentences[single + 1].startswith("Do not silently") else "")
    rows: dict[str, tuple[str, str]] = {}
    for line in lines[first_row:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.lstrip().startswith("|") else []
        if len(cells) >= 3 and cells[0].strip("`") in GOODS_FIELDS:
            rows[cells[0].strip("`")] = (cells[1], cells[2].strip("`"))
    paragraphs = _paragraphs(text)
    expansion_off = next((p for p in paragraphs if p.startswith("With label rules enabled and expansion off")), "")
    expanded = next((p for p in paragraphs if p.startswith("In expanded mode")), "")
    if not (description and hs and set(rows) == set(GOODS_FIELDS) and expansion_off and expanded and "EXPAND_GOODS_CELL=1" in text and "experimental" in text.lower()):
        raise SystemExit(f"{LABEL_RULES_PATH} mentions EXPAND_GOODS_CELL but no longer has the goods contract this script reads (the default rules in the introduction, "
                         "the two experimental rows, the 'expansion off' and 'expanded mode' paragraphs). Update scripts/gen_field_dictionary.py with it.")
    return {"default": {"nature_of_goods": description, "hs_code": hs}, "experimental": rows, "expansion_off": expansion_off, "expanded": expanded}


def esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def validator_cell(field, checks_for: list[str]) -> str:
    parts = []
    if field.validation_regex:
        parts.append("format rule")
    if field.validator:
        parts.append(f"`{field.validator}`")
    if field.checksum:
        parts.append(f"check digit `{field.checksum}`")
    if checks_for:
        parts.append("cross-check: " + ", ".join(f"`{c}`" for c in checks_for))
    return "; ".join(parts) if parts else "none"


def blank_cell(field_id: str, optional_in: list[str]) -> str:
    if optional_in:
        return "Only in " + ", ".join(f"`{t}`" for t in optional_in) + " (derived from the goods text; a person still checks it, never `auto`)"
    return "No. A blank read is never `auto`; it goes to review"


def example_problems(field, value: str) -> list[str]:
    problems = []
    if field.validation_regex and not re.fullmatch(field.validation_regex, value):
        problems.append("fails its format rule")
    if field.validator and not validators.passes(field.validator, value):
        problems.append(f"fails validator {field.validator}")
    if field.checksum and validation.CHECKSUMS[field.checksum](value) is not True:
        problems.append("fails its check digit")
    return problems


def goods_section(goods: dict) -> list[str]:
    exp = goods["experimental"]
    return [
        "## Goods fields: default and experimental contract",
        "",
        "`nature_of_goods` and `hs_code` have two contracts. **By default `nature_of_goods` is the description only and `hs_code` is a single code.** "
        "The whole goods cell and every code are experimental: they are produced only with `EXPAND_GOODS_CELL=1` (together with `LABEL_RULES=1`) and are for "
        "measurement, not for the export. Both contracts are quoted from `docs/label-rules.md`.",
        "",
        "| Field | Default contract | Experimental contract (`EXPAND_GOODS_CELL=1`) |",
        "|---|---|---|",
        *[f"| `{fid}` | {esc(goods['default'][fid])} | {esc(exp[fid][0])} (example `{esc(exp[fid][1])}`) |" for fid in GOODS_FIELDS],
        "",
        "How the app treats them (label-rules.md):",
        "",
        f"* Default: {goods['expansion_off']}",
        f"* Experimental: {goods['expanded']}",
        "",
    ]


def build(label_rules_ref: str | None = DEFAULT_LABEL_RULES_REF) -> str:
    awb = document_types.AIR_WAYBILL
    template = seed_templates.AIR_WAYBILL
    by_id = {f.id: f for f in template.fields}
    ids = list(awb.fields)
    if set(ids) != set(by_id) or len(ids) != 33:
        raise SystemExit(f"document type has {len(ids)} fields, template {len(by_id)}: they must be the same 33 ids")

    # templates of the same document type that mark a field optional
    optional_in: dict[str, list[str]] = {}
    for t in (seed_templates.AIR_WAYBILL, seed_templates.AIR_WAYBILL_ROUTING, seed_templates.AIR_WAYBILL_BKK):
        for f in t.fields:
            if f.optional:
                optional_in.setdefault(f.id, []).append(t.template_id)

    checks_of: dict[str, list[str]] = {}
    for c in seed_templates._AWB_CHECKS:
        for fid in {*c.field_ids(), *([c.target] if c.target else [])}:
            checks_of.setdefault(fid, []).append(c.id)

    text, source = read_label_rules(label_rules_ref)
    rules, general_rule, open_question = parse_label_rules(text)
    goods = parse_goods_contract(text)
    if goods:  # the table rows of the two goods fields are the experimental contract; the default one is in the introduction
        for fid in GOODS_FIELDS:
            rule, example = goods["experimental"][fid]
            rules[fid] = (f"**Default:** {goods['default'][fid]} **Experimental (`EXPAND_GOODS_CELL=1`):** {rule}. Experimental example: `{example}`")

    rows = []
    for fid in ids:
        s, f = awb.fields[fid], by_id[fid]
        example = EXAMPLES[fid]
        problems = example_problems(f, example)
        if problems:
            raise SystemExit(f"example for {fid} {', '.join(problems)}")
        aliases = ", ".join(s.aliases) if s.aliases else ("none (found next to its anchor)" if fid == "total_charge" else f.label.lower())
        if s.free_text and s.risk != "free_text":
            risk = f"{s.risk} (free text)"
        else:
            risk = s.risk
        data_type = DATA_TYPE_WORDS.get(f.data_type, f.data_type) + (", several lines" if f.multiline else "")
        rule = rules.get(fid, "")
        rows.append(
            f"| `{fid}` | {esc(s.reader.label)} | {esc(aliases)} | {data_type} | {risk} | "
            f"{validators.comparison_kind(f.validator, s.compare_as)} | {validator_cell(f, checks_of.get(fid, []))} | {blank_cell(fid, optional_in.get(fid, []))} | "
            f"{esc(rule) if rule else '-'} | `{esc(example)}` |"
        )

    formats = [f"* `{fid}`: `{by_id[fid].validation_regex}`" for fid in ids if by_id[fid].validation_regex]

    label_note = (
        f"Label rules are read from {LABEL_RULES_PATH} ({source})." if text
        else f"{LABEL_RULES_PATH} was not found, so the label-rule column is empty: regenerate once it is on this branch."
    )
    decisions = [
        "**Which flight is the first leg?** " + (open_question or "Some forms print the first leg's flight in the \"By first carrier\" cell and the later legs under "
                                                  "\"Flight/Date\". The app takes the first flight of the \"Flight/Date\" cell.")
        + " The client has to say which one the export holds.",
        "**Blank, unreadable and absent are one empty value today.** The reader returns an empty string for a field it cannot find and for one that is printed "
        "empty, a form without the box has no field at all, and a blank is never `auto`. Decide whether the three statuses below must reach the export, "
        "and whether a field printed empty on purpose (for example Accounting Information) may be approved without a person.",
        "**Which fields may be empty on a valid waybill?** Only `hs_code` and `invoice_reference` are marked optional, and only in one form. Everything else "
        "is treated as required. The client knows which of the others airlines leave empty.",
        "**More than one goods row.** The reader's wording for pieces, weights, rate class, rate and total is \"the first goods row\". A shipment with "
        "several rows loses the others. Decide whether the export needs a list of rows.",
        "**Dates.** `flight_date` and `executed_date` are exported as printed (`14 MAR 2026`, `XY0123/14MAR`); two readings are compared as dates, but "
        "the value is not converted. Decide whether the export should carry an ISO date as well.",
        "**Risk levels.** The `critical` / `standard` / `free_text` setting of each field decides whether a validator is needed before `auto`. The client "
        "should confirm the list, for instance whether the agent's IATA code and the executed date are really `standard`.",
        "**Goods: one description and one code, or the whole cell and every code?** By default `nature_of_goods` is the description only and `hs_code` is "
        "a single code (a page with several different marked codes goes to a person, who chooses). The whole goods cell in `nature_of_goods` (description, "
        "tariff codes, invoice and job references, dimensions) and every code in `hs_code` exist only as an experiment (`EXPAND_GOODS_CELL=1`): every "
        "reading of it needs a person, and it needs its own adjudicated labels before any accuracy claim. The client has to say which contract the export "
        "holds, and, if it is the whole cell, whether `hs_code` and `invoice_reference` stay as separate fields next to a `nature_of_goods` that repeats "
        "their text.",
    ]

    lines = [
        "# Field dictionary: air waybill",
        "",
        "Generated by `scripts/gen_field_dictionary.py` from `app/schemas/document_types.py`, `scripts/seed_templates.py` and `docs/label-rules.md`. "
        "Do not edit by hand: change the code or the label rules and run the script again.",
        "",
        label_note,
        "",
        f"All {len(ids)} field ids of the `air_waybill` document type, in the order the reader asks for them. Examples are invented.",
        "",
        "| Field id | Printed label | Aliases (headings looked for) | Data type | Risk | Compared as | Validator | Blank allowed | Label rule | Example |",
        "|---|---|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        "Reading the columns:",
        "",
        "* **Risk**: `critical` always needs a deterministic validator before `auto`; `standard` needs one too; `free_text` (names, addresses, "
        "descriptions) may go without one only on the strongest evidence (`docs/approval-policy.md`). \"(free text)\" on another level means a "
        "character-class format rule does not count as validation for it.",
        "* **Compared as**: how two readers' values are compared for agreement (`amount`, `date`, `airport`, `code`, `text`). The value kept is always the "
        "printed one.",
        "* **Validator**: \"format rule\" is a regular expression (listed below), a named validator is code in `app/modules/validators.py`, a check digit is "
        "in `app/modules/validation.py`, and a cross-check is a fact about two or more fields (`scripts/seed_templates.py`).",
        "* **Blank allowed**: whether an empty value can ever be accepted without a person. Today it cannot, except where the table says so.",
        "",
        *(["Rule for every field: " + general_rule, ""] if general_rule else []),
        *(goods_section(goods) if goods else []),
        "## The three statuses of a field",
        "",
        "A field on a document is in exactly one of these. They need to stay apart in the labels, the review screen and the export.",
        "",
        "| Status | Meaning | Example |",
        "|---|---|---|",
        "| **absent** | The field is not on this form. The form has no such box, or the document is a different form or type. | A form variant without a Declared Value for Customs box. |",
        "| **unreadable** | The field is on the form, a value is printed or written there, and it cannot be read with confidence (smudged, cut off, too small). | A weight cell that is torn. |",
        "| **blank** | The field is on the form and is printed empty. Nothing was written. | An Accounting Information box with no text. |",
        "",
        "What the code does today:",
        "",
        "* The page reader is told to return an empty string for a field it cannot find **or** cannot read with confidence. It does not say which.",
        "* The labels file (`doc_id, field_id, value, verified_by`) and the scorer have one empty value as well. An empty label and an empty reading "
        "count as agreeing, so a field a person could not read and wrote down as empty scores as right when the reader also returns nothing.",
        "* A blank is never `auto` (`blank` in `app/modules/eligibility.py`). That is safe, and it is also why a field that is legitimately "
        "empty costs a review.",
        "* A template can leave a field out (absent for that form), but nothing records that it was left out on purpose.",
        "",
        "Which of the three the export must show is a client decision (below).",
        "",
        "## Needs client decision",
        "",
        *[f"{i}. {d}" for i, d in enumerate(decisions, 1)],
        "",
        "## Format rules",
        "",
        "The regular expressions behind \"format rule\" (`scripts/seed_templates.py`, template `air_waybill`):",
        "",
        *formats,
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if docs/field-dictionary.md is out of date")
    ap.add_argument("--label-rules-ref", default=DEFAULT_LABEL_RULES_REF, help="git ref to read docs/label-rules.md from when it is not in the working tree")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    text = build(args.label_rules_ref)
    if args.check:
        same = args.out.is_file() and args.out.read_text(encoding="utf8") == text
        print("up to date" if same else "OUT OF DATE: run scripts/gen_field_dictionary.py")
        return 0 if same else 1
    args.out.write_text(text, encoding="utf8", newline="\n")
    print(f"wrote {args.out.relative_to(ROOT)} ({text.count(chr(10))} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
