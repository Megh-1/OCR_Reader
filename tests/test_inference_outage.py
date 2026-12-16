# ruff: noqa: F811  (pytest fixtures imported from tests/test_batch.py are 'redefined' as test parameters)
"""
The inference endpoint is configured by environment (url_env, e.g. OLLAMA_URL), and when no page engine answers the batch worker
retries the document instead of writing a read made without one; on the last attempt it reads anyway and nothing can be auto.
The cap itself (a page meant for page engines read without them never reaches auto) is tested in tests/test_page_pipeline.py.
"""

from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import select

from app import config
from app.db import SessionLocal
from app.models.batch import BatchDocumentRecord
from app.models.extraction_result import ExtractionResultRecord
from app.modules import batch, page_pipeline
from app.modules.vlm_reader.engines import EngineSpec
from tests.test_batch import (  # noqa: F401  (fixtures)
    image,
    name_template,
    ocr_reads_a_name,
    redis_conn,
    rows,
    submit,
)

SPECS = [
    EngineSpec(
        name=n,
        kind="openai_compatible",
        role="page",
        url=f"http://{n}.invalid/v1",
        model="m",
    )
    for n in ("page_a", "page_b")
]


# ------------------------------------------------------------------------- the URL from the environment


def test_url_env_replaces_the_files_url_when_set(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", " http://gpu-host:11434/v1/ ")
    spec = EngineSpec(
        name="p",
        kind="openai_compatible",
        role="page",
        url="http://127.0.0.1:11434/v1",
        url_env="OLLAMA_URL",
        model="m",
    )
    assert spec.url == "http://gpu-host:11434/v1"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_url_env_unset_or_empty_keeps_the_files_url(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("OLLAMA_URL", raising=False)
    else:
        monkeypatch.setenv("OLLAMA_URL", value)
    spec = EngineSpec(
        name="p",
        kind="openai_compatible",
        role="page",
        url="http://127.0.0.1:11434/v1",
        url_env="OLLAMA_URL",
        model="m",
    )
    assert spec.url == "http://127.0.0.1:11434/v1"


# ------------------------------------------------------------------------- the probe


def _transport(answers: dict[str, int | Exception]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        answer = answers[request.url.host]
        if isinstance(answer, Exception):
            raise answer
        assert request.url.path == "/v1/models"
        return httpx.Response(answer, json={"data": []})

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(
    "answers, reachable",
    [
        ({"page_a.invalid": 200, "page_b.invalid": 200}, True),
        (
            {"page_a.invalid": httpx.ConnectError("refused"), "page_b.invalid": 200},
            True,
        ),  # one engine is enough to try
        (
            {
                "page_a.invalid": httpx.ConnectError("refused"),
                "page_b.invalid": httpx.ConnectTimeout("hung"),
            },
            False,
        ),
        (
            {"page_a.invalid": 502, "page_b.invalid": 503},
            False,
        ),  # a proxy in front of a dead server answers, but not usefully
    ],
)
def test_the_probe_asks_each_engine_for_its_models(answers, reachable):
    assert (
        page_pipeline.engines_reachable(SPECS, transport=_transport(answers))
        is reachable
    )


# ------------------------------------------------------------------------- the batch worker


@pytest.fixture()
def engines_down(monkeypatch):
    monkeypatch.setattr(config, "READER_MODE", "page_first")
    monkeypatch.setattr(config, "READER_PAGE_ENGINES", ["page_a", "page_b"])
    monkeypatch.setattr(page_pipeline, "configured_specs", lambda: SPECS)
    probe = Mock(return_value=False)
    monkeypatch.setattr(page_pipeline, "engines_reachable", probe)
    return probe


def _document(client, name_template) -> int:
    return rows(submit(client, image(), type_hint=name_template).json()["batch_id"])[
        0
    ].id


def _results_for(document_id: int) -> int:
    with SessionLocal() as session:
        pages = (session.get(BatchDocumentRecord, document_id).result or {}).get(
            "pages", []
        )
        ids = [
            p["extraction_result_id"] for p in pages if p.get("extraction_result_id")
        ]
        return (
            len(
                session.scalars(
                    select(ExtractionResultRecord.id).where(
                        ExtractionResultRecord.id.in_(ids)
                    )
                ).all()
            )
            if ids
            else 0
        )


def test_with_no_engine_up_and_a_retry_left_the_document_waits_and_writes_nothing(
    client, redis_conn, name_template, engines_down, monkeypatch
):
    document_id = _document(client, name_template)
    process_page = Mock()
    monkeypatch.setattr(batch, "process_page", process_page)
    monkeypatch.setattr(batch, "get_current_job", lambda: Mock(should_retry=True))

    with pytest.raises(batch.InferenceUnavailable):
        batch.process_batch_document(document_id)

    with SessionLocal() as session:
        record = session.get(BatchDocumentRecord, document_id)
        assert record.status == "retrying" and record.attempts == 1
        assert record.error.startswith("InferenceUnavailable: inference_unavailable")
        assert record.payload is not None  # the retry needs the upload
    process_page.assert_not_called()  # no page was read, so a retry duplicates nothing
    engines_down.assert_called_once_with(SPECS)


def test_on_the_last_attempt_it_is_read_without_them_and_needs_review(
    client, redis_conn, name_template, engines_down, monkeypatch
):
    ocr_reads_a_name(monkeypatch)
    document_id = _document(client, name_template)
    monkeypatch.setattr(batch, "get_current_job", lambda: Mock(should_retry=False))

    batch.process_batch_document(document_id)

    with SessionLocal() as session:
        record = session.get(BatchDocumentRecord, document_id)
        assert record.status == "completed" and _results_for(document_id) == 1
        batch_id = record.batch_id
    monkeypatch.setattr(config, "INTEGRATION_API_ENABLED", True)
    status = client.get(f"/api/v1/awbs/{batch_id}").json()
    assert (status["status"], status["review_state"]) == (
        "awaiting_review",
        "needs_review",
    )
    fields = client.get(f"/api/v1/awbs/{batch_id}/result").json()["documents"][0][
        "pages"
    ][0]["fields"]
    assert fields and all(f["status"] != "auto" for f in fields.values())


def test_engines_that_answer_change_nothing(
    client, redis_conn, name_template, engines_down, monkeypatch
):
    engines_down.return_value = True
    ocr_reads_a_name(monkeypatch)
    document_id = _document(client, name_template)
    monkeypatch.setattr(batch, "get_current_job", lambda: Mock(should_retry=True))
    batch.process_batch_document(document_id)
    with SessionLocal() as session:
        assert session.get(BatchDocumentRecord, document_id).status == "completed"


def test_with_page_mode_off_nothing_is_probed(
    client, redis_conn, name_template, engines_down, monkeypatch
):
    monkeypatch.setattr(config, "READER_MODE", "template")
    ocr_reads_a_name(monkeypatch)
    document_id = _document(client, name_template)
    batch.process_batch_document(document_id)
    engines_down.assert_not_called()
