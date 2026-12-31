"""
Whole-page reader: reads a page with NO template.

A pretrained vision model (an engine with role "page" in the engines file) is shown the page image and asked, once, for its document type's
fields as JSON (the 33 air_waybill fields by default). The prompt is written from the fields' `reader` settings on the template that defines
the document type (what each field means and its format) and the type's instructions (app/schemas/document_types.py); it carries no value
from any document. Output per field: {"value", "source_text"} ("" when the field is absent or unreadable).

Failure never crashes a batch: invalid JSON is retried once, and after that (or after a timeout / connection error / bad status) every field
is "" with reason `reader_failed`. The server's JSON-schema mode (`response_format`) is used when the engine's `extra_body` does not turn it off.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Optional

import httpx
from PIL import Image

from app.modules.label_rules import active_rules
from app.modules.vlm_reader.engines import EngineSpec
from app.schemas import document_types
from app.schemas.document_types import DocumentType

log = logging.getLogger(__name__)

PAGE_MAX_LONG_EDGE_PX = 2000  # the page is scaled down to this long edge before it is sent (never up); recorded in PageRead.image_size
REQUEST_TIMEOUT_S = 120.0

@dataclass(frozen=True)
class ReaderFields:
    """What one document type's page read asks for: its fields (id, label, what it holds and its format - the template field's `reader`
    setting, in template order), the type's instructions and its named checks (app/schemas/document_types.py). Built from the template that
    defines the document type; the wording carries no value from any document."""

    defs: tuple[tuple[str, str, str], ...]
    sharper: dict
    rules: str
    skeleton_noun: str
    schema_name: str
    checks: frozenset[str] = frozenset()
    split: Optional[str] = None
    amounts: frozenset[str] = frozenset()  # fields compared as amounts: the "normalise" variant repairs their number format

    @property
    def ids(self) -> list[str]:
        return [fid for fid, _l, _d in self.defs]

    @property
    def top(self) -> list[str]:
        ids = self.ids
        return ids[:ids.index(self.split)] if self.split in ids else ids

    @property
    def bottom(self) -> list[str]:
        ids = self.ids
        return ids[ids.index(self.split):] if self.split in ids else []


def reader_fields(fields, document_type: DocumentType, label_rules: bool = False) -> ReaderFields:
    """The page read of `document_type` over the template `fields` that carry a `reader` setting (dicts of FieldReader or template models).
    `label_rules` (config.LABEL_RULES) asks for the fields with an output rule in that rule's words (docs/label-rules.md)."""
    readers = [(f.id, f.reader) for f in fields if getattr(f, "reader", None) is not None]
    ruled = {fid: r.reader for fid, r in active_rules(document_type).items()} if label_rules else {}
    return ReaderFields(
        defs=tuple((fid, r.label, ruled.get(fid, r.description)) for fid, r in readers),
        sharper={fid: r.sharper for fid, r in readers if r.sharper and fid not in ruled},
        rules=document_type.reader_rules, skeleton_noun=document_type.skeleton_noun, schema_name=document_type.schema_name,
        checks=document_type.checks, split=document_type.halves_split,
        amounts=frozenset(f.id for f in fields if getattr(f, "compare_as", "text") == "amount"),
    )


class _Field:
    def __init__(self, fid, settings):
        self.id, self.reader, self.compare_as = fid, settings.reader, settings.compare_as


# The default document type's read (the air waybill: its 33 fields, in its template's order). Kept as module names for the scripts that read
# saved pages outside the app.
AWB_READER = reader_fields([_Field(fid, s) for fid, s in document_types.AIR_WAYBILL.fields.items()], document_types.AIR_WAYBILL)
FIELD_DEFS: list[tuple[str, str, str]] = list(AWB_READER.defs)
FIELD_IDS = AWB_READER.ids
SHARPER_DEFS = AWB_READER.sharper  # variant B (wording only, no values): fields the reader confused with a neighbour, defined more narrowly
TOP_FIELDS = AWB_READER.top  # header, parties, routing, accounting: the upper part of an IATA form
BOTTOM_FIELDS = AWB_READER.bottom  # goods rows, charges, execution: the lower part
SYSTEM_RULES = AWB_READER.rules


def _requested_ids(reader: ReaderFields, only: Optional[list[str]]) -> list[str]:
    ids = reader.ids if only is None else only
    if not ids or len(set(ids)) != len(ids) or set(ids).difference(reader.ids):
        raise ValueError("Select one or more unique fields from the reader schema")
    return ids


