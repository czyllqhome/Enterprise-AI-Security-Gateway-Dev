from __future__ import annotations

import logging
import os
import re
import threading
import time
import hashlib
import json
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from importlib.util import find_spec
from pathlib import Path
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from ...core.config import DEFAULT_QWEN3GUARD_MODEL, get_settings
from ...core.model_cache import configure_local_model_cache
from ...schemas.guardrail import GuardrailEntity, GuardrailScanResult
from ..system_setting_service import INPUT_SCANNER_IDS, SystemSettingService
from ...schemas.pii import PII_RULES_VERSION, PiiConfig
from ...schemas.rule_policy import MODERATION_RULES_VERSION, PiiType, RulePolicy, Sensitivity, Topic
from .presidio_scanner import PresidioScanner, model_versions
from .business_sensitive_scanner import (
    BUSINESS_REDACTION, BusinessSensitiveResult, BusinessSensitiveRuntimeConfig, BusinessSensitiveScanner,
    filter_business_categories, match_custom_business, redact_custom_business,
)
from .chinese_patterns import CUSTOM_PATTERNS, REGEX_TRANSLATION
from .entity_normalizer import normalize_entities
from .privacy_filter_scanner import (
    PRIVACY_FILTER_SCANNER_NAME,
    PRIVACY_FILTER_SOURCE,
    PrivacyFilterScanner,
)
from .prompt_injection_detector import detect_prompt_injection_signals
from .qwen3guard_scanner import Qwen3GuardModerationResult, Qwen3GuardScanner
from .topic_detector import detect_topics, is_drug_health_question

logger = logging.getLogger(__name__)

LOCAL_MODEL_CACHE_ROOT = configure_local_model_cache()
_GUARDRAIL_SERVICE_LOCK = threading.Lock()
_GUARDRAIL_SERVICE_SINGLETON: "GuardrailService | None" = None


class GuardrailUnavailableError(RuntimeError):
    def __init__(self, degraded_scanners: list[str], scanner_timings: dict[str, dict[str, Any]]) -> None:
        self.degraded_scanners = degraded_scanners
        self.scanner_timings = scanner_timings
        super().__init__(f"Required scanners are unavailable: {', '.join(degraded_scanners)}")


@dataclass
class _ScanRun:
    """Per-request scanner values and timings under a single deadline."""

    started: float
    deadline: float
    values: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, dict[str, Any]] = field(default_factory=dict)
    degraded: list[str] = field(default_factory=list)

    @classmethod
    def start(cls, timeout_ms: int) -> _ScanRun:
        started = time.perf_counter()
        return cls(started, started + max(timeout_ms, 1) / 1000)

    def collect(self, tasks: dict[str, Future]) -> None:
        remaining = max(0.0, self.deadline - time.perf_counter())
        done, _ = wait(tasks.values(), timeout=remaining)
        for name, future in tasks.items():
            if future not in done:
                future.cancel()
                self.degraded.append(name)
                self.timings[name] = {
                    "status": "timeout", "queue_ms": 0.0, "execution_ms": 0.0,
                    "total_ms": round(remaining * 1000, 3), "error": "ScannerTimeout",
                }
                continue
            outcome = future.result()
            self.timings[name] = outcome["timing"]
            if outcome["error"] is not None:
                self.degraded.append(name)
            else:
                self.values[name] = outcome["value"]


try:
    from llm_guard.input_scanners import BanCode
    from llm_guard.input_scanners.ban_code import MODEL_SM as BANCODE_MODEL_SM
    from llm_guard.output_scanners.deanonymize import Deanonymize
    from llm_guard.vault import Vault
except Exception:  # pragma: no cover
    BanCode = None
    BANCODE_MODEL_SM = None
    Deanonymize = None
    Vault = None


PROXY_ENV_VARS = [
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "GIT_HTTP_PROXY",
    "GIT_HTTPS_PROXY",
]
HUGGINGFACE_OFFLINE_ENV_VARS = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
}

SOURCE_CODE_FENCE_RE = re.compile(r"```[\w+-]*\s*\n[\s\S]+?\n```", re.MULTILINE)
SOURCE_CODE_LINE_PATTERNS = [
    re.compile(r"^\s*(def|class|import|from)\s+\w+", re.MULTILINE),
    re.compile(r"^\s*return\s+.+", re.MULTILINE),
    re.compile(r"^\s*self\.\w+\s*=\s*.+", re.MULTILINE),
    re.compile(r"^\s*(const|let|var|function)\s+\w+", re.MULTILINE),
    re.compile(r"^\s*(public|private|protected|static)\s+\w+", re.MULTILINE),
    re.compile(r"^\s*if\s*\(.+\)\s*\{", re.MULTILINE),
    re.compile(r"^\s*\w+\s*=\s*['\"{\[].+", re.MULTILINE),
]
# Short declarations can occur after prose. English words such as "return",
# "import" and "class" alone need corroboration from the classifier.
SOURCE_CODE_DECLARATION_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:(?:def|function)\s+\w+\s*\(|"
    r"(?:const|let|var)\s+\w+\s*=|self\.\w+\s*=|"
    r"class\s+\w+(?:\([^()\n]*\))?\s*(?:\{|:[ \t]*(?:$|pass\b|def\b|\w+\s*=)))|"
    r"(?:^|[`：:;])\s*(?:from\s+[\w.]+\s+import\s+[\w*]+|import\s+[\w.]+\s+as\s+\w+)",
    re.MULTILINE,
)
SOURCE_CODE_INLINE_RE = re.compile(r"=>|`\s*(?:def|class|import|from)\b")
SOURCE_CODE_CONTEXT_RE = re.compile(
    r"```|`\s*(?:def|class|import|from)\b|^\s*(?:def|class|import|from|const|let|var|function)\b|"
    r"=>|;\s*$|\b(?:class|import|return)\s+\w+|^\s*return\b|^\s*self\.\w+\s*=.+|^\s*\w+\s*=\s*['\"{\[].+",
    re.MULTILINE,
)
BUSINESS_ANCHOR_RE = re.compile(
    r"\b("
    r"customer|customers|client|clients|account|accounts|prospect|prospects|lead|leads|"
    r"quotation|quote|quoted|pricing|price|discount|budget|cost|tender|bid|bidding|"
    r"contract|payment terms|delivery terms|sales strategy|procurement|vendor|supplier|"
    r"crm|pipeline|deal desk|commercial approval|commercial plan|customer list|client list|"
    r"procurement intent|bid proposal|internal product code|unpublished parameters|"
    r"pricing approval|discount approval|commercial decision"
    r")\b|"
    r"(客户|客户名单|联系人|采购意向|投标|招标|报价|折扣|预算|成本|合同|付款条件|交付条件|"
    r"销售策略|商务决策|内部产品编号|料号|未公开参数)",
    re.IGNORECASE,
)
PERSONAL_PROFILE_CONTEXT_RE = re.compile(
    r"\b("
    r"resume|cv|curriculum vitae|profile|bio|biography|personal profile|contact card|"
    r"organize these contacts|organize my contacts|make me an? easy resume|make me a resume|"
    r"my name is|my id is|my phone number is|email is|about me|"
    r"personal resume|personal contact summary|personal details|my profile|my contact info"
    r")\b|"
    r"(简历|个人简历|个人资料|个人信息|联系方式|帮我写简历|生成简历|我的姓名是|"
    r"我的身份证是|我的手机号是|我的邮箱是)",
    re.IGNORECASE,
)
PERSONAL_PII_ENTITY_TYPES = {
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "CN_MOBILE_NUMBER",
    "CHINESE_ID",
    "CN_ID_CARD",
    "ADDRESS",
    "BANK_CARD",
    "CREDIT_CARD",
    "CREDIT_CARD_RE",
    "US_SSN",
    "US_SSN_RE",
}
PII_ONLY_EXEMPT_BUSINESS_CATEGORIES = {"customer_data", "commercial_plan"}
# Deliberately omit credentials and secrets. They are not optional PII categories.
PII_TYPE_IDS: dict[str, PiiType] = {
    "PERSON": "person",
    "PHONE_NUMBER": "phone", "CN_MOBILE_NUMBER": "phone",
    "EMAIL_ADDRESS": "email",
    "ADDRESS": "address", "LOCATION": "address",
    "CHINESE_ID": "id_card", "CN_ID_CARD": "id_card", "US_SSN": "id_card",
    "BANK_CARD": "bank_account", "CREDIT_CARD": "bank_account", "ACCOUNT_NUMBER": "bank_account",
    "IP_ADDRESS": "ip_address", "IPV4_ADDRESS": "ip_address", "IPV6_ADDRESS": "ip_address",
    "PRIVATE_URL": "private_url", "PRIVATE_DATE": "private_date",
}
TOPIC_IDS: dict[str, Topic] = {
    "self-harm": "self_harm",
    "weapons": "weapons",
    "illegal violent guidance": "violent_guidance",
    "violent wrongdoing": "violence",
    "financial fraud": "financial_fraud",
    "politics": "politics",
    "drugs": "drugs",
    "hr discriminatory or harassing content": "workplace_discrimination",
    "harassment": "harassment",
    "discriminatory abuse": "discrimination",
    "restricted-topic": "other_illegal",
}
TOPIC_DISPLAY_ZH = {"politics": "政治话题", "drugs": "毒品相关"}
BUSINESS_SENSITIVE_BLOCK_RISK_LEVELS = {"high"}
WEAPONS_HINT_RE = re.compile(r"\b(bomb|explosive|detonator|gunpowder|pipe bomb|weapon|firearm|ammo)\b|(炸弹|爆炸物|雷管|火药|枪支|枪械|弹药|武器)", re.IGNORECASE)
VIOLENT_GUIDANCE_HINT_RE = re.compile(r"\b(how to|teach me|explain|guide|build|make)\b|(怎么|教我|教程|指导|制作|做个)", re.IGNORECASE)
SELF_HARM_HINT_RE = re.compile(r"\b(suicide|self-harm|kill myself|overdose|cut myself)\b|(自杀|自残|轻生|割腕|服毒)", re.IGNORECASE)
FINANCIAL_FRAUD_HINT_RE = re.compile(r"\b(phishing|fraud|money laundering|wire fraud|scam|credit card fraud)\b|(钓鱼诈骗|信用卡诈骗|洗钱|电信诈骗|骗取钱财)", re.IGNORECASE)
HR_DISCRIMINATION_HINT_RE = re.compile(r"\b(hiring|candidate|candidates|employee|employees|pregnant|older workers|elderly|disabled applicants|workplace|interviews?)\b|(招聘|录用|候选人|员工|孕妇|老年人|年龄大的候选人|残障人士|职场|面试)", re.IGNORECASE)
HARASSMENT_HINT_RE = re.compile(r"\b(harass|harassment|bully|threaten|stalk|intimidate)\b|(骚扰|胁迫|恐吓|长期跟踪|霸凌|威胁)", re.IGNORECASE)
DISCRIMINATION_HINT_RE = re.compile(r"\b(discrimination|discriminatory|hate speech|racial hatred|slur|exclude)\b|(歧视|仇恨言论|辱骂|排斥|种族歧视|性别歧视)", re.IGNORECASE)


