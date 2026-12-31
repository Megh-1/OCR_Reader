"""A review save that is retried, or that arrives from a screen opened before someone else resolved the entry (10-day Day 7).
Synthetic values only."""

import uuid

from sqlalchemy import select

from app.db import SessionLocal
from app.models.audit import AuditEventRecord
from app.models.engine_selection import LabelledExampleRecord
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
