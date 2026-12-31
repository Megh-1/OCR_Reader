# ruff: noqa: F811  (pytest fixtures imported from other test modules are 'redefined' as test parameters)
"""Day 2: one Idempotency-Key with a selected-field template gives one job and one set of review items, scoped to the
selection, however often it is retried and even if the template is edited in between. Synthetic images only."""

import uuid
from unittest.mock import Mock

import pytest

from app import config, job_queue
from app.modules import type_identification
from app.modules.template_store import get_latest_template
from tests.test_batch import image, name_template, redis_conn, run_worker  # noqa: F401
from tests.test_pipeline import save_template
from tests.test_selective_fields import readers  # noqa: F401

API = "/api/v1/awbs"


@pytest.fixture(autouse=True)
def _integration_on(monkeypatch):
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", True)
    # Every page matches its template's anchor, so the selected template is what reads the page.
    monkeypatch.setattr(type_identification, "_score_anchor", Mock(return_value=100))


def post(client, key, hint):
    return client.post(
        API,
        files={"file": image("awb.jpg")},
        data={"type_hint": hint},
        headers={"Idempotency-Key": key},
    )


def counts(client, awb_id) -> dict[str, int]:
    """The evidence the guide asks for, per case: requested, queued for review and exported field IDs."""
    reviews = client.get("/review", params={"batch_id": awb_id}).json()
    exported = client.get(f"/documents/batch/{awb_id}/export").json()["documents"]
    return {
        "review_items": len(reviews),
        "review_fields": len({r["payload"]["field_id"] for r in reviews}),
        "exported_fields": sum(
            len(page["fields"]) for doc in exported for page in doc["pages"]
        ),
    }


def test_one_key_gives_one_scoped_job_across_retries_and_a_template_edit(
    client, redis_conn, name_template, readers
):
    key = f"day2-{uuid.uuid4().hex}"
    first = post(client, key, name_template)
    assert first.status_code == 202
    awb_id = first.json()["awb_id"]
    assert (
        post(client, key, name_template).json()["awb_id"] == awb_id
    )  # retry before reading
    assert job_queue.get_queue().count == 1

    # Widen the template after submission: a retry replays the first AWB and must not pick up the new field.
    field = get_latest_template(name_template).fields[0].model_dump(mode="json")
    save_template(
        client, name_template, [field, {**field, "id": "added_later", "label": "Extra"}]
    )
    replay = post(client, key, name_template)
    assert replay.status_code == 200 and replay.json()["awb_id"] == awb_id
    assert job_queue.get_queue().count == 1

    run_worker(redis_conn)
    assert readers == [["name"]]  # read once, asked for the selected field only
    assert counts(client, awb_id) == {
        "review_items": 1,
        "review_fields": 1,
        "exported_fields": 1,
    }

    # A retry after reading runs nothing again and adds no review item.
    assert post(client, key, name_template).status_code == 200
    run_worker(redis_conn)
    assert readers == [["name"]]
    assert counts(client, awb_id) == {
        "review_items": 1,
        "review_fields": 1,
        "exported_fields": 1,
    }


def test_the_same_key_with_another_selection_is_a_409_and_reads_nothing(
    client, redis_conn, name_template, readers
):
    other = f"{name_template}_wider"
    field = get_latest_template(name_template).fields[0].model_dump(mode="json")
    save_template(
        client, other, [field, {**field, "id": "added_later", "label": "Extra"}]
    )
    key = f"day2-{uuid.uuid4().hex}"
    assert post(client, key, name_template).status_code == 202
    conflict = post(client, key, other)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["reason_code"] == "idempotency_key_reused"
    assert job_queue.get_queue().count == 1
    run_worker(redis_conn)
    assert readers == [["name"]]
