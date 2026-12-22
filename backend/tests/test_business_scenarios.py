import io
import json
from types import SimpleNamespace

import pytest

from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.services.file_review_scanner import FileReviewScanner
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
