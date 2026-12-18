# ruff: noqa: F811  (pytest fixtures imported from tests/test_batch.py are 'redefined' as test parameters)
"""
/api/v1/awbs: submit one AWB, poll it, fetch its JSON. Synthetic images and mocked OCR only (tests/test_batch.py's
fixtures); the queue is fakeredis and a real RQ worker drains it, so the document goes through the actual pipeline.
"""

import uuid
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app import config, job_queue
from app.main import app
from app.modules import auth, batch
from tests.test_batch import (  # noqa: F401  (fixtures)
    image,
    name_template,
    ocr_reads_a_name,
    redis_conn,
    rows,
    run_worker,
    submit,
)

API = "/api/v1/awbs"


@pytest.fixture(autouse=True)
def _integration_on(monkeypatch):
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", True)


def submit_awb(client, file=None, type_hint=None):
    name, data, mime = file or image("awb.jpg")
    return client.post(
        API,
        files={"file": (name, data, mime)},
        data={"type_hint": type_hint} if type_hint else {},
    )


def read_awb(client, redis_conn, monkeypatch, type_hint) -> str:
    """Submit a synthetic AWB whose mocked OCR reads one name field, and let a worker read it."""
    ocr_reads_a_name(monkeypatch)
    awb_id = submit_awb(client, type_hint=type_hint).json()["awb_id"]
    run_worker(redis_conn)
    return awb_id


def without_volatile(export: dict) -> dict:
    """The export minus what differs between two calls: the timestamp and the ids the database assigned."""
    out = {k: v for k, v in export.items() if k not in ("generated_at", "batch_id")}
    out["documents"] = [
        {
            **d,
            "pages": [
                {k: v for k, v in p.items() if k != "result_id"} for p in d["pages"]
            ],
        }
        for d in export["documents"]
    ]
    return out


# ------------------------------------------------------------------------- exposure


def test_the_routes_do_not_exist_unless_the_deployment_turns_them_on(
    client, redis_conn, monkeypatch
):
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", False)
    assert submit_awb(client).status_code == 404
    assert client.get(f"{API}/{uuid.uuid4().hex}").status_code == 404
    assert redis_conn.keys("rq:job:*") == []


def test_the_frontend_routes_are_unchanged(client, redis_conn, name_template):
    resp = submit(client, image("a.jpg"), type_hint=name_template)
    assert (
        resp.status_code == 202
        and resp.json()["status_url"]
        == f"/documents/batch/{resp.json()['batch_id']}/status"
    )


# ------------------------------------------------------------------------- submit


def test_submit_queues_one_awb_and_reads_nothing_yet(
    client, redis_conn, name_template, monkeypatch
):
    monkeypatch.setattr(
        batch,
        "process_page",
        Mock(side_effect=AssertionError("nothing is read on submit")),
    )
    resp = submit_awb(client, type_hint=name_template)

    assert resp.status_code == 202
    awb_id = resp.json()["awb_id"]
    assert resp.json() == {
        "awb_id": awb_id,
        "status": "processing",
        "status_url": f"{API}/{awb_id}",
        "result_url": f"{API}/{awb_id}/result",
    }
    assert len(redis_conn.keys("rq:job:batchdoc-*")) == 1


def test_submit_needs_a_file(client, redis_conn):
    assert client.post(API).status_code == 422


def test_an_oversized_awb_is_rejected_and_nothing_is_queued(
    client, redis_conn, monkeypatch
):
    monkeypatch.setattr(batch, "MAX_UPLOAD_BYTES", 50)
    resp = submit_awb(client)
    assert (
        resp.status_code == 422 and resp.json()["detail"]["reason_code"] == "oversized"
    )
    assert redis_conn.keys("rq:job:*") == []


def test_an_unreachable_queue_is_a_503(client):
    dead = Mock()
    dead.ping.side_effect = RedisConnectionError("down")
    job_queue.set_connection(dead)
    try:
        resp = submit_awb(client)
    finally:
        job_queue.set_connection(None)
    assert (
        resp.status_code == 503
        and resp.json()["detail"]["reason_code"] == "queue_unavailable"
    )


# ------------------------------------------------------------------------- processing


def test_a_queued_awb_is_processing_and_has_no_result_yet(
    client, redis_conn, name_template
):
    awb_id = submit_awb(client, type_hint=name_template).json()["awb_id"]

    s = client.get(f"{API}/{awb_id}").json()
    assert s["status"] == "processing" and s["processing_status"] == "queued"
    assert (
        s["attempts"] == 0
        and s["pages_done"] == 0
        and s["review"] is None
        and s["result_url"] is None
    )

    result = client.get(f"{API}/{awb_id}/result")
    assert (
        result.status_code == 409
        and result.json()["detail"]["reason_code"] == "not_ready"
    )


