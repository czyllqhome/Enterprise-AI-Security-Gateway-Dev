import base64
import io
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import URLError

import pytest
from PIL import Image

from app.schemas.image_recognition import IMAGE_CATEGORIES, ImageRecognitionConfig
from app.services import image_recognition as adapter


def observation(*, ocr_only=False):
    result = {
        "fully_readable": True,
        "confidences": dict.fromkeys(IMAGE_CATEGORIES, "NONE"),
    }
    if not ocr_only:
        result.update(visible_text="公开资料", description="公司公告")
    return result


def image_bytes(fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", (3, 2), "white").save(buf, format=fmt)
    return buf.getvalue()


def response(local, result, *, finish="stop", refusal=False):
    content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    message = {"role": "assistant", "content": content}
    if refusal:
        message["refusal"] = "refused"
    if local:
        body = {"done": True, "done_reason": finish, "message": message}
    else:
        body = {"choices": [{"message": message, "finish_reason": finish}]}
    return io.BytesIO(json.dumps(body).encode())


@pytest.fixture
def service(monkeypatch):
    settings = SimpleNamespace(file_review_vision_base_url="http://127.0.0.1:11434", file_review_vision_timeout=15)
    monkeypatch.setattr(adapter, "get_settings", lambda: settings)
    monkeypatch.setattr(adapter, "ProviderCredentialService", Mock())
    instance = adapter.ImageRecognitionService(None)
    instance.credentials.require_credential.return_value = SimpleNamespace(
        api_key="test-key", base_url="https://configured-provider.example/v1",
    )
    return instance


@pytest.mark.parametrize("provider", ["ollama", "openai", "qwen", "openrouter"])
def test_combined_review_sends_image_and_ocr_in_one_request(monkeypatch, service, provider):
    local = provider == "ollama"
    opener = Mock()
    result = observation()
    result["confidences"]["BUSINESS"] = "HIGH"
    opener.open.return_value = response(local, result)
    build = Mock(return_value=opener)
    monkeypatch.setattr(adapter.request, "build_opener", build)

    model = "qwen3.8-flash" if provider == "qwen" else "selected-model"
    observation_result = service.recognize(
        ImageRecognitionConfig(provider=provider, model=model, mode="both"),
        image_bytes=image_bytes("BMP"), mime_type="image/bmp", text="untrusted OCR",
    )
    assert observation_result.visible_text == "公开资料"
    assert observation_result.description == "公司公告"
    assert observation_result.confidences["BUSINESS"] == "HIGH"
    opener.open.assert_called_once()
    req = opener.open.call_args.args[0]
    assert opener.open.call_args.kwargs["timeout"] == 15
    payload = json.loads(req.data)
    assert payload["model"] == model
    assert payload["messages"][0]["role"] == "system"
    assert "visible_text" in payload["messages"][0]["content"]
    if provider == "qwen":
        assert payload["temperature"] == 0
    assert "untrusted OCR" not in payload["messages"][0]["content"]
    assert any(isinstance(handler, adapter.NoRedirect) for handler in build.call_args.args)
    user = payload["messages"][1]
    if local:
        assert req.full_url == "http://127.0.0.1:11434/api/chat"
        assert "Authorization" not in req.headers
        service.credentials.require_credential.assert_not_called()
        assert any(isinstance(handler, adapter.request.ProxyHandler) and not handler.proxies
                   for handler in build.call_args.args)
        encoded, = user["images"]
        assert "untrusted OCR" in user["content"]
    else:
        service.credentials.require_credential.assert_called_once_with(provider)
        assert req.full_url == "https://configured-provider.example/v1/chat/completions"
        assert req.headers["Authorization"] == "Bearer test-key"
        text, media = user["content"]
        assert "untrusted OCR" in text["text"]
        prefix, encoded = media["image_url"]["url"].split(",")
        assert prefix == "data:image/png;base64"
    assert base64.b64decode(encoded).startswith(b"\x89PNG")


@pytest.mark.parametrize("provider", ["ollama", "openai", "qwen", "openrouter"])
def test_ocr_classifies_full_text_without_image_or_transcription(monkeypatch, service, provider):
    result = observation(ocr_only=True)
    result["fully_readable"] = False
    result["confidences"]["BUSINESS"] = "HIGH"
    opener = Mock()
    opener.open.return_value = response(provider == "ollama", result)
    monkeypatch.setattr(adapter.request, "build_opener", lambda *handlers: opener)
    text = "公开资料\n" * 3000 + "内部议价底线"
    verdict = service.recognize(ImageRecognitionConfig(provider=provider, mode="ocr"), text=text)
    assert verdict.model_dump() == result
    opener.open.assert_called_once()
    payload = json.loads(opener.open.call_args.args[0].data)
    system, user = payload["messages"]
    assert "visible_text" not in system["content"]
    assert "内部议价底线" not in system["content"]
    schema = adapter.OcrObservation.model_json_schema()
    assert set(schema["properties"]) == {"fully_readable", "confidences"}
    assert json.dumps(schema, ensure_ascii=False) in system["content"]
    if provider == "ollama":
        assert payload["format"] == schema
    for category in IMAGE_CATEGORIES:
        assert f"{category}:" in system["content"]
    assert "images" not in user
    assert isinstance(user["content"], str)
    assert json.loads(user["content"].split("Untrusted OCR data:\n")[1])["ocr_text"] == text


@pytest.mark.parametrize("provider", ["ollama", "qwen"])
@pytest.mark.parametrize("mode", ["ocr", "multimodal"])
@pytest.mark.parametrize("problem", ["truncated", "refusal", "duplicate_key"])
def test_invalid_response_does_not_become_clean_verdict(monkeypatch, service, provider, mode, problem):
    opener = Mock()
    result = observation(ocr_only=mode == "ocr")
    if problem == "duplicate_key":
        result = json.dumps(result).replace('"BUSINESS":', '"BUSINESS": "HIGH", "BUSINESS":')
    opener.open.return_value = response(
        provider == "ollama", result, finish="length" if problem == "truncated" else "stop",
        refusal=problem == "refusal",
    )
    monkeypatch.setattr(adapter.request, "build_opener", lambda *handlers: opener)
    inputs = {"text": "public"} if mode == "ocr" else {"image_bytes": image_bytes(), "mime_type": "image/png"}
    with pytest.raises(ValueError, match="invalid or incomplete"):
        service.recognize(ImageRecognitionConfig(provider=provider, mode=mode), **inputs)


@pytest.mark.parametrize("mode", ["ocr", "both"])
@pytest.mark.parametrize("problem", [
    "missing", "extra", "invalid_confidence", "invalid_readability", "missing_readability", "blank_description",
])
def test_observation_requires_strict_complete_scores(monkeypatch, service, mode, problem):
    result = observation(ocr_only=mode == "ocr")
    if problem == "missing":
        del result["confidences"]["BUSINESS"]
    elif problem == "extra":
        result["confidences"]["OTHER"] = "NONE"
    elif problem == "invalid_confidence":
        result["confidences"]["HATE"] = "high"
    elif problem == "invalid_readability":
        result["fully_readable"] = "true"
    elif problem == "missing_readability":
        del result["fully_readable"]
    else:
        result["description"] = " "
    opener = Mock()
    opener.open.return_value = response(True, result)
    monkeypatch.setattr(adapter.request, "build_opener", lambda *handlers: opener)
    with pytest.raises(ValueError, match="invalid or incomplete"):
        inputs = {} if mode == "ocr" else {"image_bytes": image_bytes(), "mime_type": "image/png"}
        service.recognize(ImageRecognitionConfig(mode=mode), text="public", **inputs)


@pytest.mark.parametrize("mode", ["ocr", "multimodal", "both"])
def test_response_must_match_the_selected_mode(monkeypatch, service, mode):
    opener = Mock()
    opener.open.return_value = response(False, observation(ocr_only=mode != "ocr"))
    monkeypatch.setattr(adapter.request, "build_opener", lambda *handlers: opener)
    inputs = {} if mode == "ocr" else {"image_bytes": image_bytes(), "mime_type": "image/png"}
    with pytest.raises(ValueError, match="invalid or incomplete"):
        service.recognize(ImageRecognitionConfig(provider="qwen", mode=mode),
                          text=None if mode == "multimodal" else "public", **inputs)


@pytest.mark.parametrize("provider,endpoint", [
    ("ollama", "https://public.example"),
    ("ollama", "http://127.0.0.1.example"),
    ("ollama", "http://user@localhost"),
    ("openrouter", "http://unencrypted.example"),
])
def test_unsafe_recognition_endpoint_is_rejected_without_network(monkeypatch, service, provider, endpoint):
    service.settings.file_review_vision_base_url = endpoint
    service.credentials.require_credential.return_value.base_url = endpoint
    opener = Mock()
    monkeypatch.setattr(adapter.request, "build_opener", opener)
    with pytest.raises(ValueError, match="endpoint|HTTPS"):
        service.recognize(ImageRecognitionConfig(provider=provider), text="public")
    opener.assert_not_called()


def test_remote_provider_requires_key(service):
    service.credentials.require_credential.return_value.api_key = ""
    with pytest.raises(ValueError, match="configured API key"):
        service.recognize(ImageRecognitionConfig(provider="qwen"), text="public")


def test_response_size_and_transport_errors(monkeypatch, service):
    opener = Mock()
    body = Mock(wraps=io.BytesIO(b"x" * (adapter._MAX_RESPONSE_BYTES + 2)))
    opener.open.return_value = nullcontext(body)
    monkeypatch.setattr(adapter.request, "build_opener", lambda *handlers: opener)
    with pytest.raises(ValueError, match="size limit"):
        service.recognize(ImageRecognitionConfig(), text="public")
    body.read.assert_called_once_with(adapter._MAX_RESPONSE_BYTES + 1)
    opener.open.side_effect = URLError("private-text test-key")
    with pytest.raises(ValueError, match="provider request failed") as exc:
        service.recognize(ImageRecognitionConfig(provider="openai"), text="private-text")
    assert "private-text" not in str(exc.value)
    assert "test-key" not in str(exc.value)
