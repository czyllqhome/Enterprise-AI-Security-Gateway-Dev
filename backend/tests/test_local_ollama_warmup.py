import base64
from io import BytesIO
import json
from types import SimpleNamespace
from urllib import request

import httpx
from PIL import Image
import pytest
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.schemas.image_recognition import IMAGE_CATEGORIES, ImageRecognitionConfig
from app.schemas.rule_policy import BUSINESS_SENSITIVE_CATEGORIES, RulePolicySettings
from app.services import local_ollama_warmup as warm, provider_connection
from app.services.guardrails.business_sensitive_scanner import OllamaClient as BusinessClient
from app.services.image_recognition import ImageRecognitionService
from app.services.llm.ollama_client import OllamaClient
from app.services.session_title import summarize_question
from app.services.system_setting_service import SystemSettingService
from test_file_review_permissions import db_session


BASE = "http://127.0.0.1:11434"
MODEL = "detector:4b"


@pytest.fixture
def local(db_session, monkeypatch):
    settings = get_settings()
    for field, value in {
        "business_sensitive_enabled": True, "file_review_enabled": True,
        "business_sensitive_ollama_url": BASE, "business_sensitive_model": "not-the-configured-model",
        "file_review_vision_base_url": "http://localhost:11434/", "session_title_model": MODEL,
    }.items():
        monkeypatch.setattr(settings, field, value)
    monkeypatch.setattr(warm, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    monkeypatch.setattr(warm, "_registered", frozenset())
    config = SystemSettingService(db_session)
    config.set_business_sensitive_config("ollama", MODEL)
    fake = SimpleNamespace(config=config, requests=[], models=[{"name": MODEL}, {"name": "vision:latest"}], resident=None,
                           reply={"done": True, "done_reason": "length", "eval_count": 1}, redirect=False)

    def handle(req):
        fake.requests.append(req)
        assert req.url.host in {"127.0.0.1", "::1"}
        assert "Authorization" not in req.headers
        if fake.redirect:
            return httpx.Response(302, headers={"location": "https://example.org"})
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": fake.models})
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": fake.models if fake.resident is None else fake.resident})
        return httpx.Response(200, json={"model": json.loads(req.content)["model"], **fake.reply})

    def client(**options):
        assert not options["trust_env"] and not options["follow_redirects"]
        return httpx.Client(transport=httpx.MockTransport(handle), **options)

    monkeypatch.setattr(warm, "httpx", SimpleNamespace(Client=client))
    return fake


def test_text_warmup_uses_actual_saved_binding_and_real_generation(local):
    assert warm.warmup_local_ollama(include_chat=True, include_files=False) == {
        "requested": 1, "warmed": 1, "failed": 0, "skipped": 0,
    }
    tags, probe, check = local.requests
    assert tags.method == "GET" and not tags.content
    assert str(probe.url) == BASE + "/api/generate"
    assert str(check.url) == BASE + "/api/ps"
    assert json.loads(probe.content) == {
        "model": MODEL, "prompt": "Reply OK.", "keep_alive": -1, "think": False, "stream": False,
        "options": {"temperature": 0, "num_predict": 1},
    }
    assert warm.detector_keep_alive(BASE, MODEL) == {"keep_alive": -1}
    assert not warm.detector_keep_alive(BASE, "normal-chat")
    assert not warm.detector_keep_alive("http://127.0.0.1:9999", MODEL)
    local.config.set_business_sensitive_config("openrouter", "external")
    assert not warm.warmup_local_ollama(include_chat=True, include_files=True)["requested"]
    assert not warm.detector_keep_alive(BASE, MODEL)
    assert len(local.requests) == 3


def test_shared_multimodal_model_is_warmed_only_once_with_synthetic_image(local):
    local.config.set_image_recognition_config(ImageRecognitionConfig(model=MODEL, mode="both"))
    counts = warm.warmup_local_ollama(include_chat=True, include_files=True)
    assert counts == {"requested": 1, "warmed": 1, "failed": 0, "skipped": 0}
    _, probe, _ = local.requests
    assert str(probe.url) == BASE + "/api/chat"
    body = json.loads(probe.content)
    assert body["keep_alive"] == -1 and body["options"]["num_predict"] == 1
    message, = body["messages"]
    assert message["content"] == "Name the color."
    with Image.open(BytesIO(base64.b64decode(message["images"][0]))) as image:
        assert image.size == (64, 64) and image.getpixel((0, 0)) == (255, 255, 255)


def test_file_business_has_independent_gate_and_saved_ocr_uses_text(local):
    local.config.update_scanners(scanner_ids=["pii"])
    assert not warm.warmup_local_ollama(include_chat=True, include_files=False)["requested"]
    assert warm.warmup_local_ollama(include_chat=False, include_files=True)["warmed"] == 1
    local.config.set_image_recognition_config(ImageRecognitionConfig(
        model="vision", mode="ocr", thresholds=dict.fromkeys(IMAGE_CATEGORIES, "low"),
    ))
    local.requests.clear()
    assert warm.warmup_local_ollama(include_chat=False, include_files=True)["warmed"] == 2
    assert [r.url.path for r in local.requests] == ["/api/tags", "/api/generate", "/api/generate", "/api/ps"]
    assert warm.detector_keep_alive(BASE, "vision") == {"keep_alive": -1}
    local.config.update_scanners(scanner_ids=[])
    assert not warm.warmup_local_ollama(include_chat=False, include_files=True)["requested"]


def test_explicit_ocr_binding_with_filters_off_is_optional_and_never_pulled(local):
    local.config.set_business_sensitive_config("openrouter", "external")
    image = ImageRecognitionConfig(model=MODEL, mode="ocr")
    local.config.set_image_recognition_config(image)
    assert warm.warmup_local_ollama(include_chat=True, include_files=True)["warmed"] == 1
    assert local.config.get_saved_image_recognition_config() == image
    assert [r.url.path for r in local.requests] == ["/api/tags", "/api/generate", "/api/ps"]
    local.models.clear()
    local.requests.clear()
    counts = warm.warmup_local_ollama(include_chat=True, include_files=True)
    assert not counts["failed"] and not counts["warmed"] and counts["skipped"] > 0
    assert [r.url.path for r in local.requests] == ["/api/tags"]


@pytest.mark.parametrize("optional", [True, False])
def test_final_residency_detects_eviction_and_prioritizes_required_models(local, optional):
    local.config.set_image_recognition_config(ImageRecognitionConfig(model="vision", mode="ocr" if optional else "both"))
    local.resident = [{"name": MODEL}]
    counts = warm.warmup_local_ollama(include_chat=True, include_files=True)
    assert counts["requested"] == 2 and counts["warmed"] == 1
    assert counts["failed"] == int(not optional) and counts["skipped"] == int(optional)
    if optional:
        assert json.loads(local.requests[1].content)["model"] == "vision:latest"
    assert warm.detector_keep_alive(BASE, MODEL) == {"keep_alive": -1}
    assert not warm.detector_keep_alive(BASE, "vision")


def test_no_remote_disabled_or_keyword_only_warmup(local, monkeypatch):
    local.config.set_image_recognition_config(ImageRecognitionConfig(provider="openai", model="remote", mode="both"))
    local.config.update_scanners(rule_policy=RulePolicySettings(disabled_business_categories=BUSINESS_SENSITIVE_CATEGORIES))
    assert not warm.warmup_local_ollama(include_chat=True, include_files=True)["requested"]
    local.config.update_scanners(rule_policy=RulePolicySettings(disabled_business_categories=()))
    monkeypatch.setattr(get_settings(), "business_sensitive_enabled", False)
    assert not warm.warmup_local_ollama(include_chat=True, include_files=True)["requested"]
    assert not local.requests
    local.config.set_image_recognition_config(ImageRecognitionConfig(model="vision", mode="multimodal"))
    monkeypatch.setattr(get_settings(), "file_review_enabled", False)
    assert warm.warmup_local_ollama(include_chat=True, include_files=True)["warmed"] == 1


@pytest.mark.parametrize("endpoint,model", [
    ("http://localhost.example:11434", MODEL), ("https://user:pw@127.0.0.1", MODEL),
    ("http://127.0.0.1:11434/path", MODEL), ("http://[::1]?q=1", MODEL),
    (BASE, "model:cloud"), (BASE, "model:4b-cloud"),
])
def test_never_contacts_untrusted_endpoint_or_cloud_binding(local, monkeypatch, endpoint, model):
    monkeypatch.setattr(get_settings(), "business_sensitive_ollama_url", endpoint)
    local.config.set_business_sensitive_config("ollama", model)
    assert not warm.warmup_local_ollama(include_chat=True, include_files=False)["requested"]
    assert not local.requests


@pytest.mark.parametrize("case", ["missing", "remote_alias", "redirect", "incomplete", "load_only", "no_tokens"])
def test_no_pull_redirect_or_false_residency_on_failed_or_remote_warmup(local, case):
    if case == "missing":
        local.models = []
    elif case == "remote_alias":
        local.models[0]["remote_host"] = "https://example.org"
    elif case == "redirect":
        local.redirect = True
    elif case == "incomplete":
        local.reply["done"] = False
    elif case == "load_only":
        local.reply["done_reason"] = "load"
    else:
        local.reply["eval_count"] = 0
    counts = warm.warmup_local_ollama(include_chat=True, include_files=False)
    assert not counts["warmed"] and counts["skipped" if case == "remote_alias" else "failed"] == 1
    assert not warm.detector_keep_alive(BASE, MODEL)
    assert len(local.requests) == (1 if case in {"missing", "remote_alias", "redirect"} else 2)


def test_subsequent_ollama_requests_only_pin_the_registered_detector(local, monkeypatch, db_session):
    assert warm.warmup_local_ollama(include_chat=True, include_files=False)["warmed"] == 1
    payloads = []

    def respond(req, timeout):
        body = json.loads(req.data)
        payloads.append(body)
        content = "OK"
        if body.get("format") and "messages" in body:
            content = json.dumps({"fully_readable": True, "confidences": dict.fromkeys(IMAGE_CATEGORIES, "NONE")})
        return BytesIO(json.dumps({"done": True, "done_reason": "stop", "response": "OK",
                                   "message": {"content": content}}).encode())

    monkeypatch.setattr(request, "urlopen", respond)
    monkeypatch.setattr(request, "build_opener", lambda *args: SimpleNamespace(open=respond))
    BusinessClient(base_url=BASE, model=MODEL, timeout_seconds=5).generate("OK")
    ImageRecognitionService(db_session).recognize(ImageRecognitionConfig(model=MODEL, mode="ocr"), text="OK")
    assert summarize_question("OK", get_settings()) == "OK"
    chat = OllamaClient(BASE)
    chat.chat([], MODEL)
    assert list(chat.stream_chat([], MODEL)) == ["OK"]
    assert len(payloads) == 5 and all(p["keep_alive"] == -1 for p in payloads)
    chat.chat([], "ordinary-chat")
    assert "keep_alive" not in payloads[-1]

    def handle_probe(req):
        payloads.append(json.loads(req.content))
        return httpx.Response(200, json={"message": {"content": "OK"}})

    def client(**options):
        return httpx.Client(transport=httpx.MockTransport(handle_probe), **options)

    monkeypatch.setattr(provider_connection, "httpx", SimpleNamespace(Client=client))
    draft = SimpleNamespace(provider="ollama", default_model=MODEL, base_url=BASE)
    assert provider_connection._test_http(draft) is None
    assert payloads[-1]["keep_alive"] == -1
