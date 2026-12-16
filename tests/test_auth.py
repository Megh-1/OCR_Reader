"""Sign-in, roles, API keys and document ownership (app/modules/auth.py), with authentication switched on."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import config
from app.db import SessionLocal
from app.main import app
from app.models.auth import ApiKeyRecord, SessionRecord, UserRecord
from app.models.batch import BatchDocumentRecord, BatchRecord
from app.models.extraction_result import ExtractionResultRecord, PageOriginalRecord
from app.modules import auth
from tests.test_batch import redis_conn  # noqa: F401  (a fake queue)

PASSWORD = "a long test-only passphrase"


@pytest.fixture(autouse=True)
def _auth_on(monkeypatch, _auth_off):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    monkeypatch.setattr(config, "SESSION_COOKIE_SECURE", False)  # the test client speaks plain http


def _client() -> TestClient:
    return TestClient(app)


def _user(role: str) -> str:
    name = f"{role}-{uuid.uuid4().hex[:8]}"
    auth.create_user(name, PASSWORD, role)
    return name


def _signed_in(role: str) -> TestClient:
    client = _client()
    resp = client.post("/auth/login", json={"username": _user(role), "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return client


def _key_client(name: str | None = None, scopes=("upload", "documents:read", "export")) -> tuple[TestClient, str]:
    name = name or f"client-{uuid.uuid4().hex[:8]}"
    _id, key = auth.create_api_key(name, list(scopes))
    client = _client()
    client.headers["Authorization"] = f"Bearer {key}"
    return client, f"client:{name}"


def _document(owner: str | None) -> tuple[int, str]:
    """A stored result with images, and the batch it arrived in, owned by `owner`."""
    now = datetime.now(timezone.utc)
    batch_id = uuid.uuid4().hex
    with SessionLocal() as session:
        result = ExtractionResultRecord(
            template_id="air_waybill", template_version=1, extracted_at=now, overall_status="complete", owner=owner,
            fields={"f": {"field_id": "f", "value": "x", "confidence": 90.0, "needs_review": False, "reasons": [], "approval_tier": "spot_check"}},
            page_image=b"\xff\xd8synthetic",
        )
        session.add(result)
        session.add(BatchRecord(id=batch_id, created_at=now, owner=owner))
        session.flush()
        session.add(PageOriginalRecord(extraction_result_id=result.id, image=b"raw", media_type="image/png", width=1, height=1,
                                       source_width=1, source_height=1, sha256="0" * 64))
        session.add(BatchDocumentRecord(batch_id=batch_id, position=0, filename="a.png", status="completed", attempts=1, created_at=now,
                                        result={"pages": [{"extraction_result_id": result.id}]}))
        session.commit()
        return result.id, batch_id


def _document_urls(result_id: int, batch_id: str) -> list[str]:
    return [f"/results/{result_id}", f"/results/{result_id}/image", f"/results/{result_id}/original", f"/results/{result_id}/page",
            f"/results/{result_id}/locate?field_id=f", f"/documents/batch/{batch_id}/status", f"/documents/batch/{batch_id}/export"]


def _requests():
    """Every route with placeholder parameters (from the API schema, which lists the routes of every included router)."""
    for rule, operations in app.openapi()["paths"].items():
        path = rule.replace("{result_id}", "1").replace("{queue_id}", "1").replace("{batch_id}", "x").replace("{field_id}", "f")
        path = path.replace("{doc_type}", "x").replace("{version}", "1")
        for method in operations:
            yield method.upper(), rule, path


# ------------------------------------------------------------------------------------------------ everything is closed


def test_authentication_is_on_unless_explicitly_disabled(monkeypatch):
    import importlib.util

    for value, enabled in ((None, True), ("0", True), ("", True), ("1", False)):
        monkeypatch.delenv("AUTH_DISABLED", raising=False) if value is None else monkeypatch.setenv("AUTH_DISABLED", value)
        spec = importlib.util.spec_from_file_location("fresh_config", config.__file__)
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        assert fresh.AUTH_ENABLED is enabled


def test_every_route_has_an_access_rule():
    routes = {(m, rule) for m, rule, _ in _requests()}
    assert routes - set(auth.RULES) == set(), "a new route must be given a rule in app/modules/auth.py"
    assert set(auth.RULES) - routes == set(), "a rule names a route that no longer exists"


@pytest.mark.parametrize("method,rule,path", sorted(_requests()))
def test_nobody_gets_in_without_signing_in(method, rule, path):
    status = _client().request(method, path).status_code
    if auth.RULES[(method, rule)] is auth.PUBLIC:
        assert status != 401 or path == "/auth/login"
    else:
        assert status == 401, f"{method} {rule} answered {status} to an anonymous caller"


_STAFF_ONLY = sorted(
    (m, rule, path) for m, rule, path in _requests()
    if auth.RULES.get((m, rule)) not in (auth.PUBLIC, auth.SIGNED_IN, *auth.INTEGRATION_SCOPES)
)


@pytest.mark.parametrize("method,rule,path", _STAFF_ONLY)
def test_a_client_key_with_every_scope_still_reaches_no_staff_route(method, rule, path):
    """The other half of the closed door: a client's key, however scoped, is refused wherever a staff permission is needed."""
    client, _owner = _key_client()
    status = client.request(method, path).status_code
    assert status == 403, f"{method} {rule} answered {status} to an integration key"


