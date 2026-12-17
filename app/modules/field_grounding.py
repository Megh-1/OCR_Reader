"""
Field-aware grounding: is a value printed where ITS field is printed?

grounding.py answers "is this value somewhere on the page", which a value that belongs to another field also satisfies. Here the field's
printed label is found first, every word of the page is given to at most one label (the one whose cell it sits in), and a value counts for a
field only when it is read from the words that field's own label owns.

A word belongs to a label when it sits under it (inside the label's column, within a short drop, with no other label nearer) or follows it
on the same line. The captions at the foot of the form are printed under their signature line, so those own the words above them instead. A word two different labels can claim belongs to neither. A column ends at the next label on the same row and is otherwise
kept close to the label's own width, so a neighbour whose heading OCR missed does not widen it far.

Everything is conservative on purpose: a label OCR cannot read, a form with no printed label for a field, or a layout these rules do not
model all end as "not associated", which keeps the field with a person. Nothing here picks the nearest occurrence of a value.

Words are (text, (x0, y0, x1, y1)) in fractions of the upright, processed page: the PDF's text layer, or one whole-page Tesseract pass
(locate.page_words) shared by every field and by the Review screen.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import asdict, dataclass, field as dc_field
from typing import Callable, Iterable, Mapping, Optional, Sequence

from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

Box = tuple[float, float, float, float]
Word = tuple[str, Box]

# Printed headings per field: the standard IATA air waybill captions and the variants airlines commonly print. A template's own field label
# is added for every field, so other document types work from their schema.
LABEL_ALIASES: dict[str, tuple[str, ...]] = {
    "awb_number": ("air waybill number", "air waybill no", "awb number", "awb no", "master air waybill no"),
    "carrier": ("issued by",),
    "shipper_name": ("shipper's name and address", "shipper name and address", "shipper's name", "consignor's name and address", "consignor"),
    "shipper_address": ("shipper's name and address", "shipper name and address", "shipper's address", "consignor's name and address", "consignor"),
    "consignee_name": ("consignee's name and address", "consignee name and address", "consignee's name"),
    "consignee_address": ("consignee's name and address", "consignee name and address", "consignee's address"),
    "agent_name": ("issuing carrier's agent name and city", "issuing carrier's agent", "issuing agent"),
    "agent_iata_code": ("agent's iata code", "agent iata code", "iata code"),
    "airport_of_departure": ("airport of departure (addr. of first carrier) and requested routing", "airport of departure"),
    "airport_of_destination": ("airport of destination",),
    "destination_code": ("destination code",),
    "first_carrier_code": ("by first carrier", "first carrier"),
    "flight_date": ("flight/date", "requested flight/date", "flight and date"),
    "currency": ("currency",),
    "charges_code": ("chgs code", "charges code", "chgs"),
    "declared_value_carriage": ("declared value for carriage",),
    "declared_value_customs": ("declared value for customs",),
    "accounting_information": ("accounting information",),
    "pieces_rcp": ("no. of pieces rcp", "no. of pieces", "number of pieces", "pieces rcp"),
    "gross_weight": ("gross weight", "actual gross weight"),
    "rate_class": ("rate class",),
    "chargeable_weight": ("chargeable weight", "chargeable wt"),
    "rate_charge": ("rate / charge", "rate charge"),
    "total_charge": (),  # "Total" alone is printed in many places: see ANCHORED
    "nature_of_goods": ("nature and quantity of goods (incl. dimensions or volume)", "nature and quantity of goods", "description of goods"),
    "hs_code": ("nature and quantity of goods", "hs code", "hs-code", "hsn code", "h.s. code"),
    "invoice_reference": ("nature and quantity of goods", "invoice no", "inv no", "invoice number"),
    "prepaid_weight_charge": ("weight charge",),
    "total_other_charges_agent": ("total other charges due agent",),
    "total_other_charges_carrier": ("total other charges due carrier",),
    "total_prepaid": ("total prepaid",),
    "executed_date": ("executed on (date)", "executed on"),
    "executed_place": ("at (place)",),
}
# Captions the IATA layout prints over two lines with the second one set to the right ("Rate" above "/ Charge"). For these only, the
# next line's word may start further right than the usual next-line rule allows, as long as it is directly below - no more than one
# line height under the line above - and inside that word's column: between the nearest words to its left and right on that line (or
# TWO_LINE_REACH past its right edge when there is none).
TWO_LINE_CAPTIONS = frozenset({"rate / charge"})
TWO_LINE_REACH = 0.06
# Headings too short to mean anything alone: they count only on the same row as another heading, on the given side of it.
ANCHORED: dict[str, tuple[str, str, str]] = {
    "destination_code": ("to", "by first carrier", "left"),
    "total_charge": ("total", "rate / charge", "right"),
}
# Headings of cells that are not extracted. They matter because they end a neighbour's cell.
OTHER_LABELS: tuple[str, ...] = (
    "shipper's account number", "consignee's account number", "account number", "account no", "reference number", "optional shipping information",
    "handling information", "amount of insurance", "insurance", "sci", "commodity item no", "kg lb", "signature of shipper or his agent",
    "signature of issuing carrier or its agent", "total collect", "total collect charges", "valuation charge", "tax", "other charges",
    "charges at destination", "total charges", "currency conversion rates", "cc charges in dest. currency", "for carrier's use only",
    "not negotiable", "air waybill", "by first carrier", "rate / charge", "collect",
)
# Captions printed UNDER what they name, along the foot of an air waybill: their cell is above them.
FOOTER_CAPTIONS = frozenset({
    "executed on (date)", "executed on", "at (place)", "signature of shipper or his agent", "signature of issuing carrier or its agent",
})
# Cells that hold several lines of running text: their column and depth are larger.
WIDE_FIELDS = frozenset({
    "shipper_name", "shipper_address", "consignee_name", "consignee_address", "agent_name", "accounting_information", "nature_of_goods",
    "hs_code", "invoice_reference", "airport_of_departure",
})

_STOPWORDS = frozenset({"of", "and", "the", "for", "or", "no", "on"})  # a heading may lose one of these to OCR
# One heading word against one OCR word: an OCR misread of a caption is allowed this many edits (insert, delete or change one
# character) by the heading word's length. Three letters or fewer must match exactly. Captions only: values are never matched this way.
CAPTION_EDITS = ((3, 0), (6, 1), (99, 2))
VALUE_SCORE = 90.0  # a text value against the words of a cell; a value with digits must match exactly
VALUE_TOKEN_SCORE, VALUE_COVERAGE = 85.0, 0.9  # a multi-line value: the share of its words found in the cell
SAME_LINE_GAP = 0.03  # between two words of one heading on a line
COLUMN_SLACK_LEFT, COLUMN_NARROW, COLUMN_WIDE = 0.04, 0.04, 0.30  # how far a column reaches past its heading with no neighbour
DROP_NARROW, DROP_WIDE = 0.06, 0.12  # how far below its heading a cell reaches (page fraction)
INLINE_GAP = 0.03  # "Label: value": a heading this close on the left owns the word whatever is above
LEFT_GAP = 0.08  # further than this, a heading on the left says nothing
TEMPLATE_BOX_SLACK = 0.02
# A heading not found in the page's words is looked for again around the value: this far left, above, right and below it (page fractions),
# at up to this many places the value is printed, and at most this many areas per page.
REREAD_MARGINS = (0.15, 0.10, 0.15, 0.04)
REREAD_PLACES, REREAD_MAX_AREAS = 3, 24
REREAD_OVERLAP = 0.5  # an old word this much covered by a heading word found on the re-read is that word misread, and is replaced
# The air waybill number has no printed heading on many forms: it is printed at the top, once on the left and once on the right.
AWB_TOP_BAND = 0.08
_AWB = re.compile(r"^(\d{3})-?\s?(\d{8})$")
_AIRPORT = re.compile(r"^[A-Z]{3}$")
AWB_TOP_POSITION = "standard air waybill number position (top left and top right)"


@dataclass(frozen=True)
class Association:
    """The decision for one field: `status` "confirmed" or "failed", why it failed, the heading used and where the value was read."""

    status: str
    reason: Optional[str] = None
    label: str = ""
    label_box: list[float] = dc_field(default_factory=list)
    value_boxes: list[list[float]] = dc_field(default_factory=list)
    source: str = "label"  # "label" (found under its printed heading) | "template_box" (equal to the text of its matched template box)

    @property
    def confirmed(self) -> bool:
        return self.status == "confirmed"

    def record(self) -> dict:
        return asdict(self)


@dataclass
class _Label:
    phrase: str
    fields: frozenset[str]
    lines: list[list[float]]  # one box per printed line of the heading
    words: frozenset[int]

    @property
    def box(self) -> Box:
        return (min(b[0] for b in self.lines), min(b[1] for b in self.lines), max(b[2] for b in self.lines), max(b[3] for b in self.lines))

    @property
    def wide(self) -> bool:
        return bool(self.fields & WIDE_FIELDS)


def _token(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _value_key(text: str) -> str:
    """How a value and the page's words are compared. With digits, the decimal point, slash and hyphen are part of the value (only spaces,
    thousands commas and surrounding punctuation are dropped); without, only letters count."""
    lowered = text.lower()
    if any(c.isdigit() for c in lowered):
        return re.sub(r"[\s,]", "", lowered).strip(".:;()[]{}'\"|-_/*")
    return re.sub(r"[^0-9a-z]", "", lowered)


def _same_token(wanted: str, got: str) -> bool:
    """A caption word read by OCR as `got`: equal, or within CAPTION_EDITS edits of it."""
    allowed = next(edits for length, edits in CAPTION_EDITS if len(wanted) <= length)
    return wanted == got if allowed == 0 else Levenshtein.distance(wanted, got, score_cutoff=allowed) <= allowed


def _cy(box: Sequence[float]) -> float:
    return (box[1] + box[3]) / 2


def _cx(box: Sequence[float]) -> float:
    return (box[0] + box[2]) / 2


def _on_line(a: Sequence[float], b: Sequence[float]) -> bool:
    return abs(_cy(a) - _cy(b)) <= 0.6 * max(a[3] - a[1], b[3] - b[1])


class PageLayout:
    """The page's words with every heading found and each remaining word given to the heading whose cell it is in. Built once per page."""

    def __init__(self, words: Iterable[Word], fields: Sequence = ()):
        self._fields = list(fields)
        self.words: list[Word] = [(t, tuple(b)) for t, b in words if t.strip()]
        self._tokens = [_token(t) for t, _ in self.words]
        heights = [b[3] - b[1] for _, b in self.words]
        self._height = statistics.median(heights) if heights else 0.0
        self.labels = self._find_labels(fields)
        self._label_words = frozenset(i for label in self.labels for i in label.words)
        self._columns = [self._column(label) for label in self.labels]
        self._owners = {i: self._owner(i) for i in range(len(self.words)) if i not in self._label_words}

    # ---------------------------------------------------------------- headings

    def _matches(self, phrase: str) -> list[tuple[float, list[int]]]:
        """Every place `phrase` is printed: words continuing to the right on the same line, or on the next line under the heading so far.
        A slash may be printed with or without spaces round it, so "Flight/Date" can be one word or two."""
        found = []
        splits = {tuple(t for t in (_token(p) for p in re.split(r"[\s/]+", phrase)) if t)}
        if "/" in phrase:
            splits.add(tuple(t for t in (_token(p) for p in re.split(r"\s+", re.sub(r"\s*/\s*", "/", phrase))) if t))
        for wanted in splits:
            found.extend(self._matches_tokens(list(wanted), phrase in TWO_LINE_CAPTIONS))
        return found

    def _matches_tokens(self, wanted: list[str], two_line: bool = False) -> list[tuple[float, list[int]]]:
        found = []
        for start, token in enumerate(self._tokens):
            if not wanted or not token or not _same_token(wanted[0], token):
                continue
            chosen, missed = [start], 0
            for target in wanted[1:]:
                nxt = self._next_word(chosen, target, two_line)
                if nxt is not None:
                    chosen.append(nxt)
                elif target in _STOPWORDS and missed == 0:
                    missed += 1
                else:
                    break
            else:
                score = sum(fuzz.ratio(w, self._tokens[i]) for w, i in zip(wanted, chosen)) / len(chosen)
                found.append((score, chosen))
        return found

    def _column_of(self, index: int) -> tuple[float, float]:
        """The horizontal extent of word `index`'s column: from the nearest word left of it on its line to the nearest word right of it."""
        box = self.words[index][1]
        same_line = [b for j, (_t, b) in enumerate(self.words) if j != index and _on_line(box, b)]
        lefts = [b[2] for b in same_line if b[2] <= box[0]]
        rights = [b[0] for b in same_line if b[0] >= box[2]]
        return (max(lefts) if lefts else box[0] - TWO_LINE_REACH, min(rights) if rights else box[2] + TWO_LINE_REACH)

    def _next_word(self, chosen: list[int], target: str, two_line: bool = False) -> Optional[int]:
        last = self.words[chosen[-1]][1]
        left = min(self.words[i][1][0] for i in chosen)
        right = max(self.words[i][1][2] for i in chosen)
        best: Optional[tuple[float, int]] = None
        for i, (_, box) in enumerate(self.words):
            if i in chosen or not self._tokens[i] or not _same_token(target, self._tokens[i]):
                continue
            if _on_line(last, box) and -0.005 <= box[0] - last[2] <= SAME_LINE_GAP:
                distance = box[0] - last[2]
            elif 0 < _cy(box) - _cy(last) <= 2.2 * max(self._height, last[3] - last[1]) and box[0] <= right + 0.03 and box[2] >= left - 0.03:
                distance = 1 + _cy(box) - _cy(last)
            elif two_line and len(chosen) == 1 and 0 <= box[1] - last[3] <= max(self._height, last[3] - last[1]) and box[0] >= last[0]:
                lo, hi = self._column_of(chosen[0])
                if not (lo <= box[0] and box[2] <= hi):
                    continue
                distance = 2 + _cy(box) - _cy(last)
            else:
                continue
            if best is None or distance < best[0]:
                best = (distance, i)
        return best[1] if best else None

    def _find_labels(self, fields: Sequence) -> list[_Label]:
        phrases: dict[str, set[str]] = {}
        for f in fields:
            aliases = list(LABEL_ALIASES.get(f.id, ()))
            if f.id not in ANCHORED and (f.id not in LABEL_ALIASES):
                aliases.append(f.label)
            for alias in aliases:
                phrases.setdefault(alias.lower(), set()).add(f.id)
        for other in OTHER_LABELS:
            phrases.setdefault(other, set())

        candidates = []
        for phrase, ids in phrases.items():
            for score, chosen in self._matches(phrase):
                candidates.append((len(chosen), sum(len(self._tokens[i]) for i in chosen), score, phrase, frozenset(ids), chosen))
        labels: list[_Label] = []
        taken: set[int] = set()
        for _n, _length, _score, phrase, ids, chosen in sorted(candidates, key=lambda c: (-c[0], -c[1], -c[2], c[3])):
            if not taken.intersection(chosen):
                taken.update(chosen)
                labels.append(_Label(phrase, ids, self._lines(chosen), frozenset(chosen)))

        for fid, (phrase, anchor_phrase, side) in ANCHORED.items():
            if fid not in {f.id for f in fields}:
                continue
            anchors = [label for label in labels if label.phrase == anchor_phrase]
            for anchor in anchors:
                box = anchor.box
                row = [
                    chosen for _score, chosen in self._matches(phrase)
                    if not taken.intersection(chosen)
                    and self.words[chosen[0]][1][1] <= box[3] and self.words[chosen[0]][1][3] >= box[1]
                    and (self.words[chosen[0]][1][2] <= box[0] if side == "left" else self.words[chosen[0]][1][0] >= box[2])
                ]
                if not row:
                    continue
                # "To" repeats along the routing row: the first one is the first leg's destination. "Total": the one next to its anchor.
                pick = min(row, key=lambda c: self.words[c[0]][1][0])
                taken.update(pick)
                labels.append(_Label(phrase, frozenset({fid}), self._lines(pick), frozenset(pick)))
        return labels

    def _lines(self, indexes: Sequence[int]) -> list[list[float]]:
        merged: list[list[float]] = []
        for i in sorted(indexes, key=lambda i: (_cy(self.words[i][1]), self.words[i][1][0])):
            x0, y0, x1, y1 = self.words[i][1]
            if merged and _on_line(merged[-1], (x0, y0, x1, y1)):
                m = merged[-1]
                merged[-1] = [min(m[0], x0), min(m[1], y0), max(m[2], x1), max(m[3], y1)]
            else:
                merged.append([x0, y0, x1, y1])
        return merged

    # ---------------------------------------------------------------- cells

    def _column(self, label: _Label) -> tuple[float, float]:
        x0, y0, x1, y1 = label.box
        row = [other.box for other in self.labels if other is not label and other.box[1] < y1 and other.box[3] > y0]
        before = [b[2] for b in row if b[2] <= x0]
        after = [b[0] for b in row if b[0] >= x1]
        reach = COLUMN_WIDE if label.wide else COLUMN_NARROW
        left = x0 - (COLUMN_NARROW * 2 if label.wide else COLUMN_SLACK_LEFT)
        return max([left, *before]), min([x1 + reach, *after])

    def _owner(self, index: int):
        """The label whose cell word `index` is in: a _Label, None (no heading claims it) or "ambiguous" (two different ones do)."""
        box = self.words[index][1]
        above: Optional[tuple[float, _Label]] = None
        left: Optional[tuple[float, _Label]] = None
        for label, (lo, hi) in zip(self.labels, self._columns):
            lx0, ly0, _lx1, ly1 = label.box
            if label.phrase in TWO_LINE_CAPTIONS:  # its cell starts under the first line; the second line is set lower and to the right
                ly1 = label.lines[0][3]
            footer = label.phrase in FOOTER_CAPTIONS
            drop = ly0 - box[3] if footer else box[1] - ly1
            in_reach = _cy(box) < ly0 if footer else _cy(box) > ly1
            if in_reach and drop <= (DROP_WIDE if label.wide else DROP_NARROW) and lo <= _cx(box) <= hi:
                # The nearest heading wins; of two on one row, the one whose left edge is closer to the word's.
                if above is None or drop < above[0] or (drop == above[0] and abs(lx0 - box[0]) < abs(above[1].box[0] - box[0])):
                    above = (drop, label)
            for line in label.lines:
                gap = box[0] - line[2]
                if _on_line(line, box) and -0.005 <= gap <= LEFT_GAP and (left is None or gap < left[0]):
                    left = (gap, label)
        if left and above and left[1] is not above[1] and left[1].fields != above[1].fields:
            return left[1] if left[0] <= INLINE_GAP else "ambiguous"
        if left:
            return left[1]
        return above[1] if above else None

    # ---------------------------------------------------------------- values

    def _reading_order(self, indexes: Iterable[int]) -> list[int]:
        rows: list[list[int]] = []
        for i in sorted(indexes, key=lambda i: _cy(self.words[i][1])):
            if rows and _on_line(self.words[rows[-1][0]][1], self.words[i][1]):
                rows[-1].append(i)
            else:
                rows.append([i])
        return [i for row in rows for i in sorted(row, key=lambda i: self.words[i][1][0])]

    def _find(self, value: str, indexes: Iterable[int]) -> list[int]:
        """The words among `indexes` that are `value`: a run of them in reading order, else (four words or more) most of its words."""
        wanted = _value_key(value)
        if not wanted:
            return []
        order = self._reading_order(indexes)
        exact = any(c.isdigit() for c in wanted) or len(wanted) < 5
        count = len(value.split())
        for start in range(len(order)):
            joined = ""
            for end in range(start, min(len(order), start + count + 3)):
                joined += self.words[order[end]][0] + " "
                got = _value_key(joined)
                if got and (got == wanted if exact else fuzz.ratio(got, wanted) >= VALUE_SCORE):
                    return order[start:end + 1]
                if len(got) > len(wanted) + 4:
                    break
        tokens = [_value_key(t) for t in value.split()]
        tokens = [t for t in tokens if t]
        if len(tokens) < 4:
            return []
        free = list(order)
        used: list[int] = []
        missed_digits = False
        for t in tokens:
            digits = any(c.isdigit() for c in t)
            hit = next((i for i in free if (_value_key(self.words[i][0]) == t if digits or len(t) < 4 else fuzz.ratio(_value_key(self.words[i][0]), t) >= VALUE_TOKEN_SCORE)), None)
            if hit is None:
                missed_digits = missed_digits or digits
                continue
            free.remove(hit)
            used.append(hit)
        return used if not missed_digits and len(used) >= VALUE_COVERAGE * len(tokens) else []

    # ---------------------------------------------------------------- headings OCR missed

    def _places(self, value: str) -> list[list[int]]:
        """Up to REREAD_PLACES separate runs of words that are `value`, anywhere on the page."""
        free, places = list(range(len(self.words))), []
        while len(places) < REREAD_PLACES:
            found = self._find(value, free)
            if not found:
                break
            places.append(found)
            free = [i for i in free if i not in found]
        return places

    def reread(self, values: Mapping[str, str], read_area: Callable[[Box], list[Word]]) -> "PageLayout":
        """The layout with headings OCR missed found again. For every field whose value is on the page but whose heading was not found, the
        area around the value is read again (`read_area`: a higher-resolution OCR of one area, words in page fractions). Only words that make
        up a heading are kept from the re-read; no value word is added or changed, and the rules that tie a value to a heading are the same.
        Returns self when no heading is missing or the re-read finds none."""
        found_for = {fid for label in self.labels for fid in label.fields}
        areas: list[Box] = []
        for fid, value in values.items():
            if fid in found_for or not value.strip() or fid not in {f.id for f in self._fields}:
                continue
            for place in self._places(value):
                x0 = min(self.words[i][1][0] for i in place)
                y0 = min(self.words[i][1][1] for i in place)
                x1 = max(self.words[i][1][2] for i in place)
                y1 = max(self.words[i][1][3] for i in place)
                left, above, right, below = REREAD_MARGINS
                area = (max(0.0, x0 - left), max(0.0, y0 - above), min(1.0, x1 + right), min(1.0, y1 + below))
                if not any(a[0] <= area[0] and a[1] <= area[1] and a[2] >= area[2] and a[3] >= area[3] for a in areas):
                    areas.append(area)
        new: list[Word] = []
        for area in areas[:REREAD_MAX_AREAS]:
            new.extend((t, tuple(b)) for t, b in read_area(area) if t.strip())
        if not new:
            return self
        trial = PageLayout(self.words + new, self._fields)
        heading_words = [trial.words[i] for i in sorted(trial._label_words) if i >= len(self.words)]
        if not heading_words:
            return self

        def covered(old: Box) -> bool:
            area = max(1e-9, (old[2] - old[0]) * (old[3] - old[1]))
            for _t, b in heading_words:
                w = min(old[2], b[2]) - max(old[0], b[0])
                h = min(old[3], b[3]) - max(old[1], b[1])
                if w > 0 and h > 0 and w * h / area >= REREAD_OVERLAP:
                    return True
            return False

        kept = [w for i, w in enumerate(self.words) if i in self._label_words or not covered(w[1])]
        return PageLayout(kept + heading_words, self._fields)

    def _awb_at_top(self, value: str) -> Optional[tuple[list[int], list[int]]]:
        """The air waybill number where the IATA form prints it without a heading: a line at the top left and a line at the top right, each
        holding exactly that number (a three-letter airport code may sit between prefix and serial), with a valid check digit, and no
        heading claiming the words. Every other case is None."""
        m = _AWB.match(value.strip())
        if not m:
            return None
        prefix, serial = m.groups()
        if int(serial[:7]) % 7 != int(serial[7]):
            return None
        top = [i for i, (_t, b) in enumerate(self.words) if _cy(b) < AWB_TOP_BAND and i not in self._label_words]
        sides: dict[str, list[int]] = {}
        rows: list[list[int]] = []
        for i in self._reading_order(top):
            if rows and _on_line(self.words[rows[-1][0]][1], self.words[i][1]):
                rows[-1].append(i)
            else:
                rows.append([i])
        for row in rows:
            for side, part in (("left", [i for i in row if _cx(self.words[i][1]) < 0.5]), ("right", [i for i in row if _cx(self.words[i][1]) >= 0.5])):
                if not part:
                    continue
                digits = "".join(re.sub(r"\D", "", self.words[i][0]) for i in part)
                rest = [self.words[i][0] for i in part if not re.search(r"\d", self.words[i][0]) and _token(self.words[i][0])]
                if digits == prefix + serial and len(rest) <= 1 and all(_AIRPORT.match(t) for t in rest):
                    if all(self._owners.get(i) is None for i in part):
                        sides.setdefault(side, part)
        if "left" in sides and "right" in sides:
            return sides["left"], sides["right"]
        return None

    def _inside(self, index: int, box: Sequence[float]) -> bool:
        x0, y0, x1, y1 = box
        b = self.words[index][1]
        return x0 - TEMPLATE_BOX_SLACK <= _cx(b) <= x1 + TEMPLATE_BOX_SLACK and y0 - TEMPLATE_BOX_SLACK <= _cy(b) <= y1 + TEMPLATE_BOX_SLACK

    def associate(self, field_id: str, value: str, template_box: Optional[Sequence[float]] = None) -> Association:
        """Whether `value` is printed in the cell of `field_id`'s own heading (and inside the template's box for it, when one is given)."""
        if not value.strip():
            return Association("failed", "blank")
        if not self.words:
            return Association("failed", "no_page_words")
        own = [label for label in self.labels if field_id in label.fields]
        if not own and field_id == "awb_number":
            at_top = self._awb_at_top(value)
            if at_top:
                used = {"label": AWB_TOP_POSITION, "value_boxes": self._lines(at_top[0]) + self._lines(at_top[1])}
                if template_box is not None and not any(self._inside(i, template_box) for i in (*at_top[0], *at_top[1])):
                    return Association("failed", "outside_template_box", **used)
                return Association("confirmed", None, **used)
        if not own:
            return Association("failed", "label_not_found")
        for label in own:
            found = self._find(value, [i for i, owner in self._owners.items() if owner is label])
            if not found:
                continue
            boxes = self._lines(found)
            used = {"label": label.phrase, "label_box": list(label.box), "value_boxes": boxes}
            if template_box is not None:
                if not all(self._inside(i, template_box) for i in found):
                    return Association("failed", "outside_template_box", **used)
            return Association("confirmed", None, **used)

        # Not in this field's cell: say where it is instead, for the reviewer and the audit of this decision.
        first = own[0]
        used = {"label": first.phrase, "label_box": list(first.box)}
        claimed: Mapping[str, list[int]] = {
            "value_in_another_field": [i for i, o in self._owners.items() if isinstance(o, _Label) and field_id not in o.fields],
            "ambiguous_field_position": [i for i, o in self._owners.items() if o == "ambiguous"],
        }
        for reason, indexes in claimed.items():
            found = self._find(value, indexes)
            if found:
                return Association("failed", reason, value_boxes=self._lines(found), **used)
        return Association("failed", "value_not_under_label", **used)
