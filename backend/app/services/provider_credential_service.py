import ipaddress
import re
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..core.provider_catalog import ProviderDefinition, get_provider_catalog
from ..models.provider_credential import ProviderCredential
from ..schemas.providers import ProviderCredentialResponse, ProviderCredentialUpsertRequest
from .provider_secrets import ProviderSecretError, protect_api_key, reveal_api_key


class ProviderCredentialNotFoundError(Exception):
    pass


class UnsupportedProviderError(ValueError):
    pass


RETIRED_QWEN_MODELS = {"qwen-plus", "qwen3.6-plus"}
REQUIRED_QWEN_MODELS = ("qwen3.8-flash",)
OPENROUTER_DEFAULT_MODEL = "qwen/qwen3.8-flash"


def validate_base_url(url: str) -> None:
    if len(url) > 255 or re.search(r"[\s\\?#\x00-\x1f\x7f]", url):
        raise UnsupportedProviderError("接口地址不能包含空格、查询参数或片段，且最多为 255 个字符。")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"https", "http"} or not host or parsed.username is not None
                or "%" in parsed.netloc or parsed.port == 0):
            raise ValueError
    except ValueError:
        raise UnsupportedProviderError("请填写完整的接口地址，且不要在地址中填写账号或密钥。") from None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address and (address.is_link_local or address.is_unspecified or address.is_multicast):
        raise UnsupportedProviderError("不支持此接口地址。")
    if parsed.scheme != "https" and not (host == "localhost" or address and address.is_loopback):
        raise UnsupportedProviderError("远程模型平台需要使用 HTTPS，本机回环地址可使用 HTTP。")


def validate_api_key(key: str) -> None:
    if key and (not re.fullmatch(r"[!-~]{1,340}", key) or key.startswith("gateway:v1:")):
        raise UnsupportedProviderError("密钥须由不超过 340 个可见 ASCII 字符组成，不能包含空格。")


def _custom_definition(credential: ProviderCredential) -> ProviderDefinition:
    return ProviderDefinition(
        provider=credential.provider,
        display_name=credential.display_name,
        default_base_url=credential.base_url,
        default_models=tuple(credential.models_json or [credential.default_model]),
    )


