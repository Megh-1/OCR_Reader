"""Retention (app/modules/retention.py). Test rows are dated in 2000 and the periods are decades long, so nothing else is due."""

import json
import os
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models.audit import AuditEventRecord
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.extraction_result import ExtractionResultRecord, PageOriginalRecord
from app.models.review_queue import ReviewQueueRecord
from app.modules import retention
from app.modules.review_queue import enqueue_spot_check

LONG_AGO = datetime(2000, 1, 1, tzinfo=timezone.utc)
DAYS = (datetime.now(timezone.utc) - datetime(2001, 1, 1, tzinfo=timezone.utc)).days  # due: anything created before 2001


def _old_document() -> tuple[int, str]:
    batch_id = uuid.uuid4().hex
    with SessionLocal() as session:
        result = ExtractionResultRecord(
            template_id="air_waybill", template_version=1, extracted_at=LONG_AGO, overall_status="complete", page_image=b"img",
            page_words={"words": []}, fields={"f": {"field_id": "f", "value": "v", "source_text": "v on the page", "needs_review": False}},
        )
        session.add(result)
        session.add(BatchRecord(id=batch_id, created_at=LONG_AGO))
        session.flush()
        session.add(PageOriginalRecord(extraction_result_id=result.id, image=b"raw", media_type="image/png", width=1, height=1,
                                       source_width=1, source_height=1, sha256="0" * 64))
        session.add(BatchDocumentRecord(batch_id=batch_id, position=0, filename="a.png", status="completed", attempts=1,
                                        payload=b"upload", created_at=LONG_AGO, result={"pages": []}))
        session.commit()
        return result.id, batch_id


def _policy(approved: bool = True, **days) -> retention.Policy:
    return retention.Policy(approved_by="tester" if approved else "", approved_on=date(2026, 1, 1) if approved else None, days=days)


def _state(result_id: int) -> ExtractionResultRecord | None:
    with SessionLocal() as session:
        record = session.get(ExtractionResultRecord, result_id)
        if record is not None:
            record.page_words  # load the deferred column
        return record


def test_the_shipped_example_keeps_everything():
    example = retention.load_policy(Path(__file__).resolve().parent.parent / "config" / "retention.example.json")
    assert not example.approved and not example.days.model_dump(exclude_none=True)
    assert retention.run(example) == {}


def test_a_dry_run_counts_and_deletes_nothing():
    result_id, _batch = _old_document()
    counts = retention.run(_policy(uploads=DAYS, page_originals=DAYS, page_images=DAYS, ocr_evidence=DAYS, records=DAYS))
    assert all(counts[name] >= 1 for name in ("uploads", "page_originals", "page_images", "ocr_evidence", "records"))
    record = _state(result_id)
    assert record.page_image == b"img" and record.fields["f"]["source_text"]


def test_an_unapproved_policy_cannot_delete():
    result_id, _batch = _old_document()
    with pytest.raises(retention.NotApprovedError):
        retention.run(_policy(approved=False, records=DAYS), apply=True)
    assert _state(result_id) is not None


def test_each_category_removes_only_its_own_data():
    result_id, batch_id = _old_document()
    retention.run(_policy(uploads=DAYS, page_originals=DAYS), apply=True)
    with SessionLocal() as session:
        assert session.get(PageOriginalRecord, result_id) is None
        assert session.scalar(select(BatchDocumentRecord.payload).where(BatchDocumentRecord.batch_id == batch_id)) is None
    record = _state(result_id)
    assert record.page_image == b"img" and record.page_words is not None

    retention.run(_policy(page_images=DAYS, ocr_evidence=DAYS), apply=True)
    record = _state(result_id)
    assert record.page_image is None and record.page_words is None and record.fields["f"] == {"field_id": "f", "value": "v", "source_text": None, "needs_review": False}


def test_records_go_with_their_review_entries_and_batches_and_the_deletion_is_recorded():
    result_id, batch_id = _old_document()
    queue_id = enqueue_spot_check(result_id, "f", "v", 80.0, "no_validator")
    recent = ExtractionResultRecord(template_id="air_waybill", template_version=1, extracted_at=datetime.now(timezone.utc),
                                    overall_status="complete", fields={})
    with SessionLocal() as session:
        session.add(recent)
        session.commit()
        recent_id = recent.id

    retention.run(_policy(records=DAYS), apply=True, actor="cli:tester")
    assert _state(result_id) is None and _state(recent_id) is not None
    with SessionLocal() as session:
        assert session.get(ReviewQueueRecord, queue_id) is None and session.get(BatchRecord, batch_id) is None
        event = session.scalars(select(AuditEventRecord).where(AuditEventRecord.action == "deletion.retention").order_by(AuditEventRecord.id.desc())).first()
    assert event.actor == "cli:tester" and event.details["approved_by"] == "tester" and event.details["deleted"]["records"] >= 2


def test_old_audit_events_can_be_retired_and_the_table_is_append_only_again():
    with SessionLocal() as session:
        session.add(AuditEventRecord(at=LONG_AGO, actor="system", action="test.old", details={}))
        session.commit()
    assert retention.run(_policy(audit=DAYS), apply=True)["audit"] >= 1
    with SessionLocal() as session:
        assert not session.scalars(select(AuditEventRecord).where(AuditEventRecord.action == "test.old")).all()
    from tests.test_audit import test_events_cannot_be_changed_or_removed
    from sqlalchemy import delete

    test_events_cannot_be_changed_or_removed(delete(AuditEventRecord))


def test_only_old_backup_files_are_removed(tmp_path):
    old, new, other = tmp_path / "old.sql", tmp_path / "new.sql", tmp_path / "old.txt"
    for path in (old, new, other):
        path.write_text("x", encoding="utf-8")
    for path in (old, other):
        os.utime(path, (LONG_AGO.timestamp(), LONG_AGO.timestamp()))
    policy = _policy(backups=DAYS).model_copy(update={"backups_dir": str(tmp_path)})
    assert retention.run(policy) == {"backups": 1} and old.exists()
    assert retention.run(policy, apply=True) == {"backups": 1}
    assert not old.exists() and new.exists() and other.exists()


def test_a_mistyped_policy_is_refused(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"days": {"record": 30}}), encoding="utf-8")
    with pytest.raises(ValueError):
        retention.load_policy(path)
