import re
from math import inf
from typing import Literal

from sqlalchemy import Text, and_, case, column, desc, func, or_, select
from sqlalchemy.orm import Session

from ..models.chat_log import ChatLog
from ..models.chat_session import ChatSession
from ..models.scan_event import ScanEvent
from ..models.user import User


LogDecision = Literal["allowed", "review", "blocked"]

# Keep the readable audit labels searchable alongside the original scanner codes.
_DETECTION_LABELS = {
    "BAN_TOPIC:self-harm": "自杀与自伤",
    "BAN_TOPIC:weapons": "武器与爆炸物",
    "BAN_TOPIC:illegal violent guidance": "暴力行为指导",
    "BAN_TOPIC:violent wrongdoing": "其他暴力行为",
    "BAN_TOPIC:financial fraud": "金融诈骗与洗钱",
    "BAN_TOPIC:hr discriminatory or harassing content": "招聘与职场歧视",
    "BAN_TOPIC:harassment": "骚扰与威胁",
    "BAN_TOPIC:discriminatory abuse": "歧视与辱骂",
    "BAN_TOPIC:politics": "政治话题",
    "BAN_TOPIC:drugs": "毒品相关",
    "BAN_TOPIC:restricted-topic": "其他违法或不当行为",
    "BUSINESS_SENSITIVE:contract_terms": "商务 · 合同条款",
    "BUSINESS_SENSITIVE:pricing": "商务 · 价格与折扣",
    "BUSINESS_SENSITIVE:product_spec": "商务 · 产品规格",
    "BUSINESS_SENSITIVE:commercial_plan": "商务 · 商业计划",
    "BUSINESS_SENSITIVE:customer_data": "商务 · 客户资料",
    "BUSINESS_SENSITIVE:insurance_policy_terms": "商务 · 保单条款",
    "BUSINESS_SENSITIVE:insurance_coverage": "商务 · 保险责任",
    "BUSINESS_SENSITIVE:insurance_premium": "商务 · 保费",
    "BUSINESS_SENSITIVE:insurance_claims": "商务 · 理赔",
    "BUSINESS_SENSITIVE:insurance_underwriting": "商务 · 核保",
    "BUSINESS_SENSITIVE:insurance_party_data": "商务 · 投保相关方信息",
}


def _prompt_search(db: Session, term: str):
    if term.startswith("#"):
        session_id = int(term[1:]) if re.fullmatch(r"#[0-9]{1,10}", term) else 0
        return ChatLog.session_id == (session_id if session_id <= 2_147_483_647 else 0)
    # Search only the public audit projection. Keep the array lookup correlated
    # so multiple matching types cannot duplicate rows or inflate the count.
    types = ChatLog.detected_entity_types
    if db.get_bind().dialect.name == "postgresql":
        entries = func.json_array_elements_text(case((func.json_typeof(types) == "array", types)))
    else:
        entries = func.json_each(types)
    values = entries.table_valued(column("value", Text))
    codes = [code for code, label in _DETECTION_LABELS.items() if term in label]
    matches = [values.c.value.icontains(term, autoescape=True)]
    if codes:
        matches.append(values.c.value.in_(codes))
    if term in "自定义商务 · ":
        matches.append(values.c.value.startswith("BUSINESS_SENSITIVE:custom:", autoescape=True))
    predicates = [
        ChatLog.username.icontains(term, autoescape=True),
        User.display_name.icontains(term, autoescape=True),
        and_(
            or_(ChatLog.decision == "allowed", ChatLog.scan_event_id.is_not(None)),
            ChatLog.original_sensitive_content.icontains(term, autoescape=True),
        ),
        select(1).select_from(values).where(or_(*matches)).correlate(ChatLog).exists(),
    ]
    for source, label in (("local", "账密登录"), ("microsoft", "microsoft sso"), (None, "登录方式未知")):
        if term.casefold() in label:
            predicates.append(User.auth_source == source)
    return or_(*predicates)


_SCANNER_LABELS = {
    "pii": "个人信息检测",
    "qwen3guard": "提示词与内容安全检测",
    "business_sensitive": "商务敏感检测",
    "bancode": "源代码检测",
    "custom_regex": "自定义正则检测",
}
_FAILURE_LABELS = {
    "ScannerTimeout": "超时",
    "ScannerBusy": "队列已满",
    "RuntimeUnavailable": "服务不可用",
    "PrivacyScanUnavailable": "因个人信息检测不可用而暂停",
    "ScannerError": "执行失败",
}


def _failure_timing(raw: dict) -> dict:
    # Never persist arbitrary exception names, messages or diagnostic fields.
    error = raw.get("error")
    if raw.get("status") == "timeout" or error in ("TimeoutError", "ScannerTimeout"):
        error = "ScannerTimeout"
    elif not isinstance(error, str) or error not in _FAILURE_LABELS:
        error = "ScannerError"
    timing = {"status": "timeout" if error == "ScannerTimeout" else "error", "error": error}
    for field in ("queue_ms", "execution_ms", "total_ms"):
        value = raw.get(field)
        if type(value) in (int, float) and 0 <= value < inf:
            timing[field] = value
    return timing


class LogService:
    def __init__(self, db: Session):
        self.db = db

    def create_log(
        self,
        *,
        session_id: int | None,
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

    def create_scan_failure(
        self, *, session_id: int, username: str, provider: str, model: str,
        duration_ms: float, degraded_scanners: list[str], scanner_timings: dict,
    ) -> ChatLog:
        # The preview releases its database connection during scanning. A
        # session deleted in that interval must not orphan the audit insert.
        active_id = self.db.scalar(select(ChatSession.id).where(
            ChatSession.id == session_id, ChatSession.created_by == username,
        ).with_for_update())
        timings = {}
        reasons = []
        for scanner, label in _SCANNER_LABELS.items():
            if scanner not in degraded_scanners:
                continue
            raw = scanner_timings.get(scanner)
            timing = _failure_timing(raw if isinstance(raw, dict) else {})
            timings[scanner] = timing
            reasons.append(label + _FAILURE_LABELS[timing["error"]])
        detail = "、".join(reasons) or "安全检测执行失败"
        reason = f"扫描异常，{detail}，已阻止发送。未保存输入原文。"
        event = ScanEvent(
            session_id=active_id, username=username, provider=provider, model=model,
            status="blocked", blocked_reason=reason, original_input="", sanitized_input="",
            scan_duration_ms=duration_ms, scanner_timings_json=timings or None,
            degraded_scanners_json=list(timings) or None,
        )
        self.db.add(event)
        self.db.flush()
        return self.create_log(
            session_id=active_id, message_id=None, scan_event_id=event.id, username=username,
            decision="blocked", sanitized_content=reason, detected_entity_types=[],
        )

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
        session_id: int | None = None,
        keyword: str = "",
        auth_source: str | None = None,
        limit: int = 100,
        offset: int = 0,
        paged: bool = False,
    ) -> list[ChatLog] | dict:
        # Include retained users so historical logs remain readable after deletion.
        stmt = select(ChatLog, User.display_name, User.auth_source).outerjoin(
            User, User.username == ChatLog.username,
        )
        if decision is not None:
            stmt = stmt.where(ChatLog.decision == decision)
        if session_id is not None:
            stmt = stmt.where(ChatLog.session_id == session_id)
        if auth_source:
            stmt = stmt.where(User.auth_source == auth_source)
        if term := keyword.strip():
            stmt = stmt.where(_prompt_search(self.db, term))
        total = self.db.scalar(stmt.with_only_columns(func.count(ChatLog.id))) if paged else None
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
        return {"items": logs, "total": total} if paged else logs
