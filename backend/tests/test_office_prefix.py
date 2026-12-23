from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import torch
from transformers import BatchEncoding, Qwen3Config, Qwen3ForCausalLM

from app.services.guardrails import qwen3guard_scanner as guard


class PublicTokenizer:
    def apply_chat_template(self, messages, tokenize):
        return "p" * 49 + messages[0]["content"] + "end"

    def __call__(self, text, **kwargs):
        assert text == "p" * 49
        return SimpleNamespace(input_ids=[2] * 49)


def prompts(first=7, second=8):
    return BatchEncoding({
        "input_ids": torch.tensor([[0] * 3 + [2] * 48 + [first], [2] * 48 + [second] * 4]),
        "attention_mask": torch.tensor([[0] * 3 + [1] * 49, [1] * 52]),
    })


@pytest.mark.parametrize("attention", ["eager", "sdpa"])
@torch.inference_mode()
def test_public_prefix_matches_complete_qwen_generation_with_padding(attention):
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(212)
        model = Qwen3ForCausalLM(Qwen3Config(
            hidden_size=32, intermediate_size=64, num_hidden_layers=2, num_attention_heads=4,
            num_key_value_heads=2, head_dim=8, vocab_size=64, sliding_window=None,
            attn_implementation=attention, pad_token_id=0, bos_token_id=1, eos_token_id=None,
        )).eval()
    tokenizer = PublicTokenizer()
    scanner = guard.Qwen3GuardScanner.__new__(guard.Qwen3GuardScanner)
    scanner._policy_state = None
    scanner.max_new_tokens = 5
    for inputs in [prompts(), prompts(11, 25)]:
        cache = scanner._office_cache(tokenizer, model, inputs)
        assert cache.get_seq_length() == 48
        original = scanner._policy_state[2][1][0][0].clone()
        expected = model.generate(**inputs, max_new_tokens=5, do_sample=False,
                                  output_logits=True, return_dict_in_generate=True)
        result = model.generate(**inputs, past_key_values=cache, max_new_tokens=5, do_sample=False,
                                output_logits=True, return_dict_in_generate=True)
        assert torch.equal(result.sequences, expected.sequences)
        torch.testing.assert_close(result.logits, expected.logits)
        assert cache.get_seq_length() > 48
        assert torch.equal(original, scanner._policy_state[2][1][0][0])
        assert torch.equal(scanner._generate_office(tokenizer, model, inputs), expected.sequences)
    for key in ("input_ids", "attention_mask"):
        inputs = prompts()
        inputs[key][0, 8] = 0
        assert scanner._office_cache(tokenizer, model, inputs) is None


def test_failed_cache_generation_retries_full_batch():
    scanner = guard.Qwen3GuardScanner.__new__(guard.Qwen3GuardScanner)
    scanner._office_cache = Mock(return_value=object())
    scanner.max_new_tokens = 48
    model = SimpleNamespace(generate=Mock(side_effect=[RuntimeError(), "full output"]))
    inputs = prompts()
    assert scanner._generate_office(PublicTokenizer(), model, inputs) == "full output"
    assert model.generate.call_count == 2
    assert model.generate.call_args.kwargs == dict(inputs, max_new_tokens=48, do_sample=False)
