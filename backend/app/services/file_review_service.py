from __future__ import annotations

from dataclasses import dataclass
import json
import os
import tempfile
from threading import Lock
from time import perf_counter
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import select, func
from sqlalchemy.orm import Session, defer

from ..core.auth import is_admin
from ..core.config import get_settings
from ..core.db import SessionLocal
from ..models.uploaded_file import UploadedFile
from ..models.user import User
from ..schemas.file_review import (
    ExtractedSegment,
    FileReviewResult,
    FileStorageSettingsResponse,
    FileStorageSettingsUpdateRequest,
    UploadedFileListResponse,
    UploadedFileResponse,
)
from .file_extraction_service import FileExtractionService, UnsupportedFileTypeError
from .file_review_scanner import FileReviewScanner, annotate_procurement_price
from .file_storage_service import FileStorageService
from .system_setting_service import SystemSettingService
from .attachment_integrity import sha256, verify_mime, review_policy_hash, current_file_review_policy
from ..models.attachment import AttachmentIdentity
from .original_file_review import mask_excerpt, review_original_document
from .image_attachment_review import review_image_attachment
from ..schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from ..models.review_job import ReviewJob
from ..models.review_checkpoint import ReviewCheckpoint
from .review_job_service import require_lease, ReviewLeaseLost, utc
from .review_checkpoint_service import ReviewCheckpointStore
from datetime import datetime, timezone


class FileReviewValidationError(Exception):
    pass


class UploadedFileNotFoundError(Exception):
    pass


@dataclass(slots=True)
class UploadedFilePayload:
    filename: str
    content: bytes
    content_type: str = "application/octet-stream"


