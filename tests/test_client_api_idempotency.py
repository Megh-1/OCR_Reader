# ruff: noqa: F811  (pytest fixtures imported from tests/test_batch.py are 'redefined' as test parameters)
"""
Idempotency-Key on POST /api/v1/awbs. Each test counts what was created - batches in Postgres, jobs in the queue - not
only the HTTP codes. Synthetic images, mocked OCR, fakeredis; every test uses its own type_hint and keys so the counts
see only its own rows.
"""

import hashlib
import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import delete, func, select

from app import config, job_queue
from app.db import SessionLocal
from app.main import app
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.idempotency import IdempotencyKeyRecord
from app.modules import auth, client_api
from tests.test_batch import (  # noqa: F401  (fixtures)
    image,
    name_template,
    ocr_reads_a_name,
    redis_conn,
    run_worker,
)

API = "/api/v1/awbs"


@pytest.fixture(autouse=True)
def _integration_on(monkeypatch):
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", True)


@pytest.fixture()
def hint():
    """A type_hint no other test uses, so counting batches by it counts only this test's."""
    return f"idem_{uuid.uuid4().hex}"


def new_key() -> str:
    return f"key-{uuid.uuid4().hex}"


def post(client, key, hint, file=None):
    name, data, mime = file or image("awb.jpg")
    headers = {"Idempotency-Key": key} if key is not None else {}
    return client.post(
        API,
        files={"file": (name, data, mime)},
        data={"type_hint": hint},
        headers=headers,
    )


def other_file():
    name, data, mime = image("awb.jpg")
    return name, data + b"\x00", mime  # one byte longer: a different file


def batches(hint) -> int:
    with SessionLocal() as session:
        return session.scalar(
            select(func.count())
            .select_from(BatchRecord)
            .where(BatchRecord.type_hint == hint)
        )


def document(awb_id) -> BatchDocumentRecord:
    with SessionLocal() as session:
        return session.scalars(
            select(BatchDocumentRecord).where(BatchDocumentRecord.batch_id == awb_id)
        ).one()


def times_queued(awb_id) -> int:
    """How many times the AWB's job sits in the queue: 1 is right, 2 would mean it runs twice."""
    return job_queue.get_queue().job_ids.count(f"batchdoc-{document(awb_id).id}")


# ------------------------------------------------------------------------- retry


def test_a_retry_returns_the_first_awb_and_queues_nothing_new(client, redis_conn, hint):
    key = new_key()
    first = post(client, key, hint)
    second = post(client, key, hint)
    assert (first.status_code, second.status_code) == (202, 200)
    awb_id = first.json()["awb_id"]
    assert second.json() == first.json()
    assert batches(hint) == 1
    assert job_queue.get_queue().count == 1 and times_queued(awb_id) == 1


def test_a_retry_after_reading_reports_the_current_status_and_runs_nothing_again(
    client, redis_conn, name_template, monkeypatch
):
    ocr_reads_a_name(monkeypatch)
    key = new_key()
    awb_id = post(client, key, name_template).json()["awb_id"]
    run_worker(redis_conn)
    attempts = document(awb_id).attempts

    again = post(client, key, name_template)
    assert again.status_code == 200
    assert (
        again.json()["awb_id"] == awb_id and again.json()["status"] == "awaiting_review"
    )
    assert batches(name_template) == 1
    assert job_queue.get_queue().count == 0  # nothing queued for a finished AWB
    run_worker(redis_conn)
    assert document(awb_id).attempts == attempts  # and nothing was read twice


def test_without_a_key_every_post_is_a_new_awb_as_before(client, redis_conn, hint):
    a, b = post(client, None, hint), post(client, None, hint)
    assert (a.status_code, b.status_code) == (202, 202)
    assert a.json()["awb_id"] != b.json()["awb_id"]
    assert batches(hint) == 2 and job_queue.get_queue().count == 2


# ------------------------------------------------------------------------- conflict


def test_the_same_key_with_a_different_file_is_a_409_and_creates_nothing(
    client, redis_conn, hint
):
    key = new_key()
    awb_id = post(client, key, hint).json()["awb_id"]
    resp = post(client, key, hint, file=other_file())
    assert resp.status_code == 409
    assert resp.json()["detail"]["reason_code"] == "idempotency_key_reused"
    assert resp.json()["detail"]["awb_id"] == awb_id
    assert batches(hint) == 1 and job_queue.get_queue().count == 1