def test_an_awb_waiting_to_retry_is_still_processing(
    client, redis_conn, name_template, monkeypatch
):
    awb_id = submit_awb(client, type_hint=name_template).json()["awb_id"]
    monkeypatch.setattr(
        batch, "process_page", Mock(side_effect=RuntimeError("engine down"))
    )
    monkeypatch.setattr(batch, "get_current_job", lambda: Mock(should_retry=True))
    (row,) = rows(awb_id)
    with pytest.raises(RuntimeError):
        batch.process_batch_document(row.id)

    s = client.get(f"{API}/{awb_id}").json()
    assert (
        s["status"] == "processing"
        and s["processing_status"] == "retrying"
        and "engine down" in s["error"]
    )
    assert client.get(f"{API}/{awb_id}/result").status_code == 409



# ------------------------------------------------------------------------- failed


def test_an_awb_that_cannot_be_read_is_failed_with_its_error(
    client, redis_conn, name_template, monkeypatch
):
    ocr_reads_a_name(monkeypatch)
    awb_id = submit_awb(
        client, ("notes.txt", b"just some text", "text/plain"), type_hint=name_template
    ).json()["awb_id"]
    run_worker(redis_conn)

    s = client.get(f"{API}/{awb_id}").json()
    assert (
        s["status"] == "failed"
        and s["processing_status"] == "failed"
        and s["error"]
        and s["result_url"] is None
    )
    result = client.get(f"{API}/{awb_id}/result")
    assert (
        result.status_code == 422
        and result.json()["detail"]["reason_code"] == "processing_failed"
    )


def test_inference_that_keeps_failing_is_failed_after_the_batch_retries(
    client, redis_conn, name_template, monkeypatch
):
    monkeypatch.setattr(
        batch, "process_page", Mock(side_effect=RuntimeError("engine down"))
    )
    awb_id = submit_awb(client, type_hint=name_template).json()["awb_id"]
    run_worker(redis_conn)

    s = client.get(f"{API}/{awb_id}").json()
    assert (
        s["status"] == "failed"
        and s["attempts"] == config.BATCH_MAX_RETRIES + 1
        and "engine down" in s["error"]
    )


# ------------------------------------------------------------------------- awaiting review, then completed


def test_a_read_with_an_unsettled_value_awaits_review_and_its_result_withholds_it(
    client, redis_conn, name_template, monkeypatch
):
    awb_id = read_awb(client, redis_conn, monkeypatch, name_template)

    s = client.get(f"{API}/{awb_id}").json()
    assert s["status"] == "awaiting_review" and s["processing_status"] == "completed"
    assert s["review"] == {
        "fields": 1,
        "settled": 0,
        "awaiting_review": 1,
        "unrecognised_pages": 0,
    }
    assert (
        s["result_url"] == f"{API}/{awb_id}/result"
        and s["pages_done"] == s["page_count"] == 1
    )

    result = client.get(f"{API}/{awb_id}/result")
    assert (
        result.status_code == 200
        and result.headers["X-AWB-Status"] == "awaiting_review"
    )
    name = result.json()["documents"][0]["pages"][0]["fields"]["name"]
    # One reader is never enough for auto (eligibility.py): strict mode withholds the read and offers it as `suggested`.
    assert (
        name["status"] == "unverified"
        and name["value"] is None
        and name["suggested"] == "John Doe"
    )


def test_once_a_person_confirms_every_value_the_awb_is_completed(
    client, redis_conn, name_template, monkeypatch
):
    awb_id = read_awb(client, redis_conn, monkeypatch, name_template)
    result_id = client.get(f"{API}/{awb_id}/result").json()["documents"][0]["pages"][0][
        "result_id"
    ]

    assert (
        client.patch(
            f"/results/{result_id}/fields/name", json={"value": "John Doe"}
        ).status_code
        == 200
    )  # the Review screen's call

    s = client.get(f"{API}/{awb_id}").json()
    assert s["status"] == "completed" and s["review"] == {
        "fields": 1,
        "settled": 1,
        "awaiting_review": 0,
        "unrecognised_pages": 0,
    }
    result = client.get(f"{API}/{awb_id}/result")
    assert result.headers["X-AWB-Status"] == "completed"
    name = result.json()["documents"][0]["pages"][0]["fields"]["name"]
    assert (
        name["status"] == "confirmed"
        and name["value"] == "John Doe"
        and "suggested" not in name
    )


