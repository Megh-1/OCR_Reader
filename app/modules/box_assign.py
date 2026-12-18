"""
The template scan: which of the page's words belong to which field of a matched template, using the boxes the user drew - and recovering a
value that spills out of its box from the page words around it.

Input: the field boxes already moved onto this page (alignment, and a text layer's registration shift), the page word layer
(app/modules/page_layer.py) and the template's printed captions (field labels and their aliases, found on the page by
field_grounding.PageLayout). Per field:

1. Seed: the words whose centre lies inside the box, or whose area overlaps it by at least TEXT_LAYER_MIN_WORD_OVERLAP (today's rule).
2. Cell: when ruling lines enclose the box, that ruled rectangle bounds everything below: growth may fill the cell, never cross it.
3. Grow along the line: words before and after the seed on the same printed line, while the gap is at most GROW_MAX_GAP times the line's
   median character width. Stops at a ruling line, another field's seed, a printed caption, or GROW_MAX_X (page width) past the box.
4. Grow downwards, multiline fields only: the next lines whose run of words overlaps the box's column by at least half, each at most
   1.5 line heights below the previous one. Stops at a blank line, a ruling line, another field's seed, a caption, or GROW_MAX_LINES.
5. Exclusivity: a word reached by two fields goes to the one whose drawn box contains its centre. Neither or both: it goes to no field and
   both are flagged "contested".
6. Caption words inside a box (a box drawn over its own caption) are not part of the value.

The value is the assigned words in reading order. Derived fields (from_field, extract_pattern, squash_spaces, optional) are applied
afterwards by field_extraction, exactly as for a cropped read.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field as dc_field
from typing import Optional, Sequence

from app import config
from app.modules.field_extraction import group_lines
from app.modules.field_grounding import PageLayout
from app.modules.page_layer import Box, PageLayer

CELL_MAX_ABOVE, CELL_MAX_BELOW = 0.05, 0.15  # a ruled cell reaching further above / below its box (page fraction) is not taken as its cell
DOWN_MAX_GAP_LINES = 1.5  # a following line of a multiline value starts at most this many line heights below the previous one
DOWN_MIN_OVERLAP = 0.5  # and its run of words overlaps the box's column by at least this share of the run


@dataclass
class Assignment:
    field_id: str
    value: str
    words: list[int]  # word indexes into the layer, reading order
    word_boxes: list[Box]
    drawn_box: Box
    grown_box: Optional[Box]  # span of the assigned words (None when nothing was assigned)
    flags: set[str] = dc_field(default_factory=set)  # overflow_left/right/down, cell_bounded, contested
    source: str = "text_layer"  # "text_layer" | "ocr"
    confidences: list[float] = dc_field(default_factory=list)
    contested_boxes: list[Box] = dc_field(default_factory=list)  # words this field reached that went to no field

    @property
    def confidence(self) -> float:
        return sum(self.confidences) / len(self.confidences) if self.confidences else 0.0


def _centre(b: Box) -> tuple[float, float]:
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _inside(point: tuple[float, float], box: Box) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def _overlap_of_word(word: Box, box: Box) -> float:
    area = (word[2] - word[0]) * (word[3] - word[1])
    if area <= 0:
        return 0.0
    w = max(0.0, min(box[2], word[2]) - max(box[0], word[0]))
    h = max(0.0, min(box[3], word[3]) - max(box[1], word[1]))
    return w * h / area


def _span(boxes: Sequence[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def plausible_cell(cell: Optional[Box], box: Box) -> Optional[Box]:
    """`cell` when it is the box's own cell: no more than GROW_MAX_X wider than the box on either side, CELL_MAX_ABOVE above and
    CELL_MAX_BELOW below it. A scan's broken or doubled rulings can enclose a box in a rectangle half the page wide; that is not its cell."""
    if cell is None:
        return None
    if cell[0] < box[0] - config.GROW_MAX_X or cell[2] > box[2] + config.GROW_MAX_X or cell[1] < box[1] - CELL_MAX_ABOVE or cell[3] > box[3] + CELL_MAX_BELOW:
        return None
    return cell


