"""Offline PP-OCRv4. Return positioned words or delegate the whole read to Tesseract."""

import logging
import math
from collections import Counter
from functools import lru_cache
from importlib.metadata import version
from threading import Lock

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)
_lock = Lock()
Word = tuple[str, tuple[float, float, float, float], float]

# Per-process read outcomes. A configured backend does not prove the model answered: "unavailable" (engine never
# loaded), "empty" (no words) and "failed" (inference error or invalid boxes) all hand the image to Tesseract.
# Counts only, never page text. Guarded by _lock, like the engine itself.
OUTCOMES = ("successful", "empty", "failed", "unavailable")
SUMMARY_EVERY = 50  # log one aggregate line per this many attempted reads
_counts: Counter[str] = Counter()


def counters() -> dict[str, float]:
    """Snapshot: attempted reads, each outcome, and the share that fell back to Tesseract."""
    with _lock:
        return _snapshot()


def reset_counters() -> None:
    with _lock:
        _counts.clear()


def _snapshot() -> dict[str, float]:
    attempted = sum(_counts[o] for o in OUTCOMES)
    fallback = attempted - _counts["successful"]
    return {"attempted": attempted, **{o: _counts[o] for o in OUTCOMES},
            "fallback_share": fallback / attempted if attempted else 0.0}


def _format(snapshot: dict[str, float]) -> str:
    return " ".join(f"{k}={v:.3f}" if isinstance(v, float) else f"{k}={v}" for k, v in snapshot.items())


def log_summary(scope: str) -> None:
    """One INFO line with the counts so far, if anything was attempted. RQ's default worker forks a child per job, so
    the child's counters die with it and the every-SUMMARY_EVERY line never fires there: app/worker.py calls this at
    the end of each job instead. `scope` must not carry page text or file names (a job id is fine)."""
    with _lock:
        snapshot = _snapshot()
    if snapshot["attempted"]:
        log.info("PaddleOCR reads (%s): %s", scope, _format(snapshot))


def _record(outcome: str) -> None:
    # Caller holds _lock.
    _counts[outcome] += 1
    snapshot = _snapshot()
    if snapshot["attempted"] % SUMMARY_EVERY == 0:
        log.info("PaddleOCR reads: %s", _format(snapshot))


@lru_cache(maxsize=1)
def _engine():
    try:
        # Older versions silently ignore return_word_box and only return lines.
        if version("rapidocr-onnxruntime") != "1.4.4":
            raise RuntimeError("Unsupported RapidOCR version")
        from rapidocr_onnxruntime import RapidOCR

        return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    except Exception as exc:
        log.warning("PaddleOCR unavailable (%s), using Tesseract until restart", type(exc).__name__)
        return None


def _words(rows, width: int, height: int) -> tuple[Word, ...]:
    words = []
    for polygon, line, score, boxes, chars, scores in rows:
        # RapidOCR returns character quadrilaterals. Never give each word the
        # entire line box, which could associate a value with a neighbouring cell.
        tokens = line.split()
        if not tokens:
            continue
        if len(tokens) == 1:
            groups = [(tokens[0], [polygon], [score])]
        else:
            letters = [(c, b, s) for c, b, s in zip(chars, boxes, scores, strict=True) if c.strip()]
            if "".join(c for c, _, _ in letters) != "".join(tokens):
                raise ValueError("Inconsistent character boxes")
            groups = []
            start = 0
            for token in tokens:
                part = letters[start:start + len(token)]
                groups.append((token, [b for _, b, _ in part], [s for _, _, s in part]))
                start += len(token)
        for token, polygons, confidences in groups:
            points = np.asarray(polygons, dtype=float).reshape(-1, 2) / (width, height)
            confidence = float(np.mean(confidences))
            if not np.isfinite(points).all() or not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("Invalid OCR result")
            points = points.clip(0, 1)
            left, top = points.min(axis=0).tolist()
            right, bottom = points.max(axis=0).tolist()
            if left >= right or top >= bottom:
                raise ValueError("Empty OCR box")
            words.append((token, (left, top, right, bottom), confidence * 100))
    return tuple(words)


def read(image: Image.Image) -> tuple[Word, ...]:
    with _lock:
        engine = _engine()
        if engine is None:
            _record("unavailable")
            return ()
        try:
            bgr = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
            rows, _ = engine(bgr, return_word_box=True)
            words = _words(rows or (), *image.size)
        except Exception as exc:
            _record("failed")
            log.warning("PaddleOCR read failed (%s), retrying with Tesseract", type(exc).__name__)
            return ()
        _record("successful" if words else "empty")
        return words
