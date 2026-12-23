import ipaddress
import re
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..core.provider_catalog import ProviderDefinition, get_provider_catalog
from ..models.chat_session import ChatSession
from ..models.provider_credential import ProviderCredential
from ..models.system_setting import SystemSetting
from ..schemas.providers import ProviderCredentialResponse, ProviderCredentialUpsertRequest
from .provider_secrets import ProviderSecretError, protect_api_key, reveal_api_key


class ProviderCredentialNotFoundError(Exception):
    pass


class UnsupportedProviderError(ValueError):
    pass


class ProviderInUseError(ValueError):
    pass


RETIRED_QWEN_MODELS = {"qwen-plus", "qwen3.6-plus"}
REQUIRED_QWEN_MODELS = ("qwen3.8-flash",)
OPENROUTER_DEFAULT_MODEL = "qwen/qwen3.8-flash"
LOCAL_PREFIX = "chat.local_provider."
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def validate_base_url(url: str, *, local: bool = False, has_key: bool = False) -> None:
    if len(url) > 255 or re.search(r"[\s\\?#\x00-\x1f\x7f]", url):
        raise UnsupportedProviderError("接口地址不能包含空格、查询参数或片段，且最多为 255 个字符。")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"https", "http"} or not host or parsed.username is not None
                or host.endswith(".") or "%" in parsed.netloc or parsed.port == 0
                or not re.fullmatch(r"(?:\[[0-9a-fA-F:.]+\]|[^:\[\]]+)(?::[0-9]+)?", parsed.netloc)):
            raise ValueError
    except ValueError:
        raise UnsupportedProviderError("请填写完整的接口地址，且不要在地址中填写账号或密钥。") from None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
        if re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", host):
            raise UnsupportedProviderError("请填写标准 IP 地址。") from None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if host in {"metadata", "metadata.google.internal", "instance-data", "instance-data.ec2.internal"} or (
        address and (address.is_link_local or address.is_unspecified or address.is_multicast
                     or str(address) in {"fd00:ec2::254", "100.100.100.200", "168.63.129.16"})
    ):
        raise UnsupportedProviderError("不支持此接口地址。")
    private_ip = address is not None and any(address in net for net in PRIVATE_NETWORKS)
    if local and address and not (address.is_loopback or private_ip):
        raise UnsupportedProviderError("企业本地平台请使用本机、私网 IP 或企业 HTTPS 域名。")
    if local and private_ip and parsed.scheme == "http":
        if has_key:
            raise UnsupportedProviderError("通过私网发送密钥时需要 HTTPS。")
        return
    if parsed.scheme != "https" and not (host == "localhost" or address and address.is_loopback):
        raise UnsupportedProviderError("远程模型平台需要使用 HTTPS，本机回环地址可使用 HTTP。")


def validate_api_key(key: str) -> None:
    if key and (not re.fullmatch(r"[!-~]{1,340}", key) or key.startswith("gateway:v1:")):
        raise UnsupportedProviderError("密钥须由不超过 340 个可见 ASCII 字符组成，不能包含空格。")


def _custom_definition(credential: ProviderCredential, local: bool) -> ProviderDefinition:
    return ProviderDefinition(
        provider=credential.provider,
        display_name=credential.display_name,
        default_base_url=credential.base_url,
        default_models=tuple(credential.models_json or [credential.default_model]),
        requires_api_key=not local,
    )


