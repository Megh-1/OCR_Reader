"""A review save that is retried, or that arrives from a screen opened before someone else resolved the entry (10-day Day 7).
Synthetic values only."""

import threading
import uuid

import pytest
from sqlalchemy import select

from app.db import SessionLocal, engine
from app.models.audit import AuditEventRecord
from app.models.engine_selection import LabelledExampleRecord
from app.models.extraction_result import ExtractionResultRecord
from app.models.review_queue import ReviewQueueRecord
from app.modules import audit, housekeeping, output_compiler, retention, review_groups, review_queue
from app.modules.auth import ANONYMOUS
from app.modules.evidence import evidence_for
from app.modules.review_groups import BulkRefusedError
from app.schemas.extraction_result import FieldValueUpdate
from tests.test_retention import DAYS, _old_document, _policy
from tests.test_review_actions import _result, _row, _spot, _value


def _entry():
    rid = _result(f"save_{uuid.uuid4().hex}", {"shipper_name": "ACME SYNTHETIC"})
    return rid, _spot(rid, "shipper_name", "ACME SYNTHETIC")


def _events(rid):
    with SessionLocal() as session:
        return list(session.execute(select(AuditEventRecord).where(AuditEventRecord.result_id == rid)
                                    .where(AuditEventRecord.action.like("field.%"))).scalars())


def _labels(rid):
    with SessionLocal() as session:
        return list(session.execute(select(LabelledExampleRecord).where(LabelledExampleRecord.extraction_result_id == rid)).scalars())


def test_a_correction_is_audited_with_field_actor_time_and_schema_version(client):
    rid, qid = _entry()
    assert client.patch(f"/review/{qid}", json={"confirmed_value": "ACME TEST LTD"}).status_code == 200
    [event] = _events(rid)
    assert event.action == "field.corrected" and event.actor and event.at is not None
    assert event.details["field_id"] == "shipper_name" and event.details["schema_version"] == 1 and event.details["template_id"].startswith("save_")
    assert (event.details["previous"], event.details["new"]) == ("ACME SYNTHETIC", "ACME TEST LTD")


def test_a_retried_save_is_applied_once(client):
    rid, qid = _entry()
    for _ in range(2):
        assert client.patch(f"/review/{qid}", json={"confirmed_value": "ACME TEST LTD"}).status_code == 200
    assert len(_events(rid)) == 1 and len(_labels(rid)) == 1 and _value(rid, "shipper_name") == "ACME TEST LTD"


def test_a_stale_save_with_another_value_is_refused_and_changes_nothing(client):
    rid, qid = _entry()
    assert client.patch(f"/review/{qid}", json={"confirmed_value": "ACME TEST LTD"}).status_code == 200
    resp = client.patch(f"/review/{qid}", json={"confirmed_value": "OTHER NAME"})
    assert resp.status_code == 409
    status, resolution, _ = _row(qid)
    assert status == "resolved" and resolution["confirmed_value"] == "ACME TEST LTD"
    assert _value(rid, "shipper_name") == "ACME TEST LTD" and len(_events(rid)) == 1
    assert [label.value for label in _labels(rid)] == ["ACME TEST LTD"]


def test_a_stale_confirm_after_a_correction_is_refused(client):
    rid, qid = _entry()
    assert client.patch(f"/review/{qid}", json={"confirmed_value": "ACME TEST LTD"}).status_code == 200
    assert client.patch(f"/review/{qid}", json={"confirmed_value": "ACME SYNTHETIC"}).status_code == 409  # the machine value, confirmed late
    assert _value(rid, "shipper_name") == "ACME TEST LTD"


def _race(monkeypatch, first, second):
    """Runs `first` up to just before its commit (at its audit event), starts `second`, then lets `first` finish.
    Returns what each raised (None when it succeeded). `second` must not be able to finish while `first` is open."""
    paused, release = threading.Event(), threading.Event()
    real = audit.record

    def record(session, *args, **kwargs):
        real(session, *args, **kwargs)
        if threading.current_thread().name == "first":
            paused.set()
            assert release.wait(10)

    monkeypatch.setattr(audit, "record", record)
    # open the connections up front: a new one can take seconds (localhost tries IPv6 first), and second would then start too late to race
    for connection in [engine.connect() for _ in range(3)]:
        connection.close()
    raised = {"first": None, "second": None}

    def run(name, fn):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - handed to the test to assert on
            raised[name] = exc

    threads = [threading.Thread(target=run, args=(n, f), name=n) for n, f in (("first", first), ("second", second))]
    threads[0].start()
    assert paused.wait(10)
    threads[1].start()
    threads[1].join(1.5)  # long enough to reach the database; with the lock it is still waiting there
    release.set()
    for thread in threads:
        thread.join(15)
        assert not thread.is_alive()
    return raised["first"], raised["second"]


def _named(result_id):
    """The results screen returns the stored field, which (as every real result does) has to carry its own id."""
    with SessionLocal() as session:
        row = session.get(ExtractionResultRecord, result_id)
        row.fields = {fid: {**f, "field_id": fid} for fid, f in row.fields.items()}
        session.commit()
    return result_id


def _two_fields():
    rid = _result(f"save_{uuid.uuid4().hex}", {"shipper_name": "ACME SYNTHETIC", "consignee_name": "BETA SYNTHETIC"})
    _named(rid)
    return rid, _spot(rid, "shipper_name", "ACME SYNTHETIC"), _spot(rid, "consignee_name", "BETA SYNTHETIC")


