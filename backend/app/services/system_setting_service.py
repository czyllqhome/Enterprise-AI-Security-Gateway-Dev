import json
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..models.system_setting import SystemSetting
from ..schemas.image_recognition import (
    IMAGE_PROVIDERS, ImageProviderOption, ImageRecognitionConfig, ImageRecognitionConfigResponse,
    ImageRecognitionPlatformConfig,
)
from ..schemas.pii import PiiConfig
from .provider_credential_service import ProviderCredentialService

INPUT_SCANNER_IDS = (
    "bancode",
    "prompt_injection",
    "ban_topics",
    "pii",
    "business_sensitive",
    "custom_regex",
)

BUSINESS_SENSITIVE_PROVIDER_IDS = ("ollama", "qwen", "openrouter", "bedrock")
LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS = {"deepseek-v4-flash"}
DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL = "qwen3.8-flash"
FILE_REVIEW_STORAGE_PROFILES = ("windows", "linux")


class SystemSettingService:
    PII_CONFIG_KEY = "guardrail.pii_config"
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
        return ImageRecognitionConfigResponse(configured=saved is not None, config=config, providers=providers)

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

    def set_enabled_scanners(self, scanner_ids: list[str]) -> list[str]:
        validated = self.validate_enabled_scanners(scanner_ids)
        self._set(self.ENABLED_SCANNERS_KEY, json.dumps(validated))
        self.db.commit()
        return validated

    def get_scanner_strict_mode(self) -> bool:
        record = self._get(self.SCANNER_STRICT_MODE_KEY)
        if record is None:
            return self.settings.scanner_strict_mode
        return record.value.strip().lower() in {"1", "true", "yes", "on"}

    def set_scanner_strict_mode(self, enabled: bool) -> bool:
        self._set(self.SCANNER_STRICT_MODE_KEY, json.dumps(enabled))
        self.db.commit()
        return enabled

    def get_business_sensitive_config(self) -> dict[str, str]:
        provider_record = self._get(self.BUSINESS_SENSITIVE_PROVIDER_KEY)
        provider = self._normalize_business_sensitive_provider(
            provider_record.value if provider_record is not None else self.settings.business_sensitive_provider
        )

        model_record = self._get(self.BUSINESS_SENSITIVE_MODEL_KEY)
        model = (model_record.value if model_record is not None else "").strip()
        if provider == "qwen" and model in LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS:
            model = DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL
        if not model:
            model = self.get_default_business_sensitive_model(provider)

        return {"provider": provider, "model": model}

    def set_business_sensitive_config(self, provider: str, model: str | None = None) -> dict[str, str]:
        normalized_provider = self._normalize_business_sensitive_provider(provider)
        normalized_model = (model or "").strip() or self.get_default_business_sensitive_model(normalized_provider)
        if normalized_provider == "qwen" and normalized_model in LEGACY_QWEN_BUSINESS_SENSITIVE_MODELS:
            normalized_model = DEFAULT_QWEN_BUSINESS_SENSITIVE_MODEL
        self._set(self.BUSINESS_SENSITIVE_PROVIDER_KEY, normalized_provider)
        self._set(self.BUSINESS_SENSITIVE_MODEL_KEY, normalized_model)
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
        ]

    def get_default_business_sensitive_model(self, provider: str) -> str:
        normalized_provider = self._normalize_business_sensitive_provider(provider)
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
