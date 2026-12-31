"""Offline PP-OCR (RapidOCR, ONNX Runtime). Return positioned words or delegate the whole read to Tesseract."""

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


# Pinned: the word-box output (RapidOCROutput.word_results) and the bundled model set change between releases.
RAPIDOCR_VERSION = "3.10.1"


@lru_cache(maxsize=1)
def _engine():
    try:
        if version("rapidocr") != RAPIDOCR_VERSION:
            raise RuntimeError("Unsupported RapidOCR version")
        from rapidocr import RapidOCR

        # The wheel bundles its default models (PP-OCRv6 small detection and recognition, a mobile direction classifier), so
        # nothing is downloaded. Library logging stays at warning: its info lines would add noise, never page text.
        return RapidOCR(params={
            "Global.log_level": "warning",
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })
    except Exception as exc:
        log.warning("PaddleOCR unavailable (%s), using Tesseract until restart", type(exc).__name__)
        return None


def _words(output, width: int, height: int) -> tuple[Word, ...]:
    """Words with their own quadrilaterals from RapidOCR's word_results, one tuple of (word, score, quad) per detected line.

    Never give a word its whole line box, which could associate a value with a neighbouring cell: a piece without its own box, or
    pieces that do not spell the line, reject the whole read (it goes to Tesseract instead)."""
    lines = output.txts or ()
    if not lines:
        return ()  # nothing detected; RapidOCR then reports a placeholder word_results that must not be read
    if len(output.word_results) != len(lines):
        raise ValueError("Inconsistent word results")
    words = []
    for line, results in zip(lines, output.word_results, strict=True):
        tokens = line.split()
        if not tokens:
            continue
        pieces = [(w, s, b) for w, s, b in results if w.strip()]
        if "".join(w for w, _, _ in pieces) != "".join(tokens):
            raise ValueError("Inconsistent word boxes")
        # RapidOCR splits at visual gaps ("WAYBILL" can come back as "W" + "AYBILL"): join pieces back into the line's
        # whitespace tokens, each token the union of its own pieces' boxes. A piece that straddles two tokens rejects the read.
        start = 0
        for token in tokens:
            text, polygons, confidences = "", [], []
            while len(text) < len(token):
                if start >= len(pieces):
                    raise ValueError("Inconsistent word boxes")
                piece, score, quad = pieces[start]
                start += 1
                if quad is None:
                    raise ValueError("Missing word box")
                text += piece
                polygons.append(quad)
                confidences.append(score)
            if text != token:
                raise ValueError("Word box crosses a token boundary")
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
            words = _words(engine(bgr, return_word_box=True), *image.size)
        except Exception as exc:
            _record("failed")
            log.warning("PaddleOCR read failed (%s), retrying with Tesseract", type(exc).__name__)
            return ()
        _record("successful" if words else "empty")
        return words
