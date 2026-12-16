"""The audit trail (app/modules/audit.py): what is recorded, by whom, and that it cannot be edited."""

import logging
import random
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError

from app.db import SessionLocal
from app.models.audit import AuditEventRecord
from app.models.batch import BatchRecord
from app.modules import audit, auth
from app.modules.output_compiler import persist_result
from app.modules.review_groups import bulk_accept
from app.modules.review_queue import enqueue_spot_check
from app.schemas.extraction_result import CompiledResult, FieldResult
from tests.test_auth import PASSWORD, _auth_on, _signed_in, _user  # noqa: F401 (_auth_on: sign-in is on in this module too)
from tests.test_batch import redis_conn  # noqa: F401 (a fake queue)
from tests.test_review_actions import no_other_batches  # noqa: F401 (history is refused while a batch is in flight)
from tests.test_review_groups import (
    _result as _grp_result,  # spot_check fields with evidence, so a group accept is allowed
)

SECRET_BEFORE, SECRET_AFTER = "ZZ-MACHINE-READ-9911", "ZZ-PERSON-TYPED-7722"


def _events(**filters) -> list[AuditEventRecord]:
    with SessionLocal() as session:
        query = select(AuditEventRecord).order_by(AuditEventRecord.id)
        for column, wanted in filters.items():
            query = query.where(getattr(AuditEventRecord, column) == wanted)
        return list(session.scalars(query))


def _result(**engine_config) -> int:
    fields = {
        "f": FieldResult(field_id="f", value=SECRET_BEFORE, confidence=80, needs_review=False, reasons=["no_validator"], approval_tier="spot_check"),
        "g": FieldResult(field_id="g", value="12", confidence=100, needs_review=False, reasons=[], approval_tier="auto",
                         engines=["a", "b"], grounded=True, agreed=True, field_associated=True),
    }
    compiled = CompiledResult(template_id="air_waybill", version=1, template_matched=True, extracted_at=datetime.now(timezone.utc),
                              overall_status="complete", fields=fields)
    return persist_result(compiled, owner="user:uploader", engine_config=engine_config or None)


def _who(client) -> str:
    return "user:" + client.get("/auth/me").json()["username"]


def test_extraction_records_the_engines_and_what_was_approved_but_no_values():
    result_id = _result(reader="page", engines=[{"name": "a", "model": "m"}])
    completed, decided = _events(result_id=result_id)
    assert (completed.action, completed.actor) == ("extraction.completed", "system")
    assert completed.details["requested_by"] == "user:uploader" and completed.details["engine_config"]["engines"][0]["model"] == "m"
    assert decided.action == "approval.decided"
    assert set(decided.details["auto"]) == {"g"}
    assert decided.details["auto"]["g"]["basis"] == "rules" and decided.details["auto"]["g"]["field_associated"] is True
    assert decided.details["held"]["f"] == {"tier": "spot_check", "reasons": ["no_validator"]}
    assert SECRET_BEFORE not in str(completed.details) + str(decided.details)


@pytest.mark.parametrize("route", ["queue", "results_screen"])
def test_a_correction_records_both_values_the_reviewer_and_the_time(route, caplog):
    result_id = _result()
    reviewer = _signed_in("reviewer")
    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    with caplog.at_level(logging.DEBUG):
        if route == "queue":
            queue_id = enqueue_spot_check(result_id, "f", SECRET_BEFORE, 80.0, "no_validator")
            resp = reviewer.patch(f"/review/{queue_id}", json={"confirmed_value": SECRET_AFTER})
        else:
            resp = reviewer.patch(f"/results/{result_id}/fields/f", json={"value": SECRET_AFTER})
    assert resp.status_code == 200, resp.text
    [event] = _events(result_id=result_id, action="field.corrected")
    assert event.actor == _who(reviewer) and event.at >= before
    assert (event.details["field_id"], event.details["previous"], event.details["new"]) == ("f", SECRET_BEFORE, SECRET_AFTER)
    assert SECRET_BEFORE not in caplog.text and SECRET_AFTER not in caplog.text


def test_accepting_a_value_unchanged_is_recorded_as_confirmed():
    result_id = _result()
    reviewer = _signed_in("reviewer")
    queue_id = enqueue_spot_check(result_id, "f", SECRET_BEFORE, 80.0, "no_validator")
    reviewer.patch(f"/review/{queue_id}", json={"confirmed_value": SECRET_BEFORE})
    assert [e.action for e in _events(result_id=result_id) if e.actor == _who(reviewer)] == ["field.confirmed"]


def test_uploads_and_exports_are_recorded_without_file_names(redis_conn):
    operator = _signed_in("operator")
    name = "176-99999999-private.png"
    batch_id = operator.post("/documents/batch", files=[("files", (name, b"not an image", "image/png"))]).json()["batch_id"]
    assert operator.get(f"/documents/batch/{batch_id}/export").status_code == 200

    upload, export = _events(batch_id=batch_id)
    assert (upload.action, export.action) == ("document.upload", "results.exported")
    assert upload.actor == export.actor == _who(operator)
    assert upload.details["files"][0]["bytes"] == len(b"not an image") and name not in str(upload.details)
    assert export.details["strict"] is True


