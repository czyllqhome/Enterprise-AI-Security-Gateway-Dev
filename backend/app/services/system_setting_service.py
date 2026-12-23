import json
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..models.system_setting import SystemSetting
from ..schemas.image_recognition import (
    IMAGE_INPUT_SUPPORT, IMAGE_PROVIDERS, ImageProviderOption, ImageRecognitionConfig, ImageRecognitionConfigResponse,
    ImageRecognitionPlatformConfig,
)
from ..schemas.pii import PiiConfig
from ..schemas.rule_policy import PersonalBusinessRules, RulePolicy, RulePolicySettings, SavedPersonalRules
from .provider_credential_service import ProviderCredentialService, validate_api_key, validate_base_url
from .provider_secrets import key_encryption_enabled, protect_api_key, reveal_api_key

INPUT_SCANNER_IDS = (
    "bancode",
    "prompt_injection",
    "ban_topics",
    "pii",
    "business_sensitive",
    "custom_regex",
)

BUSINESS_SENSITIVE_PROVIDER_IDS = ("ollama", "qwen", "openrouter", "bedrock", "enterprise")
LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS = {"deepseek-v4-flash"}
DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL = "qwen3.8-flash"
FILE_REVIEW_STORAGE_PROFILES = ("windows", "linux")


class SystemSettingService:
    PII_CONFIG_KEY = "guardrail.pii_config"
    RULE_POLICY_KEY = "guardrail.rule_policy"
    IMAGE_RECOGNITION_CONFIG_KEY = "guardrail.image_recognition"

    def get_saved_image_recognition_config(self) -> ImageRecognitionConfig | None:
        record = self._get(self.IMAGE_RECOGNITION_CONFIG_KEY)
        return ImageRecognitionConfig.model_validate_json(record.value) if record is not None else None

    def get_image_recognition_config(self) -> ImageRecognitionConfig:
        return self.get_saved_image_recognition_config() or ImageRecognitionConfig()

    def set_image_recognition_config(self, config: ImageRecognitionConfig) -> None:
        self._set(self.IMAGE_RECOGNITION_CONFIG_KEY, config.model_dump_json())
        self.db.commit()

    def reset_image_recognition_config(self) -> None:
        self.db.execute(delete(SystemSetting).where(SystemSetting.key == self.IMAGE_RECOGNITION_CONFIG_KEY))
        self.db.commit()

    def get_image_recognition_settings(self, *, include_models: bool = True) -> ImageRecognitionConfigResponse:
        saved = self.get_saved_image_recognition_config()
        config = saved or ImageRecognitionConfig()
        if not include_models:
            return ImageRecognitionConfigResponse(
                configured=saved is not None,
                config=ImageRecognitionPlatformConfig(
                    mode=config.mode, provider=config.provider, thresholds=config.thresholds,
                ),
                providers=[ImageProviderOption(provider=provider, models=[]) for provider in IMAGE_PROVIDERS],
            )
        catalog = {p.provider: p for p in ProviderCredentialService(self.db).list_providers()}
        providers = []
        for provider in IMAGE_PROVIDERS:
            models = list(catalog[provider].models)
            if provider == "ollama":
                models = [ImageRecognitionConfig().model, "qwen3-vl:8b-instruct", *models]
            elif provider == "qwen":
                preferred = self.get_default_business_sensitive_model("qwen")
                if preferred in models:
                    models.insert(0, preferred)
            if provider == config.provider:
                models.append(config.model)
            providers.append(ImageProviderOption(provider=provider, models=list(dict.fromkeys(models))))
        return ImageRecognitionConfigResponse(
            configured=saved is not None, config=config, providers=providers, image_input_support=IMAGE_INPUT_SUPPORT,
        )

    def get_pii_config(self) -> PiiConfig:
        record = self._get(self.PII_CONFIG_KEY)
        return PiiConfig.model_validate_json(record.value) if record is not None else PiiConfig()

    def set_pii_config(self, config: PiiConfig) -> None:
        stored = PiiConfig(**{**config.model_dump(), "revision": str(uuid4())})
        self._set(self.PII_CONFIG_KEY, stored.model_dump_json())
        self.db.commit()

    FILE_REVIEW_STORAGE_PATH_KEY = "file_review.default_storage_path"
    FILE_REVIEW_ACTIVE_STORAGE_PROFILE_KEY = "file_review.active_storage_profile"
    FILE_REVIEW_WINDOWS_STORAGE_PATH_KEY = "file_review.windows_storage_path"
    FILE_REVIEW_LINUX_STORAGE_PATH_KEY = "file_review.linux_storage_path"
    FILE_REVIEW_PER_USER_SUBDIRECTORIES_KEY = "file_review.per_user_subdirectories"
    ENABLED_SCANNERS_KEY = "guardrail.enabled_scanners"
    SCANNER_STRICT_MODE_KEY = "guardrail.strict_mode"
    BUSINESS_SENSITIVE_PROVIDER_KEY = "business_sensitive.provider"
    BUSINESS_SENSITIVE_MODEL_KEY = "business_sensitive.model"
    ENTERPRISE_BUSINESS_KEY = "business_sensitive.enterprise"

    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def get_file_review_storage_path(self) -> str:
        return self.get_file_review_storage_path_for_profile(self.get_file_review_active_storage_profile())

    def get_file_review_active_storage_profile(self) -> str:
        record = self._get(self.FILE_REVIEW_ACTIVE_STORAGE_PROFILE_KEY)
        configured = record.value if record is not None else self.settings.file_review_active_storage_profile
        return self._normalize_file_review_storage_profile(configured)

    def get_file_review_storage_path_for_profile(self, profile: str) -> str:
        normalized_profile = self._normalize_file_review_storage_profile(profile)
        if normalized_profile == "windows":
            record = self._get(self.FILE_REVIEW_WINDOWS_STORAGE_PATH_KEY)
            configured = record.value if record is not None else self.settings.file_review_windows_storage_path
            if configured.strip():
                return configured.strip()
            return self._legacy_file_review_storage_path()

        record = self._get(self.FILE_REVIEW_LINUX_STORAGE_PATH_KEY)
        configured = record.value if record is not None else self.settings.file_review_linux_storage_path
        if configured.strip():
            return configured.strip()
        return self._legacy_file_review_storage_path()

    def get_file_review_per_user_subdirectories(self) -> bool:
        record = self._get(self.FILE_REVIEW_PER_USER_SUBDIRECTORIES_KEY)
        if record is None:
            return self.settings.file_review_per_user_storage_dirs
        return record.value.strip().lower() in {"1", "true", "yes", "on"}

    def set_file_review_storage_settings(
        self,
        *,
        active_storage_profile: str,
        windows_storage_path: str,
        linux_storage_path: str,
        per_user_subdirectories: bool,
    ) -> dict[str, str | bool]:
        normalized_profile = self._normalize_file_review_storage_profile(active_storage_profile)
        normalized_windows_path = windows_storage_path.strip()
        normalized_linux_path = linux_storage_path.strip()
        if not normalized_windows_path:
            raise ValueError("Windows storage path cannot be empty.")
        if not normalized_linux_path:
            raise ValueError("Linux storage path cannot be empty.")

        self._set(self.FILE_REVIEW_ACTIVE_STORAGE_PROFILE_KEY, normalized_profile)
        self._set(self.FILE_REVIEW_WINDOWS_STORAGE_PATH_KEY, normalized_windows_path)
        self._set(self.FILE_REVIEW_LINUX_STORAGE_PATH_KEY, normalized_linux_path)
        self._set(self.FILE_REVIEW_PER_USER_SUBDIRECTORIES_KEY, json.dumps(per_user_subdirectories))
        self.db.commit()
        return {
            "active_storage_profile": normalized_profile,
            "windows_storage_path": normalized_windows_path,
            "linux_storage_path": normalized_linux_path,
            "per_user_subdirectories": per_user_subdirectories,
        }

    def _legacy_file_review_storage_path(self) -> str:
        record = self._get(self.FILE_REVIEW_STORAGE_PATH_KEY)
        if record and record.value.strip():
            return record.value.strip()
        return self.settings.file_review_default_storage_path

    def set_file_review_storage_path(self, path: str) -> str:
        normalized = path.strip()
        self._set(self.FILE_REVIEW_STORAGE_PATH_KEY, normalized)
        self.db.commit()
        return normalized

    def get_enabled_scanners(self) -> list[str]:
        record = self._get(self.ENABLED_SCANNERS_KEY)
        if record is None or not record.value.strip():
            return list(INPUT_SCANNER_IDS)

        try:
            parsed = json.loads(record.value)
        except json.JSONDecodeError:
            return list(INPUT_SCANNER_IDS)

        if not isinstance(parsed, list):
            return list(INPUT_SCANNER_IDS)

        scanner_ids = [str(item) for item in parsed]
        try:
            return self.validate_enabled_scanners(scanner_ids)
        except ValueError:
            return list(INPUT_SCANNER_IDS)

    def personal_rules(self, user_id: int) -> SavedPersonalRules | None:
        record = self._get(f"guardrail.personal_business.{user_id}")
        return SavedPersonalRules.model_validate_json(record.value) if record else None

    def save_personal_rules(self, user_id: int, changes: PersonalBusinessRules) -> None:
        current = self.personal_rules(user_id)
        if changes.rules == (current.rules if current else ()):
            return
        saved = SavedPersonalRules(rules=changes.rules)
        self._set(f"guardrail.personal_business.{user_id}", saved.model_dump_json())
        self.db.commit()

    def get_rule_policy(self, user_id: int | None = None) -> RulePolicy:
        record = self._get(self.RULE_POLICY_KEY)
        policy = RulePolicy.model_validate_json(record.value) if record is not None else RulePolicy()
        personal = self.personal_rules(user_id) if user_id is not None else None
        if personal is None:
            return policy
        # Personal rules only supplement the centrally managed set. Revisions
        # remain distinct even after a rule is removed and later added back.
        return policy.model_copy(update={
            "personal_business_rules": tuple(
                rule.model_copy(update={"name": "个人·" + rule.name}) for rule in personal.rules if rule.enabled
            ),
            "business_revision": f"{policy.business_revision}:{personal.revision}",
        })

    def update_scanners(
        self, scanner_ids: list[str] | None = None, strict_mode: bool | None = None,
        rule_policy: RulePolicySettings | None = None,
    ) -> list[str] | None:
        # Commit the switches and any explicitly changed policy fields together.
        if scanner_ids is not None:
            scanner_ids = self.validate_enabled_scanners(scanner_ids)
            self._set(self.ENABLED_SCANNERS_KEY, json.dumps(scanner_ids))
        if strict_mode is not None:
            self._set(self.SCANNER_STRICT_MODE_KEY, json.dumps(strict_mode))
        if rule_policy is not None and rule_policy.model_fields_set:
            merged = self.get_rule_policy().updated(rule_policy)
            self._set(self.RULE_POLICY_KEY, merged.model_dump_json())
        self.db.commit()
        return scanner_ids

    def set_enabled_scanners(self, scanner_ids: list[str]) -> list[str]:
        return self.update_scanners(scanner_ids) or []

    def get_scanner_strict_mode(self) -> bool:
        record = self._get(self.SCANNER_STRICT_MODE_KEY)
        if record is None:
            return self.settings.scanner_strict_mode
        return record.value.strip().lower() in {"1", "true", "yes", "on"}

    def set_scanner_strict_mode(self, enabled: bool) -> bool:
        self.update_scanners(strict_mode=enabled)
        return enabled

    def _enterprise_business(self) -> dict[str, str]:
        # Scanner credentials must never become selectable chat providers.
        saved = self._get(self.ENTERPRISE_BUSINESS_KEY)
        return json.loads(saved.value) if saved else {}

    def get_enterprise_business_connection(self) -> dict[str, str | bool]:
        saved = self._enterprise_business()
        return {
            "base_url": saved.get("base_url", ""),
            "has_api_key": bool(saved.get("api_key")),
            "key_encryption_enabled": key_encryption_enabled(),
        }

    def get_enterprise_business_key(self, base_url: str) -> str:
        saved = self._enterprise_business()
        if not saved.get("api_key"):
            raise ValueError("请填写企业微调模型的 API 密钥。")
        if saved["base_url"] != base_url:
            raise ValueError("修改接口地址后，请重新填写 API 密钥。")
        return reveal_api_key(saved["api_key"], self.ENTERPRISE_BUSINESS_KEY, base_url)

    def _save_enterprise_business(self, model: str, base_url: str, api_key: str) -> None:
        if not model or len(model) > 128 or not model.isprintable():
            raise ValueError("请填写有效的模型 ID，最多 128 个字符。")
        validate_base_url(base_url)
        base_url = base_url.rstrip("/")
        if base_url.endswith("/chat/completions"):
            raise ValueError("请填写 Base URL，去掉末尾的 /chat/completions。")
        validate_api_key(api_key)
        key = api_key or self.get_enterprise_business_key(base_url)
        self._set(self.ENTERPRISE_BUSINESS_KEY, json.dumps({
            "model": model,
            "base_url": base_url,
            "api_key": protect_api_key(key, self.ENTERPRISE_BUSINESS_KEY, base_url),
        }))

    def get_business_sensitive_config(self) -> dict[str, str]:
        provider_record = self._get(self.BUSINESS_SENSITIVE_PROVIDER_KEY)
        provider = self._normalize_business_sensitive_provider(
            provider_record.value if provider_record is not None else self.settings.business_sensitive_provider
        )

        if provider == "enterprise":
            saved = self._enterprise_business()
            # Include the destination in attachment review fingerprints, never the credential.
            return {"provider": provider, "model": saved.get("model", ""), "base_url": saved.get("base_url", "")}
        model_record = self._get(self.BUSINESS_SENSITIVE_MODEL_KEY)
        model = (model_record.value if model_record is not None else "").strip()
        if provider == "qwen" and model in LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS:
            model = DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL
        if not model:
            model = self.get_default_business_sensitive_model(provider)

        return {"provider": provider, "model": model}

    def set_business_sensitive_config(
        self, provider: str, model: str | None = None, *, base_url: str | None = None, api_key: str | None = None,
    ) -> dict[str, str]:
        normalized_provider = self._normalize_business_sensitive_provider(provider)
        normalized_model = (model or "").strip()
        if normalized_provider == "enterprise":
            self._save_enterprise_business(normalized_model, (base_url or "").strip(), (api_key or "").strip())
        else:
            if base_url is not None or api_key is not None:
                raise ValueError("仅企业自定义微调模型支持在此设置接口地址和密钥。")
            normalized_model = normalized_model or self.get_default_business_sensitive_model(normalized_provider)
            if normalized_provider == "qwen" and normalized_model in LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS:
                normalized_model = DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL
            self._set(self.BUSINESS_SENSITIVE_MODEL_KEY, normalized_model)
        self._set(self.BUSINESS_SENSITIVE_PROVIDER_KEY, normalized_provider)
        self.db.commit()
        return {"provider": normalized_provider, "model": normalized_model}

    def get_business_sensitive_options(self) -> list[dict[str, str]]:
        return [
            {
                "provider": "ollama",
                "model": self.get_default_business_sensitive_model("ollama"),
                "label": "Ollama / qwen3.5:4b",
                "description": "Local Ollama scanner runtime.",
            },
            {
                "provider": "qwen",
                "model": self.get_default_business_sensitive_model("qwen"),
                "label": "阿里云百炼 / qwen3.8-flash",
                "description": "OpenAI-compatible DashScope scanner runtime.",
            },
            {
                "provider": "openrouter",
                "model": self.get_default_business_sensitive_model("openrouter"),
                "label": "OpenRouter / qwen/qwen3.8-flash",
                "description": "OpenRouter multimodal runtime for text, image, and PDF review.",
            },
            {
                "provider": "bedrock",
                "model": self.get_default_business_sensitive_model("bedrock"),
                "label": "AWS Bedrock",
                "description": "Amazon Bedrock Converse API scanner runtime.",
            },
            {
                "provider": "enterprise",
                "model": self.get_default_business_sensitive_model("enterprise"),
                "label": "企业自定义微调模型",
                "description": "OpenAI 兼容的企业商务审核接口。",
            },
        ]

    def get_default_business_sensitive_model(self, provider: str) -> str:
        normalized_provider = self._normalize_business_sensitive_provider(provider)
        if normalized_provider == "enterprise":
            return self._enterprise_business().get("model", "")
        if normalized_provider == "qwen":
            configured_model = self.settings.business_sensitive_qwen_model.strip()
            if not configured_model or configured_model in LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS:
                return DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL
            return configured_model
        if normalized_provider == "bedrock":
            return self.settings.business_sensitive_bedrock_model or self.settings.bedrock_default_model
        if normalized_provider == "openrouter":
            return "qwen/qwen3.8-flash"
        return self.settings.business_sensitive_model or "qwen3.5:4b"

    def validate_enabled_scanners(self, scanner_ids: list[str]) -> list[str]:
        seen: set[str] = set()
        normalized: list[str] = []
        allowed = set(INPUT_SCANNER_IDS)
        for scanner_id in scanner_ids:
            value = str(scanner_id).strip()
            if value == "privacy_filter":
                value = "pii"
            if value not in allowed:
                raise ValueError(f"Unknown scanner id: {value}")
            if value in seen:
                continue
            seen.add(value)
            normalized.append(value)
        return normalized

    def _normalize_business_sensitive_provider(self, provider: str) -> str:
        value = (provider or "").strip().lower()
        if value not in BUSINESS_SENSITIVE_PROVIDER_IDS:
            raise ValueError(f"Unknown business-sensitive provider: {provider}")
        return value

    def _normalize_file_review_storage_profile(self, profile: str) -> str:
        value = (profile or "").strip().lower()
        if value not in FILE_REVIEW_STORAGE_PROFILES:
            raise ValueError(f"Unknown file storage profile: {profile}")
        return value

    def _set(self, key: str, value: str) -> SystemSetting:
        record = self._get(key)
        if record is None:
            record = SystemSetting(key=key, value=value)
            self.db.add(record)
        else:
            record.value = value
        return record

    def _get(self, key: str) -> SystemSetting | None:
        return self.db.scalar(select(SystemSetting).where(SystemSetting.key == key))
