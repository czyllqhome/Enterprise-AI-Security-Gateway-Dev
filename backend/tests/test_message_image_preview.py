from io import BytesIO

import pytest
from PIL import Image, PngImagePlugin
from sqlalchemy import select

from app.models.attachment import ChatSendSnapshot, MessageAttachment
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.services.attachment_integrity import sha256, verify_mime
from test_chat_original_files import chat, confirmation, preview
from test_file_review_permissions import auth_headers, client, create_user, db_session


def set_image(chat, content, filename="photo.png"):
    chat.path = chat.path.with_name(filename)
    chat.path.write_bytes(content)
    chat.record.original_filename = filename
    chat.record.storage_path = str(chat.path)
    chat.record.size_bytes = len(content)
    chat.record.content_type = "application/octet-stream"
    chat.record.extension = chat.path.suffix.lower()
    chat.record.file_type = "image"
    chat.identity.sha256 = chat.identity.reviewed_sha256 = sha256(content)
    chat.identity.verified_mime = verify_mime(filename, content)
    chat.db.commit()


def send(chat):
    answer = chat.service.confirm_message(confirmation(preview(chat)), "alice")
    return f"/api/sessions/{answer.session_id}/messages/{answer.user_message.id}/attachments/{chat.record.id}/preview"


@pytest.fixture
def image_chat(chat):
    buffer = BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "private metadata")
    Image.new("RGBA", (840, 420), (10, 40, 100, 0)).save(buffer, "PNG", pnginfo=metadata)
    set_image(chat, buffer.getvalue())
    return chat


def test_thumbnail_and_full_use_authenticated_sent_bytes_after_reload(client, image_chat):
    chat = image_chat
    url = send(chat)
    headers = auth_headers("alice")
    # Policy changes can require a new review for forwarding but don't remove
    # a previously sent image from the owner's history.
    chat.identity.review_policy = "superseded"
    chat.db.commit()
    session = client.get(f"/api/sessions/{chat.session.id}", headers=headers).json()
    message = session["messages"][0]
    attachment, = message["attachments"]
    assert url == f"/api/sessions/{session['id']}/messages/{message['id']}/attachments/{attachment['file_id']}/preview"
    thumbnail = client.get(url, headers=headers)
    full = client.get(url + "?full=true", headers=headers)
    for response in (thumbnail, full):
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["content-disposition"] == "inline"
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
    with Image.open(BytesIO(thumbnail.content)) as image:
        assert image.size == (560, 280)
        assert image.getpixel((0, 0))[-1] == 0
        assert not image.info and not image.getexif()
    assert b"private metadata" not in thumbnail.content
    assert full.content == chat.path.read_bytes()
    assert sha256(full.content) == attachment["sha256"]
    assert chat.model.chat.call_count == 1


@pytest.mark.parametrize("suffix,fmt", [(".JPG", "JPEG"), (".jpeg", "JPEG"), (".webp", "WEBP"), (".bmp", "BMP")])
def test_small_confirmed_image_uses_verified_format_and_orientation(client, chat, suffix, fmt):
    buffer = BytesIO()
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90° clockwise
    Image.new("RGB", (80, 40), "blue").save(buffer, fmt, exif=exif)
    set_image(chat, buffer.getvalue(), "photo" + suffix)
    chat.identity.decision = "needs_confirmation"
    chat.record.review_result_json = {**chat.record.review_result_json, "review_decision": "needs_confirmation"}
    chat.db.commit()
    url = send(chat)
    thumb = client.get(url, headers=auth_headers("alice"))
    with Image.open(BytesIO(thumb.content)) as image:
        assert image.size == ((80, 40) if fmt == "BMP" else (40, 80))
        assert not image.getexif()
    full = client.get(url + "?full=true", headers=auth_headers("alice"))
    assert full.headers["content-type"] == "image/" + fmt.lower()
    assert full.content == buffer.getvalue()


