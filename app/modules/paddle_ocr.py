"""Offline PP-OCRv4. Return positioned words or delegate the whole read to Tesseract."""

import logging
import math
from functools import lru_cache
from importlib.metadata import version
from threading import Lock

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)
_lock = Lock()
Word = tuple[str, tuple[float, float, float, float], float]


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
            return ()
        try:
            bgr = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
            rows, _ = engine(bgr, return_word_box=True)
            return _words(rows or (), *image.size)
        except Exception as exc:
            log.warning("PaddleOCR read failed (%s), retrying with Tesseract", type(exc).__name__)
            return ()