def test_a_route_without_a_rule_is_refused(monkeypatch):
    monkeypatch.delitem(auth.RULES, ("GET", "/results"))
    assert _signed_in("admin").get("/results").status_code == 403


@pytest.mark.parametrize("bad", ["Bearer idp_not-a-key", "Bearer ", "Basic abc"])
def test_a_wrong_key_is_not_a_sign_in(bad):
    client = _client()
    client.headers["Authorization"] = bad
    assert client.get("/results").status_code == 401


# ------------------------------------------------------------------------------------------------ roles


def test_what_each_role_may_do():
    result_id, _batch = _document(None)
    operator, reviewer, admin = _signed_in("operator"), _signed_in("reviewer"), _signed_in("admin")
    correct = lambda c: c.patch(f"/results/{result_id}/fields/f", json={"value": "y"}).status_code  # noqa: E731
    wipe = lambda c: c.post("/documents/history/clear", json={}).status_code  # noqa: E731  (422: allowed in, not confirmed)

    for client in (operator, reviewer, admin):
        assert client.get(f"/results/{result_id}").status_code == 200
    assert (correct(operator), correct(reviewer), correct(admin)) == (403, 200, 200)
    assert (wipe(operator), wipe(reviewer), wipe(admin)) == (403, 403, 422)
    assert operator.post("/templates", json={}).status_code == 403
    assert reviewer.post("/documents/batch").status_code == 403  # reviewers do not upload
    assert operator.post("/documents/batch").status_code == 422  # operators may; nothing was sent


def test_an_integration_client_cannot_review_delete_or_manage_templates():
    result_id, _batch = _document(None)
    client, _owner = _key_client()
    assert client.get("/review").status_code == 403
    assert client.get("/templates").status_code == 403
    assert client.patch(f"/results/{result_id}/fields/f", json={"value": "y"}).status_code == 403
    assert client.post("/review/clear", json={"confirm": True}).status_code == 403


def test_a_key_is_limited_to_its_scopes():
    client, _owner = _key_client(scopes=["upload"])
    assert client.get("/results").status_code == 403
    assert client.post("/documents/batch").status_code == 422  # in, but nothing sent
    with pytest.raises(ValueError):
        auth.create_api_key("x", ["delete"])


# ------------------------------------------------------------------------------------------------ one client's documents are not another's


def test_guessing_ids_gives_a_client_nothing_of_anothers():
    mine_client, mine = _key_client()
    other_client, other = _key_client()
    staff_result, staff_batch = _document("user:someone")
    legacy_result, legacy_batch = _document(None)  # uploaded before ownership existed
    theirs_result, theirs_batch = _document(other)
    own_result, own_batch = _document(mine)

    for result_id, batch_id in ((theirs_result, theirs_batch), (staff_result, staff_batch), (legacy_result, legacy_batch)):
        for url in _document_urls(result_id, batch_id):
            assert mine_client.get(url).status_code == 404, url
    for url in _document_urls(own_result, own_batch):
        assert mine_client.get(url).status_code in (200, 404), url  # 404: the synthetic image holds no words to locate
    assert mine_client.get(f"/results/{own_result}").status_code == 200

    listed = [r["id"] for r in mine_client.get("/results", params={"limit": 200}).json()]
    assert listed == [own_result]
    assert [b["batch_id"] for b in mine_client.get("/documents/batch").json()] == [own_batch]
    assert other_client.get(f"/results/{theirs_result}").status_code == 200


