from urllib.parse import unquote

from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, status

from ..core.auth import get_current_user, is_demo_admin, require_admin
from ..core.db import get_db
from ..models.user import User
from ..schemas.providers import ProviderCatalogResponse, ProviderCredentialResponse, ProviderCredentialUpsertRequest
from ..services.llm.provider_factory import get_attachment_capabilities
from ..services.provider_credential_service import (
    ProviderCredentialNotFoundError,
    ProviderCredentialService,
    UnsupportedProviderError,
)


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


@router.get("", response_model=ProviderCatalogResponse)
def list_providers(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProviderCatalogResponse:
    service = ProviderCredentialService(db)
    providers = service.list_providers()
    return ProviderCatalogResponse(providers=[_visible_provider(item, current_user, service) for item in providers])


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
        if is_demo_admin(current_user):
            if payload.models or (payload.default_model or "").strip():
                raise HTTPException(status_code=403, detail="Admin (Demo) 使用平台默认模型。")
            current = service.get_provider(payload.provider.strip())
            # A key or endpoint edit must not discard the hidden model catalog.
            payload.models = current.models
            payload.default_model = service.demo_default_model(current.provider)
            if not payload.base_url and _url_contains_model(current):
                payload.base_url = current.base_url
        return _visible_provider(service.upsert_provider(payload), current_user, service)
    except UnsupportedProviderError as exc:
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
