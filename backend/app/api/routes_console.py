from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..core.auth import is_demo_admin, require_admin
from ..core.db import get_db
from ..core.provider_catalog import get_provider_catalog
from ..models.user import User
from ..schemas.console import (
    BusinessSensitiveScannerConfigUpdateRequest,
    BusinessSensitiveScannerOption,
    ConsoleScannersResponse,
    ConsoleScannersUpdateRequest,
    ConsoleSummaryResponse,
    LastScanResponse,
    ManagementDashboardResponse,
    ScannerPerformanceResponse,
    TokenUsageMonitoringResponse,
)
from ..schemas.image_recognition import (
    IMAGE_INPUT_SUPPORT, ImageRecognitionConfigResponse, ImageRecognitionConfigUpdate, ImageRecognitionPlatformConfig,
)
from ..schemas.pii import PiiConfig, PiiConfigUpdate
from ..services.console_service import ConsoleService
from ..services.provider_credential_service import ProviderCredentialService
from ..services.system_setting_service import INPUT_SCANNER_IDS, SystemSettingService


router = APIRouter(prefix="/api/console", tags=["console"])


def _platform_model(db: Session, provider: str, model: str | None) -> str:
    if model and model.strip():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="演示管理员只能选择平台。")
    return ProviderCredentialService(db).demo_default_model(provider)


def _scanners_for_user(response: ConsoleScannersResponse, user: User) -> ConsoleScannersResponse:
    if not is_demo_admin(user):
        return response
    # Both reads and writes return the full rule catalog, including runtime diagnostics.
    for scanner in response.scanners:
        scanner.detail = ""
        if scanner.id == "pii":
            scanner.name = "PII"
    if business := response.business_sensitive_config:
        catalog = get_provider_catalog()
        business.model = ""
        business.detail = ""
        business.enterprise = None
        business.options = [
            BusinessSensitiveScannerOption(
                provider=provider, label=catalog[provider].display_name, model="", description="",
            )
            for provider in dict.fromkeys(option.provider for option in business.options)
            if provider in catalog
        ]
    response.pii_config = None
    return response


@router.get("/scanners/image-recognition", response_model=ImageRecognitionConfigResponse)
def get_image_recognition_config(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ImageRecognitionConfigResponse:
    return SystemSettingService(db).get_image_recognition_settings(include_models=not is_demo_admin(current_user))


@router.put("/scanners/image-recognition", response_model=ImageRecognitionConfigResponse)
def update_image_recognition_config(
    payload: ImageRecognitionConfigUpdate | ImageRecognitionPlatformConfig,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ImageRecognitionConfigResponse:
    settings = SystemSettingService(db)
    demo = is_demo_admin(current_user)
    if demo:
        payload = ImageRecognitionConfigUpdate(
            provider=payload.provider, mode=payload.mode, thresholds=payload.thresholds,
            model=_platform_model(db, payload.provider, payload.model),
        )
    elif not isinstance(payload, ImageRecognitionConfigUpdate):
        raise HTTPException(status_code=422, detail="请选择图像识别模型。")
    if payload.mode != "ocr" and IMAGE_INPUT_SUPPORT.get(payload.provider, {}).get(payload.model) is False:
        raise HTTPException(status_code=422, detail="该模型仅支持文本，请切换为仅 OCR 文字识别或选择支持图片输入的模型。")
    settings.set_image_recognition_config(payload)
    return settings.get_image_recognition_settings(include_models=not demo)


@router.delete("/scanners/image-recognition", response_model=ImageRecognitionConfigResponse)
def reset_image_recognition_config(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ImageRecognitionConfigResponse:
    settings = SystemSettingService(db)
    settings.reset_image_recognition_config()
    return settings.get_image_recognition_settings(include_models=not is_demo_admin(current_user))


@router.put("/scanners/pii", response_model=ConsoleScannersResponse)
def update_pii_scanner_config(
    payload: PiiConfigUpdate,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ConsoleScannersResponse:
    if is_demo_admin(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="演示管理员不能修改 PII 识别方案。")
    try:
        return ConsoleService(db).update_pii_config(PiiConfig(**payload.model_dump()))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/performance", response_model=ScannerPerformanceResponse)
def get_scanner_performance(
    window_hours: int = Query(default=24, ge=1, le=720),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ScannerPerformanceResponse:
    report = ConsoleService(db).get_scanner_performance(window_hours=window_hours)
    if is_demo_admin(current_user):
        for metric in report.scanners:
            if metric.scanner not in INPUT_SCANNER_IDS:
                metric.scanner = "prompt_injection_and_topics" if metric.scanner == "qwen3guard" else "other"
    return report


@router.get("/summary", response_model=ConsoleSummaryResponse)
def get_summary(
    username: str | None = Query(default=None, max_length=128),
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ConsoleSummaryResponse:
    summary = ConsoleService(db).get_summary(username=username)
    if is_demo_admin(current_user):
        summary.model = ""
    return summary


@router.get("/scanners", response_model=ConsoleScannersResponse)
def get_scanners(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ConsoleScannersResponse:
    return _scanners_for_user(ConsoleService(db).get_scanners(), current_user)


@router.put("/scanners", response_model=ConsoleScannersResponse)
def update_scanners(
    payload: ConsoleScannersUpdateRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ConsoleScannersResponse:
    try:
        response = ConsoleService(db).update_scanners(
            payload.enabled_scanners, strict_mode=payload.strict_mode, rule_policy=payload.rule_policy,
        )
        return _scanners_for_user(response, current_user)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.put("/scanners/business-sensitive", response_model=ConsoleScannersResponse)
def update_business_sensitive_scanner_config(
    payload: BusinessSensitiveScannerConfigUpdateRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ConsoleScannersResponse:
    try:
        model = payload.model
        if is_demo_admin(current_user):
            if payload.provider == "enterprise" or payload.base_url is not None or payload.api_key is not None:
                raise HTTPException(status_code=403, detail="演示管理员不能配置企业微调模型。")
            model = _platform_model(db, payload.provider, model)
        response = ConsoleService(db).update_business_sensitive_config(
            provider=payload.provider, model=model, base_url=payload.base_url,
            api_key=payload.api_key.get_secret_value() if payload.api_key is not None else None,
        )
        return _scanners_for_user(response, current_user)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/last-scan", response_model=LastScanResponse)
def get_last_scan(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> LastScanResponse:
    scan = ConsoleService(db).get_last_scan()
    if is_demo_admin(current_user):
        if scan.status == "send_failed":
            scan.blocked_reason = "当前平台未能处理请求。"
        elif scan.blocked_reason and scan.model:
            scan.blocked_reason = scan.blocked_reason.replace(scan.model, "[模型]")
        scan.model = ""
        if scan.pii_metadata:
            scan.pii_metadata = {
                key: scan.pii_metadata[key] for key in ("enabled", "actual_engine")
                if key in scan.pii_metadata
            }
    return scan


@router.get("/dashboard", response_model=ManagementDashboardResponse)
def get_dashboard(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ManagementDashboardResponse:
    return ConsoleService(db).get_management_dashboard(include_models=not is_demo_admin(current_user))


@router.get("/token-usage", response_model=TokenUsageMonitoringResponse)
def get_token_usage(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> TokenUsageMonitoringResponse:
    usage = ConsoleService(db).get_token_usage_monitoring()
    if is_demo_admin(current_user):
        for user in usage.users:
            user.primary_model = ""
    return usage
