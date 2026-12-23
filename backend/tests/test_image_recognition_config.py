import pytest
from pydantic import ValidationError

from app.schemas.image_recognition import IMAGE_CATEGORIES, ImageRecognitionConfig, apply_thresholds
from app.schemas.providers import ProviderCredentialUpsertRequest
from app.services.provider_credential_service import ProviderCredentialService
from app.services.system_setting_service import SystemSettingService
from test_file_review_permissions import auth_headers, client, create_user, db_session


PATH = "/api/console/scanners/image-recognition"


@pytest.mark.parametrize(("strength", "blocked"), [
    ("none", []),
    ("low", ["HIGH"]),
    ("medium", ["MEDIUM", "HIGH"]),
    ("high", ["LOW", "MEDIUM", "HIGH"]),
])
def test_thresholds_block_at_selected_strength_for_each_category(strength, blocked):
    config = ImageRecognitionConfig(thresholds=dict.fromkeys(IMAGE_CATEGORIES, strength))
    for confidence in ("NONE", "LOW", "MEDIUM", "HIGH"):
        findings = apply_thresholds(dict.fromkeys(IMAGE_CATEGORIES, confidence), config)
        assert [f.type for f in findings] == list(IMAGE_CATEGORIES)
        assert all(f.confidence == confidence and f.blocked == (confidence in blocked) for f in findings)


def test_thresholds_are_independent_and_require_complete_scanner_output():
    config = ImageRecognitionConfig(thresholds={**dict.fromkeys(IMAGE_CATEGORIES, "none"), "SEXUAL": "medium"})
    confidences = dict.fromkeys(IMAGE_CATEGORIES, "MEDIUM")
    assert [f.type for f in apply_thresholds(confidences, config) if f.blocked] == ["SEXUAL"]
    for invalid in ({}, {**confidences, "EXTRA": "LOW"}, {**confidences, "HATE": "low"}):
        with pytest.raises(ValidationError):
            apply_thresholds(invalid, config)


def test_image_config_requires_admin_and_preserves_legacy_until_explicit_save(client, db_session, monkeypatch):
    for username, role in (("admin", "admin"), ("alice", "user")):
        create_user(db_session, username, role=role)
    settings = SystemSettingService(db_session)
    monkeypatch.setattr(settings.settings, "business_sensitive_qwen_model", "qwen3.8-flash")
    ProviderCredentialService(db_session).upsert_provider(ProviderCredentialUpsertRequest(
        provider="openai", api_key="test-image-config-secret", models=["team-vision"],
    ))
    initial_config = ImageRecognitionConfig().model_dump()
    for method in ("get", "put", "delete"):
        call = getattr(client, method)
        kwargs = {"json": initial_config} if method == "put" else {}
        assert call(PATH, **kwargs).status_code == 401
        assert call(PATH, headers=auth_headers("alice"), **kwargs).status_code == 403

    admin = auth_headers("admin")
    response = client.get(PATH, headers=admin)
    assert response.status_code == 200
    initial = response.json()
    assert initial["configured"] is False and initial["config"] == initial_config
    assert initial["config"]["mode"] == "ocr" and initial["config"]["provider"] == "ollama"
    assert set(initial["config"]["thresholds"].values()) == {"none"}
    assert all(set(option) == {"provider", "models"} for option in initial["providers"])
    options = {o["provider"]: o["models"] for o in initial["providers"]}
    assert options["openai"] == ["team-vision"]
    assert options["ollama"][0] == initial_config["model"]
    assert "qwen3-vl:8b-instruct" in options["ollama"]
    assert options["qwen"][0] == settings.get_default_business_sensitive_model("qwen")
    assert "test-image-config-secret" not in response.text
    assert settings.get_saved_image_recognition_config() is None

    updated = {**initial_config, "mode": "both", "provider": "openai", "model": "team-vision",
               "thresholds": {**initial_config["thresholds"], "MISCONDUCT": "high"}}
    saved = client.put(PATH, headers=admin, json=updated)
    assert saved.status_code == 200
    assert saved.json()["configured"] is True and saved.json()["config"] == updated
    assert client.get(PATH, headers=admin).json() == saved.json()
    assert settings.get_image_recognition_config().model_dump() == updated


def test_bailian_image_capability_is_mode_specific_and_custom_models_remain_allowed(client, db_session):
    create_user(db_session, "admin", role="admin")
    admin = auth_headers("admin")
    config = ImageRecognitionConfig(provider="qwen", mode="both", model="qwen3.8-flash").model_dump()
    saved = client.put(PATH, headers=admin, json=config)
    assert saved.status_code == 200
    capabilities = saved.json()["image_input_support"]["qwen"]
    assert capabilities["qwen3.8-flash"] is True
    for model in ("deepseek-v4-flash", "deepseek-v4-pro"):
        assert capabilities[model] is False
        for mode in ("both", "multimodal"):
            rejected = client.put(PATH, headers=admin, json={**config, "mode": mode, "model": model})
            assert rejected.status_code == 422 and "仅支持文本" in rejected.text
    assert SystemSettingService(db_session).get_image_recognition_config().model == "qwen3.8-flash"
    assert client.put(PATH, headers=admin, json={**config, "mode": "ocr", "model": "deepseek-v4-pro"}).status_code == 200
    assert client.put(PATH, headers=admin, json={**config, "model": "custom-vision"}).status_code == 200


def test_admin_can_restore_the_original_image_review_without_changing_other_settings(client, db_session):
    create_user(db_session, "admin", role="admin")
    create_user(db_session, "alice")
    settings = SystemSettingService(db_session)
    settings.set_enabled_scanners(["pii", "custom_regex"])
    admin = auth_headers("admin")
    initial = client.get(PATH, headers=admin).json()
    config = {**initial["config"], "mode": "multimodal"}
    assert client.put(PATH, json=config, headers=admin).json()["configured"] is True
    assert client.delete(PATH, headers=auth_headers("alice")).status_code == 403
    assert settings.get_saved_image_recognition_config().mode == "multimodal"
    for _ in range(2):
        restored = client.delete(PATH, headers=admin)
        assert restored.status_code == 200 and restored.json() == initial
        assert settings.get_saved_image_recognition_config() is None
        assert settings.get_enabled_scanners() == ["pii", "custom_regex"]


def test_image_config_put_rejects_incomplete_or_invalid_settings(client, db_session):
    create_user(db_session, "admin", role="admin")
    admin = auth_headers("admin")
    config = ImageRecognitionConfig().model_dump()
    thresholds = config["thresholds"]
    for payload in (
        {k: v for k, v in config.items() if k != "thresholds"},
        {**config, "thresholds": {k: v for k, v in thresholds.items() if k != "HATE"}},
        {**config, "thresholds": {**thresholds, "EXTRA": "high"}},
        {**config, "thresholds": {**thresholds, "HATE": "HIGH"}},
        {**config, "mode": "disabled"},
        {**config, "provider": "https://example.invalid"},
        {**config, "model": "  "},
    ):
        assert client.put(PATH, json=payload, headers=admin).status_code == 422
    assert SystemSettingService(db_session).get_saved_image_recognition_config() is None
