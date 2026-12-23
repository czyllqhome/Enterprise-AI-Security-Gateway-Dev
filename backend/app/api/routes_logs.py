import math
import re
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from ..core.auth import require_admin
from ..core.db import get_db
from ..models.uploaded_file import UploadedFile
from ..models.user import User
from ..models.user_management_log import UserManagementLog
from ..schemas.admin_search import AttachmentLogSearch, PromptLogSearch, UserManagementLogSearch
from ..schemas.image_recognition import IMAGE_CATEGORIES
from ..schemas.logs import (
    AttachmentAuditFinding, AttachmentDecision, AttachmentLogPage, AttachmentLogResponse,
    LogEntryResponse, PromptLogPage, UserAuditAction, UserManagementLogPage,
)
from ..schemas.rule_policy import BUSINESS_SENSITIVE_CATEGORIES
from ..services.log_service import LogService


router = APIRouter(prefix="/api/logs", tags=["logs"])


@router.get("", response_model=list[LogEntryResponse] | PromptLogPage)
def list_logs(
    decision: Literal["allowed", "review", "blocked"] | None = Query(default=None),
    session_id: int | None = Query(default=None, ge=1, le=2_147_483_647),
    auth_source: Literal["local", "microsoft"] | None = Query(default=None),
    paged: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return LogService(db).list_logs(
        decision=decision, session_id=session_id, auth_source=auth_source,
        limit=limit, offset=offset, paged=paged,
    )


@router.post("/search", response_model=PromptLogPage)
def search_logs(
    query: PromptLogSearch, _: User = Depends(require_admin), db: Session = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
):
    return LogService(db).list_logs(paged=True, limit=limit, offset=offset, **query.model_dump())


def _audit_location(value: str) -> str:
    # Locations can contain filenames, arbitrary worksheet titles and archive paths.
    # Retain only known structural markers. Never echo an unrecognized string.
    labels = {"Original filename": "文件名", "PDF metadata": "PDF 元数据", "Image": "图片",
              "Image metadata": "图片元数据", "Image OCR": "图片文字", "Image transcription": "图片文字",
              "Image description": "图片描述"}
    formats = (
        (r"(?:Rendered page|Page) (\d{1,7})(?: OCR| links)?", r"第 \1 页"),
        (r"Paragraph (\d{1,7})", r"第 \1 段"),
        (r"Table (\d{1,7}) Row (\d{1,7})", r"表格 \1 第 \2 行"),
        (r"Section (\d{1,7}) Header", r"第 \1 节页眉"),
        (r"Section (\d{1,7}) Footer", r"第 \1 节页脚"),
        (r"Slide (\d{1,7}) Shape (\d{1,7})", r"幻灯片 \1 对象 \2"),
        (r"Slide (\d{1,7}) Table (\d{1,7}) Row (\d{1,7})", r"幻灯片 \1 表格 \2 第 \3 行"),
        (r"ppt/notesSlides/notesSlide(\d{1,7})\.xml", r"幻灯片 \1 备注"),
        (r".{1,31}!Row (\d{1,7})", r"工作表第 \1 行"),
    )
    locations = []
    for part in re.split(r" / | - ", value[:300])[:3]:
        part = re.sub(r" \(chars \d+-\d+\)$", "", part)
        if part in labels:
            locations.append(labels[part])
            continue
        for pattern, label in formats:
            if match := re.fullmatch(pattern, part):
                locations.append(match.expand(label))
                break
    return "、".join(dict.fromkeys(locations))


def _audit_findings(review: dict) -> list[AttachmentAuditFinding]:
    # One entry per type with a few representative positions, even for a long
    # spreadsheet. No free-text evidence, diagnostics or model details.
    grouped: dict[str, dict[str, None]] = {}

    def add(kind, location=""):
        positions = grouped.setdefault(kind, {})
        if isinstance(location, str) and location and len(positions) < 4:
            if label := _audit_location(location):
                positions[label] = None

    def records(section, name):
        values = section.get(name) if isinstance(section, dict) else None
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    for item in records(review.get("pii_result"), "findings"):
        kind = item.get("type")
        if isinstance(kind, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", kind):
            add(kind, item.get("location"))
    categories = review.get("categories")
    hits = records(review, "hits")
    if isinstance(categories, list):
        hits.extend({"category": category} for category in categories)
    for hit in hits:
        kind = hit.get("category")
        if isinstance(kind, str) and (
            kind in BUSINESS_SENSITIVE_CATEGORIES or kind in {"safety:bancode", "safety:ban_topics", "safety:prompt_injection"}
            or (kind.startswith("custom:") and 7 < len(kind) <= 47 and kind.isprintable() and kind.count(":") == 1)
        ):
            add(kind, hit.get("location"))
    for item in records(review.get("image_recognition"), "findings"):
        if item.get("blocked") is True and item.get("type") in IMAGE_CATEGORIES:
            add("image:" + item["type"], "Image")
    return [
        AttachmentAuditFinding(type=kind, location="、".join(list(positions)[:3]) + ("…" if len(positions) > 3 else ""))
        for kind, positions in grouped.items()
    ]


@router.get("/attachments", response_model=AttachmentLogPage)
def list_attachment_logs(
    decision: AttachmentDecision | None = Query(default=None),
    auth_source: Literal["local", "microsoft"] | None = Query(default=None),
    keyword: str = Query(default="", max_length=128),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> AttachmentLogPage:
    # Report the stored review outcome, not the current permission to send.
    # Revocation invalidates permission but preserves the last review.
    stored = UploadedFile.review_result_json["review_decision"].as_string()
    outcome = case((stored.in_(("allow", "needs_confirmation", "block")), stored), else_="unknown")
    stmt = select(
        UploadedFile.id, UploadedFile.extension, UploadedFile.uploaded_by, User.display_name,
        UploadedFile.created_at, UploadedFile.status, outcome.label("decision"), UploadedFile.review_result_json,
    ).outerjoin(User, User.username == UploadedFile.uploaded_by)
    if decision:
        stmt = stmt.where(outcome == decision)
    if auth_source:
        stmt = stmt.where(User.auth_source == auth_source)
    term = keyword.strip()
    if term.startswith("#"):
        file_id = int(term[1:]) if re.fullmatch(r"#[0-9]{1,10}", term) else 0
        stmt = stmt.where(UploadedFile.id == (file_id if file_id <= 2_147_483_647 else 0))
    elif term:
        stmt = stmt.where(or_(UploadedFile.uploaded_by.icontains(term, autoescape=True),
                              User.display_name.icontains(term, autoescape=True)))
    total = db.scalar(stmt.with_only_columns(func.count(UploadedFile.id)))
    rows = db.execute(stmt.order_by(UploadedFile.created_at.desc(), UploadedFile.id.desc()).offset(offset).limit(limit))
    items = []
    for row in rows:
        review = row.review_result_json if isinstance(row.review_result_json, dict) else {}
        duration = review.get("duration_ms")
        items.append(AttachmentLogResponse(
            id=row.id, extension=row.extension, uploaded_by=row.uploaded_by, display_name=row.display_name,
            created_at=row.created_at, status=row.status, decision=row.decision,
            duration_ms=duration if type(duration) in (float, int) and 0 <= duration < math.inf else None,
            findings=_audit_findings(review),
        ))
    return AttachmentLogPage(items=items, total=total)


@router.post("/attachments/search", response_model=AttachmentLogPage)
def search_attachment_logs(
    query: AttachmentLogSearch, user: User = Depends(require_admin), db: Session = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
):
    return list_attachment_logs(_=user, db=db, limit=limit, offset=offset, **query.model_dump())


@router.get("/user-management", response_model=UserManagementLogPage)
def list_user_management_logs(
    action: UserAuditAction | None = Query(default=None),
    result: Literal["success", "failure"] | None = Query(default=None),
    auth_source: Literal["local", "microsoft"] | None = Query(default=None),
    keyword: str = Query(default="", max_length=128),
    limit: int = Query(default=25, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(UserManagementLog)
    if action:
        stmt = stmt.where(UserManagementLog.action == action)
    if result:
        stmt = stmt.where(UserManagementLog.result == result)
    if auth_source:
        stmt = stmt.where(UserManagementLog.auth_source == auth_source)
    if keyword.strip():
        fields = (UserManagementLog.actor_username, UserManagementLog.actor_display_name,
                  UserManagementLog.target_username, UserManagementLog.target_display_name)
        stmt = stmt.where(or_(*(field.icontains(keyword.strip(), autoescape=True) for field in fields)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(stmt.order_by(UserManagementLog.created_at.desc(), UserManagementLog.id.desc())
                       .offset(offset).limit(limit)).all()
    return {"items": items, "total": total}


@router.post("/user-management/search", response_model=UserManagementLogPage)
def search_user_management_logs(
    query: UserManagementLogSearch, user: User = Depends(require_admin), db: Session = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=2_147_483_647),
):
    return list_user_management_logs(_=user, db=db, limit=limit, offset=offset, **query.model_dump())