class ProviderCredentialService:
    def __init__(self, db: Session):
        self.db = db
        self.catalog = get_provider_catalog()

    def _local_providers(self) -> set[str]:
        # Keep the deployment marker separate from both model IDs and credentials.
        keys = self.db.scalars(select(SystemSetting.key).where(
            SystemSetting.key.startswith(LOCAL_PREFIX), SystemSetting.value == "1",
        ))
        return {key.removeprefix(LOCAL_PREFIX) for key in keys if key.startswith(LOCAL_PREFIX)}

    def _dependencies(self) -> dict[str, dict[str, str]]:
        from .system_setting_service import SystemSettingService

        dependencies: dict[str, dict[str, str]] = {}
        for provider, model in self.db.execute(select(ChatSession.provider, ChatSession.model).distinct()):
            dependencies.setdefault(provider, {})[model] = "聊天会话正在使用，请先切换会话模型。"
        settings = SystemSettingService(self.db)
        image = settings.get_saved_image_recognition_config()
        if image:
            dependencies.setdefault(image.provider, {})[image.model] = "图片审核正在使用，请先切换检测规则中的模型。"
        business = settings.get_business_sensitive_config()
        if business["provider"] != "enterprise" and settings.get_rule_policy().business_model_required:
            dependencies.setdefault(business["provider"], {})[business["model"]] = "商务审核正在使用，请先切换检测规则中的模型。"
        return dependencies

    def annotate_management(self, providers: list[ProviderCredentialResponse]) -> None:
        dependencies = self._dependencies()
        for item in providers:
            locks = dependencies.get(item.provider, {})
            item.deletion_blocked_reason = next(iter(locks.values()), None)
            item.locked_models = {model: note for model, note in locks.items() if model in item.models}
            if item.provider in {"qwen", "openrouter"}:
                required = REQUIRED_QWEN_MODELS if item.provider == "qwen" else (OPENROUTER_DEFAULT_MODEL,)
                for model in required:
                    item.locked_models.setdefault(model, "平台保留模型，不能删除。")

    def list_providers(self) -> list[ProviderCredentialResponse]:
        stored = {
            item.provider: item
            for item in self.db.scalars(select(ProviderCredential).order_by(ProviderCredential.provider)).all()
        }
        providers: list[ProviderCredentialResponse] = []

        for provider_name, definition in self.catalog.items():
            credential = stored.get(provider_name)
            providers.append(self._build_response(definition, credential))

        local = self._local_providers()
        for name, credential in stored.items():
            if name not in self.catalog:
                providers.append(self._build_response(_custom_definition(credential, name in local), credential))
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

    def prepare_provider(self, payload: ProviderCredentialUpsertRequest, *, testing: bool = False) -> ProviderCredential:
        """Resolve and validate a detached draft shared by save and connection test."""
        provider = payload.provider.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", provider):
            raise UnsupportedProviderError("平台标识须以字母开头，仅可包含英文字母、数字、下划线和短横线，最多 64 位。")
        saved = self._get_credential_record(provider)
        builtin = self.catalog.get(provider)
        if (payload.create_only and (builtin or saved)) or (builtin and (payload.is_custom or payload.is_enterprise_local)):
            raise UnsupportedProviderError("平台标识已存在，请更换后重试。")
        if not builtin and not saved and not payload.is_custom:
            raise UnsupportedProviderError("平台不存在，请先添加自定义平台。")
        local = provider in self._local_providers() if saved and not builtin else False
        if saved and payload.is_enterprise_local is not None and payload.is_enterprise_local != local:
            raise UnsupportedProviderError("已保存的平台不能更改部署类型。")
        if not saved:
            local = bool(payload.is_enterprise_local)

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
            validate_base_url(base_url, local=local, has_key=bool((payload.api_key or "").strip()))
            base_url = base_url.rstrip("/")
            if not builtin and base_url.endswith("/chat/completions"):
                raise UnsupportedProviderError("请填写 Base URL，去掉末尾的 /chat/completions。")

        requested_models = payload.models
        if requested_models is not None and not any(model.strip() for model in requested_models):
            raise UnsupportedProviderError("请至少保留一个模型。")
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
        if local and key:
            validate_base_url(base_url, local=True, has_key=True)
        if not builtin and not saved and not local and not key:
            raise UnsupportedProviderError("新增平台时请填写 API 密钥。")
        if testing and not key and not local and (not builtin or builtin.requires_api_key):
            raise UnsupportedProviderError("请先填写 API 密钥。")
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
        current_models = credential.models_json if credential else (
            self.catalog[draft.provider].default_models if draft.provider in self.catalog else ()
        )
        removed = set(current_models) - set(draft.models_json)
        if removed:
            locks = self._dependencies().get(draft.provider, {})
            for model in removed:
                if model in locks:
                    raise ProviderInUseError(locks[model])
        if credential is None:
            credential = ProviderCredential(provider=draft.provider)
            self.db.add(credential)
            if payload.is_enterprise_local:
                self.db.add(SystemSetting(key=LOCAL_PREFIX + draft.provider, value="1"))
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
        locks = self._dependencies().get(credential.provider)
        if locks:
            raise ProviderInUseError(next(iter(locks.values())))
        self.db.execute(delete(SystemSetting).where(SystemSetting.key == LOCAL_PREFIX + credential.provider))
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
            is_enterprise_local=credential.provider not in self.catalog and not definition.requires_api_key,
            configured=bool(key) or (not definition.requires_api_key and not credential.api_key),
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
            return _custom_definition(credential, normalized in self._local_providers())
        if definition is None:
            raise UnsupportedProviderError("平台不存在或已删除，请重新选择。")
        return definition

    def _mask_api_key(self, api_key: str) -> str:
        return "********" if len(api_key) <= 8 else f"********{api_key[-4:]}"
