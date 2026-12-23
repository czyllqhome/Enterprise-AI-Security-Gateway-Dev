import json
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.provider_credential import ProviderCredential
from app.services import provider_connection
from app.services import console_service
from app.services.system_setting_service import INPUT_SCANNER_IDS
from app.services.llm.openai_client import LLMProviderError
from app.services.llm.provider_factory import clear_llm_client_cache, get_llm_client
from app.services.provider_credential_service import ProviderCredentialNotFoundError, ProviderCredentialService
from test_file_review_permissions import auth_headers, client, create_user, db_session


PATH = "/api/providers"
PROBE = PATH + "/test"
DRAFT = {
    "provider": "team-cloud", "display_name": "团队模型", "is_custom": True, "create_only": True,
    "base_url": "https://model.example/v1/", "api_key": "test-credential-one",
    "models": ["text-a", "text-b", "text-a"], "default_model": "text-b",
}
SAVED = {"provider": DRAFT["provider"]}


@pytest.fixture()
def admin(db_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "api_key_encryption_secret", "unit-test-only-deployment-secret")
    create_user(db_session, "owner", role="admin")
    yield auth_headers("owner")
    clear_llm_client_cache()


@pytest.fixture()
def transport(monkeypatch):
    # Intercept only outbound transport. The FastAPI TestClient uses its own transport.
    send = Mock(side_effect=lambda req: httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": "OK"}}],
    }))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: send(request))
    return send


def test_connection_draft_never_persists_then_saved_provider_routes_chat(client, db_session, admin, transport):
    trial = client.post(PROBE, json=DRAFT, headers=admin)
    assert trial.status_code == 200 and trial.json()["success"] and trial.json()["latency_ms"] >= 0
    assert DRAFT["api_key"] not in trial.text
    assert db_session.scalar(select(ProviderCredential)) is None
    request = transport.call_args.args[0]
    assert str(request.url) == "https://model.example/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {DRAFT['api_key']}"
    assert json.loads(request.content)["model"] == "text-b"

    created = client.post(PATH, json=DRAFT, headers=admin)
    assert created.status_code == 201 and created.json()["is_custom"] is True
    assert DRAFT["api_key"] not in created.text and created.json()["configured"]
    assert created.json()["models"] == ["text-a", "text-b"]
    assert created.json() in client.get(PATH, headers=admin).json()["providers"]
    assert client.post(PATH, json=DRAFT, headers=admin).status_code == 400
    record = db_session.scalar(select(ProviderCredential))
    assert record.api_key != DRAFT["api_key"] and record.api_key.startswith("gateway:v1:")
    encrypted = record.api_key

    create_user(db_session, "member")
    member = auth_headers("member")
    detail = client.get(PATH + "/team-cloud", headers=member).json()
    assert detail["masked_api_key"] is None and detail["models"] == ["text-a", "text-b"]
    bad_model = client.post("/api/sessions", json={**SAVED, "model": "unlisted"}, headers=member)
    assert bad_model.status_code == 400
    session = client.post("/api/sessions", json=SAVED, headers=member).json()
    assert session["provider"] == "team-cloud" and session["model"] == "text-b"
    llm = get_llm_client(session["provider"], db_session)
    assert llm.chat([{"role": "user", "content": "hello"}], session["model"]) == "OK"
    sent = transport.call_args.args[0]
    assert sent.headers["authorization"] == f"Bearer {DRAFT['api_key']}"
    assert str(sent.url) == "https://model.example/v1/chat/completions"
    assert json.loads(sent.content)["messages"][0]["content"] == "hello"
    assert client.post(PROBE, json=SAVED, headers=admin).json()["success"]
    assert transport.call_args.args[0].headers["authorization"] == sent.headers["authorization"]
    db_session.refresh(record)
    assert record.api_key == encrypted


def test_reasoning_model_reaching_the_small_probe_limit_is_reachable(client, admin, transport):
    transport.side_effect = lambda req: httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": None}, "finish_reason": "length"}],
    })
    assert client.post(PROBE, json=DRAFT, headers=admin).json()["success"]


