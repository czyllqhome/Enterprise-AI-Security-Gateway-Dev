import importlib.util
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import jwt
import msal
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.api import routes_admin_users, routes_auth, routes_microsoft_auth
from app.core.config import Settings
from app.core.db import Base, get_db
from app.core.logging import AuthQueryFilter
from app.core.security import create_access_token, hash_password
from app.models.microsoft_auth import MicrosoftIdentity, MicrosoftAuthTransaction as Transaction
from app.models.user import User
from app.services import microsoft_auth_service as ms

TENANT = str(uuid4())
OBJECT = str(uuid4())
CLIENT = str(uuid4())


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, MICROSOFT_LOGIN_ENABLED=True, MICROSOFT_CLIENT_ID=CLIENT,
                        MICROSOFT_CLIENT_SECRET="test-secret", MICROSOFT_AUTH_COOKIE_SECURE=False)
    monkeypatch.setattr(ms, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_microsoft_auth, "get_settings", lambda: settings)
    database_url = os.environ.get("MICROSOFT_AUTH_TEST_DATABASE_URL", f"sqlite:///{tmp_path / 'auth.db'}")
    engine = create_engine(database_url, connect_args={"check_same_thread": False} if database_url.startswith("sqlite") else {})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(username="admin", password_hash=hash_password("local-password"), display_name="Admin", role="admin"))
        db.commit()
    app = FastAPI()
    app.include_router(routes_auth.router)
    app.include_router(routes_admin_users.router)
    app.include_router(routes_microsoft_auth.router)
    def get_test_db():
        with Session(engine) as db:
            yield db
    app.dependency_overrides[get_db] = get_test_db
    client = TestClient(app, base_url="http://127.0.0.1:8002")
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = SimpleNamespace(key=private.public_key(), _jwk_data={"issuer": "https://login.microsoftonline.com/{tenantid}/v2.0"})
    monkeypatch.setattr(ms, "signing_keys", lambda: SimpleNamespace(get_signing_key_from_jwt=lambda token: key))
    def claims():
        now = datetime.now(UTC)
        return {"sub": "subject", "tid": TENANT, "oid": OBJECT, "aud": CLIENT,
                "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "nonce": ms.digest("nonce"),
                "iat": now, "nbf": now, "exp": now + timedelta(minutes=5)}
    class FakeMicrosoft:
        def initiate_auth_code_flow(self, **kwargs):
            return {"state": uuid4().hex, "nonce": "nonce", "code_verifier": "verifier",
                    "auth_uri": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"}
        def acquire_token_by_auth_code_flow(self, flow, params):
            return {"id_token": jwt.encode(claims(), private, algorithm="RS256", headers={"kid": "test"})}
    monkeypatch.setattr(ms, "client", FakeMicrosoft)
    yield SimpleNamespace(client=client, engine=engine, settings=settings, private=private, claims=claims)
    Base.metadata.drop_all(engine)
    engine.dispose()


def admin_headers():
    return {"Authorization": "Bearer " + create_access_token("admin")}


def provision(s, tenant=TENANT, obj=OBJECT, role="user"):
    return s.client.post("/api/admin/users/microsoft", headers=admin_headers(), json={
        "tenant_id": tenant, "object_id": obj, "display_name": "Microsoft User", "role": role})


def start(s):
    response = s.client.get("/api/auth/microsoft/login", follow_redirects=False)
    assert response.status_code == 302
    with Session(s.engine) as db:
        return db.scalar(select(Transaction.id).where(Transaction.consumed_at.is_(None)))


def callback(s, state):
    return s.client.get("/api/auth/microsoft/callback", params={"state": state, "code": "microsoft-secret-code"}, follow_redirects=False)


def finish(s):
    response = callback(s, start(s))
    return parse_qs(urlsplit(response.headers["location"]).fragment)


@pytest.mark.parametrize("tenant", [TENANT, "9188040d-6c67-4c5b-b112-36a304b66dad"])
def test_authorized_login_and_disable(setup, tenant, monkeypatch):
    # claims() resolves the module-level tenant for both enterprise and consumer cases.
    monkeypatch.setitem(globals(), "TENANT", tenant)
    created = provision(setup, tenant=tenant)
    assert created.status_code == 201
    user = created.json()
    assert user["auth_source"] == "microsoft" and user["username"].startswith("ms_")
    result = finish(setup)
    code = result["code"][0]
    response = setup.client.post("/api/auth/microsoft/exchange", json={"code": code})
    assert response.status_code == 200
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    assert setup.client.get("/api/auth/me", headers=headers).json()["id"] == user["id"]
    assert setup.client.get("/api/admin/users", headers=headers).status_code == 403
    assert setup.client.post("/api/auth/microsoft/exchange", json={"code": code}).status_code == 400
    setup.client.patch(f"/api/admin/users/{user['id']}", headers=admin_headers(), json={"is_active": False})
    assert setup.client.get("/api/auth/me", headers=headers).status_code == 401


def test_unregistered_identity_never_creates_user(setup):
    assert finish(setup)["error"] == ["not_authorized"]
    with Session(setup.engine) as db:
        assert len(list(db.scalars(select(User)))) == 1


def test_exact_tenant_match_and_duplicate(setup):
    assert provision(setup, tenant=str(uuid4())).status_code == 201
    assert finish(setup)["error"] == ["not_authorized"]
    assert provision(setup).status_code == 201
    assert provision(setup).status_code == 409
    with Session(setup.engine) as db:
        assert len(list(db.scalars(select(User)))) == 3


def test_local_login_and_password_operations(setup):
    response = setup.client.post("/api/auth/login", json={"username": "admin", "password": "local-password"})
    assert response.status_code == 200
    assert setup.client.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert setup.client.post("/api/auth/change-password", headers=admin_headers(), json={
        "current_password": "local-password", "new_password": "changed"}).status_code == 204
    assert setup.client.post("/api/auth/login", json={"username": "admin", "password": "changed"}).status_code == 200
    assert setup.client.post("/api/admin/users/1/reset-password", headers=admin_headers(), json={"new_password": "reset"}).status_code == 200
    assert setup.client.post("/api/auth/login", json={"username": "admin", "password": "reset"}).status_code == 200


def test_microsoft_passwords_and_admin_validation(setup):
    user = provision(setup).json()
    headers = {"Authorization": "Bearer " + create_access_token(user["username"])}
    assert setup.client.post("/api/auth/login", json={"username": user["username"], "password": "anything"}).status_code == 401
    assert setup.client.post("/api/auth/change-password", headers=headers, json={"current_password": "x", "new_password": "x"}).status_code == 400
    assert setup.client.post(f"/api/admin/users/{user['id']}/reset-password", headers=admin_headers(), json={"new_password": "x"}).status_code == 400
    assert setup.client.post("/api/admin/users/microsoft", headers=headers, json={"tenant_id": TENANT, "object_id": OBJECT, "display_name": "X"}).status_code == 403
    for payload in ({"tenant_id": "invalid", "object_id": OBJECT, "display_name": "X"},
                    {"tenant_id": TENANT, "object_id": OBJECT, "display_name": "X", "role": "root"}):
        assert setup.client.post("/api/admin/users/microsoft", headers=admin_headers(), json=payload).status_code == 422
    assert setup.client.post("/api/admin/users", headers=admin_headers(), json={"username": "ms_reserved", "password": "x"}).status_code == 400
    assert "tenant_id" not in setup.client.get("/api/auth/me", headers=headers).json()
    assert setup.client.get("/api/admin/users", headers=admin_headers()).json()[1]["tenant_id"] == TENANT


@pytest.mark.parametrize("field,value", [("aud", "wrong"), ("iss", "https://evil.example/"),
    ("nonce", "wrong"), ("exp", 1), ("nbf", 9999999999), ("tid", "not-a-uuid"), ("oid", "not-a-uuid")])
def test_invalid_id_token(setup, field, value):
    claims = setup.claims()
    claims[field] = value
    token = jwt.encode(claims, setup.private, algorithm="RS256")
    with pytest.raises((jwt.PyJWTError, ValueError)):
        ms.validate_id_token(token, ms.digest("nonce"))


@pytest.mark.parametrize("field", ["tid", "oid", "nonce", "sub", "exp", "iss", "aud"])
def test_missing_claims(setup, field):
    claims = setup.claims()
    del claims[field]
    with pytest.raises(jwt.PyJWTError):
        ms.validate_id_token(jwt.encode(claims, setup.private, algorithm="RS256"), ms.digest("nonce"))


def test_wrong_signature_and_algorithm(setup):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for key, algorithm in [(other, "RS256"), ("secret", "HS256")]:
        with pytest.raises(jwt.PyJWTError):
            ms.validate_id_token(jwt.encode(setup.claims(), key, algorithm=algorithm), ms.digest("nonce"))


def test_browser_binding_and_callback_replay(setup):
    provision(setup)
    state = start(setup)
    cookie = setup.client.cookies.get(ms.COOKIE)
    setup.client.cookies.clear()
    assert "invalid_flow" in callback(setup, state).headers["location"]
    setup.client.cookies.set(ms.COOKIE, cookie)
    assert "#code=" in callback(setup, state).headers["location"]
    assert "invalid_flow" in callback(setup, state).headers["location"]


def test_expiry_cancel_and_network_error(setup, monkeypatch):
    state = start(setup)
    with Session(setup.engine) as db:
        db.get(Transaction, state).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert "invalid_flow" in callback(setup, state).headers["location"]
    state = start(setup)
    response = setup.client.get("/api/auth/microsoft/callback", params={"state": state, "error": "access_denied", "error_description": "secret"}, follow_redirects=False)
    assert "cancelled" in response.headers["location"] and "secret" not in response.headers["location"]
    monkeypatch.setattr(ms, "client", lambda: (_ for _ in ()).throw(TimeoutError("secret")))
    response = setup.client.get("/api/auth/microsoft/login")
    assert response.status_code == 502 and "secret" not in response.text


def test_exchange_wrong_browser_expired_and_disabled(setup):
    user = provision(setup).json()
    code = finish(setup)["code"][0]
    browser = setup.client.cookies.get(ms.COOKIE)
    with Session(setup.engine) as db:
        with pytest.raises(ms.MicrosoftAuthError):
            ms.MicrosoftAuthService(db).exchange(code, "other-browser")
        db.get(User, user["id"]).is_active = False
        db.commit()
        with pytest.raises(ms.MicrosoftAuthError, match="授权"):
            ms.MicrosoftAuthService(db).exchange(code, browser)
        db.get(User, user["id"]).is_active = True
        db.commit()
    code = finish(setup)["code"][0]
    browser = setup.client.cookies.get(ms.COOKIE)
    with Session(setup.engine) as db:
        tx = db.scalar(select(Transaction).where(Transaction.code_hash == ms.digest(code)))
        tx.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        with pytest.raises(ms.MicrosoftAuthError, match="过期"):
            ms.MicrosoftAuthService(db).exchange(code, browser)


def test_concurrent_exchange_only_one_succeeds(setup):
    provision(setup)
    code = finish(setup)["code"][0]
    browser = setup.client.cookies.get(ms.COOKIE)
    def exchange():
        with Session(setup.engine) as db:
            try:
                ms.MicrosoftAuthService(db).exchange(code, browser)
                return True
            except ms.MicrosoftAuthError:
                return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: exchange(), range(2))) == [False, True]


