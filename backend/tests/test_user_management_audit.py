import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from test_microsoft_auth import setup, admin_headers, provision, finish, callback
from app.api import routes_logs
from app.models.user import User
from app.models.user_management_log import UserManagementLog
from app.models.uploaded_file import UploadedFile
from app.models.attachment import AttachmentIdentity
from app.models.chat_log import ChatLog
from app.models.microsoft_auth import MicrosoftIdentity, MicrosoftAuthTransaction
from app.core.security import create_access_token
from app.schemas.users import UserCreateRequest
from app.services import user_service, auth_service, microsoft_auth_service as ms


def create(s, name="alice", role="user"):
    response = s.client.post("/api/admin/users", headers=admin_headers(), json={
        "username": name, "password": "secret-password", "role": role})
    assert response.status_code == 201
    return response.json()


def logs(s, **params):
    if not getattr(s, "logs_registered", False):
        s.client.app.include_router(routes_logs.router)
        s.logs_registered = True
    response = s.client.get("/api/logs/user-management", headers=admin_headers(), params=params)
    assert response.status_code == 200
    return response.json()


def test_delete_preserves_history_and_rejects_access(setup):
    user = create(setup)
    token = create_access_token("alice")
    with Session(setup.engine) as db:
        f = UploadedFile(original_filename="history.pdf", stored_filename="history.pdf", file_type="pdf",
                         storage_path="history.pdf", uploaded_by="alice")
        db.add(f)
        db.flush()
        file_id = f.id
        db.add(AttachmentIdentity(file_id=f.id, owner_user_id=user["id"], sha256="a" * 64, verified_mime="application/pdf"))
        db.add(ChatLog(username="alice", decision="allowed", original_sensitive_content="safe", detected_entity_types=[]))
        db.commit()
    url = f"/api/admin/users/{user['id']}"
    assert setup.client.delete(url, headers=admin_headers()).status_code == 204
    assert setup.client.delete(url, headers=admin_headers()).status_code == 404
    assert setup.client.patch(url, headers=admin_headers(), json={"is_active": True}).status_code == 404
    assert setup.client.post(url + "/reset-password", headers=admin_headers(), json={"new_password": "new"}).status_code == 404
    assert setup.client.get("/api/auth/me", headers={"Authorization": "Bearer " + token}).status_code == 401
    assert setup.client.post("/api/auth/login", json={"username": "alice", "password": "secret-password"}).status_code == 401
    assert all(u["id"] != user["id"] for u in setup.client.get("/api/admin/users", headers=admin_headers()).json())
    assert setup.client.post("/api/admin/users", headers=admin_headers(), json={"username": "alice", "password": "new"}).status_code == 409
    with Session(setup.engine) as db:
        deleted = db.get(User, user["id"])
        assert deleted.deleted_at and not deleted.is_active and deleted.password_hash is None
        assert db.get(UploadedFile, file_id) and db.get(AttachmentIdentity, file_id)
        assert db.scalar(select(ChatLog).where(ChatLog.username == "alice"))
    assert logs(setup, action="user_deleted")["total"] == 1


def test_permissions(setup):
    create(setup)
    headers = {"Authorization": "Bearer " + create_access_token("alice")}
    assert setup.client.delete("/api/admin/users/1", headers=admin_headers()).status_code == 400
    assert setup.client.delete("/api/admin/users/1", headers=headers).status_code == 403
    logs(setup)
    assert setup.client.get("/api/logs/user-management", headers=headers).status_code == 403
    assert setup.client.get("/api/logs/user-management").status_code == 401


def test_password_login_events_filters_and_no_secrets(setup):
    user = create(setup)
    for name, password in [("missing", "secret"), ("alice", "wrong")]:
        assert setup.client.post("/api/auth/login", json={"username": name, "password": password}).status_code == 401
    response = setup.client.post("/api/auth/login", json={"username": "alice", "password": "secret-password"})
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    assert setup.client.post("/api/auth/change-password", headers=headers,
        json={"current_password": "secret-password", "new_password": "self-new"}).status_code == 204
    assert setup.client.post(f"/api/admin/users/{user['id']}/reset-password", headers=admin_headers(),
        json={"new_password": "admin-new"}).status_code == 200
    setup.client.patch(f"/api/admin/users/{user['id']}", headers=admin_headers(), json={"is_active": False})
    assert setup.client.post("/api/auth/login", json={"username": "alice", "password": "admin-new"}).status_code == 401
    failures = logs(setup, action="login", result="failure")
    assert failures["total"] == 3
    known_failure = next(item for item in failures["items"] if item["target_username"] == "alice")
    assert known_failure["target_id"] == user["id"] and known_failure["actor_id"] == user["id"]
    assert logs(setup, action="login", result="success")["total"] == 1
    assert logs(setup, action="password_changed")["total"] == 1
    assert logs(setup, action="password_reset")["total"] == 1
    assert logs(setup, keyword="missing")["items"][0]["target_username"] == "missing"
    p1, p2 = logs(setup, limit=1), logs(setup, limit=1, offset=1)
    assert p1["total"] == p2["total"] == 7
    assert p1["items"][0]["id"] > p2["items"][0]["id"]
    assert logs(setup, keyword="%_")["total"] == 0
    for secret in ("secret-password", "self-new", "admin-new", "access_token", "password_hash"):
        assert secret not in str(logs(setup))


