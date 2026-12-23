from types import SimpleNamespace
from unittest.mock import Mock
import re

from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.schemas.guardrail import GuardrailScanResult, GuardrailEntity
from app.schemas.rule_policy import RulePolicy
from app.services import original_file_review as review
from app.services.attachment_integrity import review_policy_hash


def _row(index, text, name="回执"):
    return ExtractedSegmentPayload(f"{name}!Row {index}", text, sheet_name=name, source_kind="table")


def _scan(text, **kwargs):
    entities = [
        GuardrailEntity(type="EMAIL_ADDRESS", original=m.group(), masked="***", replacement="[email]",
                        source="custom_regex", start=m.start(), end=m.end())
        for m in re.finditer(r"\w+@example\.test", text)
    ]
    return GuardrailScanResult(original_text=text, sanitized_text="", has_sensitive_data=bool(entities),
                               entities=entities)


def _run(segments, scan=_scan, **kwargs):
    guard = SimpleNamespace(scan_text=Mock(side_effect=scan))
    model = Mock()
    doc = ExtractedDocument("test", "", segments, coverage_complete=True)
    result = review.review_original_document(doc, model, guard, ["pii", "custom_regex"], None, **kwargs)
    model.review.assert_not_called()
    return result, [call.args[0] for call in guard.scan_text.call_args_list]


def test_last_row_and_hidden_sheet_are_scanned_with_exact_offsets():
    rows = [_row(i, f"{i} | 普通项目 | 待检查") for i in range(1, 162)]
    rows += [_row(162, "最后 | a@example.test"), _row(1, "另一张表 | b@example.test", "隐藏")]
    rows += [ExtractedSegmentPayload("xl/worksheets/sheet1.xml", "a@example.test", source_kind="package_xml")]
    result, calls = _run(rows)
    assert result.review_decision == "block"
    assert 0 < len(calls) <= 13
    assert calls[-2:] == ["另一张表 | b@example.test", "a@example.test"]
    assert [(x.location, x.start, x.end) for x in result.pii_result.findings] == [
        ("回执!Row 162", 5, 19), ("隐藏!Row 1", 7, 21)]
    assert "a@example.test" not in result.model_dump_json()


def test_long_cell_windows_and_user_terms_are_not_truncated_or_merged():
    policy = RulePolicy(personal_business_rules=[{"name": "代号", "keywords": ["星舟图册"], "enabled": True}])
    rows = [_row(1, "星舟"), _row(2, "图册"), _row(3, "x" * 1999 + "星舟图册 | end@example.test"),
            _row(4, "ab\n星舟图册"), _row(5, "键 | tail@example.test")]
    result, calls = _run(rows, rule_policy=policy)
    assert [hit.location for hit in result.hits] == ["回执!Row 3", "回执!Row 4"]
    assert [(f.location, f.start) for f in result.pii_result.findings] == [("回执!Row 3", 2006), ("回执!Row 5", 4)]
    assert len(calls) == 4


def test_identical_batches_reuse_local_result_and_retain_both_coordinates():
    rows = [_row(i, "a@example.test" if i in (1, 17) else "相同") for i in range(1, 33)]
    result, calls = _run(rows)
    assert len(calls) == 1
    assert [x.location for x in result.pii_result.findings] == ["回执!Row 1", "回执!Row 17"]


def test_only_numbered_identical_bodies_reuse_inference_with_original_coordinates():
    rows = [_row(1, "序号 | 回执")] + [_row(i + 1, f"{i} | a@example.test") for i in range(1, 161)]
    rows[20].text = "20 | b@example.test"
    rows[90].text = "0090 | a@example.test"
    rows.append(_row(162, "161 | 仅此一行"))
    policy = RulePolicy(custom_business_rules=[{"name": "唯一", "keywords": ["23 | a@", "仅此一行"]}])
    result, calls = _run(rows, rule_policy=policy)
    assert len(calls) < 8 and sum(text.count("a@example.test") for text in calls) < 10
    assert any("20 | b@example.test" in text and "0090" not in text for text in calls)
    assert any("0090 | a@example.test" in text for text in calls)
    assert {hit.location for hit in result.hits} == {"回执!Row 24", "回执!Row 124", "回执!Row 162"}
    assert result.pii_result.hit_count == 160
    for hit in result.pii_result.findings:
        text = rows[int(hit.location.split("!Row ")[1]) - 1].text
        assert text[hit.start:hit.end] in {"a@example.test", "b@example.test"}


def test_non_sequence_identifiers_keep_full_original_row_context():
    rows = [_row(1, "客户编号 | 地址"), _row(2, "1 | 同一地址"), _row(3, "2 | 同一地址")]
    assert list(review._scan_groups(rows))[0].content == "\n".join(row.text for row in rows)


def test_safety_verdict_keeps_block_and_identifies_reviewed_range():
    def scan(text, **kw):
        return GuardrailScanResult(original_text=text, sanitized_text="", has_sensitive_data=False,
                                   entities=[], prompt_injection_triggered=True)
    result, _ = _run([_row(3, "甲"), _row(4, "乙")], scan)
    assert result.review_decision == "block"
    assert [(hit.category, hit.location) for hit in result.hits] == [("safety:prompt_injection", "回执!Row 3–4")]


def test_cross_row_finding_does_not_reveal_or_misattribute_a_partial_match():
    def scan(text, **kwargs):
        return GuardrailScanResult(original_text=text, sanitized_text="", has_sensitive_data=True, entities=[
            GuardrailEntity(type="ADDRESS", original=text[2:6], masked="aa**bb", replacement="[address]",
                            source="privacy_filter", start=2, end=6)])
    result, _ = _run([_row(1, "xxa"), _row(2, "bbx")], scan)
    assert [(x.location, x.start, x.end, x.masked) for x in result.pii_result.findings] == [
        ("回执!Row 1", 2, 3, "***"), ("回执!Row 2", 0, 2, "***")]


def test_degraded_group_records_every_unverified_row_and_prevents_sending():
    def scan(text, **kw):
        return GuardrailScanResult(original_text=text, sanitized_text="", has_sensitive_data=False,
                                   entities=[], degraded_scanners=["pii"])
    rows = [_row(i, str(i)) for i in (1, 3, 19)]
    result, _ = _run(rows, scan)
    assert result.review_decision == "unknown"
    assert result.failed_locations == [r.location for r in rows]


def test_chunk_budget_does_not_allow_incomplete_spreadsheet(monkeypatch):
    monkeypatch.setattr(review, "get_settings", lambda: SimpleNamespace(pii_file_max_chunks=1))
    result, calls = _run([_row(i, str(i)) for i in range(1, 34)])
    assert len(calls) == 1
    assert result.review_decision == "unknown"
    assert "chunk limit" in result.failed_locations[0]


def test_office_checkpoints_expire_independently():
    before = review_policy_hash(["pii"])
    assert before == review_policy_hash(["pii"], mime_type="application/pdf")
    assert before != review_policy_hash(["pii"], mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
