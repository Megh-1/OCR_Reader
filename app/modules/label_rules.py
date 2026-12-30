"""
Label rules (docs/label-rules.md): what some fields hold when a form prints more than one thing that could be meant. Decisions about the
data, not corrections of a read: every rule only selects, orders or joins what a reader copied off the page. Switch: LABEL_RULES (config.py).

Which rule applies to which field is a setting of the document type (app/schemas/document_types.py, DocumentType.output_rules):

  all_text      the cell's whole printed text, lines joined by one space (a template read: its extract_pattern is not applied)
  hs_codes      every tariff code, in printed order, each once, joined by ", "; taken from the reader's own value and from the codes that
                follow a printed "HS CODE" in its own read of the all_text field
  first_flight  the first leg only: the value up to the second flight number
  airline_code  the 2-character airline code: as printed, from the front of a flight number, or from a listed airline name

Every value, whatever its field: curly quotes become straight, runs of white space one space. Nothing else about the printed characters
changes. What no rule can decide (an airline name not listed) stays as it was read.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Mapping, Optional

from app import config
from app.schemas import document_types

_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2018": "'", "\u2019": "'", "\u201a": "'"})
_HS = r"\d{4}(?:\.?\d{2}){1,3}"  # 6, 8 or 10 digits, dots optional between the pairs
_MARKED_HS = re.compile(rf"H\.?\s?S\.?[\s-]*CODE\s*(?:NO\.?)?\s*[:.]?\s*({_HS})(?![\d.]*\d)", re.I)
_HS_WORDS = re.compile(r"H\.?\s?S\.?[\s-]*CODE\s*(?:NO\.?)?\s*[:.]?\s*", re.I)
_REFERENCE_BLOCK = re.compile(r"\bNO\..*?(?:\bNO\.|\bDT[.:]|\bDATE\b)", re.I | re.S)
_DESIGNATOR = r"(?:[A-Z][A-Z0-9]|[0-9][A-Z])"
_FLIGHT = re.compile(rf"(?<![A-Z0-9/]){_DESIGNATOR}\s?\d{{2,4}}[A-Z]?(?![A-Z0-9])", re.I)
# Airline names as waybills print them -> IATA designator. Public codes; add names as documents need them.
AIRLINE_CODES = {
    "AIR ARABIA": "G9", "AIR FRANCE": "AF", "AIR INDIA": "AI", "ALL NIPPON AIRWAYS": "NH", "BRITISH AIRWAYS": "BA", "CARGOLUX": "CV",
    "CATHAY PACIFIC": "CX", "CHINA AIRLINES": "CI", "EMIRATES": "EK", "ETIHAD AIRWAYS": "EY", "EVA AIR": "BR", "INDIGO": "6E",
    "JAPAN AIRLINES": "JL", "KLM": "KL", "KOREAN AIR": "KE", "LUFTHANSA": "LH", "MALAYSIA AIRLINES": "MH", "OMAN AIR": "WY",
    "QATAR AIRWAYS": "QR", "SALAMAIR": "OV", "SAUDIA": "SV", "SINGAPORE AIRLINES": "SQ", "SRILANKAN AIRLINES": "UL",
    "SWISS INTERNATIONAL AIR LINES": "LX", "THAI AIRWAYS": "TG", "THAI AIRWAYS INTERNATIONAL": "TG", "TURKISH AIRLINES": "TK",
}
SEPARATOR = ", "


def active_rules(document_type: document_types.DocumentType) -> Mapping[str, document_types.OutputRule]:
    """Use the same field definitions in prompts, template reads, comparison and validation."""
    return {fid: rule for fid, rule in document_type.output_rules.items()
            if not rule.expanded_cell or config.EXPAND_GOODS_CELL}


def rules_of(template) -> Mapping[str, document_types.OutputRule]:
    """{field id: rule} for the template's document type; empty when LABEL_RULES is off."""
    if not config.LABEL_RULES:
        return {}
    hints = getattr(template, "hints", None)
    return active_rules(document_types.get(hints.base_schema if hints is not None else None))


