"""The benchmark-only read trace: it joins on position, never on values; it records presence apart from blanks; it never changes a reading."""

import io
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app import config
from app.modules import page_pipeline, page_reader, pipeline, read_trace
from app.modules.grounding import PageText
from app.modules.page_reader import FIELD_IDS, PageRead, ReadField
from app.modules.vlm_reader.engines import EngineSpec
from scripts import trace_report
from scripts.dev_diagnostics import FIELDS
from scripts.seed_templates import AIR_WAYBILL, seed
from tests.layout_fixtures import form

GOOD_AWB = "176-06480751"
SPECS = [EngineSpec(name=n, kind="openai_compatible", role="page", url="http://x.invalid/v1", model="m") for n in ("page_a", "page_b")]


@pytest.fixture(scope="module", autouse=True)
def _seeded():
    seed([AIR_WAYBILL])


@pytest.fixture()
def page_mode(monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    monkeypatch.setattr(pipeline, "identify_document_type", lambda *a, **k: SimpleNamespace(confirmed=False, reason="no_match", template_id=None, version=None, alignment=None))
    monkeypatch.setattr(page_pipeline, "page_text", lambda *a, **k: PageText(layer="", ocr=f"waybill {GOOD_AWB} emirates"))
    monkeypatch.setattr(page_pipeline, "page_words", lambda *a, **k: form())


@pytest.fixture()
def traced(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "READ_TRACE_DIR", str(tmp_path))
    return tmp_path


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 1100), "white").save(buf, "PNG")
    return buf.getvalue()


def _read(engine: str, values: dict[str, str], ok: bool = True, attempts: tuple[str, ...] = ("ok",)) -> PageRead:
    fields = {fid: ReadField(value=values.get(fid, ""), source_text=values.get(fid, ""), present=fid in values) for fid in FIELD_IDS}
    return PageRead(fields=fields, ok=ok, reason=None if ok else "reader_failed", engine=engine, attempt_log=list(attempts))


def _process(reads, batch="b1", position=0, page_index=0, attempt=1):
    with read_trace.document(batch, position, attempt), read_trace.page(page_index):
        page = pipeline.process_page(_png(), page_index, None)
        read_trace.final(page)
    return page


# --- the reader records presence and one failure class per attempt -------------------------------------------------------------------

def test_an_explicit_blank_is_present_and_a_missing_key_is_not():
    got = page_reader.parse_reply(json.dumps({"awb_number": {"value": "", "source_text": ""}}), ["awb_number", "shipper_name"])
    assert got["awb_number"].present is True and got["awb_number"].value == ""
    assert got["shipper_name"].present is False and got["shipper_name"].value == ""
    assert got["awb_number"] == ReadField(value="", source_text="")  # presence is never compared: it cannot change a decision


@pytest.mark.parametrize("exc,cls", [
    (httpx.ReadTimeout("t"), "timeout"),
    (httpx.ConnectError("c"), "transport"),
    (httpx.HTTPStatusError("s", request=httpx.Request("POST", "http://x"), response=httpx.Response(500)), "bad_status"),
    (ValueError("odd body"), "other_error"),
])
def test_each_failed_call_is_classed_by_its_type_alone(exc, cls):
    assert page_reader._failure_class(exc) == cls


def test_empty_answer_and_parse_failure_are_kept_apart_and_the_retry_outcome_is_recorded(monkeypatch):
    replies = iter(["   ", '{"awb_number": "176-06480751"}'])
    monkeypatch.setattr(page_reader, "_call", lambda *a, **k: next(replies))
    r = page_reader.read_page(_png(), SPECS[0])
    assert r.ok and r.attempt_log == ["empty_answer", "ok"]
    replies = iter(["not json at all", "still not json"])
    r = page_reader.read_page(_png(), SPECS[0])
    assert not r.ok and r.attempt_log == ["parse_failure", "parse_failure"]


def test_a_timeout_then_a_transport_error_fails_the_call_with_both_attempts(monkeypatch):
    errors = iter([httpx.ReadTimeout("t"), httpx.ConnectError("c")])

    def boom(*a, **k):
        raise next(errors)

    monkeypatch.setattr(page_reader, "_call", boom)
    r = page_reader.read_page(_png(), SPECS[0])
    assert not r.ok and r.attempt_log == ["timeout", "transport"]


