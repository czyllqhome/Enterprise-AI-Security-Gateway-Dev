from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import event

from app.models.attachment import AttachmentIdentity
from app.models.review_checkpoint import ReviewCheckpoint
from app.models.review_job import ReviewJob
from app.models.uploaded_file import UploadedFile
from app.schemas.file_review import FileReviewResult
from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.services.file_review_service import UploadedFilePayload
from app.services.review_job_service import claim_job
from test_file_review_permissions import auth_headers, client, create_user, db_session, pdf_bytes
from test_image_attachment_pipeline import guard, legacy, service


@pytest.mark.parametrize("remote", [True, False])
def test_worker_phases_track_real_work(service, db_session, monkeypatch, guard, legacy, remote):
    user = create_user(db_session, "owner")
    file_id = service.create_uploaded_file(UploadedFilePayload("report.pdf", pdf_bytes()), username=user.username).id
    claim = claim_job(db_session)
    phases = []

    def record_phase():
        phases.append(service.get_progress(file_id, current_user=user)["phase"])

    def extract(*args):
        record_phase()
        return ExtractedDocument("page", "public", [ExtractedSegmentPayload("page", "public")], coverage_complete=True)

    scan = guard.side_effect

    def inspect_scan(*args, **kwargs):
        record_phase()
        return scan(*args, **kwargs)

    def business(*args, **kwargs):
        record_phase()
        return FileReviewResult(review_decision="allow", total_chunks=1, reviewed_chunks=1)

    monkeypatch.setattr("app.services.file_review_service.FileExtractionService.extract", extract)
    guard.side_effect = inspect_scan
    legacy.supports_direct_file_review.return_value = remote
    legacy.review_file.side_effect = legacy.review.side_effect = business
    service.process_uploaded_file(*claim)
    db_session.expire_all()
    assert service.get_progress(file_id, current_user=user)["status"] == "completed"
    assert phases == ["extracting", "scanning", "scanning", "business" if remote else "scanning"]
    identity = db_session.get(AttachmentIdentity, file_id)
    assert identity.decision == "allow" and identity.reviewed_sha256 == identity.sha256


def test_progress_only_counts_this_files_current_local_work(client, service, db_session, monkeypatch):
    create_user(db_session, "other")
    owner = create_user(db_session, "owner")
    file_id = service.create_uploaded_file(UploadedFilePayload("report.pdf", pdf_bytes()), username=owner.username).id
    url = f"/api/file-review/files/{file_id}/progress"
    headers = auth_headers("owner")
    assert client.get(url, headers=headers).json() == {"status": "queued", "phase": "queued"}
    claim_job(db_session)
    identity = db_session.get(AttachmentIdentity, file_id)
    identity.review_policy = "a" * 64
    db_session.get(ReviewJob, file_id).phase = "scanning"
    now = datetime.now(timezone.utc)
    db_session.get(UploadedFile, file_id).processing_started_at = now - timedelta(seconds=10)
    for index, override in enumerate([
        {}, {"source_hash": "b" * 64}, {"policy_hash": "c" * 64}, {"state": "failed"},
        {"kind": "business"}, {"updated_at": now - timedelta(hours=1)}, {"state": "running"},
    ]):
        unit = dict(file_id=file_id, source_hash=identity.sha256, policy_hash=identity.review_policy,
                    kind="privacy_v2", location="private", state="completed", updated_at=now)
        db_session.add(ReviewCheckpoint(id=str(index), **(unit | override)))
    db_session.commit()
    monkeypatch.setattr("app.services.file_review_service.current_file_review_policy", Mock(side_effect=AssertionError))
    queries = []
    event.listen(db_session.get_bind(), "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
    assert client.get(url, headers=auth_headers("other")).status_code == 404
    assert not any("file_review_checkpoints" in sql for sql in queries)
    assert client.get(url, headers=headers).json() == {
        "status": "processing", "phase": "scanning", "completed_local_segments": 1,
    }
    for column in ("extracted_text", "extracted_segments_json", "result_json", "system_settings", "location"):
        assert column not in " ".join(queries)