def test_deleted_admin_not_restored_and_actor_snapshot_retained(setup, monkeypatch):
    second = create(setup, "second", "admin")
    headers = {"Authorization": "Bearer " + create_access_token("second")}
    assert setup.client.delete("/api/admin/users/1", headers=headers).status_code == 204
    monkeypatch.setattr(auth_service, "get_settings", lambda: SimpleNamespace(
        default_admin_password="replacement", default_admin_username="admin", default_admin_display_name="Admin"))
    with Session(setup.engine) as db:
        auth_service.ensure_default_admin(db)
        admin = db.get(User, 1)
        assert admin.deleted_at and not admin.is_active and admin.password_hash is None
        created = db.scalar(select(UserManagementLog).where(UserManagementLog.target_id == second["id"]))
        assert created.actor_username == "admin" and created.actor_id == 1


def test_microsoft_delete_reprovision_and_pending_code(setup):
    user = provision(setup).json()
    code = finish(setup)["code"][0]
    assert setup.client.delete(f"/api/admin/users/{user['id']}", headers=admin_headers()).status_code == 204
    with Session(setup.engine) as db:
        assert db.get(MicrosoftIdentity, user["id"]) is None
        assert db.scalar(select(MicrosoftAuthTransaction).where(MicrosoftAuthTransaction.user_id == user["id"])) is None
    assert setup.client.post("/api/auth/microsoft/exchange", json={"code": code}).status_code == 400
    replacement = provision(setup).json()
    assert replacement["id"] != user["id"] and replacement["username"] != user["username"]


def test_microsoft_login_success_failure_once(setup):
    provision(setup)
    code = finish(setup)["code"][0]
    assert logs(setup, action="login")["total"] == 0
    assert setup.client.post("/api/auth/microsoft/exchange", json={"code": code}).status_code == 200
    assert logs(setup, action="login", result="success")["total"] == 1
    callback(setup, "invalid-state")
    failures = logs(setup, action="login", result="failure")
    assert failures["total"] == 1
    assert failures["items"][0]["target_username"] == "未知用户"
    assert "microsoft-secret-code" not in str(failures)


@pytest.mark.parametrize("stage", ["start", "callback", "exchange"])
def test_microsoft_failure_logged_once(setup, monkeypatch, stage):
    def fail(*args, **kwargs):
        raise RuntimeError("do-not-log-this-secret")
    monkeypatch.setattr(ms.MicrosoftAuthService, stage, fail)
    if stage == "start":
        setup.client.get("/api/auth/microsoft/login", follow_redirects=False)
    elif stage == "callback":
        callback(setup, "unknown")
    else:
        setup.client.post("/api/auth/microsoft/exchange", json={"code": "x" * 32})
    events = logs(setup, action="login", result="failure")
    assert events["total"] == 1
    assert "do-not-log-this-secret" not in str(events)


def test_audit_failure_rolls_back_creation(setup, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")
    monkeypatch.setattr(user_service, "record_user_event", fail)
    with Session(setup.engine) as db:
        with pytest.raises(RuntimeError):
            user_service.UserService(db).create_user(UserCreateRequest(username="rollback", password="secret"))
        db.rollback()
    with Session(setup.engine) as db:
        assert db.scalar(select(User).where(User.username == "rollback")) is None


def test_migration_preserves_user(tmp_path):
    path = Path(__file__).parents[1] / "alembic/versions/20260921_0003_user_management_audit.py"
    spec = importlib.util.spec_from_file_location("audit_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, auth_source VARCHAR(16) NOT NULL, password_hash VARCHAR(255), CONSTRAINT ck_users_auth_source CHECK ((auth_source = 'local' AND password_hash IS NOT NULL) OR (auth_source = 'microsoft' AND password_hash IS NULL)))"))
        conn.execute(text("INSERT INTO users VALUES (1, 'local', 'existing-hash')"))
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        assert conn.execute(text("SELECT password_hash, deleted_at FROM users")).one() == ("existing-hash", None)
        conn.execute(text("UPDATE users SET password_hash = NULL, deleted_at = CURRENT_TIMESTAMP WHERE id = 1"))
        with pytest.raises(RuntimeError):
            module.downgrade()
        conn.execute(text("UPDATE users SET password_hash = 'existing-hash', deleted_at = NULL WHERE id = 1"))
        module.downgrade()
    engine.dispose()


@pytest.mark.parametrize("operation", ["delete", "reset"])
def test_audit_failure_rolls_back_existing_user_change(setup, monkeypatch, operation):
    user = create(setup)
    with Session(setup.engine) as db:
        original_hash = db.get(User, user["id"]).password_hash
    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")
    monkeypatch.setattr(user_service, "record_user_event", fail)
    with Session(setup.engine) as db:
        service = user_service.UserService(db)
        with pytest.raises(RuntimeError):
            if operation == "delete":
                service.delete_user(user["id"])
            else:
                service.reset_password(user["id"], "replacement")
        db.rollback()
    with Session(setup.engine) as db:
        retained = db.get(User, user["id"])
        assert retained.deleted_at is None and retained.is_active and retained.password_hash == original_hash
        assert len(db.scalars(select(UserManagementLog)).all()) == 1


def test_microsoft_disabled_identity_failure_snapshot(setup):
    user = provision(setup).json()
    setup.client.patch(f"/api/admin/users/{user['id']}", headers=admin_headers(), json={"is_active": False})
    assert "error" in finish(setup)
    failure = logs(setup, action="login", result="failure")["items"][0]
    assert failure["target_id"] == user["id"]
    assert failure["target_display_name"] == "Microsoft User"
    assert failure["reason"] == "not_authorized"