# --- the trace through process_page ------------------------------------------------------------------------------------------------

def test_off_by_default_writes_nothing(page_mode, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "READ_TRACE_DIR", "")
    monkeypatch.setattr(page_pipeline, "read_pages", lambda *a: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {"awb_number": GOOD_AWB})])
    _process(None)
    assert not read_trace.enabled() and list(tmp_path.iterdir()) == []


def test_observing_does_not_change_the_response_review_state_or_ranking(page_mode, monkeypatch, tmp_path):
    reads = lambda *a: [_read("page_a", {"awb_number": GOOD_AWB, "shipper_name": "ACME"}), _read("page_b", {"awb_number": "176-05077439"})]
    monkeypatch.setattr(page_pipeline, "read_pages", reads)
    monkeypatch.setattr(config, "READ_TRACE_DIR", "")
    off = _process(None).model_dump(mode="json", exclude={"extraction_result_id", "field_review_queue_ids", "spot_check_queue_ids"})
    monkeypatch.setattr(config, "READ_TRACE_DIR", str(tmp_path))
    on = _process(None).model_dump(mode="json", exclude={"extraction_result_id", "field_review_queue_ids", "spot_check_queue_ids"})
    for d in (off, on):
        d["result"].pop("extracted_at", None)  # wall-clock time, the only field that may differ
        d["result"].pop("extraction_result_id", None)
    assert on == off
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_a_hook_that_fails_does_not_fail_the_page(page_mode, monkeypatch, traced):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda *a: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {"awb_number": GOOD_AWB})])
    with read_trace.document("b1", 0, 1), read_trace.page(0):
        read_trace.stage("broken", None)  # values.items() raises inside the hook
        page = pipeline.process_page(_png(), 0, None)
    assert page.confirmed


def test_the_record_holds_calls_presence_and_every_stage(page_mode, monkeypatch, traced):
    monkeypatch.setattr(page_pipeline, "read_pages", lambda *a: [
        _read("page_a", {"awb_number": GOOD_AWB, "shipper_name": ""}, attempts=("timeout", "ok")),
        _read("page_b", {}, ok=False, attempts=("transport", "transport")),
    ])
    _process(None)
    [record] = [json.loads(p.read_text()) for p in traced.glob("*.json")]
    assert record["expected_engines"] == ["page_a", "page_b"] and record["path"] == "page_first"
    assert record["calls"] == [{"engine": "page_a", "attempts": ["timeout", "ok"], "ok": True},
                               {"engine": "page_b", "attempts": ["transport", "transport"], "ok": False}]
    assert record["raw"]["page_a"]["present"] == ["awb_number", "shipper_name"]
    assert set(record["stages"]) == {"post_label_rules", "post_fallback", "post_template"}
    assert record["final"]["awb_number"]["value"] == GOOD_AWB
    assert not any(p.name.startswith(".") for p in traced.iterdir())  # no half-written file left behind


def test_pages_with_identical_output_get_separate_records(page_mode, monkeypatch, traced):
    same = lambda *a: [_read("page_a", {"awb_number": GOOD_AWB}), _read("page_b", {"awb_number": GOOD_AWB})]
    monkeypatch.setattr(page_pipeline, "read_pages", same)
    _process(None, position=0)
    _process(None, position=1)
    records = [json.loads(p.read_text()) for p in traced.glob("*.json")]
    assert sorted(r["position"] for r in records) == [0, 1] and len({r["key"] for r in records}) == 2
    assert records[0]["final"] == records[1]["final"]  # identical values, still two pages


def test_a_page_that_raises_is_written_with_the_error_type_only(traced):
    with pytest.raises(RuntimeError), read_trace.document("b1", 0, 1), read_trace.page(0):
        raise RuntimeError("SECRET page text")
    [record] = [json.loads(p.read_text()) for p in traced.glob("*.json")]
    assert record["error"] == "RuntimeError" and "SECRET" not in json.dumps(record)


# --- the counts-only report --------------------------------------------------------------------------------------------------------

def _labels(doc_ids, **override):
    base = {f: "" for f in FIELDS}
    return {d: {**base, **override} for d in doc_ids}


