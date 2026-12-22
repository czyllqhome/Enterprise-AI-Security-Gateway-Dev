import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.config import Settings
from app.schemas.pii import PiiConfig
from app.schemas.guardrail import GuardrailEntity, GuardrailScanResult
from app.schemas.file_review import FileReviewResult
from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.services.guardrails.llm_guard_service import GuardrailService, GuardrailUnavailableError
from app.services.guardrails.presidio_scanner import PresidioScanner, text_windows
from app.services.system_setting_service import SystemSettingService
from app.services.console_service import ConsoleService
from app.services.original_file_review import review_original_document
from app.services.attachment_integrity import review_policy_hash
from app.services.chat_service import ScanConfirmationError, GuardrailViolationError
from test_file_review_permissions import db_session, client, create_user, auth_headers
from test_chat_original_files import chat, preview, confirmation


@pytest.fixture
def guard():
    service = GuardrailService.__new__(GuardrailService)
    service.settings = Settings(_env_file=None)
    service._executors = {"pii": ThreadPoolExecutor(max_workers=1)}
    service._pii_slots = threading.BoundedSemaphore(2)
    service._privacy_filter_scanner = SimpleNamespace(scan=Mock(return_value=[]))
    service._presidio_scanner = SimpleNamespace(scan=Mock(return_value=[]))
    yield service
    service.close()


def match(text, source):
    return {"type": "EMAIL_ADDRESS", "original": text, "start": 0, "end": len(text), "source": source}


@pytest.mark.parametrize("engine", ["presidio", "privacy_filter"])
def test_engine_routes_once_and_uses_shared_redaction(guard, engine):
    text = "alice@example.com"
    selected = guard._presidio_scanner if engine == "presidio" else guard._privacy_filter_scanner
    other = guard._privacy_filter_scanner if engine == "presidio" else guard._presidio_scanner
    selected.scan.return_value = [match(text, engine)]
    result = guard.scan_text(text, enabled_scanners=["pii", "custom_regex"], pii_config=PiiConfig(engine=engine))
    assert result.sanitized_text == "[REDACTED_EMAIL_ADDRESS_1]"
    assert result.pii_hit_count == 1
    assert result.privacy_filter_hit_count == int(engine == "privacy_filter")
    assert result.presidio_hit_count == int(engine == "presidio")
    assert set(result.entities[0].sources) == {engine, "custom_regex"}
    selected.scan.assert_called_once()
    other.scan.assert_not_called()


def test_legacy_scanner_alias_does_not_select_legacy_engine(guard):
    result = guard.scan_text("hello", enabled_scanners=["privacy_filter"])
    assert result.pii_engine == "presidio"
    assert result.enabled_scanners == ["pii"]
    guard._privacy_filter_scanner.scan.assert_not_called()


def test_invalid_offsets_fail_closed_without_fallback(guard):
    guard._presidio_scanner.scan.return_value = [match("wrong", "presidio")]
    with pytest.raises(GuardrailUnavailableError):
        guard.scan_text("hello", enabled_scanners=["pii"], strict_mode=True)
    guard._privacy_filter_scanner.scan.assert_not_called()


def test_queue_saturation_is_explicit_and_bounded(guard):
    guard._pii_slots.acquire()
    guard._pii_slots.acquire()
    result = guard.scan_text("hello", enabled_scanners=["pii"], strict_mode=False)
    assert result.degraded_scanners == ["pii"]
    assert result.scanner_timings["pii"]["error"] == "ScannerBusy"
    guard._presidio_scanner.scan.assert_not_called()


def test_long_identifier_is_not_cut_at_chunk_boundary():
    identifier = "a" * 2500 + "@example.com"
    text = "姓名：张三 " + identifier + " next"
    windows = list(text_windows(text))
    assert any(identifier in value for _, value in windows)
    assert all(text[offset:offset + len(value)] == value for offset, value in windows)
    assert windows[-1][0] + len(windows[-1][1]) == len(text)


def test_settings_migrate_alias_and_preserve_disabled_state(db_session):
    settings = SystemSettingService(db_session)
    assert settings.get_pii_config().engine == "presidio"
    assert settings.set_enabled_scanners(["privacy_filter", "pii", "custom_regex"]) == ["pii", "custom_regex"]
    settings.set_enabled_scanners([])
    assert settings.get_enabled_scanners() == []


def test_switch_back_still_invalidates_old_proofs(db_session):
    settings = SystemSettingService(db_session)
    first = review_policy_hash(["pii"], pii_config=settings.get_pii_config())
    settings.set_pii_config(PiiConfig(engine="privacy_filter"))
    settings.set_pii_config(PiiConfig(engine="presidio"))
    assert review_policy_hash(["pii"], pii_config=settings.get_pii_config()) != first


def test_failed_warmup_keeps_saved_config(db_session):
    service = ConsoleService.__new__(ConsoleService)
    service.setting_service = SystemSettingService(db_session)
    service.guardrail_service = SimpleNamespace(warmup_pii=Mock(side_effect=RuntimeError("missing checkpoint")))
    original = service.setting_service.get_pii_config()
    with pytest.raises(RuntimeError):
        service.update_pii_config(PiiConfig(engine="privacy_filter"))
    assert service.setting_service.get_pii_config() == original


