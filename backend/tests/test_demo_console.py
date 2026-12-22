from unittest.mock import Mock

import pytest

from app.core.config import get_settings
from app.models import ChatLog, ScanEvent, UploadedFile, User
from app.schemas.image_recognition import IMAGE_PROVIDERS, ImageRecognitionConfig
from app.schemas.providers import ProviderCredentialUpsertRequest
from app.services import console_service
from app.services.guardrails.business_sensitive_scanner import BusinessSensitiveScanner
from app.services.provider_credential_service import ProviderCredentialService
from app.services.system_setting_service import INPUT_SCANNER_IDS, SystemSettingService
from app.services.user_audit_service import record_user_event
from test_file_review_permissions import auth_headers, client, db_session


MODEL = "private-model-123"
SCANNERS = "/api/console/scanners"
IMAGE = SCANNERS + "/image-recognition"


@pytest.fixture(autouse=True)
def accounts(db_session, monkeypatch):
    db_session.add_all([
        User(username=role, role=role, password_hash="unused", display_name=role)
        for role in ("admin", "admin_demo", "user")
    ])
    db_session.commit()
    # Use the real controller and queries without loading local models or fetching tokenizers.
    guard = Mock()
    guard.get_scanner_availability.return_value = dict.fromkeys((*INPUT_SCANNER_IDS, "deanonymize"), True)
    guard.get_scanner_runtime_details.return_value = dict.fromkeys(
        ("BanCode", "PromptInjection", "BanTopics", "Business Sensitive", "Custom Regex", "Deanonymize"),
        f"Loaded /models/{MODEL}",
    )
    guard.pii_metadata.side_effect = lambda config: {**config.model_dump(), "models": {"en": MODEL}}
    monkeypatch.setattr(console_service, "get_guardrail_service", lambda: guard)
    monkeypatch.setattr(console_service, "tiktoken", None)
    monkeypatch.setattr(get_settings(), "default_model", MODEL)


def demo_get(client, path):
    response = client.get(path, headers=auth_headers("admin_demo"))
    assert response.status_code == 200
    assert MODEL not in response.text
    assert client.get(path, headers=auth_headers("user")).status_code == 403
    return response.json()


def test_demo_sees_platforms_without_model_choices_or_diagnostics(client, db_session):
    service = SystemSettingService(db_session)
    service.set_business_sensitive_config("openrouter", MODEL)
    service.set_image_recognition_config(ImageRecognitionConfig(provider="openai", model=MODEL, mode="both"))

    rules = demo_get(client, SCANNERS)
    assert all(not rule["detail"] for rule in rules["scanners"])
    assert rules["pii_config"] == {"engine": "presidio", "available": True, "threshold": 0.5, "models": {}}
    business = rules["business_sensitive_config"]
    assert business["provider"] == "openrouter" and business["configured"]
    assert not business["model"] and not business["detail"]
    assert {option["provider"]: option["label"] for option in business["options"]} == {
        "openrouter": "OpenRouter", "qwen": "阿里云百炼", "bedrock": "AWS Bedrock", "ollama": "Ollama",
    }
    assert all(not opt["model"] and not opt["description"] for opt in business["options"])
    image = demo_get(client, IMAGE)
    assert image["configured"] and image["providers"] == [{"provider": p, "models": []} for p in IMAGE_PROVIDERS]
    assert image["config"]["provider"] == "openai" and image["config"]["model"] == ""
    assert image["config"]["mode"] == "both" and image["config"]["thresholds"]
    summary = demo_get(client, "/api/console/summary")
    assert summary["provider"] == get_settings().default_provider and summary["model"] == ""

    admin = auth_headers("admin")
    full = client.get(SCANNERS, headers=admin).json()
    assert full["business_sensitive_config"]["model"] == MODEL
    assert full["business_sensitive_config"]["options"] and full["pii_config"]["models"]["en"] == MODEL
    assert client.get(IMAGE, headers=admin).json()["config"]["model"] == MODEL


