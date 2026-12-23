from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError

from ..core.auth import is_demo_admin, require_admin
from ..core.db import get_db
from ..models.user import User
from ..schemas.console import (
    BusinessSensitiveScannerConfigUpdateRequest,
    ConsoleScannersResponse,
    ConsoleScannersUpdateRequest,
    ConsoleSummaryResponse,
    LastScanResponse,
    ManagementDashboardResponse,
    ScannerPerformanceResponse,
    TokenUsageMonitoringResponse,
)
from ..schemas.image_recognition import (
    IMAGE_INPUT_SUPPORT, ImageRecognitionConfig, ImageRecognitionConfigResponse, ImageRecognitionConfigUpdate,
    ImageRecognitionRulesResponse,
)
from ..schemas.pii import PiiConfig, PiiConfigUpdate
from ..services.console_service import ConsoleService
from ..services.system_setting_service import INPUT_SCANNER_IDS, SystemSettingService


router = APIRouter(prefix="/api/console", tags=["console"])
ImageSettingsResponse = ImageRecognitionConfigResponse | ImageRecognitionRulesResponse


def _require_scanner_runtime_admin(user: User = Depends(require_admin)) -> User:
    if is_demo_admin(user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="演示管理员不能修改检测引擎配置。")
    return user


def _scanners_for_user(response: ConsoleScannersResponse, user: User) -> ConsoleScannersResponse:
    if not is_demo_admin(user):
        return response
    # Strip bindings and runtime diagnostics from both read and write responses.
    for scanner in response.scanners:
        scanner.detail = ""
        if scanner.id == "pii":
            scanner.name = "PII"
    response.business_sensitive_config = None
    response.pii_config = None
    return response


@router.get("/scanners/image-recognition", response_model=ImageSettingsResponse)
def get_image_recognition_config(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ImageSettingsResponse:
    return SystemSettingService(db).get_image_recognition_settings(include_models=not is_demo_admin(current_user))


@router.put("/scanners/image-recognition", response_model=ImageSettingsResponse)
def update_image_recognition_config(
    payload: ImageRecognitionConfigUpdate,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ImageSettingsResponse:
    settings = SystemSettingService(db)
    demo = is_demo_admin(current_user)
    if demo:
        if payload.model_fields_set.intersection({"provider", "model"}):
            raise HTTPException(status_code=403, detail="演示管理员只能修改识别模式和过滤强度。")
        config = settings.get_image_recognition_config().model_copy(
            update={"mode": payload.mode, "thresholds": payload.thresholds},
        )
    else:
        try:
            # A regular admin must still supply a complete, valid binding.
            config = ImageRecognitionConfig.model_validate(payload.model_dump())
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="请选择有效的图像识别提供商和模型。") from exc
    if config.mode != "ocr" and IMAGE_INPUT_SUPPORT.get(config.provider, {}).get(config.model) is False:
        if demo:
            raise HTTPException(status_code=422, detail="当前配置仅支持 OCR 文字识别。")
        raise HTTPException(status_code=422, detail="该模型仅支持文本，请切换为仅 OCR 文字识别或选择支持图片输入的模型。")
    settings.set_image_recognition_config(config)
    return settings.get_image_recognition_settings(include_models=not demo)


@router.delete("/scanners/image-recognition", response_model=ImageSettingsResponse)
def reset_image_recognition_config(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ImageSettingsResponse:
    settings = SystemSettingService(db)
    demo = is_demo_admin(current_user)
    if demo:
        saved = settings.get_saved_image_recognition_config()
        if saved is not None:
            settings.set_image_recognition_config(ImageRecognitionConfig(provider=saved.provider, model=saved.model))
    else:
        settings.reset_image_recognition_config()
    return settings.get_image_recognition_settings(include_models=not demo)


@router.put("/scanners/pii", response_model=ConsoleScannersResponse)
def update_pii_scanner_config(
    payload: PiiConfigUpdate,
    _: User = Depends(_require_scanner_runtime_admin),
    db: Session = Depends(get_db),
) -> ConsoleScannersResponse:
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
    _: User = Depends(_require_scanner_runtime_admin),
    db: Session = Depends(get_db),
) -> ConsoleScannersResponse:
    try:
        return ConsoleService(db).update_business_sensitive_config(
            provider=payload.provider, model=payload.model, base_url=payload.base_url,
            api_key=payload.api_key.get_secret_value() if payload.api_key is not None else None,
        )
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