def test_deletions_are_recorded(no_other_batches):
    admin = _signed_in("admin")
    batch_id = uuid.uuid4().hex
    with SessionLocal() as session:
        session.add(BatchRecord(id=batch_id, created_at=datetime.now(timezone.utc)))
        session.commit()
    admin.post("/review/clear", json={"confirm": True, "field_id": "nothing_has_this"})
    assert admin.post("/documents/history/clear", json={"confirm": True}).status_code == 200
    assert _events(actor=_who(admin), action="deletion.history")[-1].details["batches"] >= 1
    assert _events(result_id=None, action="deletion.history")  # the record of the deletion survived the deletion


def test_administrative_actions_and_refusals_are_recorded():
    name = f"audited-{uuid.uuid4().hex[:8]}"
    auth.create_user(name, PASSWORD, "operator", actor="cli:tester")
    auth.set_password(name, PASSWORD + "!", actor="cli:tester")
    auth.set_user_active(name, False, actor="cli:tester")
    key_id, key = auth.create_api_key(name, ["upload"], actor="cli:tester")
    auth.revoke_api_key(key_id, actor="cli:tester")
    mine = [e for e in _events(actor="cli:tester") if e.details.get("user") == name or e.details.get("client") == name]
    assert [e.action for e in mine] == ["admin.user_created", "admin.password_set", "admin.user_disabled", "admin.key_created", "admin.key_revoked"]
    assert PASSWORD not in str([e.details for e in mine]) and key not in str([e.details for e in mine])

    operator = _signed_in("operator")
    assert operator.post("/review/clear", json={"confirm": True}).status_code == 403
    assert [e.action for e in _events(actor=_who(operator))] == ["auth.login", "access.refused"]

    other = _user("operator")
    operator.post("/auth/login", json={"username": other, "password": "wrong"})
    assert _events(actor=f"user:{other}", action="auth.refused")


def test_a_password_typed_as_the_username_is_not_stored(client):
    typed = f"Hunter2-{uuid.uuid4().hex}"
    client.post("/auth/login", json={"username": typed, "password": "x"})
    assert typed.lower() not in str([(e.actor, e.details) for e in _events(action="auth.refused")]).lower()


@pytest.mark.parametrize("change", [update(AuditEventRecord).values(actor="someone else"), delete(AuditEventRecord)])
def test_events_cannot_be_changed_or_removed(change):
    audit.record_now("test.event", "system")
    with SessionLocal() as session, pytest.raises(DBAPIError, match="append-only"):
        session.execute(change)


def test_only_an_administrator_reads_the_trail():
    result_id = _result()
    assert _signed_in("reviewer").get("/audit").status_code == 403
    admin = _signed_in("admin")
    events = admin.get("/audit", params={"result_id": result_id}).json()
    assert [e["action"] for e in events] == ["approval.decided", "extraction.completed"]


def test_each_settled_field_records_whether_a_person_settled_it_alone_or_in_a_group_accept():
    """
    review_state counts a group accept as `reviewed`; the trail is where the difference stays visible. One event per field,
    with via: "single" (one by one on the Review queue), "results_screen" (the Review screen's direct edit) or "bulk".
    """
    template_id = f"audit_via_{uuid.uuid4().hex}"
    grouped = [_grp_result(template_id, {"cur": "USD"}) for _ in range(3)]
    entries = [enqueue_spot_check(r, "cur", "USD", 80.0, "no_validator") for r in grouped]
    out = bulk_accept(entries, audit_fraction=0.10, rng=random.Random(1), actor="user:grouper")
    accepted = {e: r for e, r in zip(entries, grouped) if e in out["accepted"]}
    assert accepted and out["held_for_audit"]  # 3 entries: one is held back for a person, the rest are accepted
    for result_id in accepted.values():
        [event] = _events(result_id=result_id, action="field.confirmed")
        assert (event.actor, event.details["field_id"], event.details["via"]) == ("user:grouper", "cur", "bulk")

    [held] = out["held_for_audit"]
    reviewer = _signed_in("reviewer")
    assert reviewer.patch(f"/review/{held}", json={"confirmed_value": "USD"}).status_code == 200
    [event] = _events(result_id=grouped[entries.index(held)], action="field.confirmed")
    assert (event.actor, event.details["via"]) == (_who(reviewer), "single")

    direct = _result()
    assert reviewer.patch(f"/results/{direct}/fields/f", json={"value": SECRET_BEFORE}).status_code == 200
    [event] = _events(result_id=direct, action="field.confirmed")
    assert event.details["via"] == "results_screen"