def _save(queue_id, value):
    return lambda: review_queue.resolve_field_review(queue_id, value, actor="one")


def _on_results_screen(result_id, field_id, value):
    return lambda: output_compiler.correct_result_field(result_id, field_id, FieldValueUpdate(value=value), ANONYMOUS)


def test_two_concurrent_saves_of_one_entry_run_one_after_the_other(monkeypatch):
    rid, qid = _entry()
    first, second = _race(monkeypatch, _save(qid, "ACME TEST LTD"), _save(qid, "OTHER NAME"))
    assert first is None and isinstance(second, review_queue.ReviewConflictError)
    assert _value(rid, "shipper_name") == "ACME TEST LTD" and len(_events(rid)) == 1


def test_concurrent_saves_of_two_fields_of_one_result_keep_both(monkeypatch):
    rid, shipper, consignee = _two_fields()
    assert _race(monkeypatch, _save(shipper, "ACME TEST LTD"), _save(consignee, "BETA TEST LTD")) == (None, None)
    assert (_value(rid, "shipper_name"), _value(rid, "consignee_name")) == ("ACME TEST LTD", "BETA TEST LTD")


@pytest.mark.parametrize("bulk", [
    lambda ids: review_groups.bulk_accept(ids, actor="two"),
    lambda ids: review_groups.bulk_correct(ids, "BULK NAME", actor="two"),
], ids=["accept", "correct"])
def test_a_bulk_save_does_not_overwrite_a_save_in_flight(monkeypatch, bulk):
    template = f"save_{uuid.uuid4().hex}"
    rids = [_result(template, {"shipper_name": "ACME SYNTHETIC"}) for _ in range(2)]
    ids = [_spot(rid, "shipper_name", "ACME SYNTHETIC") for rid in rids]
    for rid in rids:  # the page words are cached first, so the bulk path has nothing of its own to commit half way
        with SessionLocal() as session:
            evidence_for(session, [(rid, "shipper_name")])
    first, second = _race(monkeypatch, _save(ids[0], "ACME TEST LTD"), lambda: bulk(ids))
    assert first is None and isinstance(second, BulkRefusedError) and second.refused == {ids[0]: "not_pending"}
    assert _value(rids[0], "shipper_name") == "ACME TEST LTD" and _row(ids[0])[1]["via"] == "single"


@pytest.mark.parametrize("field_id", ["shipper_name", "consignee_name"])
def test_a_results_screen_correction_waits_for_a_save_in_flight(monkeypatch, field_id):
    rid, shipper, _ = _two_fields()
    assert _race(monkeypatch, _save(shipper, "ACME TEST LTD"), _on_results_screen(rid, field_id, "LATER NAME")) == (None, None)
    assert _value(rid, field_id) == "LATER NAME"  # the later, deliberate correction
    if field_id != "shipper_name":
        assert _value(rid, "shipper_name") == "ACME TEST LTD"
    assert _row(shipper)[1]["confirmed_value"] == "ACME TEST LTD"  # the entry keeps the answer that resolved it


def test_a_review_save_waits_for_a_results_screen_correction_in_flight(monkeypatch):
    rid, shipper, _ = _two_fields()
    first, second = _race(monkeypatch, _on_results_screen(rid, "shipper_name", "LATER NAME"), _save(shipper, "ACME TEST LTD"))
    assert first is None and isinstance(second, review_queue.ReviewConflictError)
    assert _value(rid, "shipper_name") == "LATER NAME"


def test_a_results_screen_correction_is_audited_with_the_schema_version(client):
    rid, _ = _entry()
    _named(rid)
    assert client.patch(f"/results/{rid}/fields/shipper_name", json={"value": "ACME TEST LTD"}).status_code == 200
    [event] = _events(rid)
    assert event.details["schema_version"] == 1 and event.details["template_id"].startswith("save_")


def test_clearing_the_queue_keeps_an_entry_saved_in_the_meantime(monkeypatch):
    _, qid = _entry()
    cleared = lambda: housekeeping.clear_pending_review(field_id="shipper_name")
    assert _race(monkeypatch, _save(qid, "ACME TEST LTD"), cleared) == (None, None)
    assert _row(qid)[0] == "resolved"


def test_accept_agreed_answers_409_when_the_set_changes_under_it(client, monkeypatch):
    rid, qid = _entry()
    def stale_choice(session, batch_id=None):  # picked while pending, saved by someone else before the bulk accept
        row = session.get(ReviewQueueRecord, qid)
        review_queue.resolve_field_review(qid, "ACME TEST LTD")
        return [row]

    monkeypatch.setattr(review_groups, "agreed_rows", stale_choice)
    assert client.post("/review/accept-agreed", json={}).status_code == 409
    assert _value(rid, "shipper_name") == "ACME TEST LTD"


def test_retention_does_not_overwrite_a_save_in_flight(monkeypatch):
    rid, _batch = _old_document()
    qid = _spot(rid, "f", "v")
    purge = lambda: retention.run(_policy(page_images=DAYS, ocr_evidence=DAYS), apply=True)
    assert _race(monkeypatch, _save(qid, "corrected"), purge) == (None, None)
    with SessionLocal() as session:
        row = session.get(ExtractionResultRecord, rid)
        assert (row.fields["f"]["value"], row.fields["f"]["source_text"], row.page_image) == ("corrected", None, None)
