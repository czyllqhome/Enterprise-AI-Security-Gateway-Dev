"""Warm only configured, installed loopback detector models. Never send application data."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from io import BytesIO
import json
import re

import httpx
from PIL import Image

from ..core.config import get_settings
from ..core.db import SessionLocal
from .system_setting_service import SystemSettingService


_Key = tuple[str, str]
# Replace the snapshot atomically. Ordinary chats must never opt unrelated models into residency.
_registered: frozenset[_Key] = frozenset()
_LOOPBACK = re.compile(r"(https?)://(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?", re.I | re.ASCII)


def _local_key(base_url: str, model: str) -> _Key | None:
    match = _LOOPBACK.fullmatch(base_url or "")
    if not match or not isinstance(model, str) or "cloud" in model.lower() or not re.fullmatch(
        r"[a-zA-Z0-9_][a-zA-Z0-9_./-]*(?::[a-zA-Z0-9_][a-zA-Z0-9_.-]*)?", model,
    ):
        return None
    scheme, host, port = match.groups()
    # Never rely on DNS or host-file resolution for localhost during warmup.
    host = "[::1]" if host == "[::1]" else "127.0.0.1"
    port_number = int(port or (443 if scheme.lower() == "https" else 80))
    if not 0 < port_number <= 65535:
        return None
    return f"{scheme.lower()}://{host}:{port_number}", model if ":" in model else model + ":latest"


def detector_keep_alive(base_url: str, model: str) -> dict[str, int]:
    """Shared Ollama requests must not revert a warmed detector to the server's idle timeout."""
    return {"keep_alive": -1} if _local_key(base_url, model) in _registered else {}


@dataclass(frozen=True)
class _Target:
    vision: bool = False
    optional: bool = False


def _configured_targets(include_chat: bool, include_files: bool) -> tuple[dict[_Key, _Target], int]:
    settings = get_settings()
    targets: dict[_Key, _Target] = {}
    skipped = 0
    with SessionLocal() as db:
        service = SystemSettingService(db)
        enabled = service.get_enabled_scanners()
        # FileReviewScanner uses the same business binding as chat but has its
        # own enable switch and only runs after the local PII gate.
        files = include_files and settings.file_review_enabled and "pii" in enabled
        chat = include_chat and "business_sensitive" in enabled
        business = None
        if (chat or files) and settings.business_sensitive_enabled and service.get_rule_policy().business_model_required:
            config = service.get_business_sensitive_config()
            if config["provider"] == "ollama":
                business = _local_key(settings.business_sensitive_ollama_url, config["model"])
        if business:
            targets[business] = _Target()
        else:
            skipped += 1
        if include_files:
            # ImageRecognitionService is independent of the file business switch.
            image = service.get_saved_image_recognition_config() if "pii" in enabled else None
            if (image and image.provider == "ollama"
                    and (key := _local_key(settings.file_review_vision_base_url, image.model))):
                # A saved OCR binding with no active filters may be kept ready if installed.
                # It must never downgrade a required business detector sharing the same model.
                optional = image.mode == "ocr" and all(level == "none" for level in image.thresholds.values())
                if not optional or key not in targets:
                    targets[key] = _Target(vision=image.mode != "ocr", optional=optional)
            else:
                skipped += 1
    return targets, skipped


def _json(client: httpx.Client, url: str, payload: dict | None = None) -> dict:
    with client.stream("POST" if payload else "GET", url, json=payload, timeout=120 if payload else 5) as response:
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_bytes():
            raw.extend(chunk)
            if len(raw) > 1024 * 1024:
                raise ValueError("Oversized Ollama response.")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("Invalid Ollama response.")
    return data


def _probe(client: httpx.Client, base: str, model: str, vision: bool) -> None:
    payload = {
        "model": model, "stream": False, "think": False, "keep_alive": -1,
        "options": {"temperature": 0, "num_predict": 1},
    }
    if vision:
        # A fixed synthetic image activates the visual encoder without opening a file.
        buffer = BytesIO()
        Image.new("RGB", (64, 64), "white").save(buffer, format="PNG")
        payload["messages"] = [{"role": "user", "content": "Name the color.",
                                "images": [base64.b64encode(buffer.getvalue()).decode("ascii")]}]
        path = "/api/chat"
    else:
        payload["prompt"] = "Reply OK."
        path = "/api/generate"
    result = _json(client, base + path, payload)
    # One-token generation normally ends with 'length'. An empty load-only response is insufficient.
    if (result.get("done") is not True or result.get("done_reason") not in {"stop", "length"}
            or _local_key(base, result.get("model")) != (base, model)
            or type(result.get("eval_count")) is not int or result["eval_count"] < 1):
        raise ValueError("Incomplete Ollama inference.")


def warmup_local_ollama(*, include_chat: bool, include_files: bool) -> dict[str, int]:
    """Run sequential startup probes. Report counts only, never upstream data or configuration."""
    global _registered
    counts = {"requested": 0, "warmed": 0, "skipped": 0, "failed": 0}
    _registered = frozenset()
    if not (include_chat or include_files):
        return counts
    try:
        targets, counts["skipped"] = _configured_targets(include_chat, include_files)
    except Exception:
        counts["failed"] = 1
        return counts
    if not targets:
        return counts
    counts["requested"] = len(targets)
    inventories = {}
    generated = set()
    resident = set()
    with httpx.Client(trust_env=False, follow_redirects=False, headers={"Accept-Encoding": "identity"}) as client:
        # An optional model must not be loaded last and evict a required detector.
        for (base, model), target in sorted(targets.items(), key=lambda pair: not pair[1].optional):
            try:
                if base not in inventories:
                    inventories[base] = _json(client, base + "/api/tags")["models"]
                entry = next(item for item in inventories[base]
                             if _local_key(base, item.get("model") or item.get("name")) == (base, model))
                if (any(item.get("remote_model") or item.get("remote_host")
                        for item in (entry, entry.get("details") or {}))
                        or any("cloud" in (entry.get(field) or "").lower() for field in ("name", "model"))):
                    counts["skipped"] += 1
                    continue
                _probe(client, base, model, target.vision)
                generated.add((base, model))
            except Exception:
                # A missing installation or an unavailable model must be visible to startup.
                # Never try a pull, another model, or an external provider.
                counts["skipped" if target.optional else "failed"] += 1
        # Checking only the generation responses misses eviction by a subsequent load.
        for base in {base for base, _ in generated}:
            try:
                models = _json(client, base + "/api/ps")["models"]
                resident.update({_local_key(base, item.get("model") or item.get("name")) for item in models})
            except Exception:
                continue
    for key in generated - resident:
        counts["skipped" if targets[key].optional else "failed"] += 1
    _registered = frozenset(generated & resident)
    counts["warmed"] = len(_registered)
    return counts