def review_reasons(template, values: Mapping[str, str], page_text: str) -> dict[str, str]:
    """Agreement alone cannot resolve two possible output contracts or a choice between codes."""
    if not config.LABEL_RULES:
        return {}
    hints = getattr(template, "hints", None)
    rules = document_types.get(hints.base_schema if hints is not None else None).output_rules
    reasons = {}
    for fid, rule in rules.items():
        if not rule.expanded_cell or fid not in values:
            continue
        if config.EXPAND_GOODS_CELL:
            reasons[fid] = "expanded_cell_requires_review"
        elif rule.name == "hs_codes":
            # Repeated mentions of the same printed code do not create a choice.
            marked = {code.replace(".", "") for code in _MARKED_HS.findall(page_text)}
            if len(marked) > 1:
                reasons[fid] = "multiple_marked_codes"
        elif rule.name == "all_text" and _MARKED_HS.search(values[fid]):
            reasons[fid] = "description_contains_tariff_code"
        elif rule.name == "all_text" and _REFERENCE_BLOCK.search(values[fid]):
            # A numbered reference can follow a multiline description. Do not guess the cut point.
            reasons[fid] = "description_contains_reference"
    return reasons


def tidy(text: str) -> str:
    return " ".join((text or "").translate(_QUOTES).split())


def _hs_list(value: str) -> Optional[list[str]]:
    parts = [p for p in re.split(r"[,;&\s]+", _HS_WORDS.sub(" ", value).strip()) if p]
    return parts if parts and all(re.fullmatch(_HS, p) for p in parts) else None


def hs_codes(value: str, goods: str = "") -> str:
    """Every code of `value` and every marked code of `goods`, once each. The order is the goods text's when it holds all of them. A value
    that is not a list of codes is returned unchanged: it is the validator's to report."""
    own = _hs_list(value) if value.strip() else []
    if own is None:
        return value
    printed = _MARKED_HS.findall(goods or "")
    ordered = [*printed, *own] if set(own) <= set(printed) else [*own, *printed]
    return SEPARATOR.join(dict.fromkeys(ordered))


def first_flight(value: str) -> str:
    flights = list(_FLIGHT.finditer(value))
    return value[:flights[1].start()].rstrip(" ,;/&-") if len(flights) > 1 else value


def airline_code(value: str) -> str:
    text = value.strip().upper()
    if re.fullmatch(_DESIGNATOR, text):
        return text
    m = re.match(rf"({_DESIGNATOR})\s?\d{{2,4}}(?![A-Z0-9])", text)
    return m.group(1) if m else AIRLINE_CODES.get(re.sub(r"[^A-Z0-9 ]", "", text).strip(), value)


def apply(template, values: Mapping[str, str]) -> dict[str, str]:
    """One reader's values with the rules applied ({} rules: unchanged). Applying it twice changes nothing more."""
    rules = rules_of(template)
    if not config.LABEL_RULES:
        return dict(values)
    out = {fid: tidy(v) for fid, v in values.items()}
    goods = next((out.get(fid, "") for fid, r in rules.items() if r.name == "all_text"), "")
    for fid, rule in rules.items():
        if fid not in out:
            continue
        if rule.name == "hs_codes":
            out[fid] = hs_codes(out[fid], goods)
        elif rule.name == "first_flight":
            out[fid] = first_flight(out[fid])
        elif rule.name == "airline_code":
            out[fid] = airline_code(out[fid])
    return out


def complete(template, values: Mapping[str, str], printed: Mapping[str, str]) -> tuple[dict[str, str], frozenset[str]]:
    """The primary reader's values with the rules applied, and the fields that hold more than the reader gave for them (tariff codes found in
    its goods text). `printed` is the template reader's text on a text-layer page: its goods cell holds the printed codes, so it completes a
    list whose own codes it contains."""
    out = apply(template, values)
    rules = rules_of(template)
    more = set()
    goods = next((printed.get(fid) or "" for fid, r in rules.items() if r.name == "all_text"), "")
    for fid, rule in rules.items():
        if rule.name != "hs_codes" or fid not in out:
            continue
        own = _hs_list(values.get(fid) or "") or []
        listed = _hs_list(out[fid]) or []
        codes = _MARKED_HS.findall(goods)
        if listed and set(listed) <= set(codes):
            out[fid] = SEPARATOR.join(dict.fromkeys(codes))
        if set(_hs_list(out[fid]) or []) - set(own):
            more.add(fid)
    return out, frozenset(more)


