from urllib.parse import unquote

from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, status

from ..core.auth import get_current_user, is_admin, is_demo_admin, require_admin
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
    ProviderInUseError,
    UnsupportedProviderError,
)
from ..services.provider_secrets import ProviderSecretError, key_encryption_enabled


router = APIRouter(prefix="/api/providers", tags=["providers"])


def _url_contains_model(item: ProviderCredentialResponse) -> bool:
    # Some deployments include the model identifier in the base URL.
    url = unquote(item.base_url).casefold()
    return any(name and name.casefold() in url for name in (model.rsplit("/", 1)[-1] for model in item.models))


def _visible_provider(
    item: ProviderCredentialResponse, user: User, service: ProviderCredentialService, *, manage: bool = False,
) -> ProviderCredentialResponse:
    # A first draft has no session yet. Use the same model selection as session creation.
    capabilities = get_attachment_capabilities(item.provider)
    if user.role == "user":
        item.masked_api_key = None
        if item.is_enterprise_local:
            item.base_url = ""
    if is_demo_admin(user) and not manage:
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
    manage: bool = False,
) -> ProviderCatalogResponse:
    if manage and not is_admin(current_user):
        raise HTTPException(status_code=403, detail="仅管理员可管理模型平台。")
    service = ProviderCredentialService(db)
    providers = service.list_providers()
    if manage:
        service.annotate_management(providers)
    return ProviderCatalogResponse(
        providers=[_visible_provider(item, current_user, service, manage=manage) for item in providers],
        key_encryption_enabled=key_encryption_enabled() if is_admin(current_user) else None,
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
        return _visible_provider(service.upsert_provider(payload), current_user, service, manage=True)
    except ProviderInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
        draft = service.prepare_provider(payload, testing=True)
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
    except ProviderInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ProviderCredentialNotFoundError, UnsupportedProviderError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