def caption_groups(layer: PageLayer, fields: Sequence, document_type=None) -> list[frozenset[int]]:
    """The printed captions found on the page (a field label, an alias, or another known heading), each as the set of its words' indexes."""
    words = [(w.text, w.box) for w in layer.words]
    if not words:
        return []
    found = PageLayout(words, fields, document_type)
    # PageLayout drops blank words; the layer never holds any, so its indexes are the layer's
    return [label.words for label in found.labels] if len(found.words) == len(words) else []


def caption_words(layer: PageLayer, fields: Sequence, document_type=None) -> frozenset[int]:
    """Indexes of the layer's words that make up a printed caption."""
    return frozenset(i for group in caption_groups(layer, fields, document_type) for i in group)


class _Grower:
    def __init__(self, layer: PageLayer, fields: Sequence, captions: frozenset[int], seeds: dict[str, set[int]]):
        self.layer, self.fields, self.captions, self.seeds = layer, {f.id: f for f in fields}, captions, seeds
        self.seed_owner = {i: fid for fid, s in seeds.items() for i in s}
        self.max_gap_chars = config.GROW_MAX_GAP
        self.max_x = config.GROW_MAX_X
        self.max_lines = config.GROW_MAX_LINES

    def _blocked(self, i: int, fid: str, limit: Box) -> bool:
        if i in self.captions:
            return True
        owner = self.seed_owner.get(i)
        if owner is not None and owner != fid:
            return True
        return not _inside(_centre(self.layer.words[i].box), limit)

    def _line_char_width(self, line: list[int]) -> float:
        widths = [(self.layer.words[i].box[2] - self.layer.words[i].box[0]) / len(self.layer.words[i].text) for i in line if len(self.layer.words[i].text) >= 1]
        return statistics.median(widths) if widths else self.layer.char_width

    def along(self, fid: str, start: set[int], limit: Box) -> set[int]:
        """`start` extended left and right along each of its lines."""
        words, got = self.layer.words, set(start)
        for li in {self.layer.line_of[i] for i in start}:
            line = self.layer.lines[li]
            gap = self.max_gap_chars * self._line_char_width(line)
            pos = [k for k, i in enumerate(line) if i in got]
            for direction in (-1, 1):
                k = (min(pos) if direction < 0 else max(pos))
                while 0 <= k + direction < len(line):
                    here, nxt = line[k], line[k + direction]
                    a, b = words[here].box, words[nxt].box
                    distance = (b[0] - a[2]) if direction > 0 else (a[0] - b[2])
                    y = (a[1] + a[3]) / 2
                    if distance > gap or self._blocked(nxt, fid, limit):
                        break
                    if self.layer.vertical_between(_centre(a)[0], _centre(b)[0], y) is not None:
                        break
                    got.add(nxt)
                    k += direction
        return got

    def down(self, fid: str, got: set[int], box: Box, limit: Box) -> set[int]:
        """Following lines under the box's column, for a multiline field."""
        words, layer = self.layer.words, self.layer
        added = 0
        last_line = max(layer.line_of[i] for i in got)
        while added < self.max_lines and last_line + 1 < len(layer.lines):
            prev = [i for i in got if layer.line_of[i] == last_line]
            prev_box = _span([words[i].box for i in prev])
            # the run of words of the next line that sits under the box's column
            runs = [[i for i in seg] for seg in layer.segments if seg and layer.line_of[seg[0]] == last_line + 1]
            under = []
            for run in runs:
                span = _span([words[i].box for i in run])
                inter = min(span[2], box[2]) - max(span[0], box[0])
                if span[2] - span[0] > 0 and inter / (span[2] - span[0]) >= DOWN_MIN_OVERLAP:
                    under.append(run)
            if not under:
                break
            run = min(under, key=lambda r: abs(words[r[0]].box[0] - box[0]))
            run_box = _span([words[i].box for i in run])
            height = max(layer.line_height, prev_box[3] - prev_box[1])
            if run_box[1] - prev_box[3] > DOWN_MAX_GAP_LINES * height:
                break  # a blank line between
            if layer.horizontal_between(_centre(prev_box)[1], _centre(run_box)[1], _centre(run_box)[0]) is not None:
                break
            if any(i in self.captions or (self.seed_owner.get(i) not in (None, fid)) for i in run):
                break
            kept = [i for i in run if _inside(_centre(words[i].box), limit)]
            if not kept:
                break
            got |= set(kept)  # the run under the column only: a lower line does not grow sideways into the next cell
            added += 1
            last_line += 1
        return got