def test_only_owner_can_read_their_own_session_message_and_file(client, image_chat):
    chat = image_chat
    url = send(chat)
    admin = create_user(chat.db, "other", role="admin")
    other_session = ChatSession(title="Unrelated", created_by="alice")
    chat.db.add(other_session)
    chat.db.commit()
    blank = ChatMessage(session_id=chat.session.id, role="user")
    chat.db.add(blank)
    chat.db.commit()
    for suffix in ("", "?full=true"):
        assert client.get(url + suffix).status_code == 401
        assert client.get(url + suffix, headers=auth_headers("other")).status_code == 404
        for mismatch in (
            url.replace(f"/{chat.session.id}/messages", f"/{other_session.id}/messages"),
            f"/api/sessions/{chat.session.id}/messages/{blank.id}/attachments/{chat.record.id}/preview",
            url.replace(f"/{chat.record.id}/preview", "/999/preview"),
        ):
            assert client.get(mismatch + suffix, headers=auth_headers("alice")).status_code == 404
    # Even an admin who owns the session cannot view another user's file.
    chat.session.created_by = "other"
    chat.db.scalar(select(ChatSendSnapshot)).user_id = admin.id
    chat.db.commit()
    assert client.get(url, headers=auth_headers("other")).status_code == 404


def test_failed_send_cannot_expose_preview_even_with_message_reference(client, image_chat):
    chat = image_chat
    chat.model.chat.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        send(chat)
    ref = chat.db.scalar(select(MessageAttachment))
    url = f"/api/sessions/{chat.session.id}/messages/{ref.message_id}/attachments/{ref.file_id}/preview"
    assert client.get(url, headers=auth_headers("alice")).status_code == 404


@pytest.mark.parametrize("failure", [
    "revoked", "missing", "changed", "reference", "snapshot", "malformed_snapshot", "mismatched_type",
    "blocked", "pii", "deleted_session",
])
def test_unavailable_or_changed_images_are_not_disclosed(client, image_chat, failure):
    chat = image_chat
    headers = auth_headers("alice")
    url = send(chat)
    if failure == "revoked":
        assert client.delete(f"/api/file-review/files/{chat.record.id}", headers=headers).status_code == 204
    elif failure == "missing":
        chat.path.unlink()
    elif failure == "changed":
        content = chat.path.read_bytes()
        chat.path.write_bytes(b"X" + content[1:])
    elif failure == "reference":
        chat.db.scalar(select(MessageAttachment)).sha256 = "a" * 64
    elif failure == "snapshot":
        chat.db.scalar(select(ChatSendSnapshot)).attachments_json = []
    elif failure == "malformed_snapshot":
        chat.db.scalar(select(ChatSendSnapshot)).attachments_json = 1
    elif failure == "mismatched_type":
        chat.identity.verified_mime = "image/jpeg"
    elif failure == "blocked":
        chat.identity.decision = "block"
    elif failure == "pii":
        chat.record.review_result_json = {**chat.record.review_result_json, "pii_result": {"status": "blocked"}}
    elif failure == "deleted_session":
        chat.service.session_service.delete_session(chat.session.id, "alice")
    chat.db.commit()
    for suffix in ("", "?full=true"):
        response = client.get(url + suffix, headers=headers)
        assert response.status_code == 404
        assert response.json() == {"detail": "图片预览不可用。"}
        assert "no-store" in response.headers["cache-control"]


def test_non_image_does_not_get_a_preview(client, chat):
    url = send(chat)
    assert client.get(url, headers=auth_headers("alice")).status_code == 404
    assert client.get(url + "?full=true", headers=auth_headers("alice")).status_code == 404


def test_multiple_frames_are_rejected_even_with_a_recorded_approval(client, chat):
    buffer = BytesIO()
    first = Image.new("RGB", (8, 8), "blue")
    first.save(buffer, "PNG", save_all=True, append_images=[Image.new("RGB", first.size, "red")])
    set_image(chat, buffer.getvalue())
    url = send(chat)
    for suffix in ("", "?full=true"):
        assert client.get(url + suffix, headers=auth_headers("alice")).status_code == 404
