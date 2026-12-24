from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, HTTPException, Response, status

from ..core.auth import get_current_user, is_demo_admin
from ..core.db import get_db
from ..models.chat_session import ChatSession
from ..models.user import User
from ..schemas.sessions import SessionCreateRequest, SessionDetail, SessionSettingsUpdateRequest, SessionSummary, SessionTitle
from ..services.attachment_access_service import AttachmentAccessError
from ..services.llm.provider_factory import get_attachment_capabilities
from ..services.message_image_preview import read_message_image
from ..services.provider_credential_service import UnsupportedProviderError
from ..services.session_service import SessionNotFoundError, SessionService


router = APIRouter(prefix="/api/sessions", tags=["sessions"])


def _use_demo_default(user: User, model: str | None) -> bool:
    if not is_demo_admin(user):
        return False
    if model and model.strip():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="演示管理员只能选择平台。")
    return True


def _set_visible_settings(summary: SessionSummary, user: User) -> None:
    summary.attachment_mime_types = get_attachment_capabilities(summary.provider).get(summary.model, [])
    if is_demo_admin(user):
        summary.model = ""


def _session_summary(session: ChatSession, user: User, title: str) -> SessionSummary:
    summary = SessionSummary.model_validate(session)
    summary.title = title
    _set_visible_settings(summary, user)
    return summary


@router.post("", response_model=SessionSummary, status_code=status.HTTP_201_CREATED)
def create_session(
    payload: SessionCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SessionSummary:
    try:
        session = SessionService(db).create_session(
            title=payload.title,
            username=current_user.username,
            provider=payload.provider,
            model=payload.model,
            use_demo_default=_use_demo_default(current_user, payload.model),
        )
        return _session_summary(session, current_user, session.title)
    except UnsupportedProviderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("", response_model=list[SessionSummary])
def list_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SessionSummary]:
    service = SessionService(db)
    sessions = service.list_sessions(username=current_user.username)
    titles = service.display_titles(sessions)
    return [_session_summary(session, current_user, titles[session.id]) for session in sessions]


@router.post("/{session_id}/title", response_model=SessionTitle)
def summarize_title(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SessionTitle:
    try:
        return SessionTitle(title=SessionService(db).summarize_title(session_id, current_user.username))
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{session_id}", response_model=SessionDetail)
def get_session(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SessionDetail:
    try:
        detail = SessionService(db).get_session_detail(session_id, username=current_user.username)
        _set_visible_settings(detail, current_user)
        if is_demo_admin(current_user):
            for message in detail.messages:
                message.sensitive_entities_json = None
        return detail
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/{session_id}/messages/{message_id}/attachments/{file_id}/preview", response_class=Response)
def preview_message_image(
    session_id: int, message_id: int, file_id: int, full: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    try:
        content, mime = read_message_image(db, current_user, session_id, message_id, file_id, full=full)
    except AttachmentAccessError:
        raise HTTPException(status_code=404, detail="图片预览不可用。", headers=headers) from None
    return Response(content, media_type=mime, headers={**headers, "Content-Disposition": "inline"})


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session(
    session_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    try:
        SessionService(db).delete_session(session_id, username=current_user.username)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch("/{session_id}/settings", response_model=SessionSummary)
def update_session_settings(
    session_id: int,
    payload: SessionSettingsUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SessionSummary:
    try:
        service = SessionService(db)
        session = service.update_session_settings(
            session_id=session_id,
            provider=payload.provider,
            model=payload.model,
            use_demo_default=_use_demo_default(current_user, payload.model),
            username=current_user.username,
        )
        return _session_summary(session, current_user, service.display_title(session))
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except UnsupportedProviderError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