def assign(layer: PageLayer, fields: Sequence, captions: Optional[frozenset[int]] = None, document_type=None) -> dict[str, Assignment]:
    """Field id -> Assignment for every field with a box (derived fields, which read another field's text, are skipped). `document_type`
    (app/schemas/document_types.py) gives the captions known for its layout; the default document type when None."""
    words = layer.words
    fields = [f for f in fields if f.from_field is None]
    groups = caption_groups(layer, fields, document_type)
    captions = frozenset(i for g in groups for i in g) if captions is None else captions
    boxes = {f.id: tuple(f.bbox) for f in fields}

    def inside_captions(box: Box) -> set[int]:
        """Caption words a box holds as a whole caption: a value word that merely looks like a caption word is not stripped."""
        return {i for g in groups if all(_inside(_centre(words[j].box), box) for j in g) for i in g}

    # 1. seeds, with a word claimed by two boxes settled now
    raw: dict[str, set[int]] = {}
    for f in fields:
        raw[f.id] = {i for i, w in enumerate(words)
                     if _inside(_centre(w.box), boxes[f.id]) or _overlap_of_word(w.box, boxes[f.id]) >= config.TEXT_LAYER_MIN_WORD_OVERLAP}
    contested: dict[str, set[int]] = {f.id: set() for f in fields}
    claims: dict[int, list[str]] = {}
    for fid, s in raw.items():
        for i in s:
            claims.setdefault(i, []).append(fid)
    for i, fids in claims.items():
        if len(fids) < 2:
            continue
        holders = [fid for fid in fids if _inside(_centre(words[i].box), boxes[fid])]
        for fid in fids:
            if len(holders) == 1 and fid == holders[0]:
                continue
            raw[fid].discard(i)
            if len(holders) != 1:
                contested[fid].add(i)
    seeds = {fid: s - inside_captions(boxes[fid]) for fid, s in raw.items()}

    grower = _Grower(layer, fields, captions, seeds)
    grown: dict[str, set[int]] = {}
    cells: dict[str, Optional[Box]] = {}
    for f in fields:
        box = boxes[f.id]
        cell = plausible_cell(layer.cell_around(box), box)
        cells[f.id] = cell
        if cell is not None:
            limit = cell
        else:
            limit = (box[0] - grower.max_x, 0.0, box[2] + grower.max_x, 1.0)
        got = set(seeds[f.id])
        if got:
            got = grower.along(f.id, got, limit)
            if getattr(f, "multiline", False):
                got = grower.down(f.id, got, box, limit)
        grown[f.id] = got

    # 5. exclusivity over what growth reached
    reached: dict[int, list[str]] = {}
    for fid, s in grown.items():
        for i in s:
            reached.setdefault(i, []).append(fid)
    for i, fids in reached.items():
        if len(fids) < 2:
            continue
        holders = [fid for fid in fids if _inside(_centre(words[i].box), boxes[fid])]
        for fid in fids:
            if len(holders) == 1 and fid == holders[0]:
                continue
            grown[fid].discard(i)
            if len(holders) != 1:
                contested[fid].add(i)

    out: dict[str, Assignment] = {}
    for f in fields:
        box = boxes[f.id]
        chosen = [i for line in group_lines(sorted(grown[f.id]), box=lambda i: words[i].box) for i in line]
        flags: set[str] = set()
        if cells[f.id] is not None:
            flags.add("cell_bounded")
        if contested[f.id]:
            flags.add("contested")
        for i in chosen:
            cx, cy = _centre(words[i].box)
            if cx < box[0]:
                flags.add("overflow_left")
            if cx > box[2]:
                flags.add("overflow_right")
            if cy > box[3]:
                flags.add("overflow_down")
        out[f.id] = Assignment(
            field_id=f.id, value=" ".join(words[i].text for i in chosen), words=chosen, word_boxes=[words[i].box for i in chosen],
            drawn_box=box, grown_box=_span([words[i].box for i in chosen]) if chosen else None, flags=flags, source=layer.source,
            confidences=[words[i].conf for i in chosen], contested_boxes=[words[i].box for i in sorted(contested[f.id])],
        )
    return out


