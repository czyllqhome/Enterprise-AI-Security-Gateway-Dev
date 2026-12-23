import io
import json
from unittest.mock import Mock

import pytest

from app.core.config import get_settings
from app.models import ChatLog, ScanEvent, UploadedFile, User
from app.schemas.image_recognition import ImageRecognitionConfig
from app.services import console_service
from app.services.file_review_scanner import FileReviewScanner
from app.services.guardrails import business_sensitive_scanner
from app.services.guardrails.business_sensitive_scanner import BusinessSensitiveScanner
from app.services.provider_credential_service import ProviderCredentialService
from app.services.system_setting_service import INPUT_SCANNER_IDS, SystemSettingService
from app.services.user_audit_service import record_user_event
from test_file_review_permissions import auth_headers, client, db_session


MODEL = "private-model-123"
SCANNERS = "/api/console/scanners"
IMAGE = SCANNERS + "/image-recognition"
BUSINESS = SCANNERS + "/business-sensitive"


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


def test_demo_rule_responses_hide_providers_models_and_diagnostics(client, db_session):
    service = SystemSettingService(db_session)
    service.set_business_sensitive_config("openrouter", MODEL)
    service.set_image_recognition_config(ImageRecognitionConfig(provider="openai", model=MODEL, mode="both"))

    rules = demo_get(client, SCANNERS)
    assert all(not rule["detail"] for rule in rules["scanners"])
    assert rules["pii_config"] is None
    assert next(rule for rule in rules["scanners"] if rule["id"] == "pii")["name"] == "PII"
    assert rules["business_sensitive_config"] is None
    assert "openrouter" not in str(rules).lower()
    image = demo_get(client, IMAGE)
    assert image["configured"] and set(image) == {"configured", "config"}
    assert set(image["config"]) == {"mode", "thresholds"}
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
        pii_metadata_json={"actual_engine": "presidio", "engine": "presidio", "threshold": 0.5, "models": {"en": MODEL}},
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
    assert rules.json()["pii_config"] is None
    assert rules.json()["business_sensitive_config"] is None and "openrouter" not in rules.text.lower()


def test_only_full_admin_can_change_the_pii_engine(client, db_session):
    settings = SystemSettingService(db_session)
    original = settings.get_pii_config()
    payload = {"engine": "privacy_filter", "threshold": 0.6}
    pii = client.put(SCANNERS + "/pii", headers=auth_headers("admin_demo"), json=payload)
    assert pii.status_code == 403
    assert settings.get_pii_config() == original
    console_service.get_guardrail_service().warmup_pii.assert_not_called()
    saved = client.put(SCANNERS + "/pii", headers=auth_headers("admin"), json=payload)
    assert saved.status_code == 200 and saved.json()["pii_config"]["threshold"] == 0.6
    assert settings.get_pii_config().engine == "privacy_filter"


def test_enterprise_model_credentials_are_only_used_by_the_business_scanner(client, db_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "api_key_encryption_secret", "test-scanner-secret")
    monkeypatch.setattr(get_settings(), "business_sensitive_enabled", True)
    admin = auth_headers("admin")
    demo = auth_headers("admin_demo")
    url = "https://scanner.example/v1"
    key = "private-test-credential"
    payload = {"provider": "enterprise", "base_url": url + "/", "model": MODEL, "api_key": key}
    for role in ("admin_demo", "user"):
        assert client.put(BUSINESS, headers=auth_headers(role), json=payload).status_code == 403
    assert client.put(BUSINESS, headers=demo, json={"provider": "ollama", "api_key": key}).status_code == 403
    response = client.put(BUSINESS, headers=admin, json=payload)
    assert response.status_code == 200 and key not in response.text
    business = response.json()["business_sensitive_config"]
    assert business["provider"] == "enterprise" and business["model"] == MODEL
    assert business["enterprise"] == {"base_url": url, "has_api_key": True, "key_encryption_enabled": True}
    assert key not in client.get(SCANNERS, headers=admin).text
    hidden = demo_get(client, SCANNERS)
    assert hidden["business_sensitive_config"] is None and url not in str(hidden)
    assert "enterprise" not in str(hidden) and key not in str(hidden)
    assert url not in str(ProviderCredentialService(db_session).list_providers())
    settings = SystemSettingService(db_session)
    record = settings._get(settings.ENTERPRISE_BUSINESS_KEY)
    assert key not in record.value and "gateway:v1:" in record.value
    assert settings.get_business_sensitive_config() == {"provider": "enterprise", "model": MODEL, "base_url": url}

    opener = Mock()
    verdict = {"contains_business_sensitive": False, "risk_level": "low", "categories": [],
               "summary": "公开信息", "confidence": 0.1}
    opener.open.return_value = io.BytesIO(json.dumps({"choices": [
        {"message": {"content": json.dumps(verdict)}},
    ]}).encode())
    monkeypatch.setattr(business_sensitive_scanner.request, "build_opener", lambda *args: opener)
    scanner = BusinessSensitiveScanner()
    runtime = scanner.resolve_runtime_config(db_session)
    assert scanner.is_runtime_available(db_session) and key not in repr(runtime)
    assert scanner.scan_or_raise("测试文字", runtime=runtime).summary == "公开信息"
    request = opener.open.call_args.args[0]
    assert request.full_url == url + "/chat/completions"
    assert request.headers["Authorization"] == "Bearer " + key
    body = json.loads(request.data)
    assert body["model"] == MODEL and "测试文字" in body["messages"][1]["content"]
    assert body["response_format"] == {"type": "json_object"} and "reasoning" not in body
    reviewer = FileReviewScanner(db_session)
    assert reviewer.runtime == runtime and not reviewer.supports_direct_file_review("image/png")


