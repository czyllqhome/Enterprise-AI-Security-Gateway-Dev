from datetime import UTC, datetime, timedelta
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base, get_db
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.uploaded_file import UploadedFile
from app.models.user import User
from app.schemas.file_review import FileStorageSettingsUpdateRequest
from app.services.chat_service import ChatService, GuardrailViolationError
from app.services.file_review_service import FileReviewService, UploadedFilePayload


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    testing_session_local = sessionmaker(autoflush=False, autocommit=False, bind=engine)
    session = testing_session_local()
    try:
        yield session
    finally:
        session.close()
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def client(db_session):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def create_user(db_session, username: str, *, role: str = "user") -> User:
    user = User(
        username=username,
        password_hash=hash_password("password"),
        display_name=username.title(),
        role=role,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def create_uploaded_file(db_session, *, uploaded_by: str, filename: str) -> UploadedFile:
    record = UploadedFile(
        original_filename=filename,
        stored_filename=f"stored-{filename}",
        file_type="pdf",
        content_type="application/pdf",
        extension=".pdf",
        size_bytes=123,
        storage_path=f"/tmp/{filename}",
        uploaded_by=uploaded_by,
        status="completed",
        extraction_summary="1 extracted page",
        extracted_text="reviewed text",
        extracted_segments_json=[],
        review_result_json=None,
        error_message=None,
    )
    db_session.add(record)
    db_session.commit()
    db_session.refresh(record)
    return record


def create_completed_uploaded_file(
    db_session,
    *,
    uploaded_by: str,
    filename: str,
    text: str,
    review_result: dict | None = None,
) -> UploadedFile:
    record = create_uploaded_file(db_session, uploaded_by=uploaded_by, filename=filename)
    record.extracted_text = text
    record.extracted_segments_json = [{"location": "Image", "text": text, "source_kind": "image_ocr"}]
    record.review_result_json = review_result or {
        "review_decision": "allow",
        "pii_result": {"status": "passed"},
        "contains_business_sensitive": False,
        "risk_level": "low",
        "summary": "Attachment is allowed.",
    }
    db_session.commit()
    db_session.refresh(record)
    return record


def auth_headers(username: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def test_file_review_settings_require_admin(client, db_session, tmp_path: Path):
    create_user(db_session, "alice")
    create_user(db_session, "admin", role="admin")

    response = client.get("/api/file-review/settings")
    assert response.status_code == 401

    response = client.put(
        "/api/file-review/settings",
        json={"default_storage_path": str(tmp_path / "anonymous")},
    )
    assert response.status_code == 401

    response = client.get("/api/file-review/settings", headers=auth_headers("alice"))
    assert response.status_code == 403

    response = client.put(
        "/api/file-review/settings",
        headers=auth_headers("alice"),
        json={"default_storage_path": str(tmp_path / "user")},
    )
    assert response.status_code == 403

    response = client.get("/api/file-review/settings", headers=auth_headers("admin"))
    assert response.status_code == 200

    admin_storage_path = tmp_path / "admin"
    response = client.put(
        "/api/file-review/settings",
        headers=auth_headers("admin"),
        json={"default_storage_path": str(admin_storage_path)},
    )
    assert response.status_code == 200
    payload = response.json()
    active_path_key = f"{payload['active_storage_profile']}_storage_path"
    assert payload["default_storage_path"] == str(admin_storage_path.resolve())
    assert payload[active_path_key] == str(admin_storage_path.resolve())
    assert payload["per_user_subdirectories"] is True


def test_uploaded_file_is_stored_under_username_directory(client, db_session, tmp_path: Path):
    create_user(db_session, "alice")
    service = FileReviewService(db_session)
    service.update_storage_settings(
        FileStorageSettingsUpdateRequest(default_storage_path=str(tmp_path))
    )

    created = service.create_uploaded_file(
        UploadedFilePayload(
            filename="Quarter Plan.pdf",
            content=pdf_bytes(),
            content_type="application/pdf",
        ),
        username="alice",
    )

    stored_path = Path(created.storage_path)
    assert stored_path.parent == tmp_path.resolve() / "alice"
    assert stored_path.exists()
    assert created.status == "queued"


def test_legacy_attachment_cannot_be_forwarded_without_identity(db_session):
    create_user(db_session, "alice")
    record = create_completed_uploaded_file(
        db_session,
        uploaded_by="alice",
        filename="purchase-order.png",
        text="Purchase order total is 880000 CNY for semiconductor equipment.",
    )
    service = ChatService.__new__(ChatService)
    service.db = db_session

    with pytest.raises(GuardrailViolationError):
        service._read_attachments(record.id, username="alice")


def test_chat_attachment_context_blocks_high_risk_file(db_session):
    create_user(db_session, "alice")
    record = create_completed_uploaded_file(
        db_session,
        uploaded_by="alice",
        filename="high-risk.png",
        text="confidential pricing",
        review_result={
            "contains_business_sensitive": True,
            "risk_level": "high",
            "summary": "High risk business data.",
        },
    )
    service = ChatService.__new__(ChatService)
    service.db = db_session

    with pytest.raises(GuardrailViolationError):
        service._read_attachments(record.id, username="alice")


def test_file_list_requires_auth_and_scopes_regular_users(client, db_session):
    create_user(db_session, "alice")
    create_user(db_session, "admin", role="admin")
    alice_file = create_uploaded_file(db_session, uploaded_by="alice", filename="alice.pdf")
    bob_file = create_uploaded_file(db_session, uploaded_by="bob", filename="bob.pdf")

    response = client.get("/api/file-review/files")
    assert response.status_code == 401

    response = client.get("/api/file-review/files", headers=auth_headers("alice"))
    assert response.status_code == 200
    returned_ids = {item["id"] for item in response.json()["files"]}
    assert returned_ids == {alice_file.id}

    response = client.get("/api/file-review/files", headers=auth_headers("admin"))
    assert response.status_code == 200
    returned_ids = {item["id"] for item in response.json()["files"]}
    assert returned_ids == {alice_file.id, bob_file.id}


@pytest.mark.parametrize("compact", [False, True])
def test_file_detail_requires_owner_or_admin(client, db_session, compact):
    create_user(db_session, "alice")
    create_user(db_session, "admin", role="admin")
    alice_file = create_uploaded_file(db_session, uploaded_by="alice", filename="alice.pdf")
    bob_file = create_uploaded_file(db_session, uploaded_by="bob", filename="bob.pdf")

    params = {"compact": compact}
    response = client.get(f"/api/file-review/files/{alice_file.id}", params=params)
    assert response.status_code == 401

    response = client.get(f"/api/file-review/files/{alice_file.id}", params=params, headers=auth_headers("alice"))
    assert response.status_code == 200
    assert response.json()["id"] == alice_file.id

    response = client.get(f"/api/file-review/files/{bob_file.id}", params=params, headers=auth_headers("alice"))
    assert response.status_code == 404

    response = client.get(f"/api/file-review/files/{bob_file.id}", params=params, headers=auth_headers("admin"))
    assert response.status_code == 200
    assert response.json()["id"] == bob_file.id


def test_compact_detail_limits_queries_and_exposes_only_masked_findings_to_authorized_users(client, db_session):
    from app.models.attachment import AttachmentIdentity

    alice = create_user(db_session, "alice")
    create_user(db_session, "bob")
    create_user(db_session, "demo", role="admin_demo")
    # The historical username must not override the verified owner ID.
    record = create_completed_uploaded_file(
        db_session, uploaded_by="bob", filename="review.pdf", text="private-body",
        review_result={
            "review_decision": "block", "duration_ms": 180.5, "summary": "private-summary",
            "model": "private-model", "failed_locations": ["private-failure"],
            "image_recognition": {"mode": "both", "provider": "ollama", "model": "private-vision",
                                  "findings": [{"type": "BUSINESS", "confidence": "HIGH", "blocked": True}]},
            "hits": [{"category": "custom:项目代号", "risk_level": "high", "location": "Page 2",
                      "matched_text": "private-keyword", "masked_text": "星***图", "reason": "private-reason"}],
            "pii_result": {
                "status": "blocked", "failed_locations": ["private-pii-failure"], "hit_count": 1,
                "models": {"zh": "private-pii-model"},
                "findings": [{"type": "EMAIL_ADDRESS", "location": "Page 1", "masked": "a***@***",
                              "start": 0, "end": 14, "source": "custom_regex"}],
            },
        },
    )
    record.stored_filename = "private-storage-name"
    record.storage_path = "/private-storage-path/review.pdf"
    record.extraction_summary = "private-extraction"
    record.error_message = "private-error"
    file_id = record.id
    db_session.add(AttachmentIdentity(file_id=file_id, owner_user_id=alice.id, sha256="a" * 64,
                                      verified_mime="application/pdf", decision="block"))
    db_session.commit()
    db_session.expunge_all()
    url = f"/api/file-review/files/{file_id}?compact=true"
    assert client.get(url, headers=auth_headers("bob")).status_code == 404

    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "uploaded_files" in statement.lower():
            statements.append(statement.lower())

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        for username in ("alice", "demo"):
            response = client.get(url, headers=auth_headers(username))
            assert response.status_code == 200
            assert "private-" not in response.text
            data = response.json()
            assert data["original_filename"] == "review.pdf"
            assert data["extracted_text"] is None and data["extracted_segments"] == []
            assert not any(data[field] for field in ("storage_path", "stored_filename", "error_message", "extraction_summary"))
            review = data["review_result"]
            assert review["review_decision"] == "block" and review["duration_ms"] == 180.5
            assert not review["model"] and not review["summary"] and not review["pii_result"]["failed_locations"]
            assert not review["pii_result"]["models"] and not review["image_recognition"]["model"]
            assert review["image_recognition"]["findings"][0]["blocked"]
            assert review["pii_result"]["findings"][0]["masked"] == "a***@***"
            hit, = review["hits"]
            assert not hit["matched_text"] and not hit["reason"]
            assert (hit["category"], hit["masked_text"], hit["location"]) == ("custom:项目代号", "星***图", "Page 2")
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert statements and all("extracted_text" not in sql and "extracted_segments_json" not in sql for sql in statements)
    stored = db_session.get(UploadedFile, file_id)
    assert stored.review_result_json["hits"][0]["matched_text"] == "private-keyword"
    assert stored.extracted_text == "private-body"


def test_compact_confirmation_keeps_fingerprint_and_respects_policy_changes(client, db_session, monkeypatch):
    from app.models.attachment import AttachmentIdentity

    owner = create_user(db_session, "owner")
    record = create_completed_uploaded_file(
        db_session, uploaded_by=owner.username, filename="quote.pdf", text="original offer",
        review_result={"review_decision": "needs_confirmation", "pii_result": {"status": "passed"},
                       "summary": "offer summary", "hits": [{"category": "pricing", "risk_level": "medium",
                       "location": "Page 1", "matched_text": "original offer", "masked_text": "o***r"}]},
    )
    file_id = record.id
    db_session.add(AttachmentIdentity(file_id=file_id, owner_user_id=owner.id, verified_mime="application/pdf",
        sha256="a" * 64, reviewed_sha256="a" * 64, decision="needs_confirmation", review_policy="v1"))
    db_session.commit()
    policy = "v1"
    monkeypatch.setattr("app.services.file_review_service.current_file_review_policy", lambda *args: policy)
    url = f"/api/file-review/files/{file_id}"
    compact = client.get(url + "?compact=true", headers=auth_headers("owner")).json()
    full = client.get(url, headers=auth_headers("owner")).json()
    assert full["review_fingerprint"] and compact["review_fingerprint"] == full["review_fingerprint"]
    assert compact["review_result"]["review_decision"] == "needs_confirmation"
    assert full["review_result"]["hits"][0]["matched_text"] == "original offer"
    assert full["extracted_segments"][0]["text"] == "original offer"
    policy = "v2"
    old = client.get(url + "?compact=true", headers=auth_headers("owner")).json()
    assert old["review_result"]["review_decision"] == "unknown"


def pdf_bytes():
    import fitz
    with fitz.open() as document:
        document.new_page().insert_text((40, 40), "Public document")
        return document.tobytes()


def test_pii_blocked_file_cannot_be_retried(client, db_session):
    create_user(db_session, "alice")
    record = create_completed_uploaded_file(
        db_session, uploaded_by="alice", filename="pii.pdf", text="private",
        review_result={"review_decision": "block", "pii_result": {"status": "blocked"}},
    )
    response = client.post(
        f"/api/file-review/files/{record.id}/retry", headers=auth_headers("alice"),
    )
    assert response.status_code == 400
    assert "重新上传" in response.json()["detail"]
    db_session.refresh(record)
    assert record.status == "completed"


def test_status_and_retry_require_file_permission(client, db_session):
    from app.models.attachment import AttachmentIdentity
    from app.models.review_job import ReviewJob
    user = create_user(db_session, "alice")
    create_user(db_session, "bob")
    record = create_uploaded_file(db_session, uploaded_by="alice", filename="private.pdf")
    db_session.add(AttachmentIdentity(file_id=record.id, owner_user_id=user.id,
        sha256="a" * 64, verified_mime="application/pdf", decision="unknown"))
    db_session.commit()
    for method, suffix in [("GET", "status"), ("GET", "progress"), ("POST", "retry")]:
        url = f"/api/file-review/files/{record.id}/{suffix}"
        assert client.request(method, url).status_code == 401
        assert client.request(method, url, headers=auth_headers("bob")).status_code == 404
    status_response = client.get(f"/api/file-review/files/{record.id}/status", headers=auth_headers("alice"))
    assert status_response.status_code == 200
    assert "extracted_text" not in status_response.json()
    assert "storage_path" not in status_response.json()
    assert status_response.json()["completed_checkpoints"] == 0
    retry = client.post(f"/api/file-review/files/{record.id}/retry?compact=true", headers=auth_headers("alice"))
    assert retry.status_code == 200
    assert not retry.json()["storage_path"] and not retry.json()["stored_filename"]
    progress = client.get(f"/api/file-review/files/{record.id}/progress", headers=auth_headers("alice"))
    assert progress.json() == {"status": "processing", "phase": "queued"}
    assert retry.json()["status"] == "processing"
    assert db_session.get(ReviewJob, record.id).state == "queued"


def test_owner_can_revoke_original_file_and_stale_worker_lease(tmp_path, client, db_session):
    from datetime import datetime, timedelta, timezone
    from app.models.attachment import AttachmentIdentity
    from app.models.review_job import ReviewJob

    alice = create_user(db_session, "alice")
    create_user(db_session, "bob")
    path = tmp_path / "private.pdf"
    content = pdf_bytes()
    path.write_bytes(content)
    record = create_uploaded_file(db_session, uploaded_by="alice", filename="private.pdf")
    record.storage_path = str(path)
    db_session.add(AttachmentIdentity(
        file_id=record.id,
        owner_user_id=alice.id,
        sha256=hashlib.sha256(content).hexdigest(),
        verified_mime="application/pdf",
        reviewed_sha256=hashlib.sha256(content).hexdigest(),
        review_policy="old-policy",
        decision="allow",
    ))
    db_session.add(ReviewJob(
        file_id=record.id,
        state="running",
        phase="scanning",
        lease_token="stale-worker",
        lease_until=datetime.now(timezone.utc) + timedelta(minutes=1),
        next_attempt_at=datetime.now(timezone.utc),
        attempts=1,
    ))
    db_session.commit()

    assert client.delete(
        f"/api/file-review/files/{record.id}", headers=auth_headers("bob"),
    ).status_code == 404
    response = client.delete(
        f"/api/file-review/files/{record.id}", headers=auth_headers("alice"),
    )

    assert response.status_code == 204
    assert not path.exists()
    db_session.expire_all()
    assert db_session.get(UploadedFile, record.id).status == "deleted"
    assert db_session.get(AttachmentIdentity, record.id).decision == "unknown"
    job = db_session.get(ReviewJob, record.id)
    assert job.phase == "revoked"
    assert job.lease_token is None
    service = ChatService.__new__(ChatService)
    service.db = db_session
    with pytest.raises(GuardrailViolationError):
        service._read_attachments(record.id, username="alice")
