"""Synthetic privacy regressions, including a real preview → confirmation round trip."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.core.logging import _omit_classifier_input
from app.schemas.messages import ChatConfirmRequest, ChatPreviewRequest
from app.schemas.pii import PiiConfig
from app.services.file_extraction_service import _is_pdf_timestamp
from app.services.guardrails.llm_guard_service import GuardrailService
from app.services.guardrails.privacy_filter_scanner import PrivacyFilterScanner
from scripts.benchmark_gateway_scenarios import DIALOGUES, replay_files
from test_chat_scan_performance import build_chat_service, create_chat_session, db_session


@pytest.fixture
def guard():
    with (patch.object(GuardrailService, "_build_bancode_scanner", return_value=None),
          patch.object(GuardrailService, "_build_qwen3guard_scanner", return_value=None),
          patch.object(GuardrailService, "_build_business_sensitive_scanner", return_value=None)):
        service = GuardrailService()
    try:
        yield service
    finally:
        service.close()


@pytest.mark.parametrize("case", DIALOGUES, ids=[row[0] for row in DIALOGUES])
def test_shared_regex_masks_exact_offsets_and_restores_business_prose(guard, case):
    _, _, _, text, expected = case
    result = guard.scan_text(text, enabled_scanners=["custom_regex"])
    assert [e.original for e in result.entities] == list(expected)
    assert all(e.original == text[e.start:e.end] and e.original not in result.sanitized_text for e in result.entities)
    assert guard.deanonymize_text(result.sanitized_text, [e.model_dump() for e in result.entities]) == text


def test_overlapping_detections_protect_both_ends_without_eating_adjacent_text(guard):
    value = "demoQA_part1.part2-part3"
    text = f"访问令牌：{value}，待作废。"
    start = text.index(value)
    guard._presidio_scanner.scan = Mock(return_value=[
        dict(start=start, end=start+12, type="ACCESS_TOKEN", source="presidio", original=value[:12]),
        dict(start=start+10, end=start+18, type="PERSON", source="presidio", original=value[10:18]),
    ])
    result = guard.scan_text(text, enabled_scanners=["pii", "custom_regex"])
    entity, = result.entities
    assert entity.original == value
    assert set(entity.sources) == {"presidio", "custom_regex"}
    assert result.sanitized_text == f"访问令牌：{entity.replacement}，待作废。"


def test_file_containers_check_real_text_before_business_review(guard):
    guard._presidio_scanner.scan = Mock(return_value=[])
    rows = list(replay_files(guard, PiiConfig(), ["pii", "custom_regex"], None))
    assert len(rows) == 5
    assert all(row["ok"] for row in rows), rows


def test_pdf_only_ignores_valid_machine_timestamps():
    assert _is_pdf_timestamp("creationDate", "D:20260207105923+08'00'")
    assert _is_pdf_timestamp("modDate", "D:20261222000000Z")
    assert not _is_pdf_timestamp("title", "D:20261222000000Z")
    assert not _is_pdf_timestamp("modDate", "D:20260230000000")
    assert not _is_pdf_timestamp("creationDate", "D:20260207105923 alice@example.org")


def test_opf_distinguishes_report_and_heading_from_personal_date():
    text = "03   回执核对\n统计期间为 2025-01-01 至 2025-12-31。出生日期为 2000-05-01。"
    spans = [SimpleNamespace(label="private_date", text=value, start=text.index(value),
                            end=text.index(value) + len(value))
             for value in ("03   回执核对", "2025-01-01", "2025-12-31", "2000-05-01")]
    hits = PrivacyFilterScanner()._extract_matches(text, SimpleNamespace(detected_spans=spans))
    assert [h["original"] for h in hits] == ["2000-05-01"]


def test_chinese_phone_probe_preserves_offsets_for_repeated_numbers():
    number = "138-0000-1234"
    text = f"  电话 {number}，复核 {number}"
    def redact(probe):
        return SimpleNamespace(detected_spans=[
            SimpleNamespace(label="private_phone", start=index, end=index + len(number), text=number)
            for index in (probe.index(number), probe.rindex(number))
        ])
    hits = PrivacyFilterScanner()._scan_chinese_context_probes(SimpleNamespace(redact=redact), text)
    assert [h["start"] for h in hits] == [text.index(number), text.rindex(number)]


def test_bancode_log_omits_classified_text_but_preserves_score():
    data = {"event": "Detected code in the text", "text": "lin.qa@example.org", "score": 1.0}
    assert _omit_classifier_input(None, "warning", data) == {"event": data["event"], "score": 1.0}


def test_confirmed_messages_use_distinct_placeholders_across_turns(guard, db_session, monkeypatch):
    session = create_chat_session(db_session)
    service = build_chat_service(db_session, guard)
    service.setting_service.set_enabled_scanners(["custom_regex"])
    client = Mock()
    client.chat.side_effect = lambda messages, model: messages[-1]["content"]
    monkeypatch.setattr("app.services.chat_service.get_llm_client", lambda *args, **kwargs: client)
    previews = []
    for text in ("请将培训通知发至 first.qa@example.org。", "请改发至 second.qa@example.org。"):
        preview = service.preview_message(ChatPreviewRequest(session_id=session.id, message=text), "alice")
        assert preview.status == "needs_confirmation"
        previews.append(preview.sanitized_message)
        response = service.confirm_message(ChatConfirmRequest.model_validate(preview.model_dump()), username="alice")
        assert response.assistant_message.sanitized_content == text
        assert response.user_message.used_content == preview.sanitized_message
    assert previews[0].split("[")[1] != previews[1].split("[")[1]
    messages = client.chat.call_args.args[0]
    assert [m["content"] for m in messages if m["role"] == "user"] == previews
    assert "example.org" not in str(messages)
