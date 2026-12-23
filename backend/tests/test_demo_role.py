from types import SimpleNamespace
from uuid import uuid4

from app.services import auth_service
from test_file_review_permissions import auth_headers, client, create_user, db_session


USERS = "/api/admin/users"
PROVIDERS = "/api/providers"


def test_demo_accounts_can_manage_users_like_other_admins(client, db_session):
    admin = create_user(db_session, "owner", role="admin")
    owner = auth_headers(admin.username)
    account = {"username": "presenter", "password": "test-password"}
    created = client.post(USERS, headers=owner, json={**account, "role": "admin_demo"})
    assert created.status_code == 201 and created.json()["role"] == "admin_demo"
    identity = {"tenant_id": str(uuid4()), "object_id": str(uuid4()), "display_name": "MS Demo", "role": "admin_demo"}
    microsoft = client.post(USERS + "/microsoft", headers=owner, json=identity)
    assert microsoft.status_code == 201 and microsoft.json()["role"] == "admin_demo"
    assert identity["tenant_id"] in client.get(USERS, headers=owner).text

    login = client.post("/api/auth/login", json=account)
    demo = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert client.get("/api/auth/me", headers=demo).json()["role"] == "admin_demo"
    listing = client.get(USERS, headers=demo)
    assert listing.status_code == 200 and len(listing.json()) == 3
    assert identity["tenant_id"] in listing.text and identity["object_id"] in listing.text
    own_path = f"{USERS}/{created.json()['id']}"
    assert client.delete(own_path, headers=demo).status_code == 400
    local = client.post(USERS, headers=demo, json={"username": "member", "password": "initial"})
    assert local.status_code == 201
    member = f"{USERS}/{local.json()['id']}"
    assert client.patch(member, headers=demo, json={"role": "admin_demo"}).json()["role"] == "admin_demo"
    assert client.post(member + "/reset-password", headers=demo, json={"new_password": "changed"}).status_code == 200
    assert client.delete(member, headers=demo).status_code == 204
    second = {**identity, "object_id": str(uuid4())}
    assert client.post(USERS + "/microsoft", headers=demo, json=second).status_code == 201


def test_provider_visibility_follows_current_role_even_with_existing_admin_token(client, db_session):
    create_user(db_session, "owner", role="admin")
    other = create_user(db_session, "second", role="admin")
    owner = auth_headers("owner")
    login = client.post("/api/auth/login", json={"username": "second", "password": "password"})
    original_token = {"Authorization": "Bearer " + login.json()["access_token"]}
    config = {
        "provider": "openai", "default_model": "private-default", "models": ["private-default", "private-extra"],
        "api_key": "test-key-123456", "base_url": "https://example.org/deployments/private-default",
    }
    full = client.post(PROVIDERS, headers=original_token, json=config)
    assert full.status_code == 201 and full.json()["default_model"] == "private-default"
    change = client.patch(f"{USERS}/{other.id}", headers=owner, json={"role": "admin_demo"})
    assert change.status_code == 200 and change.json()["role"] == "admin_demo"

    listing = client.get(PROVIDERS, headers=original_token)
    detail = client.get(PROVIDERS + "/openai", headers=original_token)
    for response in (listing, detail):
        assert response.status_code == 200 and "private-" not in response.text
        assert full.json()["masked_api_key"] in response.text
    provider = detail.json()
    assert provider["display_name"] == "OpenAI" and provider["configured"]
    assert provider in listing.json()["providers"]
    assert all(not item["models"] and not item["default_model"] for item in listing.json()["providers"])
    assert provider["base_url"] == ""
    assert client.post(PROVIDERS, headers=original_token, json=config).status_code == 201
    assert "private-default" in client.get(PROVIDERS + "?manage=true", headers=original_token).text
    saved = client.post(PROVIDERS, headers=original_token, json={"provider": "openai", "api_key": "changed-key"})
    assert saved.status_code == 201 and saved.json()["models"] == config["models"]
    stored = client.get(PROVIDERS + "/openai", headers=owner).json()
    assert stored["base_url"] == config["base_url"] and stored["models"] == config["models"]
    assert stored["masked_api_key"] != full.json()["masked_api_key"]
    assert client.patch(f"{USERS}/{other.id}", headers=owner, json={"role": "user"}).status_code == 200
    assert client.get(USERS, headers=original_token).status_code == 403
    assert client.get(PROVIDERS + "?manage=true", headers=original_token).status_code == 403
    assert client.get(PROVIDERS + "/openai", headers=original_token).json()["models"] == config["models"]
    assert client.delete(PROVIDERS + "/openai", headers=original_token).status_code == 403


def test_demo_key_only_edits_preserve_saved_model_choices(client, db_session, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "business_sensitive_provider", "ollama")
    create_user(db_session, "admin", role="admin")
    create_user(db_session, "demo", role="admin_demo")
    owner, demo = auth_headers("admin"), auth_headers("demo")
    for provider, model in (("openrouter", "qwen/qwen3.8-flash"), ("qwen", "qwen3.8-flash")):
        custom = {"provider": provider, "models": ["custom", model], "default_model": "custom"}
        assert client.post(PROVIDERS, headers=owner, json=custom).status_code == 201
        url = f"https://example.org/{provider}"
        response = client.post(PROVIDERS, headers=demo, json={
            "provider": provider, "api_key": "example-credential", "base_url": url,
        })
        assert response.status_code == 201 and response.json()["default_model"] == "custom"
        assert response.json()["base_url"] == url and response.json()["configured"]
        stored = client.get(f"{PROVIDERS}/{provider}", headers=owner).json()
        assert stored["default_model"] == "custom" and stored["models"] == ["custom", model]
        assert client.delete(f"{PROVIDERS}/{provider}", headers=demo).status_code == 204


def test_restart_keeps_the_assigned_demo_role(db_session, monkeypatch):
    user = create_user(db_session, "presenter", role="admin_demo")
    original_password = user.password_hash
    monkeypatch.setattr(auth_service, "get_settings", lambda: SimpleNamespace(
        default_admin_username=user.username, default_admin_password="replacement", default_admin_display_name="Admin",
    ))
    auth_service.ensure_default_admin(db_session)
    db_session.refresh(user)
    assert user.role == "admin_demo" and user.password_hash == original_password