def test_feature_flag_and_invalid_configuration(setup):
    setup.settings.microsoft_login_enabled = False
    assert setup.client.get("/api/auth/methods").json() == {"password": True, "microsoft": False}
    assert setup.client.get("/api/auth/microsoft/login").status_code == 503
    setup.settings.microsoft_login_enabled = True
    setup.settings.microsoft_client_secret = ""
    assert setup.client.get("/api/auth/methods").json()["microsoft"] is False
    assert setup.client.post("/api/auth/login", json={"username": "admin", "password": "local-password"}).status_code == 200


def test_query_logging_redacted():
    record = logging.LogRecord("uvicorn.access", 20, "", 1, '%s %s %s %s %s',
                               ("client", "GET", "/api/auth/microsoft/callback?code=secret&state=secret", "1.1", 302), None)
    AuthQueryFilter().filter(record)
    assert "secret" not in record.getMessage()


def test_loopback_login_uses_callback_host_before_setting_cookie(setup):
    setup.settings.microsoft_redirect_uri = "http://localhost:8002/api/auth/microsoft/callback"
    setup.settings.microsoft_frontend_callback_url = "http://localhost:5173/auth/microsoft/callback"
    response = setup.client.get("/api/auth/microsoft/login?return_url=https://untrusted.example", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "http://localhost:8002/api/auth/microsoft/login"
    assert "set-cookie" not in response.headers
    with Session(setup.engine) as db:
        assert db.scalar(select(Transaction)) is None
    response = setup.client.get(response.headers["location"], follow_redirects=False)
    assert response.status_code == 302
    assert "httponly" in response.headers["set-cookie"].lower()
    with Session(setup.engine) as db:
        state = db.scalar(select(Transaction.id))
    response = setup.client.get("http://localhost:8002/api/auth/microsoft/callback",
        params={"state": state, "code": "test-code"}, follow_redirects=False)
    # Identity is not provisioned, but browser-bound verification succeeded.
    assert "not_authorized" in response.headers["location"]
    assert "invalid_flow" not in response.headers["location"]


def test_migration_preserves_existing_users(tmp_path):
    path = Path(__file__).parents[1] / "alembic/versions/20260921_0002_microsoft_auth.py"
    spec = importlib.util.spec_from_file_location("migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(128), password_hash VARCHAR(255) NOT NULL, role VARCHAR(32))"))
        connection.execute(text("INSERT INTO users VALUES (7, 'ms_existing', 'existing-hash', 'admin')"))
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        assert connection.execute(text("SELECT id, username, password_hash, role, auth_source FROM users")).one() == (7, "ms_existing", "existing-hash", "admin", "local")
        migration.downgrade()
        assert connection.execute(text("SELECT id, password_hash FROM users")).one() == (7, "existing-hash")
    engine.dispose()