def test_existing_key_cannot_be_redirected_and_is_only_cleared_explicitly(client, db_session, admin, transport):
    client.post(PATH, json=DRAFT, headers=admin)
    service = ProviderCredentialService(db_session)
    changed = {**SAVED, "base_url": "https://other.example/v1"}
    for route in (PROBE, PATH):
        response = client.post(route, json=changed, headers=admin)
        assert response.status_code == 400 and DRAFT["api_key"] not in response.text
    transport.assert_not_called()
    edit = client.post(PATH, json={**SAVED, "display_name": "团队平台", "api_key": ""}, headers=admin).json()
    assert edit["display_name"] == "团队平台" and edit["configured"] and edit["default_model"] == "text-b"
    assert service.require_credential("team-cloud").api_key == DRAFT["api_key"]
    assert client.post(PROBE, json={**changed, "api_key": "new-key"}, headers=admin).json()["success"]
    assert transport.call_args.args[0].headers["authorization"] == "Bearer new-key"
    assert service.require_credential("team-cloud").api_key == DRAFT["api_key"]
    cleared = client.post(PATH, json={**SAVED, "clear_api_key": True}, headers=admin)
    assert cleared.status_code == 201 and not cleared.json()["configured"]
    with pytest.raises(ProviderCredentialNotFoundError):
        get_llm_client("team-cloud", db_session)
    assert client.post(PROBE, json=SAVED, headers=admin).status_code == 400
    assert client.delete(PATH + "/team-cloud", headers=admin).status_code == 204
    assert "team-cloud" not in client.get(PATH, headers=admin).text
    assert client.post("/api/sessions", json=SAVED, headers=admin).status_code == 400


def test_key_storage_warning_is_only_exposed_to_admins(client, db_session, admin, monkeypatch):
    assert client.get(PATH, headers=admin).json()["key_encryption_enabled"] is True
    monkeypatch.setattr(get_settings(), "api_key_encryption_secret", "replace-me")
    assert client.get(PATH, headers=admin).json()["key_encryption_enabled"] is False
    create_user(db_session, "member")
    assert "key_encryption_enabled" not in client.get(PATH, headers=auth_headers("member")).json()


def test_dashboard_counts_input_rules_and_saved_platforms_with_usable_credentials(client, admin, monkeypatch):
    guard = Mock()
    guard.get_scanner_availability.return_value = dict.fromkeys((*INPUT_SCANNER_IDS, "deanonymize"), True)
    guard.get_scanner_runtime_details.return_value = dict.fromkeys(
        ("BanCode", "PromptInjection", "BanTopics", "Business Sensitive", "Custom Regex", "Deanonymize"), "",
    )
    guard.pii_metadata.side_effect = lambda config: config.model_dump()
    monkeypatch.setattr(console_service, "get_guardrail_service", lambda: guard)

    def snapshot():
        return client.get("/api/console/dashboard", headers=admin).json()["governance"]

    assert snapshot()["total_scanners"] == len(INPUT_SCANNER_IDS)
    assert snapshot()["configured_providers"] == 0
    assert client.post(PATH, json=DRAFT, headers=admin).status_code == 201
    assert snapshot()["configured_providers"] == 1
    assert client.post(PATH, json={**SAVED, "clear_api_key": True}, headers=admin).status_code == 201
    assert snapshot()["configured_providers"] == 0


def test_custom_permissions_and_demo_model_visibility(client, db_session, admin, transport):
    create_user(db_session, "demo", role="admin_demo")
    create_user(db_session, "member")
    member, demo = auth_headers("member"), auth_headers("demo")
    for route in (PATH, PROBE):
        assert client.post(route, json=DRAFT).status_code == 401
        assert client.post(route, json=DRAFT, headers=member).status_code == 403
    transport.assert_not_called()
    assert client.post(PROBE, json=DRAFT, headers=demo).json()["success"]
    assert client.post(PATH, json=DRAFT, headers=demo).status_code == 201
    assert client.get(PATH + "?manage=true", headers=member).status_code == 403
    assert client.get(PATH + "?manage=true", headers=admin).json() == client.get(PATH + "?manage=true", headers=demo).json()
    for route in (PATH, PROBE):
        assert client.post(route, json={**SAVED, "default_model": "other"}, headers=demo).status_code == 400
    demo_detail = client.get(PATH + "/team-cloud", headers=demo)
    assert "text-b" not in demo_detail.text and demo_detail.json()["models"] == []
    result = client.post(PROBE, json=SAVED, headers=demo)
    assert result.json()["success"] and "text-b" not in result.text
    assert json.loads(transport.call_args.args[0].content)["model"] == "text-b"
    assert client.delete(PATH + "/team-cloud", headers=demo).status_code == 204


LOCAL = {**DRAFT, "provider": "local-team", "is_enterprise_local": True,
         "api_key": "", "base_url": "http://10.20.1.30:8080/v1"}


