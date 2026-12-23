from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app.schemas.pii import PiiConfig
from app.services import model_warmup as startup
from app.services.guardrails import llm_guard_service as guard


@pytest.fixture
def startup_events(monkeypatch):
    events = []

    @contextmanager
    def session():
        yield object()
        events.append("close")

    policy = Mock()
    policy.get_enabled_scanners.return_value = ["pii"]
    policy.get_pii_config.return_value = PiiConfig()
    scanner = Mock()
    scanner.warmup_detectors.side_effect = lambda ids, pii, include_files: events.append(("guard", include_files))

    def ollama(*, include_chat, include_files):
        events.append(("ollama", include_chat, include_files))
        return {"failed": 0}

    monkeypatch.setattr(startup, "SessionLocal", session)
    monkeypatch.setattr(startup, "SystemSettingService", lambda db: policy)
    monkeypatch.setattr(startup, "get_guardrail_service", lambda: scanner)
    monkeypatch.setattr(startup, "warmup_ocr", lambda: events.append("ocr"))
    monkeypatch.setattr(startup, "warmup_local_ollama", ollama)
    return events


@pytest.mark.parametrize("role", ["api", "embedded", "worker"])
def test_startup_warms_only_inference_owners_after_closing_db(role, startup_events):
    startup.warmup_local_models(role=role)
    expected = ["close", ("guard", role != "api")]
    if role != "api":
        expected.append("ocr")
    assert startup_events == [*expected, ("ollama", role != "worker", True)]


@pytest.mark.parametrize("stage", ["paddleocr", "scanners", "ollama"])
def test_required_warmup_failure_stops_startup_without_input(monkeypatch, startup_events, stage):
    failure = Mock(side_effect=RuntimeError("secret"))
    if stage == "paddleocr":
        monkeypatch.setattr(startup, "warmup_ocr", failure)
    elif stage == "scanners":
        monkeypatch.setattr(startup, "get_guardrail_service", failure)
    else:
        monkeypatch.setattr(startup, "warmup_local_ollama", Mock(return_value={"failed": 1}))
    with pytest.raises(RuntimeError, match=f"stage={stage}") as error:
        startup.warmup_local_models(role="worker")
    assert "secret" not in str(error.value)
    assert startup_events[0] == "close"


def test_installed_alternatives_and_real_classifier_paths_are_exercised(monkeypatch):
    service = guard.GuardrailService.__new__(guard.GuardrailService)
    service._qwen3guard_scanner = Mock()
    service._qwen3guard_scanner.warmup_office.return_value = 201
    service._bancode_scanner = Mock()
    service.settings = SimpleNamespace(privacy_filter_enabled=True)
    service.warmup_pii = Mock()
    monkeypatch.setattr(guard, "model_versions", lambda: {"en": "1", "zh": "1"})
    monkeypatch.setattr(guard.PrivacyFilterScanner, "has_local_checkpoint", lambda: True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        service._executors = dict.fromkeys(["pii", "qwen3guard", "bancode"], pool)
        policy = PiiConfig(engine="privacy_filter", revision="configured")
        service.warmup_detectors(["pii", "bancode", "ban_topics"], policy, include_files=True)
    assert service.warmup_pii.call_args_list == [call(PiiConfig(engine="presidio")), call(policy)]
    assert service._pii_checked_revision == policy.revision
    service._bancode_scanner.scan.assert_called_once()
    service._qwen3guard_scanner.warmup_office.assert_called_once()
    service._qwen3guard_scanner.scan_prompts.assert_called_once()


@pytest.mark.parametrize("required", ["ban_topics", "prompt_injection", "bancode"])
def test_missing_enabled_classifier_is_not_silently_skipped(required):
    service = guard.GuardrailService.__new__(guard.GuardrailService)
    service._qwen3guard_scanner = service._bancode_scanner = None
    with pytest.raises(RuntimeError, match="Required"):
        service.warmup_detectors([required], PiiConfig(), include_files=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["embedded", "external"])
@pytest.mark.parametrize("fail", [True, False])
async def test_api_lifespan_waits_before_serving_or_polling(mode, fail, monkeypatch):
    from app import main
    from unittest.mock import MagicMock

    for name in ["configure_database", "configure_logging", "inspect", "Base", "SessionLocal",
                 "ensure_schema_compatibility", "ensure_default_admin"]:
        monkeypatch.setattr(main, name, MagicMock())
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(file_review_worker_mode=mode))
    worker = Mock()
    monkeypatch.setattr(main, "FileReviewWorker", lambda: worker)
    events = []

    def warmup(*, role):
        worker.start.assert_not_called()
        events.append(role)
        if fail:
            raise RuntimeError("startup")

    monkeypatch.setattr(main, "warmup_local_models", warmup)
    if fail:
        with pytest.raises(RuntimeError, match="startup"):
            async with main.lifespan(main.app):
                pytest.fail("API must not serve when required model failed")
        worker.start.assert_not_called()
    else:
        async with main.lifespan(main.app):
            assert worker.start.called == (mode == "embedded")
        assert worker.stop.called == (mode == "embedded")
    assert events == ["embedded" if mode == "embedded" else "api"]
