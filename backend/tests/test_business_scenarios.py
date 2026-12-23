import io
import json
from types import SimpleNamespace

import pytest

from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.schemas.rule_policy import BUSINESS_SENSITIVE_CATEGORIES, RulePolicy
from app.services.file_review_scanner import FileReviewScanner, annotate_procurement_price
from app.services.guardrails.business_sensitive_scanner import (
    BusinessSensitiveRuntimeConfig,
    BusinessSensitiveScanner,
    ModelGenerateResponse,
)


QUOTE = "Internal unit price: USD 8,400"
VERDICT = {
    "contains_business_sensitive": True, "risk_level": "medium", "summary": QUOTE, "confidence": 0.93,
    "categories": [{"name": "pricing", "matched_text": "USD 8,400", "reason": "Confidential unit price"}],
}
RUNTIME = BusinessSensitiveRuntimeConfig(provider="ollama", model="test", base_url="http://127.0.0.1:11434")


def test_ollama_requests_required_evidence_without_logging_quote(monkeypatch, caplog):
    def generate(req, timeout):
        schema = json.loads(req.data)["format"]
        assert "categories" in schema["required"]
        ref = schema["properties"]["categories"]["items"]["$ref"].split("/")[-1]
        assert set(schema["$defs"][ref]["required"]) == {"name", "matched_text", "reason"}
        return io.BytesIO(json.dumps({"response": json.dumps(VERDICT)}).encode())

    monkeypatch.setattr("app.services.guardrails.business_sensitive_scanner.request.urlopen", generate)
    scanner = BusinessSensitiveScanner()
    scanner.enabled = True
    result = scanner.scan_or_raise(QUOTE, runtime=RUNTIME)
    assert result.categories[0].matched_text == "USD 8,400"
    assert "8,400" not in caplog.text


def test_ollama_enforces_active_builtin_categories_per_policy():
    scanner = BusinessSensitiveScanner()
    limited = BusinessSensitiveRuntimeConfig(
        provider="ollama", model=RUNTIME.model, base_url=RUNTIME.base_url, disabled_categories=("pricing",),
    )
    def categories(runtime):
        schema = scanner._get_client(runtime).schema
        return schema["$defs"]["BusinessEvidence"]["properties"]["name"]["enum"]

    assert "pricing" in categories(RUNTIME)
    assert "pricing" not in categories(limited)
    assert "pricing" in categories(RUNTIME)


@pytest.mark.parametrize("verdict", [
    {}, {"risk_level": "low"}, {**VERDICT, "categories": []},
    {**VERDICT, "contains_business_sensitive": False},
    {**VERDICT, "categories": [], "contains_business_sensitive": False},
    {**VERDICT, "contains_business_sensitive": "true"},
    {**VERDICT, "confidence": 2}, {**VERDICT, "summary": "  "},
    {**VERDICT, "categories": [{"name": "pricing", "matched_text": "USD 8,400"}]},
    {**VERDICT, "categories": [{"name": "pricing", "matched_text": "USD 9,500", "reason": "Quote"}]},
])
def test_invalid_model_verdict_cannot_be_mistaken_for_clean_chat(verdict, monkeypatch, caplog):
    scanner = BusinessSensitiveScanner()
    scanner.enabled = True
    client = SimpleNamespace(generate=lambda _: ModelGenerateResponse(json.dumps(verdict), "test"))
    monkeypatch.setattr(scanner, "_get_client", lambda _: client)
    with pytest.raises(ValueError) as exc:
        scanner.scan_or_raise(QUOTE, runtime=RUNTIME)
    assert "8,400" not in str(exc.value) + caplog.text


def file_scanner(generate):
    scanner = FileReviewScanner.__new__(FileReviewScanner)
    scanner.enabled = True
    scanner.model = "test"
    scanner.client = SimpleNamespace(generate=generate)
    scanner.chunk_char_limit = 1000
    scanner.chunk_overlap_chars = 0
    return scanner


