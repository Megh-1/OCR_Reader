"""
Benchmark-only read trace (READ_TRACE_DIR). Off unless that directory is set; then every page a worker reads writes one JSON file there.

Why: the v14 observer joined its evidence to the scorer on final values, so two pages with identical output collided. Here each page gets a
run-local random key, and the file also names the batch, the document's position in it and the page index, so the scorer joins on those
and never on values. The key is never put in a response, the database or a log.

What a file holds: the engines expected to read the page, every reader call (engine, one failure class per attempt, never a response body),
each engine's raw values with presence (key missing from the reply vs an explicit blank), the values after label rules, after the second-reader
fallback and after template text-layer formatting, and the final value and tier. The values are real document text, so the directory must be
in the approved private environment and must not outlive the run: scripts/bench_vlm_input.py --trace uses a temporary directory and only
counts leave it (scripts/trace_report.py).

Observing never changes a reading: every hook copies what it is given, swallows its own errors and returns nothing.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import config

log = logging.getLogger(__name__)

# Per attempt of one reader call. "ok" is the only success.
FAILURE_CLASSES = ("timeout", "transport", "bad_status", "empty_answer", "parse_failure", "decode_failure", "other_error")


@dataclass
class _Document:
    batch_id: str
    position: int
    attempt: int


@dataclass
class _Page:
    document: _Document
    page_index: int
    key: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.perf_counter)
    expected_engines: list[str] | None = None  # None: page mode was not tried on this page
    calls: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, dict[str, Any]] = field(default_factory=dict)
    stages: dict[str, dict[str, str]] = field(default_factory=dict)
    selector: dict[str, dict[str, Any]] = field(default_factory=dict)  # CANDIDATE_SELECTOR: fields with more than one candidate, or changed
    selector_reasons: dict[str, str] = field(default_factory=dict)  # CANDIDATE_SELECTOR: every field's reason
    rereads: dict[str, dict[str, Any]] = field(default_factory=dict)  # CROP_REREAD: each field reread
    path: str | None = None  # "page_first" or "template_path"
    final: dict[str, dict[str, str]] | None = None
    error: str | None = None


_document: ContextVar[_Document | None] = ContextVar("read_trace_document", default=None)
_page: ContextVar[_Page | None] = ContextVar("read_trace_page", default=None)


def enabled() -> bool:
    return bool(config.READ_TRACE_DIR)


@contextmanager
def document(batch_id: str, position: int, attempt: int) -> Iterator[None]:
    if not enabled():
        yield
        return
    token = _document.set(_Document(batch_id, position, attempt))
    try:
        yield
    finally:
        _document.reset(token)


@contextmanager
def page(page_index: int) -> Iterator[None]:
    """Around one page's processing. The file is written even when the page raises (the error's type is kept, never its message)."""
    doc = _document.get()
    if not enabled() or doc is None:
        yield
        return
    current = _Page(doc, page_index)
    token = _page.set(current)
    try:
        yield
    except BaseException as exc:
        current.error = type(exc).__name__
        raise
    finally:
        _page.reset(token)
        _write(current)


def _guard(fn):
    """A hook that fails must not fail the page: it logs its own exception type and gives up."""
    def wrapper(*args, **kwargs):
        if _page.get() is None:
            return
        try:
            fn(_page.get(), *args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - observing must never change the reading
            log.warning("read trace: %s failed (%s)", fn.__name__, type(exc).__name__)
        return
    return wrapper


@_guard
def expected(current: _Page, engines: list[str]) -> None:
    current.expected_engines = list(engines)


@_guard
def reads(current: _Page, page_reads) -> None:
    """Every page engine's PageRead, failed ones included."""
    for r in page_reads:
        current.calls.append({"engine": r.engine, "attempts": list(r.attempt_log), "ok": bool(r.ok)})
        current.raw[r.engine] = {
            "ok": bool(r.ok),
            "values": {fid: f.value for fid, f in r.fields.items()},
            "present": sorted(fid for fid, f in r.fields.items() if f.present),
        }


@_guard
def template_read(current: _Page, name: str, values: Mapping[str, str]) -> None:
    """The crop path's own read, a second reader when a template matched. Every field is present: the crop path reads each box."""
    current.raw[name] = {"ok": True, "values": {k: v or "" for k, v in values.items()}, "present": sorted(values)}


@_guard
def stage(current: _Page, name: str, values: Mapping[str, str]) -> None:
    current.stages[name] = {k: v or "" for k, v in values.items()}


@_guard
def selection(current: _Page, selections) -> None:
    """CANDIDATE_SELECTOR: each field's choice (stage "selector"), its reason, and the candidates with their evidence where there was a choice."""
    current.stages["selector"] = {fid: s.value for fid, s in selections.items()}
    current.selector_reasons = {fid: s.reason for fid, s in selections.items()}
    current.selector = {
        fid: {"reason": s.reason, "engine": s.engine, "candidates": [
            {"engines": list(c.engines), "value": c.value, "rule": c.rule, "grounded": c.grounded, "associated": c.associated} for c in s.candidates]}
        for fid, s in selections.items() if len(s.candidates) > 1 or s.changed}


@_guard
def rereads(current: _Page, reads, keep, values) -> None:
    """CROP_REREAD: each field reread (trigger, value, attempts, seconds, size sent, kept), and the values with every kept one (stage "reread")."""
    current.rereads = {fid: {"trigger": r.trigger, "value": r.value, "attempts": list(r.attempts), "seconds": r.seconds,
                             "crop_px": list(r.crop_px), "kept": fid in keep} for fid, r in reads.items()}
    current.stages["pre_reread"] = dict(values)  # the field values the reread started from
    current.stages["reread"] = {**values, **keep}


@_guard
def path(current: _Page, name: str) -> None:
    current.path = name


@_guard
def final(current: _Page, result) -> None:
    """The PageResult's fields as the response carries them."""
    body = getattr(result, "result", None)
    fields = getattr(body, "fields", None) or {}
    current.final = {fid: {"value": f.value or "", "tier": str(f.approval_tier)} for fid, f in fields.items()}
    if current.path is None:  # page mode was not used or no page engine answered
        current.path = "template_path" if getattr(result, "confirmed", False) else "unrecognised"


def _peak_rss_mib() -> float | None:
    try:
        import resource  # POSIX only; the benchmark runs on Linux

        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)  # ru_maxrss is KiB on Linux
    except Exception:  # noqa: BLE001
        return None


def _write(current: _Page) -> None:
    try:
        out = Path(config.READ_TRACE_DIR)
        out.mkdir(parents=True, exist_ok=True)
        record = {
            "key": current.key, "batch_id": current.document.batch_id, "position": current.document.position,
            "document_attempt": current.document.attempt, "page_index": current.page_index, "pid": os.getpid(),
            "seconds": round(time.perf_counter() - current.started, 3), "peak_rss_mib": _peak_rss_mib(),
            "expected_engines": current.expected_engines, "calls": current.calls, "raw": current.raw, "stages": current.stages, "selector": current.selector,
            "selector_reasons": current.selector_reasons, "rereads": current.rereads,
            "path": current.path, "final": current.final, "error": current.error,
        }
        tmp = out / f".{current.key}.tmp"
        tmp.write_text(json.dumps(record), encoding="utf-8")
        tmp.replace(out / f"{current.key}.json")  # a reader of the directory never sees a half-written page
    except Exception as exc:  # noqa: BLE001
        log.warning("read trace: cannot write the page record (%s)", type(exc).__name__)