def test_enterprise_model_retains_key_only_for_same_destination(client, db_session):
    admin = auth_headers("admin")
    payload = {"provider": "enterprise", "model": MODEL, "base_url": "https://scanner.example/v1"}

    def save(**changes):
        return client.put(BUSINESS, json={**payload, **changes}, headers=admin)

    assert save().status_code == 400
    assert save(api_key="key-1").status_code == 200
    switched = client.put(BUSINESS, json={"provider": "ollama"}, headers=admin)
    assert switched.status_code == 200
    saved = switched.json()["business_sensitive_config"]
    assert saved["enterprise"]["has_api_key"]
    assert next(o["model"] for o in saved["options"] if o["provider"] == "enterprise") == MODEL
    for change in (
        {"base_url": "https://other.example/v1"}, {"base_url": "http://remote.example", "api_key": "key-2"},
        {"base_url": "https://example.org/v1?key=unsafe", "api_key": "key-2"},
        {"base_url": "https://example.org/v1/chat/completions", "api_key": "key-2"},
        {"model": " "}, {"api_key": "key\nbad"}, {"provider": "qwen", "api_key": "key-2"},
    ):
        rejected = save(**change)
        assert rejected.status_code == 400 and "key-2" not in rejected.text
    settings = SystemSettingService(db_session)
    assert settings.get_business_sensitive_config()["provider"] == "ollama"
    assert save(model="another", api_key="").status_code == 200
    scanner = BusinessSensitiveScanner()
    runtime = scanner.resolve_runtime_config(db_session)
    assert runtime.model == "another" and runtime.api_key == "key-1"
    assert save(base_url="http://127.0.0.1:8080/v1", api_key="key-2").status_code == 200
    updated = scanner.resolve_runtime_config(db_session)
    assert updated.api_key == "key-2" and updated.base_url == "http://127.0.0.1:8080/v1"


def test_demo_edits_image_rules_without_seeing_or_changing_model_bindings(client, db_session):
    admin = auth_headers("admin")
    demo = auth_headers("admin_demo")
    settings = SystemSettingService(db_session)
    settings.set_business_sensitive_config("openrouter", MODEL)
    config = ImageRecognitionConfig(provider="openai", model=MODEL)
    settings.set_image_recognition_config(config)
    payload = {"mode": "both", "thresholds": {**config.thresholds, "HATE": "high"}}
    assert client.put(IMAGE, json=payload, headers=admin).status_code == 422
    assert client.put(IMAGE, json=payload, headers=auth_headers("user")).status_code == 403
    for extra in ({"provider": "qwen"}, {"model": MODEL}, {"provider": "openrouter", "model": MODEL}):
        for path, body in ((BUSINESS, {"provider": "qwen", **extra}), (IMAGE, {**payload, **extra})):
            denied = client.put(path, json=body, headers=demo)
            assert denied.status_code == 403 and MODEL not in denied.text and "qwen" not in denied.text
    assert settings.get_business_sensitive_config() == {"provider": "openrouter", "model": MODEL}
    assert settings.get_image_recognition_config() == config
    saved = client.put(IMAGE, json=payload, headers=demo)
    assert saved.status_code == 200 and saved.json() == {"configured": True, "config": payload}
    assert settings.get_image_recognition_config() == config.model_copy(update=payload)
    reset = client.delete(IMAGE, headers=demo)
    assert reset.status_code == 200 and reset.json()["configured"]
    assert set(reset.json()) == {"configured", "config"} and set(reset.json()["config"]) == {"mode", "thresholds"}
    assert settings.get_saved_image_recognition_config() == config
    assert client.delete(IMAGE, headers=admin).json()["configured"] is False
    assert client.delete(IMAGE, headers=demo).json()["configured"] is False
    assert settings.get_saved_image_recognition_config() is None
    assert client.put(IMAGE, json=payload, headers=demo).json() == {"configured": True, "config": payload}
    assert settings.get_image_recognition_config() == ImageRecognitionConfig(**payload)


def test_demo_cannot_select_image_input_on_an_incompatible_saved_binding(client, db_session):
    settings = SystemSettingService(db_session)
    config = ImageRecognitionConfig(provider="qwen", model="deepseek-v4-flash", mode="ocr")
    settings.set_image_recognition_config(config)
    denied = client.put(IMAGE, json={"mode": "both", "thresholds": config.thresholds}, headers=auth_headers("admin_demo"))
    assert denied.status_code == 422 and config.provider not in denied.text and config.model not in denied.text
    assert settings.get_image_recognition_config() == config