@pytest.mark.parametrize(("risk", "decision"), [("medium", "unknown"), ("high", "block")])
def test_failed_page_never_offers_confirmation(risk, decision):
    def generate(prompt):
        if "Page 2" in prompt:
            raise TimeoutError()
        return ModelGenerateResponse(json.dumps({**VERDICT, "risk_level": risk}), "test")

    document = ExtractedDocument("", "", [
        ExtractedSegmentPayload("Page 1", QUOTE.ljust(1000, ".")),
        ExtractedSegmentPayload("Page 2", "Confidential annex"),
    ])
    result = file_scanner(generate).review(document)
    assert result.review_decision == decision
    assert result.reviewed_chunks == 1 and result.failed_locations == ["Page 2"]
    assert result.categories == ["pricing"]


def test_partial_category_evidence_does_not_authorize_confirmation():
    extra = {"name": "contract_terms", "matched_text": "invented payment terms", "reason": "Penalty"}
    verdict = {**VERDICT, "categories": [*VERDICT["categories"], extra]}
    scanner = file_scanner(lambda _: ModelGenerateResponse(json.dumps(verdict), "test"))
    result = scanner.review(ExtractedDocument("", QUOTE, [ExtractedSegmentPayload("Page 1", QUOTE)]))
    assert result.review_decision == "unknown"
    assert result.reviewed_chunks == 0 and result.failed_locations == ["Page 1"]
    assert result.categories == ["pricing"]


def test_chunk_limit_includes_inserted_row_separators():
    rows = [ExtractedSegmentPayload("Sheet 1", f"{index:04d}") for index in range(250)]
    chunks = file_scanner(None)._build_review_chunks(rows)
    assert all(len(chunk["text"]) <= 1000 for chunk in chunks)
    assert "\n".join(chunk["text"] for chunk in chunks).splitlines() == [row.text for row in rows]


def test_disabled_business_type_excluded_from_segment_and_direct_review():
    def generate(prompt):
        assert "- pricing:" not in prompt
        return ModelGenerateResponse(json.dumps(VERDICT), "test")

    scanner = file_scanner(generate)
    scanner.disabled_business_categories = ("pricing",)
    document = ExtractedDocument("", QUOTE, [ExtractedSegmentPayload("Page 1", QUOTE)])
    scanner.runtime = RUNTIME
    scanner.business_scanner = SimpleNamespace(scan_file_or_raise=lambda **kwargs: BusinessSensitiveScanner()._parse_result(
        ModelGenerateResponse(json.dumps(VERDICT), "test"),
    ))
    for result in [scanner.review(document), scanner.review_file(filename="test.pdf", mime_type="application/pdf", content=b"pdf")]:
        assert result.review_decision == "allow"
        assert not result.categories and not result.hits and QUOTE not in result.summary


def test_all_builtin_types_disabled_avoid_remote_file_review_without_ignoring_incomplete_input(monkeypatch):
    def must_not_contact_model(*args):
        raise AssertionError("Should not need a model runtime")
    monkeypatch.setattr(BusinessSensitiveScanner, "resolve_runtime_config", must_not_contact_model)
    scanner = FileReviewScanner(rule_policy=RulePolicy(disabled_business_categories=BUSINESS_SENSITIVE_CATEGORIES))
    scanner.enabled = True
    assert not scanner.supports_direct_file_review("application/pdf")
    assert scanner.review(ExtractedDocument("", "", [])).review_decision == "unknown"
    result = scanner.review(ExtractedDocument("", QUOTE, [ExtractedSegmentPayload("Page 1", QUOTE)]))
    assert result.review_decision == "allow" and not result.model


@pytest.mark.parametrize(("context", "include_plan", "label"), [
    ("内部会议纪要", True, "commercial_plan"),
    ("买方与卖方签署的供货协议", True, "contract_terms"),
    ("内部会议纪要", False, "contract_terms"),
])
def test_internal_escalation_label_never_downgrades_risk(context, include_plan, label):
    approval = "竞标超出授权时须报请管理层审批"
    categories = [{"name": "contract_terms", "matched_text": approval, "reason": "Approval"}]
    if include_plan:
        categories.append({"name": "commercial_plan", "matched_text": "标前议价策略", "reason": "Plan"})
    verdict = {**VERDICT, "risk_level": "high", "categories": categories}
    scanner = file_scanner(lambda _: ModelGenerateResponse(json.dumps(verdict), "test"))
    text = f"{context}\n标前议价策略\n{approval}"
    result = scanner.review(ExtractedDocument("", text, [ExtractedSegmentPayload("Page 1", text)]))
    assert result.review_decision == "block" and result.risk_level == "high"
    assert result.hits[0].category == label and result.hits[0].matched_text == approval
    assert not result.failed_locations


