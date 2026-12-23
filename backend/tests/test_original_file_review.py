import re
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from app.schemas.file_review import FileReviewHit, FileReviewResult
from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.schemas.guardrail import GuardrailEntity, GuardrailScanResult
from app.schemas.rule_policy import RulePolicy
from app.schemas.pii import PiiConfig
from app.services.file_extraction_service import FileExtractionService
from app.services.file_review_scanner import FileReviewScanner
from app.services.file_review_service import FileReviewService
from app.services.original_file_review import review_original_document


def run_review(*, complete=True, private=False, failure=False, enabled=None):
    document = ExtractedDocument("test", "Public text", [ExtractedSegmentPayload("Page 1", "Public text")],
                                 coverage_complete=complete)
    scanner = FileReviewScanner.__new__(FileReviewScanner)
    scanner.review = Mock(return_value=FileReviewResult(review_decision="allow", total_chunks=1, reviewed_chunks=1))
    guard = SimpleNamespace(scan_text=Mock(return_value=GuardrailScanResult(
        original_text="Public text", sanitized_text="Public text", has_sensitive_data=private, entities=[],
    )))
    if failure:
        guard.scan_text.side_effect = RuntimeError("scanner unavailable")
    result = review_original_document(document, scanner, guard,
        ["pii", "custom_regex", "business_sensitive"] if enabled is None else enabled, None)
    return result, guard


def test_complete_original_requires_business_and_privacy_review():
    result, guard = run_review()
    assert result.review_decision == "allow"
    # The original-file layer evaluates degraded_scanners itself so definite
    # findings can still block while degraded clean scans remain unknown.
    assert guard.scan_text.call_args.kwargs["strict_mode"] is False
    assert guard.scan_text.call_args.kwargs["enabled_scanners"] == ["pii", "custom_regex"]


def test_privacy_finding_blocks_original_instead_of_sending_sanitized_text():
    result, _ = run_review(private=True)
    assert result.review_decision == "block"


def test_privacy_runtime_failure_is_unknown():
    result, _ = run_review(failure=True)
    assert result.review_decision == "unknown"
    assert result.failed_locations == ["Page 1"]


def test_incomplete_parser_cannot_produce_original_file_approval():
    result, _ = run_review(complete=False)
    assert result.review_decision == "unknown"


def test_disabled_privacy_checks_cannot_approve_original_file():
    result, guard = run_review(enabled=["business_sensitive"])
    assert result.review_decision == "unknown"
    guard.scan_text.assert_not_called()


def test_strict_privacy_mode_propagates_runtime_failure():
    from app.services.guardrails.llm_guard_service import GuardrailService
    service = GuardrailService.__new__(GuardrailService)
    service.get_scanner_availability = lambda **kw: {"pii": True}
    service._privacy_filter_scanner = SimpleNamespace(scan=Mock(side_effect=RuntimeError("offline")))
    with pytest.raises(RuntimeError, match="offline"):
        service.scan_text("text", enabled_scanners=["privacy_filter"], strict=True, pii_config=PiiConfig(engine="privacy_filter"))


def test_strict_moderation_rejects_unparseable_verdict():
    from app.services.guardrails.llm_guard_service import GuardrailService
    service = GuardrailService.__new__(GuardrailService)
    service.get_scanner_availability = lambda **kw: {"prompt_injection": True}
    service._qwen3guard_scanner = SimpleNamespace(
        scan_prompt=lambda _: SimpleNamespace(raw_output="broken", safety_label="Safe"),
        _parse_output=lambda _: (None, []),
    )
    with pytest.raises(RuntimeError, match="invalid verdict"):
        service.scan_text("text", enabled_scanners=["prompt_injection"], strict=True)


def _policy(enabled=True):
    return RulePolicy(custom_business_rules=[{"name": "项目代号", "keywords": ["星舟蓝图"], "enabled": enabled}])


def _document(*rows):
    return ExtractedDocument("test", "\n".join(rows),
        [ExtractedSegmentPayload(f"Paragraph {i}", row) for i, row in enumerate(rows, 1)], coverage_complete=True)


