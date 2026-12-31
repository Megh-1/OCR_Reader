import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app import config
from app.main import app

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def _apply_migrations():
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _auth_off(monkeypatch):
    """The API tests exercise the endpoints, not sign-in: tests/test_auth.py switches it back on."""
    monkeypatch.setattr(config, "AUTH_ENABLED", False)


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def unique_doc_type():
    return f"test_doc_{uuid.uuid4().hex}"


@pytest.fixture()
def sequential_field_ocr(monkeypatch):
    """extract_fields reads fields on a thread pool, but tests.test_field_extraction.ocr_responses hands out mocked OCR
    answers in call order: with several threads one field can receive another's answer (seen on CI as name == 'O+').
    Tests that use that mock read fields one at a time."""
    from app.modules import field_extraction

    monkeypatch.setattr(field_extraction, "FIELD_OCR_WORKERS", 1)
