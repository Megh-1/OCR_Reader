# ruff: noqa: F811  (pytest fixtures imported from tests/test_batch.py are 'redefined' as test parameters)
"""
review_state on GET /api/v1/awbs/{id} and ?final=true on its /result. Synthetic images and mocked OCR (the mocked read
leaves the one `name` field held for review); where a test needs a tier the mock does not produce (auto, or a second
held field), it sets the stored field directly, as the pipeline would have written it.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.db import SessionLocal
from app.main import app
from app.models.batch import BatchDocumentRecord
from app.models.extraction_result import ExtractionResultRecord
from app.modules import auth
from app.modules.client_api import _review_state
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


def read_awb(client, redis_conn, monkeypatch, type_hint) -> tuple[str, int]:
    """(awb_id, extraction result id) of a synthetic AWB read by a worker."""
    ocr_reads_a_name(monkeypatch)
    name, data, mime = image("awb.jpg")
    awb_id = client.post(
        API, files={"file": (name, data, mime)}, data={"type_hint": type_hint}
    ).json()["awb_id"]
    run_worker(redis_conn)
    result_id = client.get(f"{API}/{awb_id}/result").json()["documents"][0]["pages"][0][
        "result_id"
    ]
    return awb_id, result_id


def set_fields(result_id: int, **fields: dict) -> None:
    """Overwrite stored fields (merged into what the pipeline wrote): the tiers and settlements the mock cannot make."""
    with SessionLocal() as session:
        record = session.get(ExtractionResultRecord, result_id)
        stored = dict(record.fields)
        for fid, changes in fields.items():
            stored[fid] = {**stored.get(fid, stored["name"]), **changes}
        record.fields = stored
        session.commit()


AUTO = {"approval_tier": "auto", "needs_review": False, "verified_by": None}
HELD = {"approval_tier": "spot_check", "needs_review": True, "verified_by": None}


def state(client, awb_id) -> tuple[str, str | None]:
    body = client.get(f"{API}/{awb_id}").json()
    return body["status"], body["review_state"]


def without_volatile(export: dict) -> dict:
    return {k: v for k, v in export.items() if k != "generated_at"}


# ------------------------------------------------------------------------- the rule


@pytest.mark.parametrize(
    "statuses, unrecognised, expected",
    [
        (["auto", "auto"], 0, "auto_complete"),
        (
            ["auto", "confirmed"],
            0,
            "reviewed",
        ),  # a person settled the held field; the rest were approved automatically
        (
            ["accepted", "accepted"],
            0,
            "reviewed",
        ),  # a group accept is still a person's decision
        (["confirmed", "unverified"], 0, "needs_review"),
        (["auto", "unverified"], 0, "needs_review"),
        (
            ["auto"],
            1,
            "needs_review",
        ),  # a page no reader could place: a person must look at it
        ([], 0, "needs_review"),  # nothing read: not "auto complete"
    ],
)
def test_review_state_rule(statuses, unrecognised, expected):
    assert _review_state(statuses, unrecognised) == expected


# ------------------------------------------------------------------------- through the API


def test_a_held_field_needs_review_and_final_refuses_the_result(
    client, redis_conn, name_template, monkeypatch
):
    awb_id, _ = read_awb(client, redis_conn, monkeypatch, name_template)
    assert state(client, awb_id) == ("awaiting_review", "needs_review")

    refused = client.get(f"{API}/{awb_id}/result", params={"final": "true"})
    assert refused.status_code == 409
    assert refused.json()["detail"]["reason_code"] == "review_pending"
    assert refused.json()["detail"]["review_state"] == "needs_review"
    assert (
        client.get(f"{API}/{awb_id}/result").status_code == 200
    )  # without final: unchanged


def test_once_a_person_confirms_the_held_field_it_is_reviewed_and_final(
    client, redis_conn, name_template, monkeypatch
):
    awb_id, result_id = read_awb(client, redis_conn, monkeypatch, name_template)
    assert (
        client.patch(
            f"/results/{result_id}/fields/name", json={"value": "John Doe"}
        ).status_code
        == 200
    )
    assert state(client, awb_id) == ("completed", "reviewed")

    final = client.get(f"{API}/{awb_id}/result", params={"final": "true"})
    plain = client.get(f"{API}/{awb_id}/result")
    assert final.status_code == 200 and final.headers["X-AWB-Status"] == "completed"
    assert without_volatile(final.json()) == without_volatile(
        plain.json()
    )  # same strict JSON


def test_every_field_approved_automatically_is_auto_complete(
    client, redis_conn, name_template, monkeypatch
):
    awb_id, result_id = read_awb(client, redis_conn, monkeypatch, name_template)
    set_fields(result_id, name=AUTO)
    assert state(client, awb_id) == ("completed", "auto_complete")
    final = client.get(f"{API}/{awb_id}/result", params={"final": "true"})
    assert final.status_code == 200
    assert (
        final.json()["documents"][0]["pages"][0]["fields"]["name"]["status"] == "auto"
    )


def test_one_held_field_among_auto_ones_holds_the_awb_until_a_person_settles_it(
    client, redis_conn, name_template, monkeypatch
):
    awb_id, result_id = read_awb(client, redis_conn, monkeypatch, name_template)
    set_fields(result_id, name=AUTO, consignee=HELD)
    assert state(client, awb_id) == ("awaiting_review", "needs_review")
    assert (
        client.get(f"{API}/{awb_id}/result", params={"final": "true"}).status_code
        == 409
    )

    set_fields(result_id, consignee={"verified_by": "person"})
    assert state(client, awb_id) == (
        "completed",
        "reviewed",
    )  # not auto_complete: a person looked at one field
    assert (
        client.get(f"{API}/{awb_id}/result", params={"final": "true"}).status_code
        == 200
    )


def test_a_field_on_the_review_tier_needs_review_too(
    client, redis_conn, name_template, monkeypatch
):
    awb_id, result_id = read_awb(client, redis_conn, monkeypatch, name_template)
    set_fields(
        result_id,
        name={"approval_tier": "review", "needs_review": True, "verified_by": None},
    )
    assert state(client, awb_id) == ("awaiting_review", "needs_review")


def test_no_review_state_before_reading_or_after_a_failure(
    client, redis_conn, name_template
):
    name, data, mime = image("awb.jpg")
    pending = client.post(
        API, files={"file": (name, data, mime)}, data={"type_hint": name_template}
    ).json()["awb_id"]
    assert state(client, pending) == ("processing", None)
    assert (
        client.get(f"{API}/{pending}/result", params={"final": "true"}).json()[
            "detail"
        ]["reason_code"]
        == "not_ready"
    )

    broken = client.post(
        API, files={"file": ("awb.txt", b"not a document", "text/plain")}
    ).json()["awb_id"]
    run_worker(redis_conn)
    assert state(client, broken) == ("failed", None)
    assert (
        client.get(f"{API}/{broken}/result", params={"final": "true"}).status_code
        == 422
    )


def test_another_clients_awb_is_a_404_on_the_status_and_on_the_final_result(redis_conn, name_template, monkeypatch):
    """review_state and final=true sit behind the same ownership check as the rest of v1: no state leaks across clients."""
    def key_client() -> TestClient:
        _id, key = auth.create_api_key(f"client-{uuid.uuid4().hex[:8]}", ["upload", "documents:read", "export"])
        return TestClient(app, headers={"Authorization": f"Bearer {key}"})

    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    alice, bob = key_client(), key_client()
    awb_id, result_id = read_awb(alice, redis_conn, monkeypatch, name_template)
    set_fields(result_id, name=AUTO)
    assert state(alice, awb_id) == ("completed", "auto_complete")

    assert bob.get(f"{API}/{awb_id}").status_code == 404
    assert bob.get(f"{API}/{awb_id}/result", params={"final": "true"}).status_code == 404
    assert bob.get(f"{API}/{awb_id}/result").status_code == 404


def test_an_awb_with_no_fields_read_needs_review_not_auto_complete(client, redis_conn, name_template, monkeypatch):
    awb_id, result_id = read_awb(client, redis_conn, monkeypatch, name_template)
    with SessionLocal() as session:
        session.get(ExtractionResultRecord, result_id).fields = {}
        session.commit()
    body = client.get(f"{API}/{awb_id}").json()
    assert (body["status"], body["review_state"], body["review"]["fields"]) == ("awaiting_review", "needs_review", 0)
    assert client.get(f"{API}/{awb_id}/result", params={"final": "true"}).json()["detail"]["reason_code"] == "review_pending"


def test_a_page_no_reader_could_place_needs_review_even_if_the_rest_is_auto(client, redis_conn, name_template, monkeypatch):
    awb_id, result_id = read_awb(client, redis_conn, monkeypatch, name_template)
    set_fields(result_id, name=AUTO)
    with SessionLocal() as session:
        doc = session.scalars(select(BatchDocumentRecord).where(BatchDocumentRecord.batch_id == awb_id)).one()
        doc.result = {**doc.result, "pages": [*doc.result["pages"], {"page": 2, "extraction_result_id": None}]}
        session.commit()
    body = client.get(f"{API}/{awb_id}").json()
    assert (body["status"], body["review_state"], body["review"]["unrecognised_pages"]) == ("awaiting_review", "needs_review", 1)
    assert client.get(f"{API}/{awb_id}/result", params={"final": "true"}).status_code == 409