def test_the_same_key_and_file_with_a_different_type_hint_is_a_409(
    client, redis_conn, hint
):
    key = new_key()
    post(client, key, hint)
    other_hint = f"{hint}_other"
    assert post(client, key, other_hint).status_code == 409
    assert batches(hint) == 1 and batches(other_hint) == 0
    assert job_queue.get_queue().count == 1


def test_the_same_key_and_file_with_read_all_pages_changed_is_a_409(client, redis_conn, hint):
    key = new_key()
    name, data, mime = image("awb.jpg")
    first = client.post(API, files={"file": (name, data, mime)}, data={"type_hint": hint}, headers={"Idempotency-Key": key})
    full = client.post(
        API, files={"file": (name, data, mime)}, data={"type_hint": hint, "read_all_pages": "true"},
        headers={"Idempotency-Key": key},
    )
    assert (first.status_code, full.status_code) == (202, 409)
    assert "read_all_pages" in full.json()["detail"]["message"]
    assert batches(hint) == 1 and document(first.json()["awb_id"]).result is None


def test_a_key_stored_before_read_all_pages_still_matches_its_retry():
    # Keys already in the table were hashed without the option; the default must hash the same way.
    data = b"same bytes"
    legacy = hashlib.sha256(b"hint" + b"\x00" + data).hexdigest()
    assert client_api._fingerprint(data, "hint") == legacy
    assert client_api._fingerprint(data, "hint", read_all_pages=True) != legacy


def test_a_renamed_file_with_the_same_bytes_is_the_same_request(
    client, redis_conn, hint
):
    key = new_key()
    _, data, mime = image("awb.jpg")
    first = post(client, key, hint, file=("scan-1.jpg", data, mime))
    second = post(client, key, hint, file=("scan-1 (retry).jpg", data, mime))
    assert (
        second.status_code == 200 and second.json()["awb_id"] == first.json()["awb_id"]
    )
    assert batches(hint) == 1


@pytest.mark.parametrize("bad", ["   ", "x" * 256, "", "tab\there"])
def test_an_unusable_key_is_a_422_and_creates_nothing(client, redis_conn, hint, bad):
    resp = post(client, bad, hint)
    assert resp.status_code == 422
    assert resp.json()["detail"]["reason_code"] == "invalid_idempotency_key"
    assert batches(hint) == 0 and job_queue.get_queue().count == 0


# ------------------------------------------------------------------------- simultaneous requests