# ------------------------------------------------------------------------------------------------ the scan, for the page-first readers


@dataclass
class TemplateScan:
    """A matched template's assignment of one page, kept for comparing the page engines' values with the boxes (page_tiers)."""

    layer: PageLayer
    assignments: dict[str, Assignment]
    captions: frozenset[int]
    anchors_passed: bool  # the template's anchors were found on this page (type identification confirmed it)
    aligned: bool  # the alignment returned a fit
    registered: frozenset[str] = frozenset()  # fields read through a text-layer registration shift

    def text(self, field_id: str) -> str:
        a = self.assignments.get(field_id)
        return a.value if a else ""

    def contested(self, field_id: str) -> bool:
        a = self.assignments.get(field_id)
        return a is not None and "contested" in a.flags

    def extend_to(self, field_id: str, target: str, prefix_key, same) -> Optional[Assignment]:
        """The field's region extended over the words that directly continue it - the rest of its line, then the following segments of its
        column block (or, failing that, the words before it on its line) - until its text equals `target` by `same(text, target)`.
        `prefix_key(text)` normalises for the prefix test: a word is added only while the text so far is still a prefix of the target.
        Stops at another field's word, a caption, or any word that does not continue the target: it never jumps over words. None when
        no such extension makes the two equal."""
        a = self.assignments.get(field_id)
        if a is None or not a.words or "contested" in a.flags:
            return None
        layer, words = self.layer, self.layer.words
        taken = {i for fid, other in self.assignments.items() if fid != field_id for i in other.words}
        want = prefix_key(target)

        def text_of(idx):
            return " ".join(words[i].text for i in idx)

        def stop(i):
            return i in taken or i in self.captions

        if same(text_of(a.words), target):  # the region already reads the target
            return a

        after: list[int] = []
        last = a.words[-1]
        line = layer.lines[layer.line_of[last]]
        after += line[line.index(last) + 1:]
        seg = layer.segment_of[last]
        block = layer.blocks[layer.block_of[seg]]
        for s in block[block.index(seg) + 1:]:
            after += layer.segments[s]
        current = list(a.words)
        for i in after:
            if stop(i):
                break
            trial = current + [i]
            if not want.startswith(prefix_key(text_of(trial))):
                break
            current = trial
            if same(text_of(current), target):
                return self._extended(a, current)
        first = a.words[0]
        line = layer.lines[layer.line_of[first]]
        current = list(a.words)
        for i in reversed(line[: line.index(first)]):
            if stop(i):
                break
            trial = [i] + current
            if not want.endswith(prefix_key(text_of(trial))):
                break
            current = trial
            if same(text_of(current), target):
                return self._extended(a, current)
        return None

    def _extended(self, a: Assignment, idx: list[int]) -> Assignment:
        words = self.layer.words
        flags = set(a.flags) | {"ai_extended"}
        return Assignment(field_id=a.field_id, value=" ".join(words[i].text for i in idx), words=list(idx), word_boxes=[words[i].box for i in idx],
                          drawn_box=a.drawn_box, grown_box=_span([words[i].box for i in idx]), flags=flags, source=a.source,
                          confidences=[words[i].conf for i in idx])


def scan(layer: PageLayer, fields: Sequence, *, anchors_passed: bool, aligned: bool, registered: frozenset[str] = frozenset(),
         document_type=None) -> TemplateScan:
    captions = caption_words(layer, [f for f in fields if f.from_field is None], document_type)
    return TemplateScan(layer=layer, assignments=assign(layer, fields, captions, document_type), captions=captions, anchors_passed=anchors_passed,
                        aligned=aligned, registered=registered)
