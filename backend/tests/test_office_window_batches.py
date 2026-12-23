from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app.core.config import get_settings
from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.schemas.guardrail import GuardrailEntity, GuardrailScanResult
from app.services.original_file_review import review_original_document


def _scan(text, **kwargs):
    entities = []
    if "a@example.test" in text:
        start = text.index("a@example.test")
        entities.append(GuardrailEntity(
            type="EMAIL_ADDRESS", original="a@example.test", masked="a***@example.test",
            source="custom_regex", replacement="[EMAIL]", start=start, end=start + 14,
        ))
    return GuardrailScanResult(
        original_text=text, sanitized_text="", entities=entities, has_sensitive_data=bool(entities),
        prompt_injection_triggered=text == "unsafe",
    )


def _guard():
    return SimpleNamespace(
        scan_text=Mock(side_effect=_scan),
        scan_file_batch=Mock(side_effect=lambda texts, **kw: [_scan(t) for t in texts]),
    )


def _review(segments, guard, batch=True, checkpoints=None):
    document = ExtractedDocument("test", "", segments, coverage_complete=True)
    business = Mock()
    result = review_original_document(
        document, business, guard, ["privacy_filter", "custom_regex", "ban_topics", "prompt_injection"],
        None, batch_office=batch, checkpoints=checkpoints,
    )
    business.review.assert_not_called()
    return result


def test_batch_preserves_positions_mirrors_duplicates_and_late_hits():
    rows = [
        ExtractedSegmentPayload("Section 1 Header", "note a@example.test"),
        ExtractedSegmentPayload("word/header1.xml", "Email a@example.test", source_kind="package_xml"),
        ExtractedSegmentPayload("Paragraph 1", "note a@example.test"),
        ExtractedSegmentPayload("List!Row 1", "public", sheet_name="List", source_kind="table"),
        ExtractedSegmentPayload("List!Row 2", "to a@example.test", sheet_name="List", source_kind="table"),
        ExtractedSegmentPayload("Paragraph 2", "unsafe"),
        ExtractedSegmentPayload("Original filename", "a@example.test.docx"),
    ]
    guard = _guard()
    checkpoints = Mock()
    checkpoints.run.side_effect = lambda kind, loc, content, evaluate, *rest: evaluate()
    result = _review(rows, guard, checkpoints=checkpoints)
    baseline = _review(rows, _guard(), batch=False)
    assert result.model_dump() == baseline.model_dump()
    assert [f.location for f in result.pii_result.findings] == [
        "Section 1 Header", "Paragraph 1", "List!Row 2", "Original filename",
    ]
    assert result.hits[0].location == "Paragraph 2"
    assert [len(c.args[0]) for c in guard.scan_file_batch.call_args_list] == [3, 2]
    assert checkpoints.run.call_count == 5
    guard.scan_text.assert_not_called()


@pytest.mark.parametrize("fault", ["short", "swapped", "timeout", "degraded"])
def test_bad_batch_retries_single_windows_and_never_allows_incomplete_review(fault):
    def faulty(texts, **kwargs):
        if fault == "timeout":
            raise TimeoutError()
        results = [_scan(t) for t in texts]
        if fault == "short":
            return results[:-1]
        if fault == "swapped":
            return results[::-1]
        results[1].degraded_scanners = ["pii"]
        return results

    guard = _guard()
    guard.scan_file_batch.side_effect = faulty
    guard.scan_text.side_effect = [_scan("first"), TimeoutError()]
    rows = [ExtractedSegmentPayload("body", "first"), ExtractedSegmentPayload("xml", "last")]
    result = _review(rows, guard)
    assert guard.scan_text.call_count == 2
    assert result.review_decision == "unknown"
    assert result.failed_locations == ["xml"]


def test_chunk_limit_and_long_text_are_not_bypassed(monkeypatch):
    monkeypatch.setattr(get_settings(), "pii_file_max_chunks", 3)
    guard = _guard()
    rows = [ExtractedSegmentPayload("body", "正" * 2200), ExtractedSegmentPayload("header", "unsafe"),
            ExtractedSegmentPayload("footer", "last")]
    result = _review(rows, guard)
    guard.scan_file_batch.assert_not_called()
    assert [len(c.args[0]) for c in guard.scan_text.call_args_list] == [2000, 328, 6]
    assert result.review_decision == "block"
    assert result.failed_locations == ["Local PII scan chunk limit exceeded."]


@pytest.mark.parametrize("enabled,fail", [(True, False), (True, True), (False, False)])
def test_worker_prewarm_is_opt_in_and_never_consumes_a_job(monkeypatch, enabled, fail):
    from app.core import db
    from app.services import system_setting_service
    from app.services.guardrails import llm_guard_service
    from app.workers import file_review_worker as entry

    events = []
    worker = Mock()
    worker.settings.worker_prewarm_local_scanners = enabled
    worker.run_forever.side_effect = lambda: events.append("poll")
    scanner = Mock()

    def warmup(config):
        events.append("warmup")
        if fail:
            raise RuntimeError()

    scanner.warmup_pii.side_effect = warmup
    monkeypatch.setattr(entry, "configure_database", Mock())
    monkeypatch.setattr(entry, "FileReviewWorker", lambda: worker)
    monkeypatch.setattr(db, "SessionLocal", MagicMock())
    monkeypatch.setattr(system_setting_service, "SystemSettingService", Mock())
    monkeypatch.setattr(llm_guard_service, "get_guardrail_service", lambda: scanner)
    entry.main()
    assert events == (["warmup", "poll"] if enabled else ["poll"])
    worker.run_once.assert_not_called()