def test_two_simultaneous_requests_with_one_key_make_one_awb(
    redis_conn, hint, monkeypatch
):
    # Hold both requests after their "have I seen this key?" lookup until both have made it: both then believe the key
    # is new and race to insert it. Only the database's unique constraint can keep this to one AWB.
    both_looked = threading.Barrier(2, timeout=20)
    real_find = client_api._find_key

    def find_then_wait(session, owner, key):
        found = real_find(session, owner, key)
        if found is None:
            both_looked.wait()
        return found

    monkeypatch.setattr(client_api, "_find_key", find_then_wait)
    key, responses = new_key(), []

    def send():
        responses.append(post(TestClient(app), key, hint))

    threads = [threading.Thread(target=send) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert sorted(r.status_code for r in responses) == [200, 202]
    assert len({r.json()["awb_id"] for r in responses}) == 1
    awb_id = responses[0].json()["awb_id"]
    assert batches(hint) == 1
    assert job_queue.get_queue().count == 1 and times_queued(awb_id) == 1


# ------------------------------------------------------------------------- crash between registering and queueing


def crash_once(monkeypatch, error: Exception):
    """The next ensure_queued in the route fails as if the process died (or Redis dropped) right after the commit."""
    real = client_api.ensure_queued
    calls = {"n": 0}

    def flaky(document_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise error
        return real(document_id)

    monkeypatch.setattr(client_api, "ensure_queued", flaky)


def test_a_crash_before_queueing_is_repaired_by_the_retry_without_a_second_awb(
    client, redis_conn, name_template, monkeypatch
):
    crash_once(monkeypatch, RuntimeError("process died"))
    key = new_key()
    with pytest.raises(RuntimeError):
        post(client, key, name_template)
    (awb,) = _awbs(name_template)
    assert (
        document(awb).status == "queued" and job_queue.get_queue().count == 0
    )  # registered, never queued

    retry = post(client, key, name_template)
    assert retry.status_code == 200 and retry.json()["awb_id"] == awb
    assert batches(name_template) == 1 and times_queued(awb) == 1

    ocr_reads_a_name(monkeypatch)
    run_worker(redis_conn)
    assert document(awb).status == "completed"  # not stuck


def test_redis_failing_after_registration_leaves_the_awb_queued_for_the_retry_not_failed(
    client, redis_conn, hint, monkeypatch
):
    crash_once(monkeypatch, RedisConnectionError("gone"))
    key = new_key()
    resp = post(client, key, hint)
    assert resp.status_code == 503
    awb_id = resp.json()["detail"]["awb_id"]
    assert (
        document(awb_id).status == "queued"
    )  # without a key the AWB would be marked failed; here the retry can fix it

    retry = post(client, key, hint)
    assert retry.status_code == 200 and retry.json()["awb_id"] == awb_id
    assert batches(hint) == 1 and times_queued(awb_id) == 1


def test_an_api_restart_queues_a_stranded_awb_and_a_later_retry_does_not_queue_it_again(
    client, redis_conn, hint, monkeypatch
):
    crash_once(monkeypatch, RuntimeError("process died"))
    key = new_key()
    with pytest.raises(RuntimeError):
        post(client, key, hint)
    (awb_id,) = _awbs(hint)
    assert times_queued(awb_id) == 0

    with TestClient(app) as restarted:  # runs the start-up sweep (app/main.py lifespan)
        assert (
            times_queued(awb_id) == 1
        )  # the client never retried, and it is not stuck
        retry = post(restarted, key, hint)
    assert retry.status_code == 200 and retry.json()["awb_id"] == awb_id
    assert batches(hint) == 1 and times_queued(awb_id) == 1


def test_keys_survive_an_api_restart(client, redis_conn, hint):
    key = new_key()
    awb_id = post(client, key, hint).json()["awb_id"]
    with TestClient(
        app
    ) as restarted:  # a new app lifecycle: nothing kept in memory carries over
        again = post(restarted, key, hint)
        assert post(restarted, key, hint, file=other_file()).status_code == 409
    assert again.status_code == 200 and again.json()["awb_id"] == awb_id
    assert batches(hint) == 1 and times_queued(awb_id) == 1


def _awbs(hint) -> list[str]:
    with SessionLocal() as session:
        return list(
            session.scalars(select(BatchRecord.id).where(BatchRecord.type_hint == hint))
        )


# ------------------------------------------------------------------------- scope


def _key_client() -> TestClient:
    _id, api_key = auth.create_api_key(
        f"client-{uuid.uuid4().hex[:8]}", ["upload", "documents:read", "export"]
    )
    return TestClient(app, headers={"Authorization": f"Bearer {api_key}"})


def test_another_client_using_the_same_key_gets_its_own_awb(
    redis_conn, hint, monkeypatch
):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    alice, bob = _key_client(), _key_client()
    key = new_key()

    a = post(alice, key, hint)
    b = post(bob, key, hint)
    assert (a.status_code, b.status_code) == (
        202,
        202,
    )  # bob's is a first use: keys are per owner
    assert a.json()["awb_id"] != b.json()["awb_id"]
    assert batches(hint) == 2 and job_queue.get_queue().count == 2

    a_again = post(alice, key, hint)
    assert a_again.status_code == 200 and a_again.json()["awb_id"] == a.json()["awb_id"]
    assert (
        post(bob, key, hint, file=other_file()).status_code == 409
    )  # bob's key now holds bob's file
    assert (
        bob.get(f"{API}/{a.json()['awb_id']}").status_code == 404
    )  # and the key never exposes alice's AWB
    assert batches(hint) == 2 and job_queue.get_queue().count == 2


def test_a_key_goes_with_its_awb_when_the_awb_is_deleted(client, redis_conn, hint):
    key = new_key()
    awb_id = post(client, key, hint).json()["awb_id"]
    with (
        SessionLocal() as session
    ):  # as retention and history deletion do: documents, then the batch
        session.execute(
            delete(BatchDocumentRecord).where(BatchDocumentRecord.batch_id == awb_id)
        )
        session.execute(delete(BatchRecord).where(BatchRecord.id == awb_id))
        session.commit()
        assert (
            session.scalars(
                select(IdempotencyKeyRecord).where(
                    IdempotencyKeyRecord.batch_id == awb_id
                )
            ).all()
            == []
        )
    resp = post(client, key, hint)
    assert resp.status_code == 202 and resp.json()["awb_id"] != awb_id