def build_prompt(layer_text: Optional[str] = None, only: Optional[list[str]] = None, sharper: bool = False, part: Optional[str] = None,
                 reader: ReaderFields = AWB_READER) -> str:
    """The one question. `only` restricts it to the named fields (the second pass for missing ones); `layer_text` adds the page's embedded text."""
    ids = _requested_ids(reader, only)
    lines = [f'- "{fid}" ({label}): {reader.sharper[fid] if sharper and fid in reader.sharper else desc}' for fid, label, desc in reader.defs if fid in ids]
    text = (f"This image is the {part} part of the page; only the fields listed below can be in it.\n\n" if part else "") + reader.rules + "\n\nFields:\n" + "\n".join(lines) + (
        '\n\nAnswer with one JSON object whose keys are exactly the field ids above, each mapping to {"value": "...", "source_text": "..."}.'
    )
    if layer_text:
        text += ("\n\nThe PDF's embedded text for this page is given below as extra help; its order and position can be off, so trust the image "
                 "where they disagree.\n<embedded_text>\n" + layer_text[:6000] + "\n</embedded_text>")
    return text


def build_skeleton_prompt(only: Optional[list[str]] = None, reader: ReaderFields = AWB_READER) -> str:
    """The extraction wording OCR-specialised parsers (GLM-OCR) are trained on: 'output the information in this JSON format', with the
    field list as a skeleton. Short labels, no explanations; values only (no source_text)."""
    ids = _requested_ids(reader, only)
    skeleton = "{\n" + ",\n".join(f'  "{fid}": ""  // {label}' for fid, label, _d in reader.defs if fid in ids) + "\n}"
    return (f"Please output the information in the image in the following JSON format, copying each value exactly as printed on {reader.skeleton_noun} "
            'and leaving "" for a field that is not on the page:\n' + skeleton)


def build_schema(only: Optional[list[str]] = None, reader: ReaderFields = AWB_READER) -> dict:
    ids = _requested_ids(reader, only)
    cell = {"type": "object", "properties": {"value": {"type": "string"}, "source_text": {"type": "string"}}, "required": ["value", "source_text"]}
    return {"type": "object", "properties": {fid: cell for fid in ids}, "required": list(ids)}


@dataclass
class ReadField:
    value: str = ""
    source_text: str = ""
    # The reply had this field's key (an explicit "" is present and blank). Diagnostics only (read_trace): never compared, never decides.
    present: bool = field(default=False, compare=False)


@dataclass
class PageRead:
    fields: dict[str, ReadField] = field(default_factory=lambda: {fid: ReadField() for fid in FIELD_IDS})
    ok: bool = False
    reason: Optional[str] = None  # None when ok, else e.g. "reader_failed"
    engine: str = ""
    seconds: float = 0.0
    image_size: tuple[int, int] = (0, 0)  # what was sent
    attempts: int = 0
    attempt_log: list[str] = field(default_factory=list)  # per attempt: "ok" or a read_trace.FAILURE_CLASSES entry


def encode_image(png: bytes, max_long_edge: int = PAGE_MAX_LONG_EDGE_PX) -> tuple[str, tuple[int, int]]:
    """The page as a base64 PNG, scaled down (never up) so its long edge is at most `max_long_edge`."""
    img = Image.open(io.BytesIO(png)).convert("RGB")
    long_edge = max(img.size)
    if long_edge > max_long_edge:
        scale = max_long_edge / long_edge
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode(), img.size


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


# GLM-OCR copies a quotation mark printed on the page into a value without escaping it (`"x": "A ""B"" C",`), which makes the
# whole reply invalid JSON: on DEV document 11 that threw away all 33 fields in every run. Its replies hold one field per line,
# so as a LAST resort each line is read as key, then everything up to the line's final quote as the value, with the inner quotes
# escaped. Nothing in a value is changed or dropped. Any line that is not exactly one such entry refuses the whole reply.
_ENTRY = re.compile(r'^\s*"([A-Za-z0-9_]+)"\s*:\s*(.*?)\s*,?\s*$')
_BARE_QUOTE = re.compile(r'(?<!\\)"')
_NEXT_KEY = re.compile(r'"\s*,\s*"[A-Za-z0-9_]+"\s*:')


