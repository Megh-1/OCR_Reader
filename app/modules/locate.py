"""
Where on the page a read value sits, for the Review screen's highlight.

Display only: it never feeds a tier, a grounding decision or a score (grounding.py decides what is on the page). The stored page image is read
once with OCR (word boxes, whole page), the words are kept in a small cache, and the run of words that best matches the value's source
text is returned as one box per printed line, in fractions of the page (the same space the field boxes of a template use).
"""

from __future__ import annotations

import io
from functools import lru_cache
from typing import Optional

import pytesseract
from PIL import Image
from rapidfuzz import fuzz

from app import config
from app.modules import paddle_ocr

MIN_SCORE = 85.0  # a run of words this similar to the source text is shown; below it the page has nothing worth pointing at
MIN_SCORE_SHORT = 90.0  # ... for a source text of 4 characters or fewer ("BEY" is not "by"): short strings match anything loosely
CLUSTER_TOKEN_SCORE = 85.0  # one word of the value against one OCR word
CLUSTER_COVERAGE = 0.6  # the share of the value's words the group must cover
CLUSTER_DX, CLUSTER_DY = 0.45, 0.12  # how far apart (fractions of the page) words of one value may sit
AMBIGUITY_MARGIN = 5.0  # another run scoring within this of the best one is an equally plausible place: the value was not located
Word = tuple[str, tuple[float, float, float, float]]


@lru_cache(maxsize=64)
def _words_cached(backend: str, image_bytes: bytes) -> tuple[tuple[str, tuple[float, float, float, float], float], ...]:
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    if backend == "paddleocr" and (result := paddle_ocr.read(image)):
        return result
    width, height = image.size
    data = pytesseract.image_to_data(image, config="--psm 6", output_type=pytesseract.Output.DICT)
    words = []
    for text, conf, x, y, w, h in zip(data["text"], data["conf"], data["left"], data["top"], data["width"], data["height"]):
        if not text.strip() or float(conf) < 0:
            continue
        words.append((text.strip(), (x / width, y / height, (x + w) / width, (y + h) / height), float(conf)))
    return tuple(words)


def page_words(image_bytes: bytes) -> tuple[Word, ...]:
    return tuple((t, b) for t, b, _c in page_words_with_confidence(image_bytes))


def page_words_with_confidence(image_bytes: bytes) -> tuple[tuple[str, tuple[float, float, float, float], float], ...]:
    """page_words with OCR confidence (0-100) for each word: the same single, cached read."""
    return _words_cached(config.OCR_BACKEND, image_bytes)


REGION_SCALE = 3  # a heading area is read again at this many times the page's resolution: printed captions are small


def region_words(image_bytes: bytes, region: tuple[float, float, float, float]) -> list[Word]:
    """The words OCR reads in `region` (page fractions) of the page, enlarged REGION_SCALE times, in fractions of the whole page.
    `image_bytes` is the OCR rendering the page's words came from (preprocessing.field_image_bytes: CLAHE-equalised), so the same
    contrast profile is used. Cached per image and area, like page_words."""
    return [(t, b) for t, b, _c in region_words_with_confidence(image_bytes, region)]


def region_words_with_confidence(image_bytes: bytes, region: tuple[float, float, float, float]) -> list[tuple[str, tuple[float, float, float, float], float]]:
    """region_words with OCR confidence (0-100) for each word: the same single, cached read."""
    return list(_region_cached(config.OCR_BACKEND, image_bytes, tuple(round(v, 4) for v in region)))


@lru_cache(maxsize=256)
def _region_cached(backend: str, image_bytes: bytes, region: tuple[float, float, float, float]) -> tuple:
    image = Image.open(io.BytesIO(image_bytes)).convert("L")
    width, height = image.size
    x0, y0 = max(0, int(region[0] * width)), max(0, int(region[1] * height))
    x1, y1 = min(width, int(region[2] * width)), min(height, int(region[3] * height))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return ()
    crop = image.crop((x0, y0, x1, y1))
    crop = crop.resize((crop.width * REGION_SCALE, crop.height * REGION_SCALE), Image.LANCZOS)
    if backend == "paddleocr" and (result := paddle_ocr.read(crop)):
        def page_box(box):
            l, t, r, b = box
            return ((x0 + l * (x1 - x0)) / width, (y0 + t * (y1 - y0)) / height,
                    (x0 + r * (x1 - x0)) / width, (y0 + b * (y1 - y0)) / height)

        return tuple((text, page_box(box), score) for text, box, score in result)
    data = pytesseract.image_to_data(crop, config="--psm 11", output_type=pytesseract.Output.DICT)
    words = []
    for text, conf, x, y, w, h in zip(data["text"], data["conf"], data["left"], data["top"], data["width"], data["height"]):
        if not text.strip() or float(conf) < 0:
            continue
        s = REGION_SCALE
        words.append((text.strip(), ((x0 + x / s) / width, (y0 + y / s) / height, (x0 + (x + w) / s) / width, (y0 + (y + h) / s) / height), float(conf)))
    return tuple(words)


