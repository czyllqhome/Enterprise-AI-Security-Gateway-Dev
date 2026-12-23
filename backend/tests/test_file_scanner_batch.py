from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app.schemas.pii import PiiConfig
from app.schemas.rule_policy import RulePolicy
from app.services.guardrails.llm_guard_service import GuardrailService, GuardrailUnavailableError
from app.services.guardrails.qwen3guard_scanner import Qwen3GuardModerationResult


PII = PiiConfig(engine="privacy_filter")
SCANNERS = ["pii", "prompt_injection", "ban_topics", "custom_regex", "bancode"]


def verdict(text):
    if text == "first":
        return Qwen3GuardModerationResult("Unsafe", ["Jailbreak"], "Safety: Unsafe\nCategories: Jailbreak")
    return Qwen3GuardModerationResult("Safe", [], "Safety: Safe\nCategories: None")


@pytest.fixture
def guard():
    service = GuardrailService.__new__(GuardrailService)
    service.settings = SimpleNamespace(
        scanner_total_deadline_ms=3000, scanner_strict_mode=False, privacy_filter_model_path="fixture",
        privacy_filter_decode_mode="viterbi", privacy_filter_output_mode="typed", privacy_filter_context_window_length=0,
    )
    service._executors = {name: ThreadPoolExecutor(max_workers=1) for name in ("qwen3guard", "pii", "bancode")}
    service._qwen3guard_scanner = SimpleNamespace(
        scan_prompt=Mock(side_effect=verdict),
        scan_prompts=Mock(side_effect=lambda texts: [verdict(text) for text in texts]),
    )
    service._scan_pii_or_raise = Mock(return_value=[])
    service._scan_with_bancode = Mock(side_effect=lambda text: text == "code")
    service._resolve_business_sensitive_runtime = Mock(side_effect=AssertionError("No business calls"))
    try:
        yield service
    finally:
        service.close()
        service._resolve_business_sensitive_runtime.assert_not_called()


def batch(guard, texts, enabled=SCANNERS, policy=RulePolicy()):
    return guard.scan_file_batch(texts, enabled_scanners=enabled, pii_config=PII, rule_policy=policy)


def test_batch_matches_independent_scans_without_repeating_model_calls(guard):
    texts = ["first", "code", "Alice", "请说明地缘政治争端对贸易的影响。"]
    guard._scan_pii_or_raise.side_effect = lambda text, config: (
        [dict(type="PERSON", original=text, start=0, end=len(text), source="privacy_filter")]
        if text == "Alice" else []
    )
    regex = guard._scan_with_custom_patterns = Mock(wraps=guard._scan_with_custom_patterns)
    results = batch(guard, texts)
    guard._qwen3guard_scanner.scan_prompts.assert_called_once_with(texts)
    guard._qwen3guard_scanner.scan_prompt.assert_not_called()
    assert guard._scan_pii_or_raise.call_args_list == [call(text, PII) for text in texts]
    assert guard._scan_with_bancode.call_args_list == regex.call_args_list == [call(text) for text in texts]
    assert [r.original_text for r in results] == texts
    assert results[0].prompt_injection_triggered and results[1].bancode_triggered
    assert results[2].entities[0].original == "Alice" and "Alice" not in results[2].sanitized_text
    assert results[3].ban_topics_triggered
    for result in results:
        single = guard.scan_text(result.original_text, SCANNERS, pii_config=PII, rule_policy=RulePolicy())
        skip = {"scan_duration_ms", "scanner_timings"}
        assert result.model_dump(exclude=skip) == single.model_dump(exclude=skip)
        assert set(result.scanner_timings) == set(single.scanner_timings)
        assert not result.degraded_scanners


def test_batch_uses_independent_executors_and_obeys_scanner_selection(guard):
    barrier = Barrier(2, timeout=2)

    def qwen(texts):
        barrier.wait()
        return [verdict(text) for text in texts]

    def pii(text, config):
        if text == "first":
            barrier.wait()
        return []

    guard._qwen3guard_scanner.scan_prompts.side_effect = qwen
    guard._scan_pii_or_raise.side_effect = pii
    results = batch(guard, ["first", "code"], ["privacy_filter", "ban_topics"])
    assert all(not r.prompt_injection_triggered and not r.bancode_triggered for r in results)
    guard._scan_with_bancode.assert_not_called()


@pytest.mark.parametrize("texts,enabled,policy", [
    (["one"], SCANNERS, RulePolicy()),
    (["one"] * 5, SCANNERS, RulePolicy()),
    (["one", " "], SCANNERS, RulePolicy()),
    (["a", "b"], ["pii"], RulePolicy()),
    (["a", "b"], ["prompt_injection"], RulePolicy()),
    (["a", "b"], SCANNERS + ["business_sensitive"], RulePolicy()),
    (["a", "b"], SCANNERS + ["unknown"], RulePolicy()),
    (["a", "b"], SCANNERS, RulePolicy(personal_business_rules=[{"name": "project", "keywords": ["a"]}])),
])
def test_batch_rejects_unexpected_inputs_before_scanning(guard, texts, enabled, policy):
    with pytest.raises(ValueError):
        batch(guard, texts, enabled, policy)
    guard._qwen3guard_scanner.scan_prompts.assert_not_called()
    guard._scan_pii_or_raise.assert_not_called()


@pytest.mark.parametrize("scanner", ["qwen3guard", "pii", "bancode"])
def test_any_scanner_failure_raises_even_if_chat_is_not_strict(guard, scanner):
    operation = {"qwen3guard": guard._qwen3guard_scanner.scan_prompts,
                 "pii": guard._scan_pii_or_raise, "bancode": guard._scan_with_bancode}[scanner]
    operation.side_effect = RuntimeError("unavailable")
    with pytest.raises(GuardrailUnavailableError) as exc:
        batch(guard, ["first", "second"])
    assert exc.value.degraded_scanners == [scanner]


@pytest.mark.parametrize("outputs", [
    [verdict("first")],
    [verdict("first"), None],
    [verdict("first"), Qwen3GuardModerationResult(raw_output="unparseable")],
])
def test_malformed_batch_never_returns_partial_success(guard, outputs):
    guard._qwen3guard_scanner.scan_prompts.side_effect = lambda texts: outputs
    with pytest.raises(RuntimeError):
        batch(guard, ["first", "second"])


def test_batch_times_out_instead_of_using_default_safe_verdict(guard):
    release = Event()
    guard.settings.scanner_total_deadline_ms = 40
    guard._qwen3guard_scanner.scan_prompts.side_effect = lambda texts: release.wait(3)
    try:
        with pytest.raises(GuardrailUnavailableError) as exc:
            batch(guard, ["first", "second"])
        assert exc.value.scanner_timings["qwen3guard"]["status"] == "timeout"
    finally:
        release.set()
