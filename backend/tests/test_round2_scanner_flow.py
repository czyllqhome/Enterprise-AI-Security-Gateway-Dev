"""Regression checks for in-app chat and attachment findings from round two."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.core.config import Settings
from app.schemas.file_review import FileReviewHit, FileReviewResult
from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.schemas.guardrail import GuardrailEntity, GuardrailScanResult
from app.schemas.pii import PiiConfig
from app.services.guardrails.business_sensitive_scanner import BusinessSensitiveResult
from app.services.guardrails.llm_guard_service import GuardrailService, GuardrailUnavailableError
from app.services.original_file_review import review_local_segments
from app.services.file_review_scanner import annotate_procurement_price


@pytest.fixture
def guard():
    service = GuardrailService.__new__(GuardrailService)
    service.settings = Settings(_env_file=None)
    service._executors = {name: ThreadPoolExecutor(max_workers=1)
                          for name in ("pii", "business_sensitive", "bancode")}
    service._scan_business_sensitive_or_raise = Mock(return_value=BusinessSensitiveResult())
    service._resolve_business_sensitive_runtime = Mock(return_value=SimpleNamespace(provider="openrouter"))
    yield service
    service.close()


def test_remote_business_uses_exact_masked_text_with_both_sources(guard):
    email = "first.qa@example.org"
    text = f"{email} 请联系 138-0000-1234，投标底价为 4900 元。"
    guard._scan_pii_or_raise = Mock(return_value=[
        dict(type="EMAIL_ADDRESS", original=email, start=0, end=len(email), source="privacy_filter")
    ])
    result = guard.scan_text(text, enabled_scanners=["pii", "custom_regex", "business_sensitive"],
                             reserved_placeholders={"[REDACTED_EMAIL_ADDRESS_1]"})
    sent = guard._scan_business_sensitive_or_raise.call_args.args[0]
    assert sent == result.sanitized_text
    assert email not in sent and "138-0000-1234" not in sent
    assert "[REDACTED_EMAIL_ADDRESS_2]" in sent and "投标底价为 4900 元" in sent
    assert result.scanner_timings["business_sensitive"]["status"] == "ok"


def test_local_block_prevents_remote_business_call(guard):
    guard._scan_with_bancode = Mock(return_value=True)
    result = guard.scan_text("def total(a, b): return a + b", enabled_scanners=["bancode", "business_sensitive"])
    assert result.bancode_triggered and result.blocked_reason
    assert result.scanner_timings["business_sensitive"]["status"] == "skipped"
    assert not result.degraded_scanners
    guard._scan_business_sensitive_or_raise.assert_not_called()


@pytest.mark.parametrize("strict", [True, False])
def test_pii_failure_never_falls_back_to_unmasked_business_request(guard, strict):
    guard._scan_pii_or_raise = Mock(side_effect=RuntimeError("unavailable"))
    def scan():
        return guard.scan_text("test@example.org", enabled_scanners=["pii", "business_sensitive"], strict_mode=strict)
    if strict:
        with pytest.raises(GuardrailUnavailableError):
            scan()
    else:
        result = scan()
        assert set(result.degraded_scanners) == {"pii", "business_sensitive"}
    guard._scan_business_sensitive_or_raise.assert_not_called()


def check_label(text, kind, original, location="Original filename", sources=()):
    start = text.index(original)
    entity = GuardrailEntity(type=kind, original=original, start=start, end=start + len(original),
                             source="privacy_filter", sources=list(sources), masked="***", replacement="[MASKED]")
    scan = GuardrailScanResult(original_text=text, sanitized_text="[MASKED]", has_sensitive_data=True, entities=[entity])
    doc = ExtractedDocument("test", text, [ExtractedSegmentPayload(location, text)], coverage_complete=True)
    result = review_local_segments(doc, SimpleNamespace(scan_text=Mock(return_value=scan)), ["pii"], None,
                                   PiiConfig(engine="privacy_filter"), None)
    return result.pii_result.status


def test_series_label_exception_is_limited_to_the_filename_and_opf_span():
    text = "R2QA-F03-设备归还通知.pdf"
    assert check_label(text, "ACCOUNT_NUMBER", "R2QA-F03") == "passed"
    assert check_label(text, "ACCOUNT_NUMBER", "R2QA-F03", "Page 1") == "blocked"
    assert check_label(text, "ACCOUNT_NUMBER", "R2QA-F03", sources=["custom_regex"]) == "blocked"
    for name in ["R2QA-F04-设备归还登记回执.pdf", "OPS-A07-采购会议纪要.docx"]:
        assert check_label(name, "PRIVATE_DATE", name) == "passed"


@pytest.mark.parametrize("text,kind,original", [
    ("OPS-A07-1988-03-07-设备通知.pdf", "PRIVATE_DATE", "1988-03-07"),
    ("OPS-A07-员工生日通知.pdf", "PRIVATE_DATE", "OPS-A07-员工生日通知.pdf"),
    ("OPS-A07-账号变更通知.pdf", "ACCOUNT_NUMBER", "OPS-A07"),
    ("OPS-A07-6222000000000000-归还通知.pdf", "ACCOUNT_NUMBER", "6222000000000000"),
    ("OPS-A07-hr.qa@example.org-登记回执.pdf", "EMAIL_ADDRESS", "hr.qa@example.org"),
    ("OPS-A07-张三归还通知.pdf", "PERSON", "张三"),
    ("OPS-A07-归还通知.pdf", "SECRET", "OPS-A07"),
])
def test_series_labels_do_not_clear_sensitive_filenames(text, kind, original):
    assert check_label(text, kind, original) == "blocked"


@pytest.mark.parametrize("quote,source,expected", [
    ("内部采购预算上限为人民币 280 万元", "内部采购预算上限为人民币280万元。", True),
    ("最终授权底价为每台 4,900 元", "最终授权底价为\n每台 4,900 元", True),
    ("目标成交总价为 245 万元", "目标成交总价为 246 万元", False),
    ("谈判策略", "采购预算上限为人民币280万元", False),
    ("投标底价：____元", "投标底价：____元", False),
    ("违约金为 5000 元", "违约金为 5000 元", False),
    ("赔付上限为 5000 元", "赔付上限为 5000 元", False),
])
def test_file_pricing_annotation_requires_corresponding_evidence(quote, source, expected):
    review = FileReviewResult(
        review_decision="block", risk_level="high", contains_business_sensitive=True, categories=["commercial_plan"],
        hits=[FileReviewHit(category="commercial_plan", risk_level="high", matched_text=quote)],
    )
    doc = ExtractedDocument("test", source, [ExtractedSegmentPayload("Page 1", source)])
    result = annotate_procurement_price(review, doc)
    assert result.review_decision == "block" and result.risk_level == "high"
    assert ("pricing" in result.categories) == expected
    if expected:
        assert result.hits[-1].matched_text in source and result.hits[-1].location == "Page 1"
    assert annotate_procurement_price(result, doc) == result
