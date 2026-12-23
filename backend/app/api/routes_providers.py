from urllib.parse import unquote

from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, status

from ..core.auth import get_current_user, is_demo_admin, require_admin
from ..core.db import get_db
from ..models.user import User
from ..schemas.providers import (
    ProviderCatalogResponse, ProviderConnectionResult, ProviderCredentialResponse, ProviderCredentialUpsertRequest,
)
from ..services.llm.provider_factory import get_attachment_capabilities
from ..services.provider_connection import check_provider_connection
from ..services.provider_credential_service import (
    ProviderCredentialNotFoundError,
    ProviderCredentialService,
    UnsupportedProviderError,
)
from ..services.provider_secrets import ProviderSecretError, key_encryption_enabled


router = APIRouter(prefix="/api/providers", tags=["providers"])


def _url_contains_model(item: ProviderCredentialResponse) -> bool:
    # Some deployments include the model identifier in the base URL.
    url = unquote(item.base_url).casefold()
    return any(name and name.casefold() in url for name in (model.rsplit("/", 1)[-1] for model in item.models))


def _visible_provider(
    item: ProviderCredentialResponse, user: User, service: ProviderCredentialService,
) -> ProviderCredentialResponse:
    # A first draft has no session yet. Use the same model selection as session creation.
    capabilities = get_attachment_capabilities(item.provider)
    if user.role == "user":
        item.masked_api_key = None
    if is_demo_admin(user):
        if capabilities:
            item.attachment_mime_types_by_model = {"": capabilities.get(service.demo_default_model(item.provider), [])}
        if _url_contains_model(item):
            item.base_url = ""
        item.default_model = ""
        item.models = []
    else:
        item.attachment_mime_types_by_model = {
            model: capabilities[model] for model in item.models if model in capabilities
        }
    return item


def _apply_role_limits(
    payload: ProviderCredentialUpsertRequest, user: User, service: ProviderCredentialService,
) -> ProviderCredentialUpsertRequest:
    if not is_demo_admin(user):
        return payload
    if payload.create_only or payload.models or (payload.default_model or "").strip():
        raise HTTPException(status_code=403, detail="演示管理员仅可编辑已有平台的地址和密钥。")
    try:
        current = service.get_provider(payload.provider)
    except UnsupportedProviderError:
        raise HTTPException(status_code=403, detail="演示管理员不能添加平台。") from None
    if payload.display_name is not None and payload.display_name != current.display_name:
        raise HTTPException(status_code=403, detail="演示管理员不能更改平台名称。")
    # A key or endpoint edit must not discard the hidden model catalog.
    return payload.model_copy(update={
        "models": current.models,
        "default_model": service.demo_default_model(current.provider),
        "base_url": payload.base_url or current.base_url,
    })


@router.get("", response_model=ProviderCatalogResponse)
def list_providers(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProviderCatalogResponse:
    service = ProviderCredentialService(db)
    providers = service.list_providers()
    return ProviderCatalogResponse(
        providers=[_visible_provider(item, current_user, service) for item in providers],
        key_encryption_enabled=key_encryption_enabled() if current_user.role in {"admin", "admin_demo"} else None,
    )


@router.get("/{provider}", response_model=ProviderCredentialResponse)
def get_provider(
    provider: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProviderCredentialResponse:
    try:
        service = ProviderCredentialService(db)
        return _visible_provider(service.get_provider(provider), current_user, service)
    except UnsupportedProviderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("", response_model=ProviderCredentialResponse, status_code=status.HTTP_201_CREATED)
def upsert_provider(
    payload: ProviderCredentialUpsertRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ProviderCredentialResponse:
    try:
        service = ProviderCredentialService(db)
        payload = _apply_role_limits(payload, current_user, service)
        return _visible_provider(service.upsert_provider(payload), current_user, service)
    except (UnsupportedProviderError, ProviderSecretError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/test", response_model=ProviderConnectionResult)
def test_provider_connection(
    payload: ProviderCredentialUpsertRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ProviderConnectionResult:
    try:
        service = ProviderCredentialService(db)
        payload = _apply_role_limits(payload, current_user, service)
        draft = service.prepare_provider(payload)
        return check_provider_connection(draft)
    except (UnsupportedProviderError, ProviderSecretError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/{provider}", status_code=status.HTTP_204_NO_CONTENT)
def delete_provider(
    provider: str,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> None:
    try:
        ProviderCredentialService(db).delete_provider(provider)
    except (ProviderCredentialNotFoundError, UnsupportedProviderError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