@pytest.mark.parametrize(("text", "evidence", "expected"), [
    ("投标底价为每套五千元，未经经理批准不得继续降价。",
     [("pricing", "投标底价为每套五千元")], {"pricing", "commercial_plan"}),
    ("项目竞标底价为三万元，\n首轮报价为六万元，须经主管授权方可调整报价。",
     [("pricing", "三万元"), ("pricing", "首轮报价为六万元")], {"pricing", "commercial_plan"}),
    ("内部成本每件五元，对外报价每件八元，仅限审批使用。",
     [("pricing", "每件五元"), ("pricing", "每件八元")], {"pricing"}),
    ("投标底价为每套五千元。另一项目未经批准不得降价。",
     [("pricing", "五千元")], {"pricing"}),
    ("供货协议约定验收后十五天付款，逾期按货款的千分之三收取违约金。",
     [("contract_terms", "验收后十五天付款"), ("pricing", "千分之三")], {"contract_terms"}),
    ("验收后三十日内付清货款，每逾期一天按货款的千分之二收取违约金。",
     [("contract_terms", "收取违约金"), ("pricing", "验收后三十日内付清货款")], {"contract_terms"}),
    ("合同约定逾期支付违约金，另按采购量给予三个百分点的折扣。",
     [("contract_terms", "逾期支付违约金"), ("pricing", "三个百分点的折扣")], {"contract_terms", "pricing"}),
    ("单价为五十元，逾期交货承担违约金。",
     [("contract_terms", "逾期交货承担违约金"), ("pricing", "单价为五十元")], {"contract_terms", "pricing"}),
])
def test_bid_controls_and_penalty_rates_do_not_change_the_verdict(monkeypatch, text, evidence, expected):
    verdict = {**VERDICT, "risk_level": "high", "categories": [
        {"name": name, "matched_text": matched, "reason": "Test evidence"} for name, matched in evidence
    ]}
    scanner = BusinessSensitiveScanner()
    scanner.enabled = True
    document = ExtractedDocument("", text, [ExtractedSegmentPayload("Page 2", text)])
    reviewer = file_scanner(lambda _: ModelGenerateResponse(json.dumps(verdict), "test"))
    monkeypatch.setattr(scanner, "_get_client", lambda _: reviewer.client)
    result = scanner.scan_or_raise(text, runtime=RUNTIME)
    assert result.risk_level == "high" and result.contains_business_sensitive
    assert {item.name for item in result.categories} == expected
    assert all(item.matched_text in text for item in result.categories)
    review = reviewer.review(document)
    assert review.review_decision == "block" and not review.failed_locations
    assert set(review.categories) == expected
    assert all(hit.location == "Page 2" and hit.matched_text in text for hit in review.hits)


def test_direct_bid_annotations_require_local_evidence_and_respect_disabled_plan():
    text = "内部投标底价为 42,000 元，未经批准不得再降价。"
    document = ExtractedDocument("", text, [ExtractedSegmentPayload("Page 2", text)])
    scanner = file_scanner(None)
    verdict = BusinessSensitiveScanner()._parse_result(ModelGenerateResponse(json.dumps(VERDICT), "test"))
    review = scanner._business_result_to_file_result(verdict, location="document.pdf")
    review.hits[0].matched_text = "投标底价为 42,100 元"
    assert annotate_procurement_price(review, document) == review
    review.hits[0].matched_text = "投标底价为 42,000 元"
    assert annotate_procurement_price(review, document, ("commercial_plan",)) == review
    annotated = annotate_procurement_price(review, document)
    assert set(annotated.categories) == {"pricing", "commercial_plan"}
    assert annotated.hits[-1].location == "Page 2" and annotated.hits[-1].matched_text == "未经批准不得再降价"
    assert annotated.review_decision == "needs_confirmation"
    assert annotate_procurement_price(annotated, document) == annotated