def _scan(text, **kwargs):
    entities = []
    for match in re.finditer(r"[ab]@example\.test", text):
        # Identical masks on purpose. Distinct original values must not collapse.
        entities.append(GuardrailEntity(type="EMAIL_ADDRESS", original=match.group(), masked="***@example.test",
            source="custom_regex", replacement="[EMAIL]", start=match.start(), end=match.end()))
    return GuardrailScanResult(original_text=text, sanitized_text="", has_sensitive_data=bool(entities), entities=entities)


def test_mixed_file_masks_terms_and_reuses_identical_windows_with_correct_positions():
    model = Mock()
    guard = SimpleNamespace(scan_text=Mock(side_effect=_scan))
    doc = _document("星舟蓝图", "a@example.test", "a@example.test")
    result = review_original_document(doc, model, guard, ["pii"], None, rule_policy=_policy())
    assert result.review_decision == "block" and result.pii_result.status == "blocked"
    assert result.hits[0].masked_text == "星***图" and result.hits[0].location == "Paragraph 1"
    assert result.categories == ["custom:项目代号"]
    assert [f.location for f in result.pii_result.findings] == ["Paragraph 2", "Paragraph 3"]
    assert "星舟蓝图" not in result.model_dump_json()
    assert guard.scan_text.call_count == 2
    model.review.assert_not_called()


def test_office_hidden_sheet_matches_remain_distinct_from_visible_rows_and_xml(tmp_path):
    from openpyxl import Workbook

    path = tmp_path / "agenda.xlsx"
    book = Workbook()
    book.active.title = "公开安排"
    book.active.append(["星舟蓝图", "a@example.test"])
    hidden = book.create_sheet("回执")
    hidden.sheet_state = "veryHidden"
    hidden.append(["星舟蓝图", "a@example.test"])
    hidden.append(["备注", "b@example.test"])
    hidden.row_dimensions[2].hidden = True
    book.save(path)
    doc = FileExtractionService().extract(path)
    model = Mock()
    guard = SimpleNamespace(scan_text=Mock(side_effect=_scan))
    result = review_original_document(doc, model, guard, ["pii"], None, rule_policy=_policy())
    assert result.review_decision == "block" and result.pii_result.hit_count == 3
    assert [item.location for item in result.pii_result.findings] == ["公开安排!Row 1", "回执!Row 1", "回执!Row 2"]
    assert [hit.location for hit in result.hits] == ["公开安排!Row 1", "回执!Row 1"]
    # Identical rows were scanned once, and the XML inventory was also checked.
    inputs = [call.args[0] for call in guard.scan_text.call_args_list]
    assert inputs.count("星舟蓝图 | a@example.test") == 1
    assert any("a@example.test" in text and "b@example.test" in text for text in inputs)
    model.review.assert_not_called()


def test_word_xml_only_revision_is_not_lost_when_ordinary_paragraphs_are_present(tmp_path):
    from docx import Document
    from docx.oxml import OxmlElement

    path = tmp_path / "agenda.docx"
    document = Document()
    document.add_paragraph("a@example.test")
    deletion = OxmlElement("w:del")
    run = OxmlElement("w:r")
    deleted_text = OxmlElement("w:delText")
    deleted_text.text = "星舟蓝图 a@example.test b@example.test"
    run.append(deleted_text)
    deletion.append(run)
    document.add_paragraph()._p.append(deletion)
    document.save(path)
    doc = FileExtractionService().extract(path)
    assert [s.location for s in doc.segments if "星舟蓝图" in s.text] == ["word/document.xml"]
    model = Mock()
    result = review_original_document(doc, model, SimpleNamespace(scan_text=_scan), ["pii"], None, rule_policy=_policy())
    assert result.review_decision == "block"
    assert [(hit.category, hit.location) for hit in result.hits] == [("custom:项目代号", "word/document.xml")]
    assert result.pii_result.hit_count == 3
    assert [item.location for item in result.pii_result.findings] == ["Paragraph 1", "word/document.xml", "word/document.xml"]
    assert not any(raw in result.model_dump_json() for raw in ("a@example.test", "b@example.test", "星舟蓝图"))
    model.review.assert_not_called()


