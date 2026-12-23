from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status

from ..core.auth import get_current_user, is_demo_admin, require_admin
from ..core.db import get_db
from ..models.user import User
from ..schemas.file_review import (
    FileStorageSettingsResponse,
    FileStorageSettingsUpdateRequest,
    UploadedFileListResponse,
    UploadedFileResponse,
    FileReviewStatusResponse,
)
from ..schemas.pii import FilePiiResult
from ..services.file_review_service import (
    FileReviewService,
    FileReviewValidationError,
    UploadedFileNotFoundError,
)


router = APIRouter(prefix="/api/file-review", tags=["file-review"])
_REVIEW_ERROR = "附件审核未完成，请重试或联系管理员。"


def _hide_pii_runtime(pii: FilePiiResult) -> None:
    pii.engine = "pii" if pii.engine else ""
    for finding in pii.findings:
        finding.source = "pii"
    pii.models = {}
    pii.config_fingerprint = ""
    # Coverage diagnostics may include raw exception text and local paths.
    pii.failed_locations = []


def _file_for_user(file: UploadedFileResponse, user: User) -> UploadedFileResponse:
    if not is_demo_admin(user):
        return file
    # Only edit the response. The original review and its fingerprint are
    # used for confirmation and must remain intact on the server.
    if file.error_message:
        file.error_message = _REVIEW_ERROR
    review = file.review_result
    if review is not None:
        review.model = ""
        review.failed_locations = []
        _hide_pii_runtime(review.pii_result)
        if review.image_recognition is not None:
            review.image_recognition.model = ""
    return file


@router.get("/settings", response_model=FileStorageSettingsResponse)
def get_file_review_settings(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> FileStorageSettingsResponse:
    return FileReviewService(db).get_storage_settings()


@router.put("/settings", response_model=FileStorageSettingsResponse)
def update_file_review_settings(
    payload: FileStorageSettingsUpdateRequest,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> FileStorageSettingsResponse:
    try:
        return FileReviewService(db).update_storage_settings(payload)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/files", response_model=UploadedFileListResponse)
def list_uploaded_files(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UploadedFileListResponse:
    result = FileReviewService(db).list_files(current_user=current_user, limit=limit, offset=offset)
    for file in result.files:
        _file_for_user(file, current_user)
    return result


@router.get("/files/{file_id}", response_model=UploadedFileResponse)
def get_uploaded_file(
    file_id: int,
    compact: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UploadedFileResponse:
    try:
        file = FileReviewService(db).get_file(file_id, current_user=current_user, compact=compact)
        return _file_for_user(file, current_user)
    except UploadedFileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/files/upload", response_model=UploadedFileResponse, status_code=status.HTTP_201_CREATED)
def upload_file_for_review(
    file: UploadFile = File(...),
    compact: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UploadedFileResponse:
    try:
        service = FileReviewService(db)
        result = service.create_uploaded_file_from_stream(
            filename=file.filename or "upload",
            stream=file.file,
            content_type=file.content_type or "application/octet-stream",
            username=current_user.username,
            compact=compact,
        )
        return _file_for_user(result, current_user)
    except FileReviewValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/files/{file_id}/progress")
def file_progress(file_id: int, current_user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)) -> dict[str, str | int]:
    try:
        return FileReviewService(db).get_progress(file_id, current_user=current_user)
    except UploadedFileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/files/{file_id}/status", response_model=FileReviewStatusResponse)
def file_status(file_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        result = FileReviewStatusResponse.model_validate(
            FileReviewService(db).get_status(file_id, current_user=current_user)
        )
        if is_demo_admin(current_user):
            _hide_pii_runtime(result.pii_result)
            if result.error_message:
                result.error_message = _REVIEW_ERROR
        return result
    except UploadedFileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/files/{file_id}/retry", response_model=UploadedFileResponse)
def retry_file(file_id: int, compact: bool = False, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        file = FileReviewService(db).retry_review(file_id, current_user=current_user, compact=compact)
        return _file_for_user(file, current_user)
    except UploadedFileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileReviewValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_file(file_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    try:
        FileReviewService(db).revoke_file(file_id, current_user=current_user)
    except UploadedFileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
