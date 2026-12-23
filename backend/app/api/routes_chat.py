import json

from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import StreamingResponse

from ..core.auth import get_current_user, is_demo_admin
from ..core.db import get_db
from ..models.user import User
from ..schemas.messages import AssistantReplyResponse, ChatConfirmRequest, ChatPreviewRequest, ChatPreviewResponse
from ..schemas.rule_policy import PersonalBusinessRules
from ..services.chat_service import ChatService, GuardrailViolationError, PromptScanError, ScanConfirmationError
from ..services.guardrails.llm_guard_service import GuardrailUnavailableError
from ..services.llm.openai_client import LLMProviderError
from ..services.provider_credential_service import ProviderCredentialNotFoundError
from ..services.session_service import SessionNotFoundError
from ..services.system_setting_service import SystemSettingService


router = APIRouter(prefix="/api/chat", tags=["chat"])
_PROVIDER_ERROR = "当前平台未能处理请求，请检查附件支持情况或联系管理员。"


def _provider_error(user: User, exc: Exception) -> str:
    # Provider exceptions can include the model identifier and endpoint URL.
    return _PROVIDER_ERROR if is_demo_admin(user) else str(exc)


@router.get("/business-rules", response_model=PersonalBusinessRules)
def get_personal_rules(response: Response, current_user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)) -> PersonalBusinessRules:
    response.headers["Cache-Control"] = "no-store"
    settings = SystemSettingService(db).personal_rules(current_user.id)
    return PersonalBusinessRules(rules=settings.rules if settings else ())


@router.put("/business-rules", response_model=PersonalBusinessRules)
def update_personal_rules(payload: PersonalBusinessRules, response: Response,
                          current_user: User = Depends(get_current_user),
                          db: Session = Depends(get_db)) -> PersonalBusinessRules:
    response.headers["Cache-Control"] = "no-store"
    SystemSettingService(db).save_personal_rules(current_user.id, payload)
    return payload


@router.post("/preview", response_model=ChatPreviewResponse)
def preview_message(
    payload: ChatPreviewRequest,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChatPreviewResponse:
    try:
        demo = is_demo_admin(current_user)
        result = ChatService(db).preview_message(payload, username=current_user.username, hide_engine_details=demo)
        response.headers["Server-Timing"] = f"scanner;dur={result.scan_duration_ms:.3f}"
        if demo:
            result.pii_engine = "pii" if result.pii_engine else None
            result.privacy_filter_hit_count = result.presidio_hit_count = 0
            result.scanners = [
                "PII" if name in {"Privacy Filter", "Presidio"} else name for name in result.scanners
            ]
            if "qwen3guard" in result.degraded_scanners:
                result.degraded_scanners.remove("qwen3guard")
                result.degraded_scanners.extend(
                    rule for rule in result.enabled_scanners if rule in {"prompt_injection", "ban_topics"}
                )
        return result
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except GuardrailViolationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (LLMProviderError, ProviderCredentialNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_provider_error(current_user, exc)) from exc
    except GuardrailUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="必要的检测规则暂不可用，请稍后重试。" if is_demo_admin(current_user) else str(exc),
            headers={"Retry-After": "3"},
        ) from exc
    except PromptScanError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from None


@router.post("/confirm", response_model=AssistantReplyResponse, status_code=status.HTTP_201_CREATED)
def confirm_message(
    payload: ChatConfirmRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AssistantReplyResponse:
    try:
        return ChatService(db).confirm_message(payload, username=current_user.username)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ScanConfirmationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GuardrailViolationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (LLMProviderError, ProviderCredentialNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_provider_error(current_user, exc)) from exc


@router.post("/confirm/stream", status_code=status.HTTP_200_OK)
def confirm_message_stream(
    payload: ChatConfirmRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    demo = is_demo_admin(current_user)
    try:
        events = ChatService(db).confirm_message_stream(payload, username=current_user.username)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ScanConfirmationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GuardrailViolationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (LLMProviderError, ProviderCredentialNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_provider_error(current_user, exc)) from exc

    def encode_events():
        for event in events:
            if demo and event["event"] == "error":
                event = {**event, "detail": _PROVIDER_ERROR}
            yield json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"

    return StreamingResponse(
        encode_events(),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )
