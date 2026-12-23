"""Failed prompt scans must remain visible without persisting unexamined input."""
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.models.attachment import ChatSendSnapshot
from app.models.chat_log import ChatLog
from app.models.chat_message import ChatMessage
from app.models.scan_event import ScanEvent
from app.services.guardrails.llm_guard_service import GuardrailUnavailableError
from app.services.log_service import LogService
from test_chat_original_files import chat, preview
from test_file_review_permissions import auth_headers, client, create_user, db_session
from test_rule_policy import guard


PROMPT = "unreviewed-secret@example.invalid"


def test_strict_scanner_rejection_reaches_admin_logs_without_prompt_or_hits(
    chat, guard, client, monkeypatch, caplog,
):
    create_user(chat.db, "admin", role="admin")
    chat.service.setting_service.update_scanners(["pii", "business_sensitive"], strict_mode=True)
    monkeypatch.setattr("app.services.chat_service.get_guardrail_service", lambda: guard)
    monkeypatch.setattr(guard, "_scan_pii_or_raise", Mock(side_effect=TimeoutError(PROMPT)))
    session_id = chat.session.id
    response = client.post("/api/chat/preview", headers=auth_headers("alice"), json={
        "session_id": session_id, "message": PROMPT, "username": "forged",
    })
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "3"
    assert PROMPT not in response.text and PROMPT not in caplog.text
    chat.model.chat.assert_not_called()

    # Roll back request-local state to ensure that the failure audit was committed.
    chat.db.rollback()
    assert chat.db.scalar(select(ChatSendSnapshot)) is None
    assert chat.db.scalar(select(ChatMessage)) is None
    event = chat.db.scalars(select(ScanEvent)).one()
    assert event.status == "blocked" and event.username == "alice"
    assert event.session_id == session_id and event.provider == "openai" and event.model == "verified"
    assert event.original_input == event.sanitized_input == ""
    assert event.proof_expires_at is event.input_digest is None
    assert not event.scanners_json and not event.detected_entities_json and not event.entity_types_json
    assert not event.has_sensitive_data and event.business_sensitive_result_json is None
    assert event.degraded_scanners_json == ["pii", "business_sensitive"]
    assert event.scanner_timings_json["pii"]["status"] == "timeout"
    assert event.scanner_timings_json["business_sensitive"]["error"] == "PrivacyScanUnavailable"
    assert event.scan_duration_ms >= 0
    with pytest.raises(ValueError, match="not confirmable"):
        chat.service.scan_event_service.claim_for_confirmation(event)

    assert client.get("/api/logs").status_code == 401
    assert client.get("/api/logs", headers=auth_headers("alice")).status_code == 403
    logs = client.get("/api/logs", headers=auth_headers("admin"),
                      params={"decision": "blocked", "session_id": session_id})
    assert logs.status_code == 200 and PROMPT not in logs.text
    row, = logs.json()
    assert row["username"] == "alice" and row["scan_event_id"] == event.id
    assert row["message_id"] is None and row["detected_entity_types"] == []
    assert row["decision"] == "blocked" and row["sanitized_content"] == event.blocked_reason
    assert "个人信息检测超时" in row["sanitized_content"] and "未保存输入原文" in row["sanitized_content"]


def test_audit_accepts_only_known_diagnostic_values_and_retry_creates_new_event(chat):
    guard = chat.service.guardrail_service
    original_scan = guard.scan_text
    guard.scan_text = Mock(side_effect=GuardrailUnavailableError(
        ["pii", "qwen3guard", PROMPT],
        {
            "pii": {"error": "ScannerBusy", "total_ms": 1.5, "details": PROMPT, "queue_ms": float("inf")},
            "qwen3guard": {"error": PROMPT, "status": PROMPT, "execution_ms": PROMPT},
            PROMPT: {"error": PROMPT},
        },
    ))
    with pytest.raises(GuardrailUnavailableError):
        preview(chat, PROMPT)
    event = chat.db.scalars(select(ScanEvent)).one()
    log = chat.db.scalars(select(ChatLog)).one()
    assert PROMPT not in repr(vars(event)) and PROMPT not in repr(vars(log))
    assert "队列已满" in log.sanitized_content and "执行失败" in log.sanitized_content
    assert event.scanner_timings_json == {
        "pii": {"error": "ScannerBusy", "total_ms": 1.5, "status": "error"},
        "qwen3guard": {"error": "ScannerError", "status": "error"},
    }
    guard.scan_text = original_scan
    result = preview(chat, "retry")
    assert result.status == "clean" and result.scan_event_id != event.id
    assert chat.db.scalars(select(ChatLog.decision).order_by(ChatLog.id)).all() == ["blocked", "allowed"]
    assert chat.db.scalars(select(ChatSendSnapshot.scan_event_id)).one() == result.scan_event_id


@pytest.mark.parametrize(("error", "code"), [(RuntimeError, 500), (ValueError, 400)])
def test_unexpected_scanner_failure_keeps_audit_if_session_deleted_during_scan(chat, client, caplog, error, code):
    def fail(*args, **kwargs):
        assert not chat.db.in_transaction()
        chat.db.delete(chat.session)
        chat.db.commit()
        raise error(PROMPT)

    chat.service.guardrail_service.scan_text = fail
    response = client.post("/api/chat/preview", headers=auth_headers("alice"),
                           json={"session_id": chat.session.id, "message": PROMPT})
    assert response.status_code == code
    assert "安全检测未完成" in response.json()["detail"]
    assert PROMPT not in response.text and PROMPT not in caplog.text
    log = chat.db.scalars(select(ChatLog)).one()
    event = chat.db.scalars(select(ScanEvent)).one()
    assert log.session_id is event.session_id is None
    assert log.username == event.username == "alice" and log.scan_event_id == event.id
    assert "安全检测执行失败" in log.sanitized_content
    assert PROMPT not in repr(vars(event)) and PROMPT not in repr(vars(log))


def test_audit_failure_rolls_back_both_rows_and_keeps_original_error(chat, client, monkeypatch, caplog):
    chat.service.guardrail_service.scan_text = Mock(side_effect=GuardrailUnavailableError(["pii"], {}))
    monkeypatch.setattr(LogService, "create_log", Mock(side_effect=SQLAlchemyError(PROMPT)))
    response = client.post("/api/chat/preview", headers=auth_headers("alice"),
                           json={"session_id": chat.session.id, "message": PROMPT})
    assert response.status_code == 503 and response.headers["Retry-After"] == "3"
    assert "Could not persist" in caplog.text and PROMPT not in caplog.text
    assert chat.db.scalar(select(ScanEvent)) is None and chat.db.scalar(select(ChatLog)) is None


def test_unauthorized_or_invalid_requests_do_not_create_failed_scans(chat, client):
    create_user(chat.db, "bob")
    payload = {"session_id": chat.session.id, "message": PROMPT}
    assert client.post("/api/chat/preview", json=payload).status_code == 401
    assert client.post("/api/chat/preview", json=payload, headers=auth_headers("bob")).status_code == 404
    assert client.post("/api/chat/preview", json={**payload, "message": " "},
                       headers=auth_headers("alice")).status_code == 400
    assert chat.db.scalar(select(ScanEvent)) is None and chat.db.scalar(select(ChatLog)) is None
    assert chat.scans == []
