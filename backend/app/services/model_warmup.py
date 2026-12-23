"""Synchronous startup barrier. Never claim a job or use a customer's data here."""
import logging
import os
from time import monotonic
from typing import Literal

from ..core.db import SessionLocal
from .file_ocr_service import warmup_ocr
from .guardrails.llm_guard_service import get_guardrail_service
from .local_ollama_warmup import warmup_local_ollama
from .system_setting_service import SystemSettingService

logger = logging.getLogger(__name__)


def warmup_local_models(*, role: Literal["api", "embedded", "worker"]) -> None:
    started = monotonic()
    stage = "policy"
    try:
        with SessionLocal() as db:
            policy = SystemSettingService(db)
            enabled = policy.get_enabled_scanners()
            pii = policy.get_pii_config()

        # Close the transaction before loading weights or waiting for inference.
        stage = "scanners"
        guard = get_guardrail_service()
        files = role != "api"
        guard.warmup_detectors(enabled, pii, include_files=files)
        logger.info("Local scanners ready role=%s ms=%d", role, (monotonic() - started) * 1000)
        if files:
            stage = "paddleocr"
            before = monotonic()
            warmup_ocr()
            logger.info("PaddleOCR ready role=%s ms=%d", role, (monotonic() - before) * 1000)

        # Ollama is shared by API and worker. Register file bindings in both so
        # a chat or title using the same model cannot reset its idle timeout.
        stage = "ollama"
        counts = warmup_local_ollama(include_chat=role != "worker", include_files=True)
        logger.info("Local Ollama warmup role=%s counts=%s", role, counts)
        if counts["failed"]:
            raise RuntimeError("Required local Ollama detector unavailable.")
    except Exception as exc:
        # Do not put provider responses, URLs, credentials or input into startup logs.
        raise RuntimeError(f"Local model warmup failed role={role} stage={stage} error={type(exc).__name__}") from None
    logger.info("Local model warmup complete role=%s pid=%d ms=%d", role, os.getpid(), (monotonic() - started) * 1000)