def _status(batch="b1", n=2, pages=1):
    return {"batch_id": batch, "documents": [
        {"index": i, "filename": f"doc{i}.pdf", "status": "completed", "page_count": pages,
         "result": {"pages": [{"result": {"fields": {"awb_number": {"value": GOOD_AWB}}}}]}} for i in range(n)]}


def _record(position, page_index=0, *, batch="b1", attempt=1, a_ok=True, b_ok=True, a=None, b=None, final=None, stages=None, path="page_first"):
    a = {"awb_number": GOOD_AWB} if a is None else a
    b = {"awb_number": GOOD_AWB} if b is None else b
    final = {"awb_number": GOOD_AWB} if final is None else final
    full = lambda v: {f: v.get(f, "") for f in FIELDS}  # a reader's PageRead and the result carry every field, read or not
    stages = {s: full(v) for s, v in stages.items()} if stages else None
    return {
        "key": f"k{position}{page_index}{attempt}{batch}", "batch_id": batch, "position": position, "document_attempt": attempt,
        "page_index": page_index, "pid": 1, "seconds": 2.0, "peak_rss_mib": 100.0, "expected_engines": ["page_a", "page_b"],
        "calls": [{"engine": "page_a", "attempts": ["ok"] if a_ok else ["timeout", "timeout"], "ok": a_ok},
                  {"engine": "page_b", "attempts": ["ok"] if b_ok else ["transport", "transport"], "ok": b_ok}],
        "raw": {"page_a": {"ok": a_ok, "values": full(a), "present": sorted(a)}, "page_b": {"ok": b_ok, "values": full(b), "present": sorted(b)}},
        "stages": stages or {s: full(final) for s in ("post_label_rules", "post_fallback", "post_template")},
        "path": path, "final": {f: {"value": v, "tier": "auto"} for f, v in full(final).items()}, "error": None,
    }


def test_report_accounts_for_every_page_and_target():
    status = _status(n=2)
    rep = trace_report.report([_record(0), _record(1)], status, {"doc0": "digital", "doc1": "scan"}, _labels(["doc0", "doc1"], awb_number=GOOD_AWB))
    assert rep["pages"]["expected"] == 2 and rep["pages"]["traced"] == 2 and rep["pages"]["missing"] == 0
    assert rep["unique_targets"] == 2 * len(FIELDS)
    assert rep["targets"]["digital"]["right"]["final"] == len(FIELDS)  # every field right: GOOD_AWB, the rest blank
    assert trace_report.healthy(rep) == []


def test_a_labelled_document_absent_from_the_batch_blocks_promotion():
    rep = trace_report.report([_record(0)], _status(n=1), {"doc0": "digital", "doc1": "scan"}, _labels(["doc0", "doc1"], awb_number=GOOD_AWB))
    assert "pages_documents_missing=1" in trace_report.healthy(rep)


def test_identical_output_pages_are_joined_by_position_not_value():
    wrong = _record(1, final={"awb_number": "176-05077439"})
    rep = trace_report.report([_record(0), wrong], _status(n=2), {"doc0": "digital", "doc1": "digital"}, _labels(["doc0", "doc1"], awb_number=GOOD_AWB))
    assert rep["targets"]["digital"]["right"]["final"] == 2 * len(FIELDS) - 1  # only doc1's awb is wrong; doc0 is not mistaken for it


def test_an_unavailable_reader_is_a_failed_call_and_blocks_promotion():
    rep = trace_report.report([_record(0, b_ok=False, b={})], _status(n=1), {"doc0": "scan"}, _labels(["doc0"], awb_number=GOOD_AWB))
    assert {"engine": "page_b", "category": "scored", "outcome": "failed", "count": 1} in rep["calls"]
    assert {"engine": "page_b", "category": "scored", "attempt": "transport", "count": 2} in rep["attempts"]
    assert rep["unavailable_reader_pages"]["scored"] == 1 and "reader_calls_failed=1" in trace_report.healthy(rep)
    assert rep["targets"]["scan"]["presence"]["other_page_engine:nonblank_label:failed_call"] == 1