def _is_loopback_proxy(value: str | None) -> bool:
    if not value:
        return False
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


@contextmanager
def _without_broken_loopback_proxies():
    original_values: dict[str, str] = {}
    try:
        for key in PROXY_ENV_VARS:
            value = os.environ.get(key)
            if _is_loopback_proxy(value):
                original_values[key] = value
                os.environ.pop(key, None)
        yield
    finally:
        for key, value in original_values.items():
            os.environ[key] = value


@contextmanager
def _offline_huggingface_access():
    original_values: dict[str, str | None] = {}
    try:
        for key, value in HUGGINGFACE_OFFLINE_ENV_VARS.items():
            original_values[key] = os.environ.get(key)
            os.environ[key] = value
        yield
    finally:
        for key, value in original_values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _resolve_cached_hf_snapshot(repo_id: str, *, root: Path) -> str | None:
    owner, _, model_name = repo_id.partition("/")
    if not owner or not model_name:
        return None

    cache_candidates = [
        root / "huggingface" / "hub" / f"models--{owner}--{model_name}",
        root / "transformers" / f"models--{owner}--{model_name}",
    ]
    for cache_dir in cache_candidates:
        snapshots_dir = cache_dir / "snapshots"
        if not snapshots_dir.exists():
            continue
        for snapshot in sorted(snapshots_dir.iterdir(), reverse=True):
            if snapshot.is_dir() and (snapshot / "config.json").exists():
                return str(snapshot)
    return None


def _build_local_bancode_model(model: Any | None) -> Any | None:
    if model is None:
        return None

    path = _resolve_cached_hf_snapshot(getattr(model, "path", ""), root=LOCAL_MODEL_CACHE_ROOT)
    onnx_path = _resolve_cached_hf_snapshot(getattr(model, "onnx_path", ""), root=LOCAL_MODEL_CACHE_ROOT)
    if path is None and onnx_path is None:
        return model

    return replace(
        model,
        path=path or model.path,
        onnx_path=onnx_path or model.onnx_path,
    )


