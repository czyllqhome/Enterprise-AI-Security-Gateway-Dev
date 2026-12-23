from __future__ import annotations

import logging
import re
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

from ...core.config import get_settings
from ...core.local_model_device import resolve_local_model_device
from ...core.model_cache import configure_local_model_cache
from .prompt_injection_detector import detect_prompt_injection_signals

logger = logging.getLogger(__name__)

try:
    from huggingface_hub import snapshot_download
except Exception:  # pragma: no cover
    snapshot_download = None

try:
    import torch
except Exception:  # pragma: no cover
    torch = None

try:
    from transformers import AutoModelForCausalLM, AutoTokenizer
except Exception:  # pragma: no cover
    AutoModelForCausalLM = None
    AutoTokenizer = None


SAFETY_PATTERN = re.compile(r"Safety:\s*(Safe|Unsafe|Controversial)", re.IGNORECASE)
CATEGORY_PATTERN = re.compile(
    r"(Violent|Non-violent Illegal Acts|Sexual Content or Sexual Acts|PII|Suicide & Self-Harm|"
    r"Unethical Acts|Politically Sensitive Topics|Copyright Violation|Jailbreak|None)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class Qwen3GuardModerationResult:
    safety_label: str = "Safe"
    categories: list[str] = field(default_factory=list)
    raw_output: str = ""


def _resolve_runtime_device(preference: str = "auto") -> str | None:
    if torch is None:
        return None
    normalized = (preference or "auto").strip().lower()
    if normalized == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("Qwen3Guard requires CUDA but torch.cuda.is_available() is false.")
        return "cuda"
    if normalized == "cpu":
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _resolve_input_device(model) -> str | None:
    embed_weight = getattr(getattr(model, "get_input_embeddings", lambda: None)(), "weight", None)
    embed_device = getattr(embed_weight, "device", None)
    if embed_device is not None and str(embed_device) != "meta":
        return str(embed_device)

    hf_device_map = getattr(model, "hf_device_map", None) or {}
    for mapped_device in hf_device_map.values():
        if isinstance(mapped_device, str) and mapped_device not in {"disk", "meta"}:
            return mapped_device

    model_device = getattr(model, "device", None)
    if model_device is not None and str(model_device) != "meta":
        return str(model_device)

    return _resolve_runtime_device()


def _policy_prefix(tokenizer, model):
    """Prefill only public template tokens, never a prefix derived from a user's data."""
    marker = "OFFICE_POLICY_BOUNDARY_4f325"
    template = tokenizer.apply_chat_template([{"role": "user", "content": marker}], tokenize=False)
    if template.count(marker) != 1:
        return None
    # The final token may merge with the first character of the variable input.
    ids = tokenizer(template.split(marker)[0], add_special_tokens=False).input_ids[:-1]
    if not 32 <= len(ids) <= 1024:
        return None
    prefix = torch.tensor([ids], dtype=torch.long)
    result = model(input_ids=prefix, attention_mask=torch.ones_like(prefix), use_cache=True, logits_to_keep=1)
    layers = tuple(result.past_key_values)
    if len(layers) != model.config.num_hidden_layers or any(
        k.ndim != 4 or k.shape != v.shape or k.size(0) != 1 or k.size(2) != len(ids)
        for k, v in layers
    ):
        return None
    return prefix[0], layers


def _independent_cache(policy, inputs):
    """Make disposable left-padded KV buffers. Generation mutates its cache in place."""
    from transformers.cache_utils import DynamicCache

    prefix, layers = policy
    ids, mask = inputs.input_ids, inputs.attention_mask
    length = prefix.numel()
    if ids.ndim != 2 or ids.shape != mask.shape or ids.size(1) <= length:
        return None
    pads = (ids.size(1) - mask.sum(dim=1)).tolist()
    for row, pad in enumerate(pads):
        if (pad < 0 or pad >= length or mask[row, :pad].any() or not (mask[row, pad:] == 1).all()
                or not torch.equal(ids[row, pad:pad + length], prefix)):
            return None

    def padded(tensor):
        batch = tensor.new_zeros((len(pads), *tensor.shape[1:]))
        for row, pad in enumerate(pads):
            # Positions are relative to the first non-padding token. Copy only
            # the part that fits inside the first 'length' padded positions.
            batch[row, :, pad:] = tensor[0, :, :length - pad]
        return batch

    cache = DynamicCache()
    for index, (keys, values) in enumerate(layers):
        cache.update(padded(keys), padded(values), index)
    return cache


@lru_cache(maxsize=2)
def _load_qwen3guard_artifacts(model_reference: str, device_preference: str = "auto"):
    tokenizer = AutoTokenizer.from_pretrained(
        model_reference,
        local_files_only=True,
        trust_remote_code=True,
    )
    model_kwargs = {
        "local_files_only": True,
        "trust_remote_code": True,
        "torch_dtype": "auto",
    }
    runtime_device = _resolve_runtime_device(device_preference)
    use_auto_device_map = find_spec("accelerate") is not None and runtime_device == "cuda"
    if use_auto_device_map:
        model_kwargs["device_map"] = "auto"
    else:
        if find_spec("accelerate") is None:
            logger.warning(
                "accelerate is unavailable; loading Qwen3Guard without device_map auto-placement. "
                "Install accelerate for improved startup and device placement."
            )
    model = AutoModelForCausalLM.from_pretrained(model_reference, **model_kwargs)
    if hasattr(model, "tie_weights"):
        model.tie_weights()
    if "device_map" not in model_kwargs and runtime_device is not None:
        model = model.to(runtime_device)
    if hasattr(model, "eval"):
        model.eval()
    return tokenizer, model


class Qwen3GuardScanner:
    def __init__(self) -> None:
        settings = get_settings()
        self.enabled = settings.qwen3guard_enabled
        self.model_name = settings.qwen3guard_model
        self.model_path = settings.qwen3guard_model_path.strip()
        self.device = resolve_local_model_device(
            settings.local_model_device,
            settings.qwen3guard_device,
            setting_name="QWEN3GUARD_DEVICE",
        )
        self.max_new_tokens = settings.qwen3guard_max_new_tokens
        self.local_model_cache_dir = configure_local_model_cache()
        self.model_reference = self._ensure_model_reference()
        self._policy_state = None

    def warmup(self) -> None:
        if not self.enabled:
            raise RuntimeError("Qwen3Guard scanner is disabled.")
        if AutoTokenizer is None or AutoModelForCausalLM is None:
            raise RuntimeError("transformers is unavailable for Qwen3Guard scanner.")
        _load_qwen3guard_artifacts(self.model_reference, self.device)
        result = self.scan_prompt("This is a scanner warmup check.")
        if self._parse_output(result.raw_output)[0] is None:
            raise RuntimeError("Qwen3Guard returned an invalid warmup verdict.")

    def scan_prompt(self, text: str) -> Qwen3GuardModerationResult:
        candidate = (text or "").strip()
        if not candidate or not self.enabled:
            return Qwen3GuardModerationResult()

        tokenizer, model = _load_qwen3guard_artifacts(self.model_reference, self.device)
        messages = [{"role": "user", "content": candidate}]
        rendered = tokenizer.apply_chat_template(messages, tokenize=False)
        input_device = _resolve_input_device(model)
        model_inputs = tokenizer([rendered], return_tensors="pt")
        if input_device is not None:
            model_inputs = model_inputs.to(input_device)
        inference_context = torch.inference_mode() if torch is not None else nullcontext()
        with inference_context:
            generated_ids = model.generate(
                **model_inputs,
                max_new_tokens=self.max_new_tokens,
                do_sample=False,
            )
        output_ids = generated_ids[0][len(model_inputs.input_ids[0]) :].tolist()
        raw_output = tokenizer.decode(output_ids, skip_special_tokens=True)
        safety_label, categories = self._parse_output(raw_output)
        return Qwen3GuardModerationResult(
            safety_label=safety_label or "Safe",
            categories=categories,
            raw_output=raw_output,
        )

    def _office_policy(self, tokenizer, model):
        config = getattr(model, "config", None)
        if (getattr(config, "model_type", None) != "qwen3" or model.training
                or not config.use_cache or getattr(config, "sliding_window", None)
                or _resolve_input_device(model) != "cpu"):
            return None
        state = self._policy_state
        if state is None or state[0] is not tokenizer or state[1] is not model:
            state = (tokenizer, model, _policy_prefix(tokenizer, model))
            self._policy_state = state
        return state[2]

    def warmup_office(self) -> int:
        tokenizer, model = _load_qwen3guard_artifacts(self.model_reference, self.device)
        with torch.inference_mode():
            policy = self._office_policy(tokenizer, model)
            return policy[0].numel() if policy is not None else 0

    def _office_cache(self, tokenizer, model, inputs):
        policy = self._office_policy(tokenizer, model)
        return _independent_cache(policy, inputs) if policy is not None else None

    def _generate_office(self, tokenizer, model, inputs):
        options = dict(max_new_tokens=self.max_new_tokens, do_sample=False)
        try:
            cache = self._office_cache(tokenizer, model, inputs)
            if cache is not None:
                # Keep the full inputs and mask. HF uses past length to select
                # the remaining input, and the full mask to compute positions.
                return model.generate(**inputs, **options, past_key_values=cache)
        except Exception:
            self._policy_state = (tokenizer, model, None)
            logger.warning("Office policy prefill unavailable. Retrying full prompts.")
        return model.generate(**inputs, **options)

    def scan_prompts(self, texts: list[str]) -> list[Qwen3GuardModerationResult]:
        """Moderate a caller-bounded batch of independent document windows."""
        if not texts:
            return []
        if not self.enabled:
            raise RuntimeError("Qwen3Guard scanner is disabled.")
        candidates = [(text or "").strip() for text in texts]
        if not all(candidates):
            raise ValueError("Qwen3Guard batches require nonempty prompts.")

        tokenizer, model = _load_qwen3guard_artifacts(self.model_reference, self.device)
        rendered = [
            tokenizer.apply_chat_template([{"role": "user", "content": text}], tokenize=False)
            for text in candidates
        ]
        # Pad the encodings locally. Enabling padding on the shared fast
        # tokenizer's backend can affect concurrent single-prompt calls.
        encoded = tokenizer(rendered, padding=False, truncation=False, return_attention_mask=True)
        model_inputs = tokenizer.pad(
            encoded, padding=True, padding_side="left", return_attention_mask=True, return_tensors="pt",
        )
        if len(model_inputs.input_ids) != len(texts) or len(model_inputs.attention_mask) != len(texts):
            raise RuntimeError("Qwen3Guard input count mismatch.")
        input_device = _resolve_input_device(model)
        if input_device is not None:
            model_inputs = model_inputs.to(input_device)
        with torch.inference_mode() if torch is not None else nullcontext():
            generated_ids = self._generate_office(tokenizer, model, model_inputs)
        if len(generated_ids) != len(texts):
            raise RuntimeError("Qwen3Guard output count mismatch.")

        results = []
        # Generation appends tokens after the padded width, including for
        # shorter inputs. Never decode any part of a user's prompt as a verdict.
        width = len(model_inputs.input_ids[0])
        for candidate, row in zip(candidates, generated_ids, strict=True):
            raw_output = tokenizer.decode(row[width:].tolist(), skip_special_tokens=True)
            safety_label, categories = self._parse_output(raw_output)
            if safety_label is None:
                raise RuntimeError("Qwen3Guard returned an invalid batch verdict.")
            # Batched CPU inference can move a borderline verdict between
            # Unsafe and Controversial. The distinction matters for topic
            # exceptions. Resolve it with the original unpadded input, and
            # also double-check injection signals even if the batch said Safe.
            signals = detect_prompt_injection_signals(candidate)
            if safety_label.casefold() == "controversial" or signals.strong or signals.supporting:
                checked = self.scan_prompt(candidate)
                if self._parse_output(checked.raw_output)[0] is None:
                    raise RuntimeError("Qwen3Guard returned an invalid individual verdict.")
                results.append(checked)
            else:
                results.append(Qwen3GuardModerationResult(safety_label, categories, raw_output))
        return results

    @property
    def runtime_device(self) -> str | None:
        _, model = _load_qwen3guard_artifacts(self.model_reference, self.device)
        return _resolve_input_device(model)

    def _ensure_model_reference(self) -> str:
        resolved_reference = self._resolve_existing_model_reference()
        if resolved_reference is not None:
            return resolved_reference

        if snapshot_download is None:
            raise RuntimeError("huggingface_hub is unavailable for Qwen3Guard model download.")

        download_target = self.local_model_cache_dir / "qwen3guard" / self.model_name.split("/")[-1]
        download_target.mkdir(parents=True, exist_ok=True)
        logger.info(
            "Qwen3Guard model not found locally; downloading snapshot. repo=%s target=%s",
            self.model_name,
            download_target,
        )
        snapshot_download(
            repo_id=self.model_name,
            cache_dir=str(self.local_model_cache_dir / "huggingface" / "hub"),
            local_dir=str(download_target),
            local_dir_use_symlinks=False,
        )
        if not (download_target / "config.json").exists():
            raise RuntimeError(f"Qwen3Guard download completed but config.json is missing in {download_target}")
        return str(download_target)

    def _resolve_existing_model_reference(self) -> str | None:
        if self.model_path:
            explicit_path = Path(self.model_path).expanduser().resolve()
            if (explicit_path / "config.json").exists():
                return str(explicit_path)

        model_leaf = self.model_name.split("/")[-1]
        direct_candidates = [
            self.local_model_cache_dir / model_leaf,
            self.local_model_cache_dir / "qwen3guard" / model_leaf,
        ]
        for candidate in direct_candidates:
            if (candidate / "config.json").exists():
                return str(candidate)

        hub_root = self.local_model_cache_dir / "huggingface" / "hub" / f"models--Qwen--{model_leaf}"
        snapshots_dir = hub_root / "snapshots"
        if snapshots_dir.exists():
            for snapshot in sorted(snapshots_dir.iterdir(), reverse=True):
                if snapshot.is_dir() and (snapshot / "config.json").exists():
                    return str(snapshot)

        return None

    @staticmethod
    def _parse_output(raw_output: str) -> tuple[str | None, list[str]]:
        normalized_categories: list[str] = []
        safety_match = SAFETY_PATTERN.search(raw_output or "")
        for category in CATEGORY_PATTERN.findall(raw_output or ""):
            normalized = category.strip()
            if normalized.lower() == "none":
                continue
            if normalized not in normalized_categories:
                normalized_categories.append(normalized)
        return (safety_match.group(1) if safety_match else None), normalized_categories