class _ProgressCheckpoints(ReviewCheckpointStore):
    """Publish worker phases without sharing the review session across model threads."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._phase = "extracting"
        self._lock = Lock()

    def set_phase(self, phase: str) -> None:
        with self._lock:
            if self._phase == phase:
                return
            with self.session_factory() as db:
                require_lease(db, self.file_id, self.lease_token).phase = phase
                db.commit()
            self._phase = phase

    def run(self, kind, location, content, evaluate, encode, decode, reusable):
        if kind == "privacy_v2":
            # Images perform extraction inside their review pipeline.
            self.set_phase("scanning")
        if kind in {"business", "business_file"}:
            # Local-only rules and cached business results never enter this callback.
            def evaluate_business():
                self.set_phase("business")
                return evaluate()

            return super().run(kind, location, content, evaluate_business, encode, decode, reusable)
        return super().run(kind, location, content, evaluate, encode, decode, reusable)


class FileReviewService:
    ALLOWED_EXTENSIONS = {".docx", ".xlsx", ".pptx", ".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".webp"}

    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.setting_service = SystemSettingService(db)

    def get_storage_settings(self) -> FileStorageSettingsResponse:
        active_profile = self.setting_service.get_file_review_active_storage_profile()
        windows_path = self.setting_service.get_file_review_storage_path_for_profile("windows")
        linux_path = self.setting_service.get_file_review_storage_path_for_profile("linux")
        return FileStorageSettingsResponse(
            default_storage_path=self.setting_service.get_file_review_storage_path_for_profile(active_profile),
            active_storage_profile=active_profile,
            windows_storage_path=windows_path,
            linux_storage_path=linux_path,
            per_user_subdirectories=self.setting_service.get_file_review_per_user_subdirectories(),
            max_upload_mb=self.settings.file_review_max_upload_mb,
        )

    def update_storage_settings(self, payload: FileStorageSettingsUpdateRequest) -> FileStorageSettingsResponse:
        current = self.get_storage_settings()
        active_profile = payload.active_storage_profile or current.active_storage_profile
        windows_path = payload.windows_storage_path or current.windows_storage_path
        linux_path = payload.linux_storage_path or current.linux_storage_path
        per_user_subdirectories = (
            payload.per_user_subdirectories
            if payload.per_user_subdirectories is not None
            else current.per_user_subdirectories
        )

        if payload.default_storage_path:
            if active_profile == "windows":
                windows_path = payload.default_storage_path
            else:
                linux_path = payload.default_storage_path

        resolved_windows_path = self._normalize_storage_path("windows", windows_path)
        resolved_linux_path = self._normalize_storage_path("linux", linux_path)
        active_path = resolved_windows_path if active_profile == "windows" else resolved_linux_path
        if self._profile_matches_runtime(active_profile):
            Path(active_path).mkdir(parents=True, exist_ok=True)
        self.setting_service.set_file_review_storage_settings(
            active_storage_profile=active_profile,
            windows_storage_path=resolved_windows_path,
            linux_storage_path=resolved_linux_path,
            per_user_subdirectories=per_user_subdirectories,
        )
        return self.get_storage_settings()

    def list_files(self, *, current_user: User, limit: int = 100, offset: int = 0) -> UploadedFileListResponse:
        stmt = select(UploadedFile).order_by(UploadedFile.created_at.desc(), UploadedFile.id.desc())
        if not is_admin(current_user):
            stmt = stmt.where(UploadedFile.uploaded_by == current_user.username)
        stmt = stmt.offset(offset).limit(limit)
        records = self.db.scalars(stmt).all()
        return UploadedFileListResponse(files=[self._to_response(item) for item in records])

    def get_file(self, file_id: int, *, current_user: User, compact: bool = False) -> UploadedFileResponse:
        stmt = select(UploadedFile).where(UploadedFile.id == file_id)
        if compact:
            stmt = stmt.options(defer(UploadedFile.extracted_text), defer(UploadedFile.extracted_segments_json))
        record = self.db.scalar(stmt)
        if record is None or not self._can_access_file(record, current_user):
            raise UploadedFileNotFoundError(f"Uploaded file {file_id} was not found.")
        return self._to_response(record, compact=compact)

    def create_uploaded_file(self, file: UploadedFilePayload, *, username: str | None = None,
                             compact: bool = False) -> UploadedFileResponse:
        original_filename = file.filename or "upload"
        extension = Path(original_filename).suffix.lower()
        if extension == ".doc":
            raise FileReviewValidationError(
                "Legacy .doc files are not supported. Save the document as .docx or PDF and upload it again."
            )
        if extension not in self.ALLOWED_EXTENSIONS:
            raise FileReviewValidationError(f"Unsupported file type: {extension or 'unknown'}")

        content = file.content
        max_bytes = self.settings.file_review_max_upload_mb * 1024 * 1024
        if len(content) > max_bytes:
            raise FileReviewValidationError(
                f"File exceeds the {self.settings.file_review_max_upload_mb}MB limit."
            )

        try:
            verified_mime = verify_mime(original_filename, content)
        except ValueError as exc:
            raise FileReviewValidationError(str(exc)) from exc
        owner = self.db.scalar(select(User).where(User.username == username))
        if owner is None:
            raise FileReviewValidationError("An authenticated file owner is required.")

        storage_root = self.setting_service.get_file_review_storage_path()
        storage = FileStorageService(storage_root)
        upload_username = (username or "").strip() or "Guest"
        target_path = storage.build_target_path(
            original_filename,
            username=upload_username,
            use_user_directory=self.setting_service.get_file_review_per_user_subdirectories(),
        )
        try:
            with target_path.open("xb") as handle:
                handle.write(content)

            record = UploadedFile(
                original_filename=original_filename,
                stored_filename=target_path.name,
                file_type=self._detect_file_type(extension),
                content_type=verified_mime,
                extension=extension,
                size_bytes=len(content),
                storage_path=str(target_path),
                uploaded_by=upload_username,
                status="queued",
            )
            self.db.add(record)
            self.db.flush()
            self.db.add(AttachmentIdentity(
                file_id=record.id, owner_user_id=owner.id, sha256=sha256(content),
                verified_mime=verified_mime, decision="unknown",
            ))
            self.db.add(ReviewJob(file_id=record.id, state="queued", phase="queued", attempts=0))
            self.db.commit()
        except Exception:
            self.db.rollback()
            target_path.unlink(missing_ok=True)
            raise
        self.db.refresh(record)
        return self._to_response(record, compact=compact)

    def create_uploaded_file_from_stream(
        self,
        *,
        filename: str,
        stream: BinaryIO,
        content_type: str = "application/octet-stream",
        username: str | None = None,
        compact: bool = False,
    ) -> UploadedFileResponse:
        max_bytes = self.settings.file_review_max_upload_mb * 1024 * 1024
        content = bytearray()
        while chunk := stream.read(1024 * 1024):
            content.extend(chunk)
            if len(content) > max_bytes:
                raise FileReviewValidationError(
                    f"File exceeds the {self.settings.file_review_max_upload_mb}MB limit.",
                )
        return self.create_uploaded_file(
            UploadedFilePayload(filename=filename, content=bytes(content), content_type=content_type),
            username=username,
            compact=compact,
        )

    def revoke_file(self, file_id: int, *, current_user: User) -> None:
        record = self.db.scalar(select(UploadedFile).where(UploadedFile.id == file_id).with_for_update())
        if record is None or not self._can_access_file(record, current_user):
            raise UploadedFileNotFoundError("File was not found.")
        identity = self.db.get(AttachmentIdentity, file_id)
        job = self.db.get(ReviewJob, file_id)
        if identity is not None:
            identity.decision = "unknown"
            identity.reviewed_sha256 = None
            identity.review_policy = None
        if job is not None:
            job.state = "failed"
            job.phase = "revoked"
            job.lease_token = None
            job.lease_until = None
            job.last_error = "Attachment was revoked by its owner."
        record.status = "deleted"
        record.error_message = "Attachment was revoked by its owner."
        record.lease_owner = None
        record.lease_expires_at = None
        storage_path = Path(record.storage_path)
        # Commit the access revocation before attempting irreversible byte cleanup.
        self.db.commit()
        try:
            storage_path.unlink(missing_ok=True)
        except OSError:
            # The tombstone remains fail-closed; an operator can retry physical cleanup.
            return

    def process_uploaded_file(self, file_id: int, lease_token: str | None = None) -> None:
        started = perf_counter()
        db = SessionLocal()
        record = None
        identity = None
        try:
            if lease_token:
                job = require_lease(db, file_id, lease_token)
                job.phase = "extracting"
            record = db.scalar(select(UploadedFile).where(UploadedFile.id == file_id))
            if record is None:
                return
            identity = db.get(AttachmentIdentity, file_id)
            if identity is None:
                raise ValueError("Legacy attachment needs to be uploaded again for original-file review.")
            identity.decision = "unknown"
            original_bytes = Path(record.storage_path).read_bytes()
            if sha256(original_bytes) != identity.sha256:
                raise ValueError("Original file differs from the uploaded content.")
            settings_service = SystemSettingService(db)
            enabled = settings_service.get_enabled_scanners()
            business_config = settings_service.get_business_sensitive_config()
            pii_config = settings_service.get_pii_config()
            owner_id = identity.owner_user_id
            rule_policy = settings_service.get_rule_policy(owner_id)
            image_config = (settings_service.get_saved_image_recognition_config()
                            if identity.verified_mime.startswith("image/") else None)
            policy = review_policy_hash(enabled, business_config, pii_config, image_config, rule_policy,
                                        mime_type=identity.verified_mime)
            # Bind progress to this run's policy. Only the final integrity and
            # policy checks can publish a reviewed digest and decision.
            identity.reviewed_sha256 = None
            identity.review_policy = policy
            original_hash = identity.sha256
            suffix = record.extension
            db.commit()

            from .guardrails.llm_guard_service import get_guardrail_service
            checkpoints = _ProgressCheckpoints(SessionLocal, file_id, original_hash, policy, lease_token) if lease_token else None
            with tempfile.TemporaryDirectory(prefix="gateway-review-") as directory:
                review_path = Path(directory) / ("original" + suffix)
                review_path.write_bytes(original_bytes)
                if image_config is not None:
                    extracted, review = review_image_attachment(
                        review_path, original_bytes, identity.verified_mime, record.original_filename, image_config,
                        get_guardrail_service(), enabled, pii_config, db, policy, checkpoints, rule_policy, owner_id,
                    )
                else:
                    extracted = FileExtractionService().extract(review_path)
                    if checkpoints:
                        checkpoints.set_phase("scanning")
                    extracted.segments.append(ExtractedSegmentPayload("Original filename", record.original_filename))
                    # Manual retries reset the attempt counter. Let the checkpoint
                    # store serve saved windows before doing any speculative work.
                    batch_office = (
                        suffix in {".docx", ".xlsx", ".pptx"} and record.attempt_count <= 1
                        and (not checkpoints or db.scalar(select(ReviewCheckpoint.id).where(
                            ReviewCheckpoint.file_id == file_id, ReviewCheckpoint.policy_hash == policy,
                            ReviewCheckpoint.kind == "privacy_v2", ReviewCheckpoint.state == "completed",
                        ).limit(1)) is None)
                    )
                    review = review_original_document(
                        extracted, None, get_guardrail_service(), enabled, db,
                        checkpoints=checkpoints, pii_config=pii_config, rule_policy=rule_policy,
                        batch_office=batch_office,
                        business_review=lambda: self._review_business(db, record, original_bytes, extracted, checkpoints),
                    )
            if lease_token:
                require_lease(db, file_id, lease_token)
            db.refresh(record)
            db.refresh(identity)
            if (sha256(Path(record.storage_path).read_bytes()) != original_hash
                    or identity.sha256 != original_hash
                    or current_file_review_policy(settings_service, identity.verified_mime, owner_id) != policy):
                raise ValueError("Original file or review policy changed during review.")
            identity.reviewed_sha256 = original_hash
            identity.review_policy = policy
            identity.decision = review.review_decision
            record.status = "completed"
            record.extraction_summary = extracted.summary
            record.extracted_text = extracted.plain_text
            record.extracted_segments_json = [segment.model_dump() for segment in extracted.segments]
            self._locate_business_hits(review, extracted)
            review.duration_ms = round((perf_counter() - started) * 1000, 2)
            record.review_result_json = review.model_dump(mode="json")
            record.error_message = None
        except ReviewLeaseLost:
            db.rollback()
        except UnsupportedFileTypeError as exc:
            if lease_token:
                try:
                    require_lease(db, file_id, lease_token)
                except ReviewLeaseLost:
                    db.rollback()
                    return
            if identity is not None:
                identity.decision = "unknown"
            if record is not None:
                record.status = "failed"
                record.error_message = str(exc)
        except Exception as exc:
            if lease_token:
                try:
                    require_lease(db, file_id, lease_token)
                except ReviewLeaseLost:
                    db.rollback()
                    return
            if identity is not None:
                identity.decision = "unknown"
            if record is not None:
                record.status = "failed"
                record.error_message = str(exc)
        finally:
            db.commit()
            db.close()

    @staticmethod
    def _locate_business_hits(review, extracted):
        # The model may only return a range of pages or the file name. Prefer
        # a verified segment over the range. Do not guess for ambiguous quotes.
        quotes = [hit for hit in review.hits if hit.matched_text]
        if not quotes:
            return
        segments = [(s.location, s.source_kind, "".join(s.text.split()).casefold()) for s in extracted.segments]
        for hit in quotes:
            text = "".join(hit.matched_text.split()).casefold()
            if not text:
                continue
            matches = [(loc, kind) for loc, kind, value in segments if text in value]
            if matches:
                hit.masked_text = mask_excerpt(hit.matched_text)
                locations = [loc for loc, kind in matches if kind != "package_xml"] or [loc for loc, _ in matches]
                if len(locations) == 1:
                    hit.location = locations[0]

    @staticmethod
    def _review_business(db, record, original_bytes, extracted, checkpoints):
        scanner = FileReviewScanner(db)
        if checkpoints:
            scanner.checkpoint_store = checkpoints
        if not scanner.supports_direct_file_review(record.content_type):
            return scanner.review(extracted)

        def evaluate():
            return scanner.review_file(filename=record.original_filename, mime_type=record.content_type,
                                       content=original_bytes)

        review = checkpoints.run(
            "business_file", record.original_filename, original_bytes, evaluate,
            lambda value: value.model_dump(mode="json"), FileReviewResult.model_validate,
            lambda value: value.review_decision in {"allow", "needs_confirmation", "block"},
        ) if checkpoints else evaluate()
        return annotate_procurement_price(review, extracted, getattr(scanner, "disabled_business_categories", ()))

    def retry_review(self, file_id: int, *, current_user: User, compact: bool = False):
        job = self.db.scalar(select(ReviewJob).where(ReviewJob.file_id == file_id).with_for_update())
        record = self.db.scalar(select(UploadedFile).where(UploadedFile.id == file_id).with_for_update())
        if record is None or not self._can_access_file(record, current_user):
            raise UploadedFileNotFoundError("File was not found.")
        previous = self._load_json_payload(record.review_result_json) or {}
        if (previous.get("pii_result") or {}).get("status") == "blocked":
            raise FileReviewValidationError("文件含有个人身份信息，请修改文件后重新上传；不能直接重新审核并放行原件。")
        identity = self.db.get(AttachmentIdentity, file_id)
        if identity is None:
            raise FileReviewValidationError("Please upload this legacy file again.")
        now = datetime.now(timezone.utc)
        if job and (job.state == "queued" or (job.state == "running" and job.lease_until and utc(job.lease_until) > now)):
            self.db.rollback()
            return self.get_file(file_id, current_user=current_user, compact=compact)
        if job is None:
            job = ReviewJob(file_id=file_id)
            self.db.add(job)
        job.state, job.phase, job.attempts = "queued", "queued", 0
        job.lease_token, job.lease_until, job.last_error = None, None, None
        job.next_attempt_at = now
        record.status, record.error_message = "processing", None
        record.processing_started_at = record.completed_at = None
        record.attempt_count = 0
        record.next_attempt_at = now
        record.lease_owner = None
        record.lease_expires_at = None
        identity.decision = "unknown"
        self.db.commit()
        return self.get_file(file_id, current_user=current_user, compact=compact)

    def get_progress(self, file_id: int, *, current_user: User) -> dict[str, str | int]:
        # Poll only metadata. Do not load document contents, findings or policy settings.
        row = self.db.execute(
            select(UploadedFile.status, ReviewJob.phase, UploadedFile.uploaded_by, AttachmentIdentity.owner_user_id,
                   UploadedFile.processing_started_at, AttachmentIdentity.sha256, AttachmentIdentity.review_policy,
                   ReviewJob.state, ReviewJob.lease_until)
            .select_from(UploadedFile)
            .outerjoin(ReviewJob, ReviewJob.file_id == UploadedFile.id)
            .outerjoin(AttachmentIdentity, AttachmentIdentity.file_id == UploadedFile.id)
            .where(UploadedFile.id == file_id)
        ).one_or_none()
        if row is None or not (is_admin(current_user) or (
            row.owner_user_id == current_user.id if row.owner_user_id is not None else row.uploaded_by == current_user.username
        )):
            raise UploadedFileNotFoundError("File was not found.")
        progress = {"status": row.status, "phase": row.phase or row.status}
        if (row.status == "processing" and row.phase == "scanning" and row.state == "running"
                and row.lease_until and utc(row.lease_until) > datetime.now(timezone.utc)
                and row.processing_started_at and row.sha256 and row.review_policy):
            progress["completed_local_segments"] = self.db.scalar(select(func.count()).where(
                ReviewCheckpoint.file_id == file_id, ReviewCheckpoint.kind == "privacy_v2",
                ReviewCheckpoint.state == "completed", ReviewCheckpoint.source_hash == row.sha256,
                ReviewCheckpoint.policy_hash == row.review_policy,
                ReviewCheckpoint.updated_at >= row.processing_started_at,
            ))
        return progress

    def get_status(self, file_id: int, *, current_user: User):
        record = self.db.get(UploadedFile, file_id, options=(
            defer(UploadedFile.extracted_text), defer(UploadedFile.extracted_segments_json),
        ))
        if record is None or not self._can_access_file(record, current_user):
            raise UploadedFileNotFoundError("File was not found.")
        job = self.db.get(ReviewJob, file_id)
        identity = self.db.get(AttachmentIdentity, file_id)
        review = self._load_json_payload(record.review_result_json) or {}
        checkpoint_counts = dict(self.db.execute(select(ReviewCheckpoint.state, func.count()).where(
            ReviewCheckpoint.file_id == file_id).group_by(ReviewCheckpoint.state)).all())
        return {"id": file_id, "status": record.status, "phase": job.phase if job else record.status,
                "review_decision": identity.decision if identity and identity.review_policy == current_file_review_policy(
                    self.setting_service, identity.verified_mime, identity.owner_user_id) else "unknown",
                "pii_result": review.get("pii_result", {}),
                "total_chunks": review.get("total_chunks", 0), "reviewed_chunks": review.get("reviewed_chunks", 0),
                "total_visual_units": review.get("total_visual_units", 0),
                "reviewed_visual_units": review.get("reviewed_visual_units", 0),
                "completed_checkpoints": checkpoint_counts.get("completed", 0),
                "failed_checkpoints": checkpoint_counts.get("failed", 0),
                "attempts": job.attempts if job else 0, "error_message": record.error_message}

    def _to_response(self, record: UploadedFile, *, compact: bool = False) -> UploadedFileResponse:
        segments = [] if compact else [
            ExtractedSegment.model_validate(item)
            for item in self._normalize_extracted_segments(record.extracted_segments_json)
        ]
        review_payload = self._load_json_payload(record.review_result_json)
        review = FileReviewResult.model_validate(review_payload) if review_payload else None
        identity = self.db.get(AttachmentIdentity, record.id)
        if review is not None and review.review_decision != "block" and (
            identity is None or identity.decision != review.review_decision or identity.reviewed_sha256 != identity.sha256
            or identity.review_policy != current_file_review_policy(self.setting_service, identity.verified_mime, identity.owner_user_id)
        ):
            review.review_decision = "unknown"
            review.summary = "Original-file safety and privacy review is not complete. " + review.summary
        if compact and review:
            # The chat dialog needs only the masked findings. Keep the fingerprint
            # based on the unchanged stored review for subsequent confirmation.
            review.summary = ""
            review.model = ""
            review.failed_locations = ["incomplete"] if review.failed_locations or review.pii_result.failed_locations else []
            review.pii_result.failed_locations = []
            review.pii_result.models = {}
            if review.image_recognition:
                review.image_recognition.model = ""
            for hit in review.hits:
                hit.matched_text = hit.reason = ""
        return UploadedFileResponse(
            id=record.id,
            original_filename=record.original_filename,
            stored_filename="" if compact else record.stored_filename,
            file_type=record.file_type,
            content_type=record.content_type,
            extension=record.extension,
            size_bytes=record.size_bytes,
            storage_path="" if compact else record.storage_path,
            uploaded_by=record.uploaded_by,
            status=record.status,
            attempt_count=record.attempt_count,
            next_attempt_at=record.next_attempt_at,
            processing_started_at=record.processing_started_at,
            completed_at=record.completed_at,
            extraction_summary=None if compact else record.extraction_summary,
            extracted_text=None if compact else record.extracted_text,
            extracted_segments=segments,
            review_result=review,
            review_fingerprint=(sha256(json.dumps({"sha256": identity.sha256, "review": review_payload},
                                                   sort_keys=True, default=str).encode())
                                if identity is not None and review_payload else None),
            error_message=None if compact else record.error_message,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    def _detect_file_type(self, extension: str) -> str:
        if extension in {".png", ".jpg", ".jpeg", ".bmp", ".webp"}:
            return "image"
        if extension == ".pdf":
            return "pdf"
        if extension == ".docx":
            return "word"
        if extension == ".xlsx":
            return "excel"
        if extension == ".pptx":
            return "powerpoint"
        return "file"

    def _normalize_storage_path(self, profile: str, path: str) -> str:
        cleaned = path.strip()
        if self._profile_matches_runtime(profile):
            return str(Path(cleaned).expanduser().resolve())
        return cleaned

    def _profile_matches_runtime(self, profile: str) -> bool:
        return (profile == "windows" and os.name == "nt") or (profile == "linux" and os.name != "nt")

    def _can_access_file(self, record: UploadedFile, current_user: User) -> bool:
        identity = self.db.get(AttachmentIdentity, record.id)
        return is_admin(current_user) or (
            identity.owner_user_id == current_user.id if identity else record.uploaded_by == current_user.username
        )

    def _normalize_extracted_segments(self, payload: Any) -> list[dict]:
        raw_segments = self._load_json_payload(payload)
        if not isinstance(raw_segments, list):
            return []

        normalized: list[dict] = []
        for index, item in enumerate(raw_segments, start=1):
            if not isinstance(item, dict):
                continue
            segment = dict(item)
            if not segment.get("location"):
                if segment.get("page") is not None:
                    segment["location"] = f"Page {segment['page']}"
                    segment.setdefault("page_number", segment.get("page"))
                else:
                    segment["location"] = f"Segment {index}"
            segment.setdefault("text", "")
            normalized.append(segment)
        return normalized

    def _load_json_payload(self, payload: Any) -> Any:
        if not isinstance(payload, str):
            return payload
        try:
            return json.loads(payload)
        except json.JSONDecodeError:
            return None