def test_enterprise_keyless_connection_and_chat_never_inherit_a_key(client, admin, db_session, transport, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-this-key")
    monkeypatch.setenv("OPENAI_ORG_ID", "not-this-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "not-this-project")
    assert client.post(PROBE, json=LOCAL, headers=admin).json()["success"]
    assert "authorization" not in transport.call_args.args[0].headers
    assert client.get(PATH + "/local-team", headers=admin).status_code == 400
    saved = client.post(PATH, json=LOCAL, headers=admin).json()
    assert saved["configured"] and saved["is_enterprise_local"] and not saved["requires_api_key"]
    assert saved["masked_api_key"] is None and saved["base_url"] == LOCAL["base_url"]
    create_user(db_session, "member")
    assert client.get(PATH + "/local-team", headers=auth_headers("member")).json()["base_url"] == ""
    assert client.post(PROBE, json={"provider": "local-team"}, headers=admin).json()["success"]
    model = get_llm_client("local-team", db_session)
    assert model.chat([{"role": "user", "content": "ok"}], "text-a") == "OK"
    assert "authorization" not in transport.call_args.args[0].headers
    assert "openai-organization" not in transport.call_args.args[0].headers
    assert "openai-project" not in transport.call_args.args[0].headers
    assert str(transport.call_args.args[0].url) == LOCAL["base_url"] + "/chat/completions"
    assert client.delete(PATH + "/local-team", headers=admin).status_code == 204
    again = {**DRAFT, "provider": "local-team"}
    assert client.post(PATH, json=again, headers=admin).json()["requires_api_key"]


def test_enterprise_encrypted_keys_are_bound_to_their_address(client, admin, db_session, transport):
    local = {**LOCAL, "base_url": "https://models.internal.example/v1", "api_key": "local-credential"}
    assert client.post(PATH, json=local, headers=admin).status_code == 201
    assert db_session.scalar(select(ProviderCredential)).api_key.startswith("gateway:v1:")
    assert client.post(PROBE, json={"provider": "local-team"}, headers=admin).json()["success"]
    assert transport.call_args.args[0].headers["authorization"] == "Bearer local-credential"
    transport.reset_mock()
    for route in (PROBE, PATH):
        for update in ({"is_enterprise_local": False}, {"base_url": "https://other.example/v1"}):
            assert client.post(route, json={"provider": "local-team", **update}, headers=admin).status_code == 400
    transport.assert_not_called()


def test_local_platform_rejects_metadata_invalid_targets_and_builtin_replacement(client, admin, transport):
    for updates in (
        {"base_url": "https://169.254.169.254/v1"}, {"base_url": "http://[fd00:ec2::254]/v1"},
        {"base_url": "https://metadata.google.internal/v1"}, {"base_url": "http://remote.example/v1"},
        {"base_url": "https://0xa9fea9fe/v1"}, {"base_url": "http://1.1.1.1/v1"},
        {"base_url": "http://[::1]example.com/v1"}, {"base_url": "http://10.0.0.1./v1"},
        {"api_key": "do-not-send-over-network"}, {"base_url": "http://127.0.0.1:8080/v1/chat/completions"},
        {"provider": "ollama", "create_only": False}, {"provider": "openai", "is_custom": False, "create_only": False},
    ):
        for route in (PROBE, PATH):
            assert client.post(route, json={**LOCAL, **updates}, headers=admin).status_code == 400
    transport.assert_not_called()


def test_model_and_platform_removal_respects_session_dependencies(client, admin, db_session):
    assert client.post(PATH, json=DRAFT, headers=admin).status_code == 201
    assert client.post(PATH, json={**SAVED, "models": []}, headers=admin).status_code == 400
    create_user(db_session, "member")
    member = auth_headers("member")
    session = client.post("/api/sessions", json=SAVED, headers=member).json()
    catalog = client.get(PATH + "?manage=true", headers=admin).json()["providers"]
    entry = next(p for p in catalog if p["provider"] == SAVED["provider"])
    assert entry["deletion_blocked_reason"] and list(entry["locked_models"]) == ["text-b"]
    assert "locked_models" not in client.get(PATH + "/team-cloud", headers=member).json()
    edit = {**SAVED, "models": ["text-a", "new-model"]}
    assert client.post(PATH, json=edit, headers=admin).status_code == 409
    assert client.delete(PATH + "/team-cloud", headers=admin).status_code == 409
    assert client.delete(f"/api/sessions/{session['id']}", headers=member).status_code == 204
    updated = client.post(PATH, json=edit, headers=admin).json()
    assert updated["models"] == edit["models"] and updated["default_model"] == "text-a"
    assert client.delete(PATH + "/team-cloud", headers=admin).status_code == 204


def test_bound_scan_platform_cannot_be_reset_or_lose_models(client, admin, db_session):
    from app.schemas.image_recognition import ImageRecognitionConfig
    from app.services.system_setting_service import SystemSettingService

    settings = SystemSettingService(db_session)
    settings.set_business_sensitive_config("openrouter", "custom-business")
    settings.set_image_recognition_config(ImageRecognitionConfig(provider="openrouter", model="custom-vision"))
    provider = {"provider": "openrouter", "models": ["custom-business", "custom-vision"]}
    assert client.post(PATH, json=provider, headers=admin).status_code == 201
    for model in provider["models"]:
        assert client.post(PATH, json={**provider, "models": [model]}, headers=admin).status_code == 409
    assert client.delete(PATH + "/openrouter", headers=admin).status_code == 409


def test_reject_invalid_drafts_before_network_or_write(client, db_session, admin, transport):
    for invalid in (
        {"provider": "openai"}, {"provider": "a/b"}, {"models": []}, {"display_name": " "},
        {"default_model": "missing"}, {"api_key": ""}, {"api_key": "line\nbreak"},
        {"base_url": "http://external.example"}, {"base_url": "https://user:secret@other.example"},
        {"base_url": "https://example.org/?key=secret"}, {"base_url": "https://169.254.169.254"},
        {"base_url": "file:///local/path"}, {"base_url": "https://bad.example:99999"},
    ):
        for route in (PROBE, PATH):
            response = client.post(route, json={**DRAFT, **invalid}, headers=admin)
            assert response.status_code == 400 and DRAFT["api_key"] not in response.text
    transport.assert_not_called()
    assert db_session.scalar(select(ProviderCredential)) is None


def test_failures_do_not_echo_upstream_data_or_follow_redirects(client, db_session, admin, transport):
    for status in (200, 307, 401, 429, 500):
        transport.side_effect = lambda req: httpx.Response(
            status, text=DRAFT["api_key"], headers={"Location": "https://other.example/v1"},
        )
        response = client.post(PROBE, json=DRAFT, headers=admin)
        assert not response.json()["success"] and DRAFT["api_key"] not in response.text
    assert transport.call_count == 5
    transport.side_effect = httpx.ReadTimeout(DRAFT["api_key"])
    response = client.post(PROBE, json=DRAFT, headers=admin)
    assert not response.json()["success"] and DRAFT["api_key"] not in response.text
    client.post(PATH, json=DRAFT, headers=admin)
    transport.side_effect = lambda req: httpx.Response(
        307, text=DRAFT["api_key"], headers={"Location": "https://other.example/v1"},
    )
    with pytest.raises(LLMProviderError) as exc:
        get_llm_client("team-cloud", db_session).chat([{"role": "user", "content": "hi"}], "text-a")
    assert DRAFT["api_key"] not in str(exc.value) and transport.call_count == 7


def test_legacy_key_compatibility_and_recovery_after_secret_change(client, db_session, admin, monkeypatch):
    record = ProviderCredential(
        provider="openai", display_name="OpenAI", api_key="legacy-plaintext", base_url="https://example.org/v1",
        default_model="a", models_json=["a"],
    )
    db_session.add(record)
    db_session.commit()
    assert ProviderCredentialService(db_session).require_credential("openai").api_key == "legacy-plaintext"
    assert client.post(PATH, json={"provider": "openai"}, headers=admin).status_code == 201
    assert record.api_key != "legacy-plaintext"
    monkeypatch.setattr(get_settings(), "api_key_encryption_secret", "new-deployment-secret")
    assert not client.get(PATH + "/openai", headers=admin).json()["configured"]
    assert client.post(PROBE, json={"provider": "openai"}, headers=admin).status_code == 400
    update = client.post(PATH, json={"provider": "openai", "api_key": "replacement"}, headers=admin)
    assert update.status_code == 201 and update.json()["configured"]


def test_native_connection_checks_use_their_own_protocol(client, admin, monkeypatch, transport):
    transport.side_effect = lambda req: httpx.Response(200, json={"message": {"content": "OK"}})
    ollama = {"provider": "ollama", "base_url": "http://127.0.0.1:11434"}
    assert client.post(PROBE, headers=admin, json=ollama).json()["success"]
    sent = transport.call_args.args[0]
    assert str(sent.url) == "http://127.0.0.1:11434/api/chat" and "authorization" not in sent.headers
    bedrock = Mock()
    bedrock.return_value.client.converse.return_value = {"output": {"message": {"content": [{"text": "OK"}]}}}
    monkeypatch.setattr(provider_connection, "BedrockClient", bedrock)
    assert client.post(PROBE, headers=admin, json={"provider": "bedrock"}).json()["success"]
    bedrock.return_value.client.close.assert_called_once()