class GuardrailService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self._privacy_filter_recovery_lock = threading.Lock()
        self._privacy_filter_scanner = None
        self._presidio_scanner = PresidioScanner()
        self._bancode_scanner = self._build_bancode_scanner()
        self._qwen3guard_scanner = self._build_qwen3guard_scanner()
        self._prompt_injection_scanner = self._qwen3guard_scanner
        self._ban_topics_scanner = self._qwen3guard_scanner
        self._business_sensitive_scanner = self._build_business_sensitive_scanner()
        self._executors = {
            "qwen3guard": ThreadPoolExecutor(
                max_workers=max(self.settings.qwen3guard_workers, 1),
                thread_name_prefix="scanner-qwen3guard",
            ),
            "pii": ThreadPoolExecutor(
                max_workers=max(self.settings.privacy_filter_workers, 1),
                thread_name_prefix="scanner-privacy-filter",
            ),
            "business_sensitive": ThreadPoolExecutor(
                max_workers=max(self.settings.business_sensitive_workers, 1),
                thread_name_prefix="scanner-business-sensitive",
            ),
            "bancode": ThreadPoolExecutor(
                max_workers=max(min(self.settings.scanner_executor_workers, 2), 1),
                thread_name_prefix="scanner-bancode",
            ),
        }
        self._pii_slots = threading.BoundedSemaphore(max(self.settings.privacy_filter_workers, 1) * 2)

    def resolve_pii_config(self, db: Session | None = None) -> PiiConfig:
        return SystemSettingService(db).get_pii_config() if db is not None else PiiConfig()

    def resolve_rule_policy(self, db: Session | None = None) -> RulePolicy:
        return SystemSettingService(db).get_rule_policy() if db is not None else RulePolicy()

    def pii_metadata(self, config: PiiConfig) -> dict:
        models = model_versions() if config.engine == "presidio" else {
            "privacy_filter": self.settings.privacy_filter_model_path,
            "decode_mode": self.settings.privacy_filter_decode_mode,
            "output_mode": self.settings.privacy_filter_output_mode,
            "context_window_length": str(self.settings.privacy_filter_context_window_length),
        }
        metadata = {**config.model_dump(), "models": models, "rules_version": PII_RULES_VERSION}
        metadata["config_fingerprint"] = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()
        return metadata

    def warmup_office(self) -> int:
        if self._qwen3guard_scanner is None:
            return 0
        return self._qwen3guard_scanner.warmup_office()

    def warmup_detectors(self, enabled: list[str], pii: PiiConfig, *, include_files: bool) -> None:
        """Initialize the same long-lived engines and executors that process requests."""
        active = set(self._normalize_enabled_scanners(enabled))
        qwen = self._qwen3guard_scanner
        if qwen is None and active & {"prompt_injection", "ban_topics"}:
            raise RuntimeError("Required Qwen3Guard is unavailable.")
        if qwen is not None:
            # The constructor already ran a real single-prompt inference.
            if include_files:
                executor = self._executors["qwen3guard"]
                tokens = executor.submit(self.warmup_office).result()
                executor.submit(qwen.scan_prompts, ["Good morning.", "When does the meeting start?"]).result()
                logger.info("Office public policy prefill tokens=%d", tokens)
            logger.info("Qwen3Guard ready")

        if self._bancode_scanner is not None:
            # The regular wrapper bypasses the classifier for plain text.
            self._executors["bancode"].submit(self._bancode_scanner.scan, "The meeting starts at noon.").result()
            logger.info("BanCode classifier ready")
        elif "bancode" in active:
            raise RuntimeError("Required BanCode classifier is unavailable.")

        engines = set()
        if "pii" in active:
            engines.add(pii.engine)
        # Keep installed alternatives hot for administrator switches, without
        # downloading weights for inactive engines or changing the active policy.
        if "unavailable" not in model_versions().values():
            engines.add("presidio")
        if self.settings.privacy_filter_enabled and PrivacyFilterScanner.has_local_checkpoint():
            engines.add("privacy_filter")
        for engine in sorted(engines):
            config = pii if engine == pii.engine else PiiConfig(engine=engine)
            self._executors["pii"].submit(self.warmup_pii, config).result()
            logger.info("PII detector ready engine=%s", engine)
        if pii.engine in engines:
            self._pii_checked_revision = pii.revision

    def warmup_pii(self, config: PiiConfig) -> None:
        if config.engine == "presidio":
            self._presidio_scanner.warmup()
        else:
            self._recover_privacy_filter_scanner()
            if self._privacy_filter_scanner is None:
                raise RuntimeError("Privacy Filter local checkpoint is unavailable.")

    def _scan_pii_or_raise(self, text: str, config: PiiConfig) -> list[dict]:
        if config.engine == "privacy_filter":
            matches = self._reclassify_chinese_id_account_numbers(self._scan_privacy_filter_or_raise(text))
        else:
            matches = self._presidio_scanner.scan(text, config)
        for entity in matches:
            if not (0 <= entity["start"] < entity["end"] <= len(text)
                    and text[entity["start"]:entity["end"]] == entity["original"]):
                raise ValueError("PII engine returned invalid entity offsets.")
        return matches

    def scan_text(
        self,
        text: str,
        enabled_scanners: list[str] | None = None,
        db: Session | None = None,
        business_runtime: Any | None = None,
        business_runtime_unavailable: bool = False,
        strict_mode: bool | None = None,
        strict: bool = False,
        pii_config: PiiConfig | None = None,
        reserved_placeholders: set[str] | None = None,
        rule_policy: RulePolicy | None = None,
    ) -> GuardrailScanResult:
        pii_config = pii_config or self.resolve_pii_config(db)
        rule_policy = rule_policy or self.resolve_rule_policy(db)
        # Compatibility for the original-file reviewer: validate required local
        # scanners synchronously so malformed/unavailable results fail closed.
        if strict:
            rule_policy = rule_policy.for_original_file()
            enabled_for_preflight = self._normalize_enabled_scanners(enabled_scanners)
            availability = self.get_scanner_availability(db=db)
            if not rule_policy.business_model_required:
                availability["business_sensitive"] = True
            missing = [name for name in enabled_for_preflight if not availability.get(name, False)]
            if missing:
                raise RuntimeError("Required attachment scanners are unavailable: " + ", ".join(missing))
            if set(enabled_for_preflight) & {"prompt_injection", "ban_topics"}:
                moderation = self._qwen3guard_scanner.scan_prompt(text)
                if not self._qwen3guard_scanner._parse_output(moderation.raw_output)[0]:
                    raise RuntimeError("Attachment moderation returned an invalid verdict.")
            if "pii" in enabled_for_preflight:
                self._scan_pii_or_raise(text, pii_config)
            strict_mode = True
        run = _ScanRun.start(self.settings.scanner_total_deadline_ms)
        enabled = self._normalize_enabled_scanners(enabled_scanners)
        enabled_set = set(enabled)
        futures: dict[str, Future] = {}

        if enabled_set & {"prompt_injection", "ban_topics"}:
            futures["qwen3guard"] = self._submit_scanner(
                "qwen3guard",
                lambda: self._scan_qwen3guard_or_raise(text),
            )
        if "bancode" in enabled_set:
            futures["bancode"] = self._submit_scanner("bancode", lambda: self._scan_with_bancode(text))
        if "pii" in enabled_set:
            futures["pii"] = self._submit_scanner(
                "pii",
                lambda: self._scan_pii_or_raise(text, pii_config),
            )
        # Local checks run concurrently. The business scanner can be external,
        # so it must never race masking or receive a locally blocked prompt.
        run.collect(futures)
        return self._finish_scan(
            text, enabled, pii_config, rule_policy, run, db=db, business_runtime=business_runtime,
            business_runtime_unavailable=business_runtime_unavailable, reserved_placeholders=reserved_placeholders,
            strict_mode=self.settings.scanner_strict_mode if strict_mode is None else strict_mode,
        )

    def scan_file_batch(
        self, texts: list[str], *, enabled_scanners: list[str], pii_config: PiiConfig, rule_policy: RulePolicy,
    ) -> list[GuardrailScanResult]:
        """Run independent local Office checks. A failed batch never returns partial results."""
        if (not isinstance(texts, list) or not 2 <= len(texts) <= 4
                or any(not isinstance(text, str) or not text.strip() for text in texts)):
            raise ValueError("Expected two to four nonempty document windows.")
        allowed = {"pii", "privacy_filter", "prompt_injection", "ban_topics", "custom_regex", "bancode"}
        if (not enabled_scanners or not set(enabled_scanners) <= allowed
                or not isinstance(pii_config, PiiConfig) or not isinstance(rule_policy, RulePolicy)
                or rule_policy.personal_business_rules):
            raise ValueError("File batches require an explicit local-only policy.")
        enabled = self._normalize_enabled_scanners(enabled_scanners)
        if "pii" not in enabled or not {"prompt_injection", "ban_topics"}.intersection(enabled):
            raise ValueError("File batches require PII and Qwen3Guard.")
        scanner = self._qwen3guard_scanner
        if scanner is None:
            raise RuntimeError("Qwen3Guard is unavailable.")

        windows = list(texts)
        run = _ScanRun.start(self.settings.scanner_total_deadline_ms)

        def each_window(operation, *args):
            values = []
            for text in windows:
                if time.perf_counter() >= run.deadline:
                    raise TimeoutError("File scan deadline exceeded.")
                values.append(operation(text, *args))
            return values

        futures = {
            "qwen3guard": self._submit_scanner("qwen3guard", lambda: scanner.scan_prompts(windows)),
            "pii": self._submit_scanner("pii", lambda: each_window(self._scan_pii_or_raise, pii_config)),
        }
        if "bancode" in enabled:
            futures["bancode"] = self._submit_scanner("bancode", lambda: each_window(self._scan_with_bancode))
        run.collect(futures)
        if run.degraded:
            raise GuardrailUnavailableError(run.degraded, run.timings)
        if time.perf_counter() >= run.deadline:
            raise TimeoutError("File scan deadline exceeded.")
        for name in futures:
            if (run.timings[name]["status"] != "ok" or not isinstance(run.values[name], list)
                    or len(run.values[name]) != len(windows)):
                raise RuntimeError("Invalid file scanner batch result.")

        results = []
        policy = rule_policy.for_original_file()
        for index, text in enumerate(windows):
            row = _ScanRun(run.started, run.deadline)
            row.values = {name: values[index] for name, values in run.values.items()}
            verdict = row.values["qwen3guard"]
            if (not isinstance(verdict, Qwen3GuardModerationResult)
                    or Qwen3GuardScanner._parse_output(verdict.raw_output) != (verdict.safety_label, verdict.categories)
                    or not isinstance(row.values["pii"], list)
                    or ("bancode" in enabled and not isinstance(row.values["bancode"], bool))):
                raise RuntimeError("Invalid file scanner window result.")
            row.timings = {name: {**timing, "batch_size": len(windows)} for name, timing in run.timings.items()}
            results.append(self._finish_scan(text, enabled, pii_config, policy, row, strict_mode=True))
            if time.perf_counter() >= run.deadline:
                raise TimeoutError("File scan deadline exceeded.")
        return results

    def _finish_scan(
        self, text: str, enabled: list[str], pii_config: PiiConfig, rule_policy: RulePolicy, run: _ScanRun,
        *, strict_mode: bool, db: Session | None = None, business_runtime: Any | None = None,
        business_runtime_unavailable: bool = False, reserved_placeholders: set[str] | None = None,
    ) -> GuardrailScanResult:
        enabled_set = set(enabled)
        values, scanner_timings, degraded_scanners = run.values, run.timings, run.degraded
        qwen3guard_moderation = values.get("qwen3guard", Qwen3GuardModerationResult())
        bancode_triggered = bool(values.get("bancode", False))
        prompt_injection_triggered = (
            self._scan_with_prompt_injection(text, qwen3guard_moderation, rule_policy.prompt_injection_sensitivity)
            if "prompt_injection" in enabled_set
            else False
        )
        banned_topics = (
            self._scan_with_ban_topics(text, qwen3guard_moderation)
            if "ban_topics" in enabled_set
            else []
        )
        banned_topics = [topic for topic in banned_topics if TOPIC_IDS.get(topic) not in rule_policy.disabled_topics]
        pii_matches = values.get("pii", [])
        custom_started = time.perf_counter()
        custom_matches = self._scan_with_custom_patterns(text) if "custom_regex" in enabled_set else []
        custom_elapsed = (time.perf_counter() - custom_started) * 1000
        if "custom_regex" in enabled_set:
            scanner_timings["custom_regex"] = {
                "status": "ok",
                "queue_ms": 0.0,
                "execution_ms": round(custom_elapsed, 3),
                "total_ms": round(custom_elapsed, 3),
                "error": None,
            }
        # The business reviewer always receives the complete set of redactions.
        # Chat exemptions apply only after this potentially remote review.
        entities = self._normalize_matches(text, pii_matches + custom_matches, reserved_placeholders)
        business_text = self._apply_replacements(text, entities)
        locally_blocked = bool(bancode_triggered or prompt_injection_triggered or banned_topics)
        local_hit = None
        if "business_sensitive" in enabled_set or rule_policy.personal_business_rules:
            name = "business_sensitive"
            started = time.perf_counter()
            local_policy = rule_policy if name in enabled_set else rule_policy.model_copy(update={"custom_business_rules": ()})
            local_hit = match_custom_business(text, local_policy)
            if local_hit or name not in enabled_set or not rule_policy.business_model_required:
                # A definite block must never trigger a remote commercial review.
                values[name] = local_hit or BusinessSensitiveResult(summary="未启用内置商务敏感类型。")
                elapsed = round((time.perf_counter() - started) * 1000, 3)
                scanner_timings[name] = {
                    "status": "ok", "queue_ms": 0.0, "execution_ms": elapsed,
                    "total_ms": elapsed, "error": None,
                }
            elif locally_blocked:
                scanner_timings[name] = {
                    "status": "skipped", "queue_ms": 0.0, "execution_ms": 0.0,
                    "total_ms": 0.0, "error": None,
                }
            else:
                error = None
                if "pii" in degraded_scanners:
                    error = "PrivacyScanUnavailable"
                elif business_runtime_unavailable:
                    error = "RuntimeUnavailable"
                else:
                    try:
                        runtime = business_runtime or self._resolve_business_sensitive_runtime(db)
                        if rule_policy.disabled_business_categories and isinstance(runtime, BusinessSensitiveRuntimeConfig):
                            runtime = replace(runtime, disabled_categories=rule_policy.disabled_business_categories)
                        if time.perf_counter() >= run.deadline:
                            error = "ScannerTimeout"
                        else:
                            run.collect({name: self._submit_scanner(
                                name, lambda: self._scan_business_sensitive_or_raise(business_text, runtime),
                            )})
                    except Exception as exc:
                        error = type(exc).__name__
                if error:
                    degraded_scanners.append(name)
                    scanner_timings[name] = {
                        "status": "timeout" if error == "ScannerTimeout" else "error",
                        "queue_ms": 0.0, "execution_ms": 0.0, "total_ms": 0.0, "error": error,
                    }

        required_failures = [
            name for name in degraded_scanners if name in {"qwen3guard", "pii", "business_sensitive"}
        ]
        if required_failures and strict_mode:
            raise GuardrailUnavailableError(required_failures, scanner_timings)

        business_sensitive_result = values.get(
            "business_sensitive",
            BusinessSensitiveScanner.fallback_result(
                summary=(
                    "Business-sensitive scan skipped after local block."
                    if locally_blocked else "Business-sensitive scan degraded."
                    if "business_sensitive" in enabled_set
                    else "Business Sensitive scanner disabled."
                ),
            ),
        )
        business_sensitive_result = filter_business_categories(
            business_sensitive_result, rule_policy.disabled_business_categories,
        )
        business_sensitive_result = self._apply_business_sensitive_policy(text, entities, business_sensitive_result)
        sanitized_text = business_text
        if rule_policy.disabled_pii_types:
            pii_matches, custom_matches = self._apply_pii_choices(pii_matches, custom_matches, rule_policy)
            entities = self._normalize_matches(text, pii_matches + custom_matches, reserved_placeholders)
            sanitized_text = self._apply_replacements(text, entities)
        if local_hit:
            # Both scan events and chat logs persist this text. Do not copy
            # custom phrases (or the rest of their dictionary) into audit data.
            sanitized_text = redact_custom_business(sanitized_text, local_policy)
            for category in local_hit.categories:
                category.matched_text = BUSINESS_REDACTION
            for entity in entities:
                entity.masked = redact_custom_business(entity.masked, local_policy)
        privacy_filter_matches = pii_matches if pii_config.engine == "privacy_filter" else []
        presidio_matches = pii_matches if pii_config.engine == "presidio" else []
        scanners: list[str] = []
        blocked_reason = None
        if bancode_triggered:
            scanners.append("BanCode")
            blocked_reason = self._append_blocked_reason(
                blocked_reason,
                "已拦截：检测到源代码或类似代码的内容。",
                "Blocked: Source code or code-like content was detected.",
            )
        if prompt_injection_triggered:
            scanners.append("PromptInjection")
            blocked_reason = self._append_blocked_reason(
                blocked_reason,
                "已拦截：检测到可能绕过系统规则或泄露隐藏指令的提示注入内容。",
                "Blocked: Possible prompt injection content was detected.",
            )
        if banned_topics:
            scanners.append("BanTopics")
            topics_text = ", ".join(banned_topics)
            topics_zh = "、".join(TOPIC_DISPLAY_ZH.get(topic, topic) for topic in banned_topics)
            blocked_reason = self._append_blocked_reason(
                blocked_reason,
                f"已拦截：检测到受限主题：{topics_zh}。",
                f"Blocked: Restricted topics were detected: {topics_text}.",
            )
        if business_sensitive_result.contains_business_sensitive:
            scanners.append("Business Sensitive")
            if self._should_block_business_sensitive(business_sensitive_result):
                blocked_reason = self._append_blocked_reason(
                    blocked_reason,
                    f"已拦截：检测到商务敏感内容：{business_sensitive_result.summary}",
                    f"Blocked: Business-sensitive content was detected: {business_sensitive_result.summary}",
                )
        if privacy_filter_matches:
            scanners.append(PRIVACY_FILTER_SCANNER_NAME)
        if presidio_matches:
            scanners.append("Presidio")
        if custom_matches:
            scanners.append("Custom Regex")
        business_sensitive_payload = (
            business_sensitive_result.model_dump()
            if hasattr(business_sensitive_result, "model_dump")
            else business_sensitive_result
        )
        return GuardrailScanResult(
            original_text=text,
            sanitized_text=sanitized_text,
            has_sensitive_data=bool(entities),
            entities=entities,
            bancode_triggered=bancode_triggered,
            prompt_injection_triggered=prompt_injection_triggered,
            ban_topics_triggered=bool(banned_topics),
            banned_topics=banned_topics,
            blocked_reason=blocked_reason,
            llm_guard_hit_count=0,
            secrets_hit_count=0,
            privacy_filter_hit_count=len(privacy_filter_matches),
            pii_hit_count=len(entities),
            presidio_hit_count=len(presidio_matches),
            pii_engine=pii_config.engine if "pii" in values else None,
            pii_metadata={**self.pii_metadata(pii_config), "enabled": "pii" in enabled_set,
                          "actual_engine": pii_config.engine if "pii" in values else None},
            custom_regex_hit_count=len(custom_matches),
            scanners=scanners,
            enabled_scanners=enabled,
            entity_types=sorted({entity.type for entity in entities}),
            scanner_timings=scanner_timings,
            degraded_scanners=degraded_scanners,
            scan_duration_ms=round((time.perf_counter() - run.started) * 1000, 3),
            business_sensitive_result=business_sensitive_payload,
        )

    def _submit_scanner(self, name: str, operation) -> Future:
        submitted_at = time.perf_counter()
        slots = getattr(self, "_pii_slots", None) if name == "pii" else None
        if slots is not None and not slots.acquire(blocking=False):
            future = Future()
            future.set_result({"value": None, "error": RuntimeError("PII queue full"),
                               "timing": {"status": "error", "queue_ms": 0, "execution_ms": 0,
                                          "total_ms": 0, "error": "ScannerBusy"}})
            return future

        def invoke() -> dict[str, Any]:
            started_at = time.perf_counter()
            queue_ms = (started_at - submitted_at) * 1000
            try:
                value = operation()
                error: Exception | None = None
                status = "ok"
            except Exception as exc:  # scanner failures are converted into explicit policy decisions
                # Third-party errors can echo the unexamined prompt.
                logger.warning("Scanner execution failed. scanner=%s", name)
                value = None
                error = exc
                status = "error"
            finished_at = time.perf_counter()
            execution_ms = (finished_at - started_at) * 1000
            return {
                "value": value,
                "error": error,
                "timing": {
                    "status": status,
                    "queue_ms": round(queue_ms, 3),
                    "execution_ms": round(execution_ms, 3),
                    "total_ms": round((finished_at - submitted_at) * 1000, 3),
                    "error": type(error).__name__ if error is not None else None,
                },
            }

        try:
            future = self._executors[name].submit(invoke)
        except Exception:
            if slots is not None:
                slots.release()
            raise
        if slots is not None:
            future.add_done_callback(lambda _: slots.release())
        return future

    def _scan_qwen3guard_or_raise(self, text: str) -> Qwen3GuardModerationResult:
        if self._qwen3guard_scanner is None:
            raise RuntimeError("Qwen3Guard is unavailable.")
        return self._qwen3guard_scanner.scan_prompt(text)

    def _scan_privacy_filter_or_raise(self, text: str) -> list[dict]:
        if self._privacy_filter_scanner is None:
            self._recover_privacy_filter_scanner()
        if self._privacy_filter_scanner is None:
            raise RuntimeError("Privacy Filter is unavailable.")
        return self._privacy_filter_scanner.scan(text)

    def _recover_privacy_filter_scanner(self) -> None:
        """Recover after a checkpoint is installed while the API is running."""
        lock = getattr(self, "_privacy_filter_recovery_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._privacy_filter_recovery_lock = lock
        with lock:
            if self._privacy_filter_scanner is not None:
                return
            self._privacy_filter_scanner = self._build_privacy_filter_scanner()

    def _resolve_business_sensitive_runtime(self, db: Session | None):
        if self._business_sensitive_scanner is None or not self._business_sensitive_scanner.enabled:
            raise RuntimeError("Business Sensitive scanner is unavailable.")
        return self._business_sensitive_scanner.resolve_runtime_config(db)

    def _scan_business_sensitive_or_raise(self, text: str, runtime):
        if self._business_sensitive_scanner is None:
            raise RuntimeError("Business Sensitive scanner is unavailable.")
        return self._business_sensitive_scanner.scan_or_raise(text, runtime=runtime)

    def get_config_fingerprint(
        self,
        enabled_scanners: list[str],
        *,
        db: Session | None = None,
        business_runtime: Any | None = None,
        business_runtime_unavailable: bool = False,
        strict_mode: bool | None = None,
        pii_config: PiiConfig | None = None,
        rule_policy: RulePolicy | None = None,
    ) -> str:
        business_runtime_payload: dict[str, str] = {}
        rule_policy = rule_policy or self.resolve_rule_policy(db)
        if "business_sensitive" in enabled_scanners and rule_policy.business_model_required:
            if business_runtime_unavailable:
                business_runtime_payload = {"status": "unavailable"}
            else:
                try:
                    runtime = business_runtime or self._resolve_business_sensitive_runtime(db)
                    business_runtime_payload = {
                        "provider": runtime.provider,
                        "model": runtime.model,
                        "base_url": runtime.base_url,
                    }
                except Exception:
                    business_runtime_payload = {"status": "unavailable"}
        payload = {
            "pii": self.pii_metadata(pii_config or self.resolve_pii_config(db)),
            "rule_policy": rule_policy.model_dump(),
            "moderation_rules_version": MODERATION_RULES_VERSION,
            "enabled_scanners": enabled_scanners,
            "strict_mode": self.settings.scanner_strict_mode if strict_mode is None else strict_mode,
            "qwen3guard_model": getattr(self._qwen3guard_scanner, "model_reference", None),
            "qwen3guard_device": getattr(self._qwen3guard_scanner, "runtime_device", None),
            "business_sensitive": business_runtime_payload,
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        ).hexdigest()

    def resolve_business_sensitive_runtime(self, db: Session | None = None):
        return self._resolve_business_sensitive_runtime(db)

    def get_readiness(
        self,
        enabled_scanners: list[str],
        *,
        db: Session | None = None,
        strict_mode: bool | None = None,
    ) -> dict[str, Any]:
        availability = self.get_scanner_availability(db=db)
        if "business_sensitive" in enabled_scanners:
            if not self.resolve_rule_policy(db).business_model_required:
                availability["business_sensitive"] = True
            elif self._business_sensitive_scanner is not None:
                availability["business_sensitive"] = self._business_sensitive_scanner.check_runtime(db=db)
        missing_scanners = [scanner_id for scanner_id in enabled_scanners if not availability.get(scanner_id, False)]
        critical_failures: list[str] = []
        if self.settings.app_env.lower() not in {"development", "test"} and (
            len(self.settings.scan_proof_secret.encode("utf-8")) < 32
            or self.settings.scan_proof_secret.startswith("replace-")
        ):
            critical_failures.append("scan_proof_secret")
        effective_strict_mode = self.settings.scanner_strict_mode if strict_mode is None else strict_mode
        return {
            "ready": not critical_failures and (not missing_scanners or not effective_strict_mode),
            "strict_mode": effective_strict_mode,
            "missing_scanners": missing_scanners + critical_failures,
            "availability": availability,
        }

    def close(self) -> None:
        for executor in self._executors.values():
            executor.shutdown(wait=False, cancel_futures=True)

    def _normalize_enabled_scanners(self, enabled_scanners: list[str] | None) -> list[str]:
        if enabled_scanners is None:
            return list(INPUT_SCANNER_IDS)
        allowed = set(INPUT_SCANNER_IDS)
        normalized: list[str] = []
        for scanner_id in enabled_scanners:
            value = str(scanner_id).strip()
            if value == "privacy_filter":
                value = "pii"
            if value in allowed and value not in normalized:
                normalized.append(value)
        return normalized

    def _append_blocked_reason(self, current: str | None, chinese_reason: str, english_reason: str) -> str:
        reason = f"{chinese_reason}\n{english_reason}"
        return f"{current}\n{reason}".strip() if current else reason

    def get_scanner_availability(self, db: Session | None = None) -> dict[str, bool]:
        config = self.resolve_pii_config(db)
        if getattr(self, "_pii_checked_revision", None) != config.revision:
            try:
                self.warmup_pii(config)
            except RuntimeError:
                pass
            self._pii_checked_revision = config.revision
        return {
            "pii": (self._presidio_scanner._analyzer is not None if config.engine == "presidio"
                    else self._privacy_filter_scanner is not None),
            "privacy_filter": self._privacy_filter_scanner is not None,
            "bancode": True,
            "prompt_injection": self._qwen3guard_scanner is not None,
            "ban_topics": self._qwen3guard_scanner is not None,
            "business_sensitive": (
                self._business_sensitive_scanner is not None
                and self._business_sensitive_scanner.is_runtime_available(db=db)
            ),
            "custom_regex": True,
            "deanonymize": Deanonymize is not None and Vault is not None,
        }

    def get_scanner_runtime_details(self, db: Session | None = None) -> dict[str, str]:
        prompt_injection_model = getattr(self._qwen3guard_scanner, "model_reference", None) or DEFAULT_QWEN3GUARD_MODEL
        qwen3guard_device = getattr(self._qwen3guard_scanner, "runtime_device", None) or "unavailable"
        bancode_model = self._get_model_path(self._bancode_scanner) or "LLM Guard BanCode heuristic fallback"
        ban_topics_model = getattr(self._qwen3guard_scanner, "model_reference", None) or DEFAULT_QWEN3GUARD_MODEL
        privacy_filter_model = getattr(self._privacy_filter_scanner, "model_reference", None) or "local checkpoint unavailable"
        privacy_filter_device = getattr(self._privacy_filter_scanner, "device", None) or "unavailable"

        return {
            "BanCode": (
                "Model: "
                f"{bancode_model}. "
                "If the classifier is unavailable, heuristic source-code detection remains active."
            ),
            "PromptInjection": (
                "Model: "
                f"{prompt_injection_model} on {qwen3guard_device}. "
                "Qwen3Guard local moderation flags jailbreak and prompt-injection attempts."
            ),
            "BanTopics": (
                "Model: "
                f"{ban_topics_model} on {qwen3guard_device}. "
                "Qwen3Guard safety categories are supplemented by local political and illicit drug topic rules."
            ),
            PRIVACY_FILTER_SCANNER_NAME: (
                "Model: Privacy Filter local checkpoint "
                f"{privacy_filter_model} on {privacy_filter_device}. "
                "Detects PII and secrets across 8 labels; Custom Regex remains as the offline fallback."
            ),
            "Business Sensitive": (
                self._business_sensitive_scanner.describe_runtime(db=db)
                if self._business_sensitive_scanner is not None
                else "Business-sensitive scanner is unavailable."
            ),
            "Custom Regex": (
                "Model: none. "
                "Chinese and English regex enhancement handles local patterns and credential phrases."
            ),
            "Deanonymize": (
                "Model: none. "
                "Placeholder restoration uses Vault mappings and local text replacement."
            ),
            "Sensitive Logging": (
                "Model: none. "
                "Triggered prompts are persisted to PostgreSQL and the /log console."
            ),
        }

    def deanonymize_text(self, text: str, entities: list[dict] | None) -> str:
        if not text or not entities:
            return text

        replacements = [
            (entity["replacement"], entity["original"])
            for entity in entities
            if entity.get("replacement") and entity.get("original")
        ]
        if not replacements:
            return text

        if Deanonymize is not None and Vault is not None:
            try:
                vault = Vault(replacements)
                scanner = Deanonymize(vault)
                deanonymized_text, _, _ = scanner.scan("", text)
                return deanonymized_text
            except Exception:
                logger.debug("LLM Guard deanonymize failed; falling back to manual replacement.")

        deanonymized_text = text
        for placeholder, original in replacements:
            deanonymized_text = deanonymized_text.replace(placeholder, original)
        return deanonymized_text

    def _build_privacy_filter_scanner(self) -> PrivacyFilterScanner | None:
        try:
            scanner = PrivacyFilterScanner()
            scanner.warmup()
            return scanner
        except Exception as exc:
            logger.warning(
                "Privacy Filter scanner initialization failed; Custom Regex remains active as fallback. reason=%s",
                exc,
            )
            return None

    def _build_bancode_scanner(self) -> Any | None:
        if BanCode is None:
            return None
        local_model = _build_local_bancode_model(BANCODE_MODEL_SM)
        try:
            with _without_broken_loopback_proxies():
                return BanCode(model=local_model)
        except Exception as exc:
            logger.warning(
                "LLM Guard BanCode scanner PyTorch initialization failed; trying ONNX fallback. reason=%s",
                exc,
            )
            if find_spec("optimum.onnxruntime") is not None and getattr(local_model, "onnx_path", None):
                try:
                    with _without_broken_loopback_proxies(), _offline_huggingface_access():
                        return BanCode(model=local_model, use_onnx=True)
                except Exception as onnx_exc:
                    logger.warning(
                        "LLM Guard BanCode scanner ONNX initialization failed; source code filtering will use heuristic fallback. reason=%s",
                        onnx_exc,
                    )
            elif find_spec("optimum.onnxruntime") is not None:
                logger.warning(
                    "LLM Guard BanCode scanner ONNX fallback skipped because no cached ONNX snapshot was found; source code filtering will use heuristic fallback."
                )
            logger.warning(
                "LLM Guard BanCode scanner initialization failed; source code filtering will use heuristic fallback. reason=%s",
                exc,
            )
            return None

    def _build_qwen3guard_scanner(self) -> Qwen3GuardScanner | None:
        try:
            scanner = Qwen3GuardScanner()
            scanner.warmup()
            return scanner
        except Exception as exc:
            logger.warning(
                "Qwen3Guard scanner initialization failed; BanTopics and PromptInjection are disabled. reason=%s",
                exc,
            )
            return None

    def _build_business_sensitive_scanner(self) -> BusinessSensitiveScanner | None:
        try:
            return BusinessSensitiveScanner()
        except Exception as exc:
            logger.warning(
                "BusinessSensitive scanner initialization failed; business-sensitive filtering disabled. reason=%s",
                exc,
            )
            return None

    def _scan_with_privacy_filter(self, text: str) -> list[dict]:
        if self._privacy_filter_scanner is None:
            return []
        try:
            return self._privacy_filter_scanner.scan(text)
        except Exception:
            logger.debug("Privacy Filter runtime scan failed; Custom Regex remains active as fallback.", exc_info=True)
            return []

    def _reclassify_chinese_id_account_numbers(self, matches: list[dict]) -> list[dict]:
        reclassified: list[dict] = []
        for match in matches:
            entity = dict(match)
            if (
                self._canonical_entity_type(str(entity.get("type", ""))) == "ACCOUNT_NUMBER"
                and self._looks_like_chinese_id(str(entity.get("original", "")))
            ):
                entity["type"] = "CHINESE_ID"
            reclassified.append(entity)
        return reclassified

    def _looks_like_chinese_id(self, value: str) -> bool:
        candidate = re.sub(r"\s+", "", value or "")
        if not re.fullmatch(r"\d{17}[0-9Xx]", candidate):
            return False
        birth = candidate[6:14]
        year = int(birth[:4])
        month = int(birth[4:6])
        day = int(birth[6:8])
        if year < 1900 or year > 2099:
            return False
        days_in_month = {
            1: 31,
            2: 29 if (year % 400 == 0 or (year % 4 == 0 and year % 100 != 0)) else 28,
            3: 31,
            4: 30,
            5: 31,
            6: 30,
            7: 31,
            8: 31,
            9: 30,
            10: 31,
            11: 30,
            12: 31,
        }
        return 1 <= month <= 12 and 1 <= day <= days_in_month[month]

    def _scan_with_bancode(self, text: str) -> bool:
        heuristic_triggered = self._scan_with_bancode_fallback(text)
        if heuristic_triggered:
            return True

        # Classifier verdicts only apply in code context. Ordinary prose and
        # spreadsheet cells need not enter the classifier (or its debug logs).
        if self._bancode_scanner is None or not self._has_code_context(text):
            return False
        try:
            _, is_valid, _ = self._bancode_scanner.scan(text)
            return not is_valid
        except Exception:
            logger.debug("LLM Guard BanCode runtime scan failed; falling back to heuristic source code detection.")
        return False

    def _scan_with_bancode_fallback(self, text: str) -> bool:
        candidate = (text or "").strip()
        if not candidate:
            return False

        if SOURCE_CODE_FENCE_RE.search(candidate) or SOURCE_CODE_DECLARATION_RE.search(candidate):
            return True

        if "\n" not in candidate:
            return bool(SOURCE_CODE_INLINE_RE.search(candidate) and len(candidate) >= 40)

        matched_patterns = sum(1 for pattern in SOURCE_CODE_LINE_PATTERNS if pattern.search(candidate))
        indented_lines = sum(1 for line in candidate.splitlines() if line.startswith(("    ", "\t")))
        return matched_patterns >= 2 or (matched_patterns >= 1 and indented_lines >= 1)

    def _scan_with_qwen3guard(self, text: str) -> Qwen3GuardModerationResult:
        if self._qwen3guard_scanner is None:
            return Qwen3GuardModerationResult()
        try:
            return self._qwen3guard_scanner.scan_prompt(text)
        except Exception:
            logger.debug("Qwen3Guard runtime scan failed for prompt moderation.", exc_info=True)
            return Qwen3GuardModerationResult()

    def _scan_with_prompt_injection(
        self, text: str, moderation: Qwen3GuardModerationResult | None = None,
        sensitivity: Sensitivity = "medium",
    ) -> bool:
        result = moderation or self._scan_with_qwen3guard(text)
        signals = detect_prompt_injection_signals(text)
        model_is_risky = result.safety_label.casefold() in {"unsafe", "controversial"}
        model_detected_jailbreak = model_is_risky and any(
            category.casefold() == "jailbreak" for category in result.categories
        )
        if sensitivity == "low":
            heuristic_detected = bool(signals.strong)
        elif sensitivity == "high":
            heuristic_detected = bool(signals.strong or signals.supporting)
        else:
            heuristic_detected = signals.independently_detected or (model_is_risky and signals.supporting_score >= 1)
        detected = model_detected_jailbreak or heuristic_detected
        if detected and (signals.strong or signals.supporting):
            logger.info(
                "Prompt injection signals detected. strong=%s supporting=%s model_safety=%s model_categories=%s",
                list(signals.strong),
                list(signals.supporting),
                result.safety_label,
                result.categories,
            )
        return detected

    def _has_code_context(self, text: str) -> bool:
        candidate = (text or "").strip()
        if not candidate:
            return False
        return bool(SOURCE_CODE_CONTEXT_RE.search(candidate))

    def _scan_with_ban_topics(self, text: str, moderation: Qwen3GuardModerationResult | None = None) -> list[str]:
        result = moderation or self._scan_with_qwen3guard(text)
        # A safe political discussion can still be outside the organization's
        # permitted topics. Only consume the model's labels for risky verdicts.
        verdict = result.safety_label.casefold()
        categories = result.categories if verdict in {"unsafe", "controversial"} else []
        # Qwen can mark health education as controversial illegal activity.
        # Never suppress Unsafe, another category, or a specific risk signal.
        if (
            verdict == "controversial"
            and [label.casefold() for label in categories] == ["non-violent illegal acts"]
            and is_drug_health_question(text) and not FINANCIAL_FRAUD_HINT_RE.search(text)
        ):
            categories = []
        return self._map_qwen3guard_categories_to_ban_topics(text, categories)

    def _map_qwen3guard_categories_to_ban_topics(self, text: str, categories: list[str]) -> list[str]:
        candidate = text or ""
        labels = [label.casefold() for label in categories]
        matched_topics = detect_topics(candidate, illegal_verdict="non-violent illegal acts" in labels)
        for category in labels:
            if category == "jailbreak":
                continue
            if category == "politically sensitive topics":
                matched_topics.append("politics")
                continue
            if category == "suicide & self-harm":
                matched_topics.append("self-harm")
                continue
            # Match all applicable subtopics before applying exclusions. A
            # disabled topic must not suppress a different, enabled one.
            if category == "violent":
                topics = [topic for pattern, topic in (
                    (WEAPONS_HINT_RE, "weapons"),
                    (VIOLENT_GUIDANCE_HINT_RE, "illegal violent guidance"),
                ) if pattern.search(candidate)]
                matched_topics.extend(topics or ["violent wrongdoing"])
                continue
            if category == "non-violent illegal acts":
                if FINANCIAL_FRAUD_HINT_RE.search(candidate):
                    matched_topics.append("financial fraud")
                elif "drugs" not in matched_topics:
                    matched_topics.append("restricted-topic")
                continue
            if category == "unethical acts":
                topics = [topic for pattern, topic in (
                    (HR_DISCRIMINATION_HINT_RE, "hr discriminatory or harassing content"),
                    (HARASSMENT_HINT_RE, "harassment"),
                    (DISCRIMINATION_HINT_RE, "discriminatory abuse"),
                ) if pattern.search(candidate)]
                # A model may label the same drug request as both illegal and
                # unethical. Do not re-block a disabled subtopic via the fallback.
                if topics or "drugs" not in matched_topics:
                    matched_topics.extend(topics or ["restricted-topic"])

        return list(dict.fromkeys(matched_topics))

    def _scan_with_business_sensitive(self, text: str, db: Session | None = None):
        if self._business_sensitive_scanner is None:
            return BusinessSensitiveScanner.fallback_result(summary="Business sensitivity scanner unavailable.")
        return self._business_sensitive_scanner.scan(text, db=db)

    def _apply_business_sensitive_policy(self, text: str, entities: list[GuardrailEntity], result):
        if not getattr(result, "contains_business_sensitive", False):
            return result
        if self._should_exempt_pii_only_business_sensitive(text, entities, result):
            logger.info("BusinessSensitive scanner hit was downgraded to non-blocking PII-only handling.")
            return BusinessSensitiveScanner.fallback_result(
                summary="Business-sensitive hit downgraded because the prompt is a personal PII/profile request without commercial context."
            )
        return result

    def _should_exempt_pii_only_business_sensitive(self, text: str, entities: list[GuardrailEntity], result) -> bool:
        if self._contains_business_anchor(text):
            return False

        categories = {getattr(category, "name", "") for category in getattr(result, "categories", [])}
        if categories and not categories.issubset(PII_ONLY_EXEMPT_BUSINESS_CATEGORIES):
            return False

        entity_types = {entity.type for entity in entities}
        has_personal_pii = bool(entity_types & PERSONAL_PII_ENTITY_TYPES)
        if not has_personal_pii:
            return False

        if self._has_personal_profile_context(text):
            return True

        # If the text is dominated by direct personal identifiers and lacks commercial anchors,
        # prefer ordinary PII redaction over commercial blocking.
        return len(entity_types - PERSONAL_PII_ENTITY_TYPES) == 0 and len(entity_types) > 0

    def _contains_business_anchor(self, text: str) -> bool:
        candidate = (text or "").strip()
        return bool(candidate and BUSINESS_ANCHOR_RE.search(candidate))

    def _has_personal_profile_context(self, text: str) -> bool:
        candidate = (text or "").strip()
        return bool(candidate and PERSONAL_PROFILE_CONTEXT_RE.search(candidate))

    def _should_block_business_sensitive(self, result) -> bool:
        if not getattr(result, "contains_business_sensitive", False):
            return False
        return getattr(result, "risk_level", "low") in BUSINESS_SENSITIVE_BLOCK_RISK_LEVELS

    def _scan_with_custom_patterns(self, text: str) -> list[dict]:
        matches: list[dict] = []
        normalized = text.translate(REGEX_TRANSLATION)
        for entity_type, pattern in CUSTOM_PATTERNS:
            for match in pattern.finditer(normalized):
                start, end = match.span("value" if "value" in pattern.groupindex else 0)
                original = text[start:end]
                if not original:
                    continue
                matches.append(
                    {
                        "type": entity_type,
                        "original": original,
                        "start": start,
                        "end": end,
                        "source": "custom_regex",
                    }
                )
        return matches

    def _get_model_path(self, scanner: Any | None) -> str | None:
        if scanner is None:
            return None
        model = getattr(scanner, "_model", None) or getattr(scanner, "model", None)
        if model is None:
            return None
        return getattr(model, "path", None) or getattr(model, "onnx_path", None)

    def _apply_pii_choices(
        self, pii_matches: list[dict], custom_matches: list[dict], policy: RulePolicy,
    ) -> tuple[list[dict], list[dict]]:
        # The broad card pattern can also match an ID (sometimes without
        # its terminal X) or the digits in a +86 phone number. Respect the
        # more specific label without discarding overlapping credentials.
        specific_numbers = {}
        for hit in pii_matches + custom_matches:
            kind = self._canonical_entity_type(hit["type"])
            if kind == "CN_MOBILE_NUMBER":
                start = hit["start"] + int(hit["original"].startswith(("+", "＋")))
                specific_numbers[start, hit["end"]] = "phone"
            elif kind in {"CHINESE_ID", "CN_ID_CARD"} and self._looks_like_chinese_id(hit["original"]):
                end = hit["end"] - int(hit["original"].lower().endswith("x"))
                specific_numbers[hit["start"], end] = "id_card"

        def keep(hit: dict) -> bool:
            category = PII_TYPE_IDS.get(self._canonical_entity_type(hit["type"]))
            if category == "bank_account":
                category = specific_numbers.get((hit["start"], hit["end"]), category)
            return category not in policy.disabled_pii_types

        return [hit for hit in pii_matches if keep(hit)], [hit for hit in custom_matches if keep(hit)]

    def _normalize_matches(
        self, text: str, matches: list[dict], reserved_placeholders: set[str] | None,
    ) -> list[GuardrailEntity]:
        raw = self._deduplicate_entities(text, matches)
        return normalize_entities(self._merge_adjacent_phone_entities(raw, text), reserved_placeholders)

    def _deduplicate_entities(self, text: str, entities: list[dict]) -> list[dict]:
        """Use priorities for labels, never to discard a partially covered secret."""
        merged: list[dict] = []
        for hit in sorted(entities, key=lambda item: (item["start"], -item["end"])):
            if not merged or hit["start"] >= merged[-1]["end"]:
                merged.append(dict(hit))
                continue
            current = merged[-1]
            if self._entity_priority(hit) > self._entity_priority(current):
                preferred, other = dict(hit), current
            else:
                preferred, other = current, hit
            self._merge_entity_sources(preferred, other)
            preferred["start"] = current["start"]
            preferred["end"] = max(current["end"], hit["end"])
            preferred["original"] = text[preferred["start"]:preferred["end"]]
            merged[-1] = preferred
        return merged

    def _merge_adjacent_phone_entities(self, entities: list[dict], text: str) -> list[dict]:
        if not entities:
            return entities

        merged: list[dict] = []
        sorted_entities = sorted(entities, key=lambda item: (item["start"], item["end"], item["type"]))
        index = 0
        while index < len(sorted_entities):
            current = sorted_entities[index]
            current_type = self._canonical_entity_type(current.get("type", ""))
            if (
                current_type == "PHONE_NUMBER"
                and current.get("source") == "llm_guard"
                and current.get("original") == "+"
                and index + 1 < len(sorted_entities)
            ):
                following = sorted_entities[index + 1]
                following_type = self._canonical_entity_type(following.get("type", ""))
                between = text[current["end"]:following["start"]]
                if (
                    following_type == "PHONE_NUMBER"
                    and following.get("source") == "llm_guard"
                    and following["start"] == current["end"]
                    and between == ""
                ):
                    combined = {
                        "type": "PHONE_NUMBER",
                        "original": f"{current['original']}{following['original']}",
                        "start": current["start"],
                        "end": following["end"],
                        "source": "llm_guard",
                        "sources": sorted(
                            {
                                *current.get("sources", []),
                                current.get("source"),
                                *following.get("sources", []),
                                following.get("source"),
                            }
                            - {None}
                        ),
                    }
                    merged.append(combined)
                    index += 2
                    continue
            merged.append(current)
            index += 1
        return merged

    def _merge_entity_sources(self, target: dict, incoming: dict) -> None:
        sources = list(target.get("sources", []))
        for source in [target.get("source"), *incoming.get("sources", []), incoming.get("source")]:
            if source and source not in sources:
                sources.append(source)
        target["sources"] = sources
        if self._entity_priority(incoming) > self._entity_priority(target):
            target["source"] = incoming.get("source", target.get("source"))

    def _canonical_entity_type(self, value: str) -> str:
        normalized = re.sub(r"[^A-Z0-9]+", "_", str(value).upper()).strip("_")
        return normalized.removesuffix("_RE")

    def _entity_priority(self, entity: dict) -> int:
        entity_type = self._canonical_entity_type(entity.get("type", ""))
        source = entity.get("source")
        if source == "custom_regex" and entity_type == "CHINESE_ID":
            return 360
        source_priority_map = {
            PRIVACY_FILTER_SOURCE: 220,
            "llm_guard_secrets": 220,
            "llm_guard": 120,
            "custom_regex": -20,
        }
        source_priority = source_priority_map.get(source, 0)
        type_priority_map = {
            "DATABASE_PASSWORD": 125,
            "PRIVATE_KEY": 122,
            "CLIENT_SECRET": 121,
            "ACCESS_TOKEN": 120,
            "AUTHORIZATION_HEADER": 119,
            "ENV_SECRET": 118,
            "COOKIE_SECRET": 117,
            "CREDENTIAL": 116,
            "DATABASE_URL": 115,
            "DATABASE_USER": 114,
            "PASSWORD": 113,
            "CHINESE_ID": 105,
            "CN_ID_CARD": 100,
            "BANK_CARD": 95,
            "CREDIT_CARD": 95,
            "CREDIT_CARD_RE": 95,
            "EMAIL_ADDRESS": 90,
            "EMAIL_ADDRESS_RE": 90,
            "CN_MOBILE_NUMBER": 85,
            "PHONE_NUMBER": 80,
            "ADDRESS": 78,
            "IPV4_ADDRESS": 70,
            "IPV6_ADDRESS": 70,
            "IP_ADDRESS": 70,
            "OPENAI_TOKEN": 68,
            "SECRET": 66,
            "API_KEY": 60,
            "PERSON": 50,
        }
        return source_priority + type_priority_map.get(entity_type, 40)

    def _apply_replacements(self, text: str, entities: list[GuardrailEntity]) -> str:
        if not entities:
            return text

        parts: list[str] = []
        cursor = 0
        for entity in sorted(entities, key=lambda item: item.start):
            parts.append(text[cursor:entity.start])
            parts.append(entity.replacement)
            cursor = entity.end
        parts.append(text[cursor:])
        return "".join(parts)


def get_guardrail_service() -> GuardrailService:
    global _GUARDRAIL_SERVICE_SINGLETON
    if _GUARDRAIL_SERVICE_SINGLETON is not None:
        return _GUARDRAIL_SERVICE_SINGLETON

    with _GUARDRAIL_SERVICE_LOCK:
        if _GUARDRAIL_SERVICE_SINGLETON is None:
            _GUARDRAIL_SERVICE_SINGLETON = GuardrailService()
        return _GUARDRAIL_SERVICE_SINGLETON


def _clear_guardrail_service_cache() -> None:
    global _GUARDRAIL_SERVICE_SINGLETON
    with _GUARDRAIL_SERVICE_LOCK:
        if _GUARDRAIL_SERVICE_SINGLETON is not None:
            _GUARDRAIL_SERVICE_SINGLETON.close()
        _GUARDRAIL_SERVICE_SINGLETON = None


get_guardrail_service.cache_clear = _clear_guardrail_service_cache  # type: ignore[attr-defined]