def _parse_lines(body: str) -> Optional[dict]:
    lines = [line for line in body.splitlines() if line.strip()]
    if len(lines) < 3 or lines[0].strip() != "{" or lines[-1].strip() != "}":
        return None
    data: dict = {}
    for line in lines[1:-1]:
        m = _ENTRY.match(line)
        if m is None or m.group(1) in data:
            return None
        raw = m.group(2)
        if _NEXT_KEY.search(raw):  # a second entry on the same line: not the one-field-per-line shape this fallback trusts
            return None
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = '"' + _BARE_QUOTE.sub('\\"', raw[1:-1]) + '"'
        try:
            data[m.group(1)] = json.loads(raw)
        except ValueError:
            return None
    return data

def parse_reply(text: str, ids: list[str]) -> Optional[dict[str, ReadField]]:
    """The reply's JSON as {field id: ReadField}; None when it is not a JSON object. Missing or non-string entries become ''."""
    body = _FENCE.sub("", text.strip())
    try:
        data = json.loads(body)
    except ValueError:
        start, end = body.find("{"), body.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(body[start:end + 1])
        except ValueError:
            data = _parse_lines(body[start:end + 1])
            if data is None:
                return None
    if not isinstance(data, dict):
        return None
    out: dict[str, ReadField] = {}
    for fid in ids:
        cell = data.get(fid)
        if isinstance(cell, dict):
            value, source = cell.get("value"), cell.get("source_text")
        else:
            value, source = cell, ""
        out[fid] = ReadField(
            value=" ".join(value.split()) if isinstance(value, str) else ("" if value is None else str(value)),
            source_text=" ".join(source.split()) if isinstance(source, str) else "",
            present=fid in data,
        )
    return out


_THOUSANDS_DOTS = re.compile(r"^\d{1,3}(?:\.\d{3})+\.\d{2}$")
_AWB_COMPACT = re.compile(r"^(\d{3})-?(\d{8})$")
_LEADING_UNIT = re.compile(r"^[A-Za-z]{1,3}\s+(?=[\d.,]+$)")


def normalise_value(fid: str, value: str, checks: frozenset[str] = AWB_READER.checks, amounts: frozenset[str] = AWB_READER.amounts) -> str:
    """Deterministic repairs by data type (never by document): spaces inside the AWB number, a unit word before an amount, '.' used as a
    thousands separator. Anything that does not fit its pattern is returned unchanged."""
    if fid == "awb_number" and "awb_number_compact" in checks:
        m = _AWB_COMPACT.match("".join(value.split()))
        return f"{m.group(1)}-{m.group(2)}" if m else value
    if fid in amounts:
        v = _LEADING_UNIT.sub("", value.strip())
        v = "".join(v.split()) if re.fullmatch(r"[\d.,\s]+", v) else v
        if _THOUSANDS_DOTS.match(v):
            head, tail = v.rsplit(".", 1)
            v = head.replace(".", ",") + "." + tail
        return v
    return value


def _call(spec: EngineSpec, image_b64: str, prompt: str, schema: Optional[dict], transport=None, schema_name: str = AWB_READER.schema_name) -> str:
    headers = {}
    token = os.environ.get(spec.token_env, "") if spec.token_env else ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {
        "model": spec.model, "temperature": 0, "max_tokens": spec.max_tokens or 4096,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + image_b64}},
            {"type": "text", "text": prompt}]}],
        **spec.extra_body,
    }
    if schema is not None and "response_format" not in body:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": schema_name, "schema": schema, "strict": True}}
    timeout = httpx.Timeout(spec.timeout_s or REQUEST_TIMEOUT_S, connect=spec.connect_timeout_s or 10.0)
    with httpx.Client(timeout=timeout, transport=transport) as client:
        r = client.post(spec.url.rstrip("/") + "/chat/completions", json=body, headers=headers)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""