def test_primary_is_the_first_engine_that_answered():
    rec = _record(0, a_ok=False, a={}, b={"awb_number": GOOD_AWB})
    rep = trace_report.report([rec], _status(n=1), {"doc0": "scan"}, _labels(["doc0"], awb_number=GOOD_AWB))
    assert rep["targets"]["scan"]["right"]["raw_primary"] == len(FIELDS)  # page_b became primary, as in read_page_first


def test_explicit_blank_missing_key_and_value_are_counted_apart():
    a = {"awb_number": GOOD_AWB, "shipper_name": ""}  # shipper_name explicit blank, every other field missing
    rep = trace_report.report([_record(0, a=a)], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], awb_number=GOOD_AWB))
    presence = rep["targets"]["digital"]["presence"]
    assert presence["primary:nonblank_label:value"] == 1
    assert presence["primary:blank_label:explicit_blank"] == 1
    assert presence["primary:blank_label:missing_key"] == len(FIELDS) - 2


def test_stage_transitions_find_where_a_right_value_was_lost():
    stages = {"post_label_rules": {"awb_number": GOOD_AWB}, "post_fallback": {"awb_number": "176-05077439"}, "post_template": {"awb_number": "176-05077439"}}
    rec = _record(0, final={"awb_number": "176-05077439"}, stages=stages)
    rep = trace_report.report([rec], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], awb_number=GOOD_AWB))
    t = rep["targets"]["digital"]
    assert t["post_label_rules->post_fallback"]["right_to_wrong"] == 1
    assert t["raw_primary->post_label_rules"]["right_to_wrong"] == 0
    [miss] = [m for m in rep["misses"] if m["field"] == "awb_number"]
    assert miss["reader_mask"] == 3 and miss["auto"] is True  # both page engines had it right; the fallback lost it


def test_missing_duplicated_foreign_and_unexpected_pages_are_counted():
    retried = _record(0, attempt=2)
    records = [_record(0), retried, _record(0, page_index=5), _record(0, batch="warmup")]
    rep = trace_report.report(records, _status(n=2), {"doc0": "digital", "doc1": "digital"}, _labels(["doc0", "doc1"], awb_number=GOOD_AWB))
    p = rep["pages"]
    assert p["missing"] == 1 and p["duplicated"] == 1 and p["foreign_records"] == 1 and p["unexpected"] == 1
    assert {"pages_missing=1", "pages_duplicated=1", "pages_unexpected=1"} <= set(trace_report.healthy(rep))


def test_other_pages_are_counted_apart_from_the_scored_page():
    rep = trace_report.report([_record(0), _record(0, page_index=1, b_ok=False)], _status(n=1, pages=2), {"doc0": "digital"},
                              _labels(["doc0"], awb_number=GOOD_AWB))
    assert {"engine": "page_b", "category": "other", "outcome": "failed", "count": 1} in rep["calls"]
    assert rep["unavailable_reader_pages"] == {"scored": 0, "other": 1}


def test_a_missing_or_duplicate_label_is_refused():
    labels = _labels(["doc0"])
    del labels["doc0"]["awb_number"]
    with pytest.raises(ValueError):
        trace_report.report([_record(0)], _status(n=1), {"doc0": "digital"}, labels)
    with pytest.raises(ValueError):  # a label for a document the manifest does not have
        trace_report.report([_record(0)], _status(n=1), {"doc0": "digital"}, _labels(["doc0", "docX"]))


def test_the_trace_disagreeing_with_the_response_blocks_promotion():
    rec = _record(0, final={"awb_number": "176-05077439"})  # the response in _status carries GOOD_AWB
    rep = trace_report.report([rec], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], awb_number=GOOD_AWB))
    assert "trace_response_mismatch=1" in trace_report.healthy(rep)


def test_the_report_holds_no_value_key_or_document_id():
    private_value = "SECRET-SHIPPER"
    rec = _record(0, a={"awb_number": GOOD_AWB, "shipper_name": private_value}, final={"awb_number": GOOD_AWB, "shipper_name": private_value})
    rep = trace_report.report([rec], _status(n=1), {"doc0": "digital"}, _labels(["doc0"], awb_number=GOOD_AWB))
    text = json.dumps(rep)
    assert private_value not in text and GOOD_AWB not in text and "doc0" not in text and rec["key"] not in text