def _lines(boxes: list[tuple[float, float, float, float]]) -> list[list[float]]:
    """One box per printed line: consecutive word boxes whose vertical centres sit within one word height of each other are merged."""
    merged: list[list[float]] = []
    for x0, y0, x1, y1 in boxes:
        if merged:
            last = merged[-1]
            if abs((y0 + y1) / 2 - (last[1] + last[3]) / 2) <= max(y1 - y0, last[3] - last[1]):
                last[0], last[1], last[2], last[3] = min(last[0], x0), min(last[1], y0), max(last[2], x1), max(last[3], y1)
                continue
        merged.append([x0, y0, x1, y1])
    return merged


def locate(words: tuple[Word, ...] | list[Word], source_text: str) -> list[list[float]]:
    """The boxes (one per line) of the run of page words that best matches `source_text`, or [] when nothing matches well enough."""
    needle = " ".join(source_text.lower().split())
    if not needle or not words:
        return []
    count = len(needle.split())
    lowered = [w[0].lower() for w in words]
    best: Optional[tuple[float, int, int]] = None
    for size in sorted({max(1, count - 1), count, count + 1}):
        for start in range(0, len(words) - size + 1):
            score = fuzz.ratio(" ".join(lowered[start:start + size]), needle)
            if best is None or score > best[0]:
                best = (score, start, size)
    if best is not None and best[0] >= (MIN_SCORE_SHORT if len(needle) <= 4 else MIN_SCORE):
        _, start, size = best
        return _lines([w[1] for w in words[start:start + size]])
    return _cluster(words, lowered, needle.split())


def _clusters(words, lowered: list[str], tokens: list[str]) -> list[list[int]]:
    """The groups of page words that each cover most of the value's own words. Only the largest ones, and only groups sharing no word."""
    wanted = [t for t in dict.fromkeys(tokens) if len(t) >= 3]
    if len(wanted) < 2:
        return []
    hits = [(t, i) for t in wanted for i, w in enumerate(lowered) if fuzz.ratio(t, w) >= CLUSTER_TOKEN_SCORE]
    groups: list[list[int]] = []
    for _, seed in hits:
        sx, sy = words[seed][1][0], words[seed][1][1]
        chosen: dict[str, int] = {}
        for t, i in hits:
            x, y = words[i][1][0], words[i][1][1]
            if abs(x - sx) <= CLUSTER_DX and abs(y - sy) <= CLUSTER_DY:
                chosen.setdefault(t, i)
        groups.append(sorted(chosen.values()))
    size = max((len(g) for g in groups), default=0)
    if size < max(2, int(len(wanted) * CLUSTER_COVERAGE + 0.999)):
        return []
    out: list[list[int]] = []
    taken: set[int] = set()
    for group in groups:  # in the order the words were met, so the first of equals is the one locate() marks
        if len(group) == size and not taken.intersection(group):
            taken.update(group)
            out.append(group)
    return out


def _group_lines(words, group: list[int]) -> list[list[float]]:
    return _lines(sorted((words[i][1] for i in group), key=lambda b: (round(b[1], 2), b[0])))


def _cluster(words, lowered: list[str], tokens: list[str]) -> list[list[float]]:
    """A form's columns break the page's reading order, so a multi-line value is not one run of OCR words. Fall back to the words that match
    the value's own words one by one (>= 85 each) and keep the group that sits together on the page and covers most of them."""
    groups = _clusters(words, lowered, tokens)
    return _group_lines(words, groups[0]) if groups else []


def find_matches(words: tuple[Word, ...] | list[Word], source_text: str) -> list[list[list[float]]]:
    """Every distinct place on the page that could be where `source_text` was read, best first, each as its line boxes. One entry: the value
    is located. Several: it is printed more than once (or something almost like it is), and picking one would be a guess."""
    needle = " ".join(source_text.lower().split())
    if not needle or not words:
        return []
    count = len(needle.split())
    lowered = [w[0].lower() for w in words]
    threshold = MIN_SCORE_SHORT if len(needle) <= 4 else MIN_SCORE
    scored: list[tuple[float, int, int]] = []
    for size in sorted({max(1, count - 1), count, count + 1}):
        for start in range(0, len(words) - size + 1):
            score = fuzz.ratio(" ".join(lowered[start:start + size]), needle)
            if score >= threshold:
                scored.append((score, size, start))
    if not scored:
        return [_group_lines(words, g) for g in _clusters(words, lowered, needle.split())]
    top = max(s[0] for s in scored)
    taken: set[int] = set()
    out: list[list[list[float]]] = []
    for score, size, start in sorted((s for s in scored if s[0] >= top - AMBIGUITY_MARGIN), key=lambda s: (-s[0], abs(s[1] - count), s[2])):
        span = range(start, start + size)
        if not taken.intersection(span):
            taken.update(span)
            out.append(_lines([words[i][1] for i in span]))
    return out