def test_pii_api_enforces_admin_and_predefined_options(client, db_session):
    create_user(db_session, "alice")
    create_user(db_session, "admin", role="admin")
    assert client.put("/api/console/scanners/pii", json={"engine": "presidio"}).status_code == 401
    assert client.put("/api/console/scanners/pii", json={"engine": "presidio"}, headers=auth_headers("alice")).status_code == 403
    for payload in [{"engine": "remote"}, {"engine": "presidio", "threshold": 2}, {"engine": "presidio", "revision": "forged"}]:
        assert client.put("/api/console/scanners/pii", json=payload, headers=auth_headers("admin")).status_code == 422


def test_file_hits_block_before_business_and_store_only_masked_values():
    text = "alice@example.com"
    entity = GuardrailEntity(**match(text, "presidio"), masked="a***@example.com", replacement="[REDACTED_EMAIL_ADDRESS_1]")
    scan = GuardrailScanResult(original_text=text, sanitized_text=entity.replacement, has_sensitive_data=True, entities=[entity])
    document = ExtractedDocument("test", text, [ExtractedSegmentPayload("Page 1", text)], coverage_complete=True)
    business = Mock(side_effect=AssertionError("must not transmit"))
    result = review_original_document(document, None, SimpleNamespace(scan_text=Mock(return_value=scan)), ["pii"], None, business_review=business)
    assert result.review_decision == "block"
    assert result.pii_result.status == "blocked"
    assert result.pii_result.findings[0].location == "Page 1"
    assert text not in result.model_dump_json()
    business.assert_not_called()


@pytest.mark.parametrize("complete,degraded", [(False, []), (True, ["pii"])])
def test_incomplete_files_never_reach_business(complete, degraded):
    document = ExtractedDocument("test", "hello", [ExtractedSegmentPayload("Image", "hello")], coverage_complete=complete)
    scan = GuardrailScanResult(original_text="hello", sanitized_text="hello", entities=[], has_sensitive_data=False, degraded_scanners=degraded)
    business = Mock()
    result = review_original_document(document, None, SimpleNamespace(scan_text=lambda *a, **kw: scan), ["pii"], None, business_review=business)
    assert result.review_decision == "unknown"
    assert result.pii_result.status == "incomplete"
    business.assert_not_called()


def test_pii_check_runs_before_medium_business_confirmation():
    order = []
    def scan(text, **kwargs):
        order.append("pii")
        return GuardrailScanResult(original_text=text, sanitized_text=text, entities=[], has_sensitive_data=False)
    def business():
        order.append("business")
        return FileReviewResult(review_decision="needs_confirmation")
    document = ExtractedDocument("test", "hello", [ExtractedSegmentPayload("Page 1", "hello")], coverage_complete=True)
    result = review_original_document(document, None, SimpleNamespace(scan_text=scan), ["pii"], None, business_review=business)
    assert order == ["pii", "business"]
    assert result.review_decision == "needs_confirmation" and result.pii_result.status == "passed"


def test_switch_after_chat_preview_blocks_confirmation(chat):
    request = confirmation(preview(chat, file=False))
    SystemSettingService(chat.db).set_pii_config(PiiConfig(engine="privacy_filter"))
    with pytest.raises(ScanConfirmationError, match="configuration"):
        chat.service.confirm_message(request, "alice")
    chat.model.chat.assert_not_called()


def test_blocked_pii_file_cannot_be_overridden_by_business_confirmation(chat):
    chat.record.review_result_json = {"review_decision": "needs_confirmation", "pii_result": {"status": "blocked"}}
    chat.identity.decision = "needs_confirmation"
    chat.db.commit()
    with pytest.raises(GuardrailViolationError, match="PII"):
        preview(chat)
    chat.model.chat.assert_not_called()


def test_old_file_without_explicit_pii_proof_is_rejected(chat):
    chat.record.review_result_json = {"review_decision": "allow"}
    chat.db.commit()
    with pytest.raises(GuardrailViolationError, match="PII"):
        preview(chat)


def test_real_models_detect_bilingual_pii_without_network(monkeypatch):
    pytest.importorskip("en_core_web_sm")
    pytest.importorskip("zh_core_web_sm")
    def offline(*args, **kwargs):
        raise AssertionError("PII must not access the network")
    monkeypatch.setattr("socket.socket.connect", offline)
    scanner = PresidioScanner()
    text = "姓名：张三，邮箱 alice@example.com。My name is Jane Smith."
    found = scanner.scan(text, PiiConfig())
    assert {"张三", "alice@example.com", "Jane Smith"}.issubset({item["original"] for item in found})
    assert not any(item["original"] == "name" for item in found)
    assert all(text[item["start"]:item["end"]] == item["original"] for item in found)


def test_missing_models_are_not_downloaded(monkeypatch):
    import spacy
    monkeypatch.setattr(spacy, "load", Mock(side_effect=OSError("missing model")))
    with pytest.raises(RuntimeError, match="local models"):
        PresidioScanner().warmup()