def read_page(png: bytes, spec: EngineSpec, *, layer_text: Optional[str] = None, only: Optional[list[str]] = None,
              max_long_edge: int = PAGE_MAX_LONG_EDGE_PX, transport=None, normalise: bool = False, sharper: bool = False,
              halves: bool = False, part: Optional[str] = None, skeleton: bool = False, reader: ReaderFields = AWB_READER,
              max_attempts: int = 2) -> PageRead:
    """Read one page image with one engine. Never raises. `normalise`, `sharper`, `halves` are the measured variants (see docs/reader-results.md).
    `reader`: the document type's fields and wording (the default document type's when not given). `max_attempts`: calls before giving up."""
    try:
        ids = _requested_ids(reader, only)
    except ValueError:
        return PageRead(engine=spec.name, fields={}, ok=False, reason="invalid_field_selection")
    if halves and part is None and reader.bottom:
        return _read_with_halves(png, spec, layer_text=layer_text, only=only, max_long_edge=max_long_edge, transport=transport, normalise=normalise,
                                 sharper=sharper, reader=reader, max_attempts=max_attempts)
    result = PageRead(engine=spec.name, fields={fid: ReadField() for fid in reader.ids})
    t0 = time.time()
    try:
        image_b64, result.image_size = encode_image(png, max_long_edge)
    except Exception as exc:  # an unreadable image is this page's failure, not the batch's
        log.warning("page reader %s: cannot decode the page image: %s", spec.name, exc)
        result.reason = "reader_failed"
        result.attempt_log.append("decode_failure")
        return result
    prompt, schema = ((build_skeleton_prompt(only, reader), None) if skeleton
                      else (build_prompt(layer_text, only, sharper=sharper, part=part, reader=reader), build_schema(only, reader)))
    for attempt in range(1, max_attempts + 1):
        result.attempts = attempt
        try:
            reply = _call(spec, image_b64, prompt, schema, transport, reader.schema_name)
        except Exception as exc:  # timeout, connection error, bad status, odd body
            log.warning("page reader %s attempt %d failed: %s", spec.name, attempt, exc)
            result.attempt_log.append(_failure_class(exc))
            continue
        if not reply.strip():
            log.warning("page reader %s attempt %d: the reply was empty", spec.name, attempt)
            result.attempt_log.append("empty_answer")
            continue
        parsed = parse_reply(reply, ids)
        if parsed is not None:
            for fid, rf in parsed.items():
                result.fields[fid] = rf
            result.ok = True
            result.attempt_log.append("ok")
            break
        log.warning("page reader %s attempt %d: the reply was not a JSON object", spec.name, attempt)
        result.attempt_log.append("parse_failure")
    if not result.ok:
        result.reason = "reader_failed"
    elif normalise:
        for fid, rf in result.fields.items():
            rf.value = normalise_value(fid, rf.value, reader.checks, reader.amounts)
    result.seconds = round(time.time() - t0, 2)
    return result


def _failure_class(exc: Exception) -> str:
    """The kind of a failed call, for read_trace. Only the exception's type is looked at, never a body."""
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        return "bad_status"
    if isinstance(exc, httpx.TransportError):
        return "transport"
    return "other_error"


def _crop_png(png: bytes, top: float, bottom: float) -> bytes:
    img = Image.open(io.BytesIO(png)).convert("RGB")
    out = io.BytesIO()
    img.crop((0, round(img.height * top), img.width, round(img.height * bottom))).save(out, "PNG")
    return out.getvalue()


def _read_with_halves(png: bytes, spec: EngineSpec, *, layer_text, only, max_long_edge, transport, normalise, sharper, reader: ReaderFields,
                      max_attempts: int) -> PageRead:
    """Variant C (small text): the whole page, then the upper and lower part each at the page's own resolution (10% overlap), merged by field:
    a field of the upper (lower) part takes the part's value when it has one, else the whole-page value."""
    full = read_page(png, spec, layer_text=layer_text, only=only, max_long_edge=max_long_edge, transport=transport, normalise=normalise, sharper=sharper,
                     reader=reader, max_attempts=max_attempts)
    parts = (("upper", _crop_png(png, 0.0, 0.55), [f for f in reader.top if not only or f in only]),
             ("lower", _crop_png(png, 0.45, 1.0), [f for f in reader.bottom if not only or f in only]))
    for name, crop, ids in parts:
        if not ids:
            continue
        r = read_page(crop, spec, only=ids, max_long_edge=max(max_long_edge, 2600), transport=transport, normalise=normalise, sharper=sharper, part=name,
                      reader=reader, max_attempts=max_attempts)
        full.seconds += r.seconds
        full.attempt_log += [f"{name}:{a}" for a in r.attempt_log]
        if r.ok:
            full.ok = True
            full.reason = None
            for fid in ids:
                if r.fields[fid].value:
                    full.fields[fid] = r.fields[fid]
    return full