def test_demo_keeps_usage_and_audit_contents_without_model_diagnostics(client, db_session):
    event = ScanEvent(
        username="user", status="blocked", provider="bedrock", model=MODEL,
        original_input="private prompt", sanitized_input="redacted prompt", blocked_reason=f"{MODEL} failed",
        pii_metadata_json={"actual_engine": "presidio", "models": {"en": MODEL}},
        scanner_timings_json={"qwen3guard": {"total_ms": 123.0, "status": "ok"}},
    )
    db_session.add(event)
    db_session.flush()
    db_session.add_all([
        ChatLog(username="user", decision="review", original_sensitive_content="reviewed content",
                scan_event_id=event.id, message_id=1, detected_entity_types=["EMAIL"]),
        UploadedFile(original_filename="a.pdf", stored_filename="a.pdf", file_type="pdf",
                     storage_path="a.pdf", status="failed", error_message=MODEL),
    ])
    record_user_event(db_session, action="login", username="user")
    db_session.commit()

    report = demo_get(client, "/api/console/token-usage")
    usage = report["users"][0]
    assert usage["primary_provider"] == "bedrock" and usage["primary_model"] == ""
    assert usage["total_tokens"] > 0
    dashboard = demo_get(client, "/api/console/dashboard")
    incidents = {item["channel"]: item for item in dashboard["incidents"]}
    assert incidents["audit"]["summary"] == "reviewed content"
    assert "failed" in incidents["chat"]["summary"] and "a.pdf" in incidents["file"]["title"]
    entry = demo_get(client, "/api/logs?decision=review")[0]
    assert entry["username"] == "user" and entry["detected_entity_types"] == ["EMAIL"]
    assert entry["pii_engine"] == "presidio" and entry["sanitized_content"] == "reviewed content"
    assert demo_get(client, "/api/logs/user-management")["total"] == 1
    scan = demo_get(client, "/api/console/last-scan")
    assert scan["provider"] == "bedrock" and not scan["model"]
    assert scan["sanitized_input"] == "redacted prompt"
    assert scan["pii_metadata"] == {"actual_engine": "presidio"}
    metric = demo_get(client, "/api/console/performance")["scanners"][0]
    assert metric["scanner"] != "qwen3guard" and metric["max_ms"] == 123

    admin = auth_headers("admin")
    assert client.get("/api/logs", headers=admin).json()[0] == entry
    assert client.get("/api/console/token-usage", headers=admin).json()["users"][0]["primary_model"] == MODEL
    assert MODEL in client.get("/api/console/dashboard", headers=admin).text


def test_demo_can_edit_rules_without_exposing_models_in_write_responses(client, db_session):
    demo = auth_headers("admin_demo")
    settings = SystemSettingService(db_session)
    settings.set_business_sensitive_config("openrouter", MODEL)
    rules = client.put(SCANNERS, headers=demo, json={"enabled_scanners": ["pii"], "strict_mode": False})
    assert rules.status_code == 200 and MODEL not in rules.text
    assert settings.get_enabled_scanners() == ["pii"] and not settings.get_scanner_strict_mode()
    pii = client.put(SCANNERS + "/pii", headers=demo, json={"engine": "privacy_filter", "threshold": 0.6})
    assert pii.status_code == 200 and MODEL not in pii.text
    assert pii.json()["pii_config"] == {
        "engine": "privacy_filter", "threshold": 0.6, "models": {}, "available": True,
    }
    assert settings.get_pii_config().engine == "privacy_filter"


@pytest.mark.parametrize(("provider", "expected"), [
    ("openrouter", "qwen/qwen3.8-flash"), ("qwen", "qwen3.8-flash"),
])
def test_demo_platform_only_writes_apply_runtime_default_and_reject_specific_models(
    client, db_session, provider, expected,
):
    admin = auth_headers("admin")
    demo = auth_headers("admin_demo")
    ProviderCredentialService(db_session).upsert_provider(ProviderCredentialUpsertRequest(
        provider=provider, api_key="unused", default_model=MODEL, models=[MODEL, expected],
    ))
    image_payload = ImageRecognitionConfig(provider=provider, mode="both").model_dump(exclude={"model"})
    assert client.put(IMAGE, json=image_payload, headers=admin).status_code == 422
    for path, payload in ((SCANNERS + "/business-sensitive", {"provider": provider}), (IMAGE, image_payload)):
        admin_response = client.put(path, json={**payload, "model": MODEL}, headers=admin)
        assert admin_response.status_code == 200 and MODEL in admin_response.text
        saved = client.put(path, json=payload, headers=demo)
        assert saved.status_code == 200 and expected not in saved.text and MODEL not in saved.text
        assert client.put(path, json={**payload, "model": MODEL}, headers=demo).status_code == 403
        assert client.put(path, json=payload, headers=auth_headers("user")).status_code == 403
    runtime = BusinessSensitiveScanner().resolve_runtime_config(db_session)
    assert runtime.provider == provider and runtime.model == expected
    image = SystemSettingService(db_session).get_image_recognition_config()
    assert image.provider == provider and image.model == expected and image.mode == "both"
    reset = client.delete(IMAGE, headers=demo)
    assert reset.status_code == 200 and not reset.json()["configured"]
    assert not reset.json()["config"]["model"] and all(not p["models"] for p in reset.json()["providers"])