def items(template, field_id: str, value: str) -> list[str]:
    """The separate values a field holds: the codes of an hs_codes field, else the value itself. Rules and grounding judge each one."""
    rule = rules_of(template).get(field_id)
    return [p for p in value.split(SEPARATOR) if p.strip()] or [value] if rule is not None and rule.name == "hs_codes" else [value]


def _cell_text(layer, box, captions: frozenset[int]) -> list[int]:
    """Indexes of the layer's words in a cell whose template boxes cover only its first lines: the words in the box's column from its top
    down, line by line, until a heading, a ruled line or a gap of more than three lines."""
    from app.modules.field_extraction import group_lines

    words = layer.words
    centre = lambda i: ((words[i].box[0] + words[i].box[2]) / 2, (words[i].box[1] + words[i].box[3]) / 2)  # noqa: E731
    column = [i for i in range(len(words)) if box[0] <= centre(i)[0] <= box[2] and centre(i)[1] >= box[1]]
    out: list[int] = []
    last = None
    for line in group_lines(sorted(column), box=lambda i: words[i].box):
        y = centre(line[0])[1]
        if captions.intersection(line) or (last is not None and (y - last > 4 * max(layer.line_height, 0.005) or layer.horizontal_between(last, y, (box[0] + box[2]) / 2) is not None)):
            break
        out.extend(line)
        last = y
    return out


def template_read(template, fields, read, out, layer=None):
    """The template reader's fields (`out`, after the field options) with the rules applied. `read` is what stood in the boxes before them, so
    an all_text field gets its cell's whole text back. Where the cell is split over several boxes (a tariff code with a box of its own) and the
    page's word layer is given, the text is the cell's words from the first box down."""
    rules = rules_of(template)
    if not config.LABEL_RULES:
        return out
    out = dict(out)
    by_id = {f.id: f for f in fields}
    for fid, rule in rules.items():
        if rule.name != "all_text" or fid not in read or fid not in by_id:
            continue
        source = read[fid]
        text, confidence = source.raw_text, source.aggregate_confidence
        split = [by_id[x] for x, r in rules.items() if r.name == "hs_codes" and x in by_id and by_id[x].from_field is None]
        if split and layer is not None and layer.source == "text_layer":
            from app.modules import box_assign

            boxes = [by_id[fid].bbox, *(f.bbox for f in split)]
            box = (min(b[0] for b in boxes), by_id[fid].bbox[1], max(b[2] for b in boxes), 1.0)
            captions = box_assign.caption_words(layer, [f for f in fields if f.from_field is None], document_types.get(template.hints.base_schema))
            # a printed tariff-code marker is the cell's own text here, not the heading of another cell
            chosen = _cell_text(layer, box, captions - {i for i, w in enumerate(layer.words) if re.match(r"H\.?S\.?|CODE|INV", w.text, re.I)})
            text = " ".join(layer.words[i].text for i in chosen) or text
        out[fid] = replace(source, raw_text=text, aggregate_confidence=confidence)
    ruled = apply(template, {fid: r.raw_text for fid, r in out.items()})
    for fid, value in ruled.items():
        if value != out[fid].raw_text:
            goods = next((out[x] for x, r in rules.items() if r.name == "all_text" and x in out), None)
            took_from_goods = fid in rules and rules[fid].name == "hs_codes" and goods is not None
            out[fid] = replace(out[fid], raw_text=value, aggregate_confidence=min(out[fid].aggregate_confidence or goods.aggregate_confidence, goods.aggregate_confidence) if took_from_goods else out[fid].aggregate_confidence)
    return out
