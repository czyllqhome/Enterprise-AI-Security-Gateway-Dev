import json
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.chat_session import ChatSession
from app.models.user import User
from app.schemas.guardrail import GuardrailEntity
from app.schemas.messages import ChatPreviewResponse
from app.schemas.providers import ProviderCredentialUpsertRequest
from app.services.guardrails.llm_guard_service import GuardrailUnavailableError
from app.services.llm.openai_client import LLMProviderError
from app.services.provider_credential_service import ProviderCredentialService
from test_chat_original_files import chat, confirmation
from test_file_review_permissions import (
    auth_headers, client, create_user, create_uploaded_file, db_session,
)


def test_attachment_permissions_follow_model_selection_without_leaking_hidden_models(client, db_session, monkeypatch):
    monkeypatch.setattr(get_settings(), "attachment_capabilities", {
        "openrouter": {"qwen/qwen3.8-flash": ["application/pdf"], "custom": ["image/jpeg"], "hidden": ["image/png"]},
        "ollama": {"custom": ["image/jpeg"]},
    })
    create_user(db_session, "demo", role="admin_demo")
    create_user(db_session, "alice")
    demo, alice = auth_headers("demo"), auth_headers("alice")
    ProviderCredentialService(db_session).upsert_provider(ProviderCredentialUpsertRequest(
        provider="openrouter", default_model="custom", models=["custom", "qwen/qwen3.8-flash"],
    ))
    provider = client.get("/api/providers/openrouter", headers=alice).json()
    assert provider["attachment_mime_types_by_model"] == {
        "custom": ["image/jpeg"], "qwen/qwen3.8-flash": ["application/pdf"],
    }
    catalog = client.get("/api/providers", headers=demo).json()["providers"]
    demo_provider = next(p for p in catalog if p["provider"] == "openrouter")
    assert demo_provider["attachment_mime_types_by_model"] == {"": ["application/pdf"]}
    assert "qwen/qwen3.8-flash" not in json.dumps(demo_provider)
    assert next(p for p in catalog if p["provider"] == "ollama")["attachment_mime_types_by_model"] == {}

    url = "/api/sessions"
    created = client.post(url, headers=demo, json={"provider": "openrouter"}).json()
    assert created["model"] == "" and created["attachment_mime_types"] == ["application/pdf"]
    assert client.get(url, headers=demo).json() == [created]
    detail = client.get(f"{url}/{created['id']}", headers=demo).json()
    assert detail["model"] == "" and detail["attachment_mime_types"] == ["application/pdf"]
    other = client.post(url, headers=alice, json={"provider": "openrouter"}).json()
    assert other["attachment_mime_types"] == ["image/jpeg"]
    update = client.patch(f"{url}/{other['id']}/settings", headers=alice,
                          json={"provider": "openrouter", "model": "qwen/qwen3.8-flash"}).json()
    assert update["attachment_mime_types"] == ["application/pdf"]
    disabled = client.patch(f"{url}/{created['id']}/settings", headers=demo, json={"provider": "qwen"}).json()
    assert disabled["model"] == "" and disabled["attachment_mime_types"] == []


def test_demo_sessions_resolve_defaults_without_exposing_or_overwriting_them(client, db_session):
    create_user(db_session, "demo", role="admin_demo")
    create_user(db_session, "alice")
    demo = auth_headers("demo")
    alice = auth_headers("alice")
    providers = ProviderCredentialService(db_session)
    providers.upsert_provider(ProviderCredentialUpsertRequest(
        provider="openai", default_model="private-default", models=["private-default", "custom"],
    ))
    providers.upsert_provider(ProviderCredentialUpsertRequest(
        provider="openrouter", default_model="custom", models=["custom", "qwen/qwen3.8-flash"],
    ))
    base = "/api/sessions"
    custom = {"provider": "openai", "model": "custom"}
    assert client.post(base, headers=demo, json=custom).status_code == 403
    other = client.post(base, headers=alice, json=custom).json()
    assert other["model"] == "custom"
    assert client.get(f"{base}/{other['id']}", headers=demo).status_code == 404

    created = client.post(base, headers=demo, json={"provider": "openai", "model": ""}).json()
    assert created["provider"] == "openai" and created["model"] == ""
    url = f"{base}/{created['id']}"
    assert client.get(base, headers=demo).json() == [created]
    assert client.get(url, headers=demo).json()["model"] == ""
    assert client.patch(f"{url}/settings", headers=demo, json=custom).status_code == 403
    assert db_session.get(ChatSession, created["id"]).model == "private-default"

    updated = client.patch(f"{url}/settings", headers=demo, json={"provider": "openrouter", "model": ""}).json()
    assert updated["provider"] == "openrouter" and updated["model"] == ""
    assert db_session.get(ChatSession, created["id"]).model == "qwen/qwen3.8-flash"
    platform_only = client.patch(f"{url}/settings", headers=demo, json={"provider": "qwen"}).json()
    assert platform_only["provider"] == "qwen" and platform_only["model"] == ""
    assert db_session.get(ChatSession, created["id"]).model == "qwen3.8-flash"
    fresh = client.post(base, headers=demo, json={"provider": "openrouter"}).json()
    assert fresh["model"] == ""
    assert db_session.get(ChatSession, fresh["id"]).model == "qwen/qwen3.8-flash"
    assert providers.get_provider("openrouter").default_model == "custom"


@pytest.fixture()
def demo_chat(chat, client):
    chat.db.scalar(select(User).where(User.username == "alice")).role = "admin_demo"
    chat.db.commit()
    client.headers.update(auth_headers("alice"))
    return chat


