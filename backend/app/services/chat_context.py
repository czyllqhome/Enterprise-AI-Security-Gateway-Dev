"""Shared history window for model requests and their attachment previews."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import Settings
from ..models.attachment import AttachmentIdentity, MessageAttachment
from ..models.chat_message import ChatMessage
from ..models.uploaded_file import UploadedFile
from ..schemas.messages import AttachmentContext

SYSTEM_PLACEHOLDER_INSTRUCTION = (
    "You are assisting with a privacy-preserving chat. "
    "If the conversation contains placeholders like [REDACTED_EMAIL_ADDRESS_1], "
    "you must preserve them exactly when referring to those values. "
    "Do not translate, paraphrase, summarize, or replace those placeholders with labels like [hidden] or [MASKED]."
)


def _estimate_tokens(text: str) -> int:
    return max((len((text or "").encode("utf-8")) + 2) // 3, 1)


def recent_messages(db: Session, session_id: int, limit: int) -> list[ChatMessage]:
    return list(db.scalars(
        select(ChatMessage).where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(max(limit, 1))
    ).all())


def active_history(newest_first: list[ChatMessage], settings: Settings) -> list[ChatMessage]:
    remaining = max(settings.chat_context_token_budget - _estimate_tokens(SYSTEM_PLACEHOLDER_INSTRUCTION), 1)
    selected = []
    for message in newest_first[:max(settings.chat_context_max_messages, 1)]:
        cost = _estimate_tokens(message.used_content or "")
        if selected and cost > remaining:
            break
        selected.append(message)
        remaining = max(remaining - cost, 0)
    return selected[::-1]


def attachment_context(db: Session, history: list[ChatMessage]) -> AttachmentContext:
    """Count each reference as sent, without reading the originals or exposing their paths."""
    ids = [m.id for m in history if m.attachments]
    if not ids:
        return AttachmentContext()
    refs = db.execute(
        select(UploadedFile.size_bytes, AttachmentIdentity.verified_mime)
        .select_from(MessageAttachment)
        .join(UploadedFile, UploadedFile.id == MessageAttachment.file_id)
        .outerjoin(AttachmentIdentity, AttachmentIdentity.file_id == MessageAttachment.file_id)
        .where(MessageAttachment.message_id.in_(ids))
    ).all()
    return AttachmentContext(
        size_bytes=sum(size for size, _ in refs),
        mime_types=sorted({mime or "application/octet-stream" for _, mime in refs}),
    )