def test_a_page_no_reader_could_place_awaits_review(client, redis_conn, monkeypatch):
    # Without TEMPLATE_HINT_FALLBACK (on by default since configuration B), the page with an unknown hint is not identified again: the
    # mocked OCR here has no word boxes, which landmark alignment on a second identification needs and real Tesseract always gives.
    # The fallback's own path is tested in tests/test_pipeline.py and tests/test_template_hint.py.
    from app import config

    monkeypatch.setattr(config, "TEMPLATE_HINT_FALLBACK", False)
    awb_id = read_awb(
        client, redis_conn, monkeypatch, type_hint=f"no_such_type_{uuid.uuid4().hex}"
    )

    s = client.get(f"{API}/{awb_id}").json()
    assert s["status"] == "awaiting_review" and s["review"]["unrecognised_pages"] == 1
    body = client.get(f"{API}/{awb_id}/result").json()
    assert (
        body["documents"][0]["pages"][0]["recognised"] is False
        and body["summary"]["unrecognised_pages"] == 1
    )


# ------------------------------------------------------------------------- the JSON schema is the batch export's


def test_the_result_is_the_batch_export_of_the_same_document(
    client, redis_conn, name_template, monkeypatch
):
    awb_id = read_awb(client, redis_conn, monkeypatch, name_template)
    for strict in ("true", "false"):
        via_api = client.get(f"{API}/{awb_id}/result", params={"strict": strict}).json()
        via_export = client.get(
            f"/documents/batch/{awb_id}/export", params={"strict": strict}
        ).json()
        assert via_api == {**via_export, "generated_at": via_api["generated_at"]}


def test_an_api_awb_and_a_one_document_batch_give_the_same_json(
    client, redis_conn, name_template, monkeypatch
):
    ocr_reads_a_name(monkeypatch)
    awb_id = submit_awb(client, image("a.jpg"), type_hint=name_template).json()[
        "awb_id"
    ]
    batch_id = submit(client, image("a.jpg"), type_hint=name_template).json()[
        "batch_id"
    ]
    run_worker(redis_conn)

    assert without_volatile(
        client.get(f"{API}/{awb_id}/result").json()
    ) == without_volatile(client.get(f"/documents/batch/{batch_id}/export").json())


# ------------------------------------------------------------------------- not found


def test_an_unknown_awb_is_a_404(client, redis_conn):
    missing = uuid.uuid4().hex
    assert client.get(f"{API}/{missing}").status_code == 404
    assert client.get(f"{API}/{missing}/result").status_code == 404


def test_a_multi_document_batch_is_not_an_awb(client, redis_conn, name_template):
    batch_id = submit(
        client, image("a.jpg"), image("b.jpg"), type_hint=name_template
    ).json()["batch_id"]
    assert client.get(f"{API}/{batch_id}").status_code == 404
    assert client.get(f"{API}/{batch_id}/result").status_code == 404


# ------------------------------------------------------------------------- the existing access gate applies


def _key_client(scopes=("upload", "documents:read", "export")) -> TestClient:
    _id, key = auth.create_api_key(f"client-{uuid.uuid4().hex[:8]}", list(scopes))
    return TestClient(app, headers={"Authorization": f"Bearer {key}"})


def test_a_client_key_sees_only_its_own_awbs(redis_conn, monkeypatch):
    """Not new authentication: the routes are in auth.RULES, so the existing API keys, scopes and ownership apply."""
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    alice, bob = _key_client(), _key_client()
    resp = submit_awb(alice)
    assert resp.status_code == 202
    awb_id = resp.json()["awb_id"]

    assert alice.get(f"{API}/{awb_id}").status_code == 200
    assert bob.get(f"{API}/{awb_id}").status_code == 404
    assert bob.get(f"{API}/{awb_id}/result").status_code == 404
    assert TestClient(app).get(f"{API}/{awb_id}").status_code == 401
    assert submit_awb(TestClient(app)).status_code == 401


def test_a_key_needs_the_matching_scope(redis_conn, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    assert submit_awb(_key_client(scopes=("documents:read",))).status_code == 403
    uploader = _key_client(scopes=("upload",))
    awb_id = submit_awb(uploader).json()["awb_id"]
    assert uploader.get(f"{API}/{awb_id}").status_code == 403
    assert uploader.get(f"{API}/{awb_id}/result").status_code == 403