def test_demo_can_read_and_update_file_configuration(client, demo_chat, tmp_path):
    url = "/api/file-review/settings"
    initial = client.get(url).json()
    assert initial["active_storage_profile"] in {"linux", "windows"}
    assert initial["windows_storage_path"] and initial["linux_storage_path"]
    changes = {"default_storage_path": str(tmp_path), "per_user_subdirectories": False}
    updated = client.put(url, json=changes)
    assert updated.status_code == 200
    assert updated.json()["default_storage_path"] == str(tmp_path.resolve())
    assert updated.json()["per_user_subdirectories"] is False
    assert client.get(url).json() == updated.json()


def test_demo_files_keep_verdict_and_platform_but_hide_runtime(client, demo_chat):
    record, db = demo_chat.record, demo_chat.db
    other = create_uploaded_file(db, uploaded_by="bob", filename="other.pdf")
    record.review_result_json = {
        "model": "private-business", "review_decision": "allow",
        "pii_result": {"status": "passed", "models": {"en": "private-en"}, "failed_locations": ["private-path"]},
        "image_recognition": {"mode": "both", "provider": "openrouter", "model": "private-image", "findings": []},
    }
    record.error_message = "Failed loading private-model"
    db.commit()

    base = "/api/file-review/files"
    assert client.get(f"{base}/{other.id}").status_code == 200
    listing = client.get(base)
    assert {item["id"] for item in listing.json()["files"]} == {record.id, other.id}
    url = f"{base}/{record.id}"
    detail = client.get(url)
    review = detail.json()["review_result"]
    assert review["image_recognition"]["provider"] == "openrouter"
    assert review["review_decision"] == "allow" and review["pii_result"]["status"] == "passed"
    assert detail.json()["review_fingerprint"]
    for response in [listing, detail, client.get(f"{url}/status"), client.post(f"{url}/retry")]:
        assert response.status_code == 200
        assert "private-" not in response.text
    assert record.review_result_json["image_recognition"]["model"] == "private-image"


def test_demo_preview_and_confirmation_still_send_the_approved_file(client, demo_chat):
    # Full admins and demo admins have the same cross-owner attachment access.
    owner = create_user(demo_chat.db, "bob")
    demo_chat.identity.owner_user_id = owner.id
    demo_chat.record.uploaded_by = owner.username
    demo_chat.db.commit()
    guard = demo_chat.service.guardrail_service
    scan = guard.scan_text

    def degraded_scan(text, **kwargs):
        result = scan(text, **kwargs)
        result.scanners = ["Privacy Filter"]
        result.degraded_scanners = ["qwen3guard", "business_sensitive"]
        return result

    guard.scan_text = degraded_scan
    payload = {"session_id": demo_chat.session.id, "message": "Summarize", "attachment_file_id": demo_chat.record.id}
    response = client.post("/api/chat/preview", json=payload)
    result = ChatPreviewResponse.model_validate(response.json())
    assert demo_chat.session.model not in response.text
    assert result.scanners == ["PII"]
    assert set(result.degraded_scanners) == {"prompt_injection", "ban_topics", "business_sensitive"}
    reply = client.post("/api/chat/confirm", json=confirmation(result).model_dump())
    assert reply.status_code == 201
    messages, model = demo_chat.model.chat.call_args.args
    assert model == demo_chat.session.model
    assert messages[-1]["attachments"][0].content == demo_chat.bytes


def test_demo_hides_provider_and_scanner_preview_errors(client, demo_chat):
    payload = {"session_id": demo_chat.session.id, "message": "Hello"}
    for error, code in [(LLMProviderError("private-model"), 400), (GuardrailUnavailableError(["private-model"], {}), 503)]:
        demo_chat.model.validate_attachments.side_effect = error
        response = client.post("/api/chat/preview", json=payload)
        assert response.status_code == code
        assert "private-model" not in response.text


def test_demo_can_confirm_redactions_without_exposing_the_engine(client, demo_chat):
    guard = demo_chat.service.guardrail_service
    original_scan = guard.scan_text

    def scan(text, **kwargs):
        result = original_scan(text, **kwargs)
        result.entities = [GuardrailEntity(
            type="PERSON", original=text, masked="L**", replacement="[PERSON_1]", start=0, end=len(text),
            source="privacy_filter", sources=["privacy_filter"],
        )]
        result.sanitized_text = "[PERSON_1]"
        result.has_sensitive_data = True
        result.pii_engine = "privacy_filter"
        result.pii_hit_count = result.privacy_filter_hit_count = 1
        return result

    guard.scan_text = scan
    payload = {"session_id": demo_chat.session.id, "message": "Lee"}
    preview = ChatPreviewResponse.model_validate(client.post("/api/chat/preview", json=payload).json())
    assert preview.pii_engine == "pii" and preview.pii_hit_count == 1
    assert preview.detected_entities[0].source == "pii" and not preview.detected_entities[0].sources
    response = client.post("/api/chat/confirm", json=confirmation(preview).model_dump())
    assert response.status_code == 201
    assert demo_chat.model.chat.call_args.args[0][-1]["content"] == "[PERSON_1]"


@pytest.mark.parametrize("stream", [True, False])
def test_demo_hides_confirmation_errors(client, demo_chat, stream):
    payload = {"session_id": demo_chat.session.id, "message": "Hello"}
    result = ChatPreviewResponse.model_validate(client.post("/api/chat/preview", json=payload).json())
    error = LLMProviderError("Could not call private-model")
    demo_chat.model.stream_chat = Mock(side_effect=error)
    demo_chat.model.chat.side_effect = error
    path = "/api/chat/confirm/stream" if stream else "/api/chat/confirm"
    response = client.post(path, json=confirmation(result).model_dump())
    assert "private-model" not in response.text
    if stream:
        assert [json.loads(line)["event"] for line in response.text.splitlines()] == ["accepted", "error"]
    else:
        assert response.status_code == 502