class ProviderCredentialService:
    def __init__(self, db: Session):
        self.db = db
        self.catalog = get_provider_catalog()

    def list_providers(self) -> list[ProviderCredentialResponse]:
        stored = {
            item.provider: item
            for item in self.db.scalars(select(ProviderCredential).order_by(ProviderCredential.provider)).all()
        }
        providers: list[ProviderCredentialResponse] = []

        for provider_name, definition in self.catalog.items():
            credential = stored.get(provider_name)
            providers.append(self._build_response(definition, credential))

        for name, credential in stored.items():
            if name not in self.catalog:
                providers.append(self._build_response(_custom_definition(credential), credential))
        return providers

    def get_provider(self, provider: str) -> ProviderCredentialResponse:
        credential = self._get_credential_record(provider)
        definition = self._get_definition(provider, credential)
        return self._build_response(definition, credential)

    def demo_default_model(self, provider: str) -> str:
        """Resolve the model server-side for a platform-only selection."""
        normalized = provider.strip().lower()
        if normalized == "openrouter":
            return OPENROUTER_DEFAULT_MODEL
        if normalized == "qwen":
            return REQUIRED_QWEN_MODELS[0]
        return self.get_provider(normalized).default_model

    def get_credential_record(self, provider: str) -> ProviderCredential | None:
        credential = self._get_credential_record(provider)
        self._get_definition(provider, credential)
        return credential

    def require_credential(self, provider: str) -> ProviderCredential:
        credential = self._get_credential_record(provider)
        definition = self._get_definition(provider, credential)
        if definition.requires_api_key and (not credential or not credential.api_key):
            raise ProviderCredentialNotFoundError(f"No API key is configured for provider '{provider}'.")
        if credential is None:
            return ProviderCredential(
                provider=definition.provider, display_name=definition.display_name, api_key="",
                base_url=definition.default_base_url, default_model=definition.default_models[0],
                models_json=list(definition.default_models),
            )
        # Never place plaintext into a session-managed encrypted record.
        return ProviderCredential(
            provider=credential.provider, display_name=credential.display_name,
            api_key=reveal_api_key(credential.api_key, credential.provider, credential.base_url),
            base_url=credential.base_url, default_model=credential.default_model,
            models_json=credential.models_json,
        )

    def prepare_provider(self, payload: ProviderCredentialUpsertRequest) -> ProviderCredential:
        """Resolve and validate a detached draft shared by save and connection test."""
        provider = payload.provider.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", provider):
            raise UnsupportedProviderError("平台标识须以字母开头，仅可包含英文字母、数字、下划线和短横线，最多 64 位。")
        saved = self._get_credential_record(provider)
        builtin = self.catalog.get(provider)
        if (payload.create_only and (builtin or saved)) or (builtin and payload.is_custom):
            raise UnsupportedProviderError("平台标识已存在，请更换后重试。")
        if not builtin and not saved and not payload.is_custom:
            raise UnsupportedProviderError("平台不存在，请先添加自定义平台。")

        name = payload.display_name
        if builtin:
            name = builtin.display_name
        elif name is None and saved:
            name = saved.display_name
        name = (name or "").strip()
        if not name or len(name) > 128 or not name.isprintable():
            raise UnsupportedProviderError("平台名称不能为空，且最多为 128 个字符。")

        base_url = (payload.base_url or "").strip()
        if builtin and provider == "bedrock":
            base_url = builtin.default_base_url
        else:
            if not base_url and saved:
                base_url = saved.base_url
            if not base_url and builtin:
                base_url = builtin.default_base_url
            validate_base_url(base_url)
            base_url = base_url.rstrip("/")

        requested_models = payload.models
        if requested_models is None and saved:
            requested_models = saved.models_json
        models = self._normalize_models(requested_models, builtin)
        if not models:
            raise UnsupportedProviderError("请至少填写一个模型名称。")
        if any(len(model) > 128 or not model.isprintable() for model in models):
            raise UnsupportedProviderError("每个模型名称最多为 128 个字符，且不能包含控制字符。")
        default = (payload.default_model or "").strip() or (
            saved.default_model if saved and saved.default_model in models else models[0]
        )
        if default not in models:
            raise UnsupportedProviderError("默认模型必须在模型列表中。")

        key = (payload.api_key or "").strip()
        if key and payload.clear_api_key:
            raise UnsupportedProviderError("请勿在清除密钥时同时填写新密钥。")
        validate_api_key(key)
        if builtin and not builtin.requires_api_key:
            key = ""
        elif not key and not payload.clear_api_key and saved and saved.api_key:
            if base_url != saved.base_url.rstrip("/"):
                raise UnsupportedProviderError("修改接口地址后，请重新填写 API 密钥。")
            key = reveal_api_key(saved.api_key, provider, saved.base_url)
        if not builtin and not saved and not key:
            raise UnsupportedProviderError("新增平台时请填写 API 密钥。")
        return ProviderCredential(
            provider=provider, display_name=name, api_key=key, base_url=base_url,
            default_model=default, models_json=models,
        )

    def upsert_provider(self, payload: ProviderCredentialUpsertRequest) -> ProviderCredentialResponse:
        draft = self.prepare_provider(payload)
        encrypted = protect_api_key(draft.api_key, draft.provider, draft.base_url)
        if len(encrypted) > 512:
            raise UnsupportedProviderError("密钥过长，请更新密钥后重试。")
        credential = self._get_credential_record(draft.provider)
        if credential is None:
            credential = ProviderCredential(provider=draft.provider)
            self.db.add(credential)
        elif payload.create_only:
            raise UnsupportedProviderError("平台标识已存在，请更换后重试。")
        credential.display_name = draft.display_name
        credential.api_key = encrypted
        credential.base_url = draft.base_url
        credential.default_model = draft.default_model
        credential.models_json = draft.models_json
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise UnsupportedProviderError("平台配置保存冲突，请刷新后重试。") from None
        self.db.refresh(credential)
        return self._build_response(self._get_definition(draft.provider, credential), credential)

    def delete_provider(self, provider: str) -> None:
        credential = self.get_credential_record(provider)
        if credential is None:
            raise ProviderCredentialNotFoundError(f"No saved API key was found for provider '{provider}'.")
        self.db.delete(credential)
        self.db.commit()

    def _build_response(
        self,
        definition: ProviderDefinition,
        credential: ProviderCredential | None,
    ) -> ProviderCredentialResponse:
        if credential is None:
            return ProviderCredentialResponse(
                provider=definition.provider,
                display_name=definition.display_name,
                configured=not definition.requires_api_key,
                requires_api_key=definition.requires_api_key,
                masked_api_key=None,
                base_url=definition.default_base_url,
                default_model=definition.default_models[0],
                models=list(definition.default_models),
                updated_at=None,
            )

        stored_models = [(item or "").strip() for item in (credential.models_json or [])]
        models = self._normalize_models(stored_models, definition)
        if definition.provider == "openrouter" and OPENROUTER_DEFAULT_MODEL not in stored_models:
            default_model = OPENROUTER_DEFAULT_MODEL
        else:
            default_model = credential.default_model if credential.default_model in models else models[0]
        try:
            key = reveal_api_key(credential.api_key, credential.provider, credential.base_url)
        except ProviderSecretError:
            # Keep the catalog accessible so an administrator can replace a lost key.
            key = ""
        return ProviderCredentialResponse(
            provider=credential.provider,
            display_name=definition.display_name,
            is_custom=credential.provider not in self.catalog,
            configured=bool(key) or not definition.requires_api_key,
            requires_api_key=definition.requires_api_key,
            masked_api_key=self._mask_api_key(key) if key else None,
            base_url=credential.base_url,
            default_model=default_model,
            models=models,
            updated_at=credential.updated_at,
        )

    def _normalize_models(self, models: list[str] | None, definition: ProviderDefinition | None) -> list[str]:
        normalized = [(item or "").strip() for item in (models or [])]
        normalized = list(dict.fromkeys(item for item in normalized if item))
        if definition is None:
            return normalized
        normalized = normalized or list(definition.default_models)
        if definition.provider == "qwen":
            normalized = [item for item in normalized if item not in RETIRED_QWEN_MODELS]
            normalized.extend(item for item in REQUIRED_QWEN_MODELS if item not in normalized)
        elif definition.provider == "openrouter" and OPENROUTER_DEFAULT_MODEL not in normalized:
            normalized.insert(0, OPENROUTER_DEFAULT_MODEL)
        return normalized

    def _get_credential_record(self, provider: str) -> ProviderCredential | None:
        stmt = select(ProviderCredential).where(ProviderCredential.provider == provider.strip().lower())
        return self.db.scalar(stmt)

    def _get_definition(self, provider: str, credential: ProviderCredential | None) -> ProviderDefinition:
        normalized = provider.lower().strip()
        definition = self.catalog.get(normalized)
        if not definition and credential:
            return _custom_definition(credential)
        if definition is None:
            raise UnsupportedProviderError("平台不存在或已删除，请重新选择。")
        return definition

    def _mask_api_key(self, api_key: str) -> str:
        return "********" if len(api_key) <= 8 else f"********{api_key[-4:]}"