def test_staff_see_every_document_and_an_upload_records_its_owner():
    result_id, batch_id = _document("client:somebody")
    reviewer = _signed_in("reviewer")
    assert all(reviewer.get(url).status_code == 200 for url in _document_urls(result_id, batch_id) if "locate" not in url)


def test_a_submitted_batch_belongs_to_who_sent_it(redis_conn):
    client, owner = _key_client()
    batch_id = client.post("/documents/batch", files=[("files", ("a.png", b"not an image", "image/png"))]).json()["batch_id"]
    with SessionLocal() as session:
        assert session.get(BatchRecord, batch_id).owner == owner


# ------------------------------------------------------------------------------------------------ passwords and sessions


def test_passwords_are_stored_hashed_and_salted():
    name = _user("operator")
    with SessionLocal() as session:
        stored = session.scalar(select(UserRecord.password_hash).where(UserRecord.username == name))
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert auth.hash_password(PASSWORD) != auth.hash_password(PASSWORD)
    assert auth.verify_password(PASSWORD, stored) and not auth.verify_password(PASSWORD + "x", stored)
    with pytest.raises(ValueError):
        auth.create_user("shorty", "short", "admin")


def test_the_session_cookie_is_protected_and_only_its_hash_is_stored(monkeypatch):
    monkeypatch.setattr(config, "SESSION_COOKIE_SECURE", True)
    resp = _client().post("/auth/login", json={"username": _user("admin"), "password": PASSWORD})
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    token = resp.cookies[auth.SESSION_COOKIE]
    with SessionLocal() as session:
        assert session.get(SessionRecord, token) is None and session.get(SessionRecord, auth.token_hash(token)) is not None


def test_changes_need_the_sessions_csrf_token():
    client = _signed_in("admin")
    del client.headers["X-CSRF-Token"]
    assert client.get("/results").status_code == 200
    assert client.post("/review/clear", json={}).status_code == 403
    client.headers["X-CSRF-Token"] = "someone-elses"
    assert client.post("/review/clear", json={}).status_code == 403


def test_logout_and_disabling_end_the_session():
    client = _signed_in("operator")
    name = client.get("/auth/me").json()["username"]
    auth.set_user_active(name, False)
    assert client.get("/results").status_code == 401

    client = _signed_in("operator")
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/results").status_code == 401


@pytest.mark.parametrize("column,age", [("expires_at", timedelta(seconds=-1)), ("last_seen_at", timedelta(days=-1))])
def test_an_expired_or_idle_session_is_dropped(column, age):
    client = _signed_in("operator")
    token = client.cookies[auth.SESSION_COOKIE]
    with SessionLocal() as session:
        session.execute(update(SessionRecord).where(SessionRecord.token_hash == auth.token_hash(token)).values(**{column: datetime.now(timezone.utc) + age}))
        session.commit()
    assert client.get("/results").status_code == 401


def test_repeated_wrong_passwords_lock_the_account():
    name, client = _user("operator"), _client()
    for _ in range(config.LOGIN_MAX_FAILURES):
        assert client.post("/auth/login", json={"username": name, "password": "wrong"}).status_code == 401
    locked = client.post("/auth/login", json={"username": name, "password": PASSWORD})
    unknown = client.post("/auth/login", json={"username": "nobody-at-all", "password": PASSWORD})
    assert locked.status_code == unknown.status_code == 401 and locked.json() == unknown.json()
    auth.set_user_active(name, True)
    assert client.post("/auth/login", json={"username": name, "password": PASSWORD}).status_code == 200


@pytest.mark.parametrize("end", ["revoked_at", "expires_at"])
def test_a_revoked_or_expired_key_stops_working(end):
    key_id, key = auth.create_api_key(f"client-{uuid.uuid4().hex[:8]}", ["documents:read"])
    client = _client()
    client.headers["Authorization"] = f"Bearer {key}"
    assert client.get("/results").status_code == 200
    with SessionLocal() as session:
        row = session.get(ApiKeyRecord, key_id)
        assert key not in row.key_hash
        setattr(row, end, datetime.now(timezone.utc) - timedelta(seconds=1))
        session.commit()
    assert client.get("/results").status_code == 401
