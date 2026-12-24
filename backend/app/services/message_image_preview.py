"""Read-only images for previously sent messages. This never authorizes a new send."""
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore

from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import ATTACHMENT_REQUEST_MAX_BYTES
from ..models.attachment import AttachmentIdentity, ChatSendSnapshot, MessageAttachment
from ..models.chat_message import ChatMessage
from ..models.chat_session import ChatSession
from ..models.uploaded_file import UploadedFile
from ..models.user import User
from .attachment_access_service import AttachmentAccessError
from .attachment_integrity import IMAGE_FORMATS, sha256


_THUMBNAIL_SIZE = (560, 560)
# Multiple visible messages can request thumbnails at once. Bound the number
# of full-resolution pixel buffers allocated concurrently in each API process.
_image_slots = BoundedSemaphore(2)


def read_message_image(
    db: Session, user: User, session_id: int, message_id: int, file_id: int, *, full: bool,
) -> tuple[bytes, str]:
    # A message reference is written *before* model invocation. Require the
    # owner's completed send as well, even for admins. Changing today's policy
    # must not erase history, but revocation or a changed original must win.
    row = db.execute(
        select(UploadedFile.storage_path, UploadedFile.size_bytes, AttachmentIdentity.verified_mime,
               MessageAttachment.sha256, ChatSendSnapshot.attachments_json)
        .select_from(MessageAttachment)
        .join(ChatMessage, ChatMessage.id == MessageAttachment.message_id)
        .join(ChatSession, ChatSession.id == ChatMessage.session_id)
        .join(ChatSendSnapshot, ChatSendSnapshot.user_message_id == ChatMessage.id)
        .join(UploadedFile, UploadedFile.id == MessageAttachment.file_id)
        .join(AttachmentIdentity, AttachmentIdentity.file_id == UploadedFile.id)
        .where(
            ChatSession.id == session_id, ChatSession.created_by == user.username,
            ChatMessage.id == message_id, ChatMessage.role == "user",
            ChatSendSnapshot.session_id == session_id, ChatSendSnapshot.user_id == user.id,
            ChatSendSnapshot.state == "completed",
            MessageAttachment.file_id == file_id, AttachmentIdentity.owner_user_id == user.id,
            AttachmentIdentity.verified_mime.in_(IMAGE_FORMATS),
            AttachmentIdentity.sha256 == MessageAttachment.sha256,
            AttachmentIdentity.reviewed_sha256 == MessageAttachment.sha256,
            AttachmentIdentity.decision.in_(("allow", "needs_confirmation")),
            UploadedFile.status == "completed",
            UploadedFile.review_result_json["review_decision"].as_string() == AttachmentIdentity.decision,
            UploadedFile.review_result_json["pii_result"]["status"].as_string() == "passed",
            UploadedFile.size_bytes.between(1, ATTACHMENT_REQUEST_MAX_BYTES),
        )
    ).first()
    if row is None or not isinstance(row.attachments_json, list) or not any(
        isinstance(item, dict) and item.get("file_id") == file_id and item.get("sha256") == row.sha256
        for item in row.attachments_json
    ):
        raise AttachmentAccessError("Image unavailable.")

    try:
        with _image_slots:
            with Path(row.storage_path).open("rb") as source:
                content = source.read(row.size_bytes + 1)
            if len(content) != row.size_bytes or sha256(content) != row.sha256:
                raise ValueError("Image changed.")
            return _render(content, row.verified_mime, full)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise AttachmentAccessError("Image unavailable.") from exc


def _render(content: bytes, mime: str, full: bool) -> tuple[bytes, str]:
    with Image.open(BytesIO(content), formats=[IMAGE_FORMATS[mime]]) as image:
        if image.format != IMAGE_FORMATS[mime] or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Unsupported image.")
        if Image.MAX_IMAGE_PIXELS is not None and image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError("Image too large.")
        if full:
            image.verify()
            return content, mime

        # Resize first so JPEG draft decoding can reduce peak memory. The
        # square bounds stay correct after the EXIF rotation.
        image.thumbnail(_THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(image, in_place=True)
        with image.convert("RGBA") as thumbnail:
            thumbnail.info.clear()
            output = BytesIO()
            thumbnail.save(output, format="PNG")
            return output.getvalue(), "image/png"