@pytest.mark.parametrize("location", ["ppt/notesSlides/notesSlide1.xml", "docProps/core.xml", "word/comments.xml"])
def test_office_notes_and_metadata_are_independent_evidence_even_when_body_has_the_same_value(location):
    value = "星舟蓝图 a@example.test"
    doc = _document(value)
    doc.segments.append(ExtractedSegmentPayload(location, value, source_kind="package_xml"))
    result = review_original_document(doc, Mock(), SimpleNamespace(scan_text=_scan), ["pii"], None, rule_policy=_policy())
    assert [hit.location for hit in result.hits] == ["Paragraph 1", location]
    assert [item.location for item in result.pii_result.findings] == ["Paragraph 1", location]


def test_overlapping_windows_count_exact_span_once_without_merging_other_matches():
    text = "甲" * 1950 + "a@example.test" + "乙" * 70 + "a@example.test"
    guard = SimpleNamespace(scan_text=Mock(side_effect=_scan))
    result = review_original_document(_document(text), Mock(), guard, ["pii"], None)
    assert guard.scan_text.call_count == 2
    assert result.pii_result.hit_count == 2
    assert [(item.start, item.end) for item in result.pii_result.findings] == [(1950, 1964), (2034, 2048)]


@pytest.mark.parametrize("enabled", [True, False])
def test_personal_rule_on_hidden_office_content_is_independent_of_admin_rule(enabled):
    doc = _document("公开展览")
    doc.segments.append(ExtractedSegmentPayload("word/comments.xml", "星舟蓝图", source_kind="package_xml"))
    policy = RulePolicy(
        custom_business_rules=[{"name": "内部项目", "keywords": ["星舟蓝图"], "enabled": False}],
        personal_business_rules=[{"name": "个人·项目", "keywords": ["星舟蓝图"], "enabled": enabled}],
    )
    model = Mock(return_value=FileReviewResult(review_decision="allow"))
    result = review_original_document(doc, None, SimpleNamespace(scan_text=_scan), ["pii"], None,
                                      rule_policy=policy, business_review=model)
    assert result.review_decision == ("block" if enabled else "allow")
    assert [(hit.location, hit.category) for hit in result.hits] == (
        [("word/comments.xml", "custom:个人·项目")] if enabled else []
    )
    assert model.call_count == (0 if enabled else 1)


@pytest.mark.parametrize("enabled", [True, False])
def test_attachment_term_at_window_boundary_respects_rule_and_does_not_override_pii(enabled):
    model = Mock(return_value=FileReviewResult(review_decision="allow"))
    guard = SimpleNamespace(scan_text=_scan)
    result = review_original_document(_document("甲"*1999 + "星舟蓝图"), None, guard, ["pii"], None,
        rule_policy=_policy(enabled), business_review=model)
    assert result.review_decision == ("block" if enabled else "allow")
    assert result.pii_result.status == "passed"
    assert model.call_count == (0 if enabled else 1)
    result = review_original_document(_document("a@example.test"), None, guard, ["pii"], None,
        rule_policy=_policy(enabled), business_review=model)
    assert result.pii_result.status == "blocked" and result.review_decision == "block"
    assert model.call_count == (0 if enabled else 1)


def test_safety_hits_prevent_model_use_with_no_raw_excerpt():
    scan = _scan("abc")
    scan.bancode_triggered = True
    guard = SimpleNamespace(scan_text=Mock(return_value=scan))
    model = Mock()
    result = review_original_document(_document("abc"), model, guard, ["pii", "bancode"], None)
    assert result.review_decision == "block"
    assert [(h.category, h.location, h.masked_text) for h in result.hits] == [("safety:bancode", "Paragraph 1", "")]
    model.review.assert_not_called()


def test_masked_model_quote_requires_source_match_and_specific_location():
    doc = _document("通知", "目标采购价 56780 元", "通知")
    doc.segments.append(ExtractedSegmentPayload("word/document.xml", "目标采购价 56780 元", source_kind="package_xml"))
    review = FileReviewResult(hits=[FileReviewHit(category="pricing", risk_level="medium", location="Document",
        matched_text=text) for text in ("目标采购价56780元", "未找到的报价", "通知")])
    FileReviewService._locate_business_hits(review, doc)
    assert review.hits[0].location == "Paragraph 2" and review.hits[0].masked_text
    assert "56780" not in review.hits[0].masked_text
    assert review.hits[1].masked_text == ""
    assert review.hits[2].location == "Document"