def test_real_msal_pkce_scopes_nonce_and_exchange(setup, monkeypatch):
    import base64
    import hashlib
    import json
    posted = {}
    wire = {}
    class Http:
        def get(self, url, **kwargs):
            assert url.startswith("https://login.microsoftonline.com/")
            metadata = {"authorization_endpoint": ms.AUTHORITY + "/oauth2/v2.0/authorize",
                        "token_endpoint": ms.AUTHORITY + "/oauth2/v2.0/token",
                        "issuer": "https://login.microsoftonline.com/{tenantid}/v2.0"}
            return SimpleNamespace(status_code=200, text=json.dumps(metadata), headers={})
        def post(self, url, data=None, **kwargs):
            posted.update(data)
            claims = setup.claims()
            claims["nonce"] = wire["nonce"][0]
            token = jwt.encode(claims, setup.private, algorithm="RS256")
            body = {"id_token": token, "access_token": "never-save-this-token", "token_type": "Bearer", "expires_in": 3600}
            return SimpleNamespace(status_code=200, text=json.dumps(body), headers={})
    real_client = msal.ConfidentialClientApplication(CLIENT, authority=ms.AUTHORITY, client_credential="secret",
        exclude_scopes=["offline_access"], instance_discovery=False, http_client=Http())
    monkeypatch.setattr(ms, "client", lambda: real_client)
    provision(setup)
    response = setup.client.get("/api/auth/microsoft/login", follow_redirects=False)
    wire.update(parse_qs(urlsplit(response.headers["location"]).query))
    assert set(wire["scope"][0].split()) == {"openid", "profile", "email"}
    assert wire["prompt"] == ["select_account"] and wire["code_challenge_method"] == ["S256"]
    result = callback(setup, wire["state"][0])
    assert "#code=" in result.headers["location"]
    expected = base64.urlsafe_b64encode(hashlib.sha256(posted["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert wire["code_challenge"] == [expected]
    with Session(setup.engine) as db:
        assert all(tx.flow is None for tx in db.scalars(select(Transaction)))


def test_jwks_refreshes_on_unknown_kid(setup, monkeypatch):
    import io
    import json
    import urllib.request
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    def jwk(key, kid):
        return {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "use": "sig"}
    responses = [{"keys": [jwk(setup.private, "old")]}, {"keys": [jwk(other, "new")]}]
    def fetch(*args, **kwargs):
        return io.BytesIO(json.dumps(responses.pop(0)).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    resolver = jwt.PyJWKClient("https://login.microsoftonline.com/common/discovery/v2.0/keys")
    monkeypatch.setattr(ms, "signing_keys", lambda: resolver)
    for key, kid in [(setup.private, "old"), (other, "new")]:
        token = jwt.encode(setup.claims(), key, algorithm="RS256", headers={"kid": kid})
        assert ms.validate_id_token(token, ms.digest("nonce"))["oid"] == OBJECT
    assert not responses


def test_migration_has_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["20261223_0001"]


def test_microsoft_admin_uses_local_role_and_rejects_id_token_as_session(setup):
    user = provision(setup, role="admin").json()
    code = finish(setup)["code"][0]
    token = setup.client.post("/api/auth/microsoft/exchange", json={"code": code}).json()["access_token"]
    headers = {"Authorization": "Bearer " + token}
    assert setup.client.get("/api/admin/users", headers=headers).status_code == 200
    setup.client.patch(f"/api/admin/users/{user['id']}", headers=admin_headers(), json={"role": "user"})
    assert setup.client.get("/api/admin/users", headers=headers).status_code == 403
    id_token = jwt.encode(setup.claims(), setup.private, algorithm="RS256")
    assert setup.client.get("/api/auth/me", headers={"Authorization": "Bearer " + id_token}).status_code == 401


def test_same_email_does_not_link_and_default_admin_does_not_overwrite(setup, monkeypatch):
    from app.services import auth_service
    def claims_with_same_email():
        return {**setup.claims(), "email": "admin", "preferred_username": "admin"}
    monkeypatch.setattr(ms, "validate_id_token", lambda *_: claims_with_same_email())
    assert finish(setup)["error"] == ["not_authorized"]
    user = provision(setup).json()
    settings = setup.settings
    settings.default_admin_username = user["username"]
    settings.default_admin_password = "should-not-be-assigned"
    monkeypatch.setattr(auth_service, "get_settings", lambda: settings)
    with Session(setup.engine) as db:
        auth_service.ensure_default_admin(db)
        record = db.get(User, user["id"])
        assert record.auth_source == "microsoft" and record.password_hash is None and record.role == "user"
