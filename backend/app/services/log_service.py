from typing import Literal

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..models.chat_log import ChatLog
from ..models.scan_event import ScanEvent
from ..models.user import User


LogDecision = Literal["allowed", "review", "blocked"]


class LogService:
    def __init__(self, db: Session):
        self.db = db

    def create_log(
        self,
        *,
        session_id: int,
        message_id: int | None,
        scan_event_id: int | None,
        username: str,
        decision: LogDecision,
        sanitized_content: str,
        detected_entity_types: list[str],
    ) -> ChatLog:
        log = ChatLog(
            session_id=session_id,
            message_id=message_id,
            scan_event_id=scan_event_id,
            username=username,
            decision=decision,
            original_sensitive_content=sanitized_content,
            detected_entity_types=detected_entity_types,
        )
        self.db.add(log)
        self.db.flush()
        return log

    def attach_message(self, *, scan_event_id: int, message_id: int) -> ChatLog | None:
        log = self.db.scalar(select(ChatLog).where(ChatLog.scan_event_id == scan_event_id))
        if log is not None:
            log.message_id = message_id
            self.db.flush()
        return log

    def list_logs(
        self,
        *,
        decision: LogDecision | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ChatLog]:
        # Include retained users so historical logs remain readable after deletion.
        stmt = select(ChatLog, User.display_name, User.auth_source).outerjoin(
            User, User.username == ChatLog.username,
        )
        if decision is not None:
            stmt = stmt.where(ChatLog.decision == decision)
        stmt = (
            stmt
            .order_by(desc(ChatLog.created_at), desc(ChatLog.id))
            .offset(max(offset, 0))
            .limit(min(max(limit, 1), 500))
        )
        rows = self.db.execute(stmt).all()
        logs = []
        for log, display_name, auth_source in rows:
            log.display_name = display_name
            log.auth_source = auth_source
            logs.append(log)
        event_ids = [log.scan_event_id for log in logs if log.scan_event_id is not None]
        metadata = dict(self.db.execute(select(ScanEvent.id, ScanEvent.pii_metadata_json)
                                       .where(ScanEvent.id.in_(event_ids))).all()) if event_ids else {}
        for log in logs:
            log.pii_engine = (metadata.get(log.scan_event_id) or {}).get("actual_engine")
        return logs
