from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import ChatLog, ScanEvent
from app.models.uploaded_file import UploadedFile
from app.services import console_service


@pytest.fixture
def console(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(console_service, "get_guardrail_service", lambda: None)
    monkeypatch.setattr(console_service, "tiktoken", None)
    with Session(engine) as db:
        service = console_service.ConsoleService(db)
        monkeypatch.setattr(service, "get_scanners", lambda: SimpleNamespace(scanners=[]))
        yield service
    engine.dispose()


def add_scan(console, status="confirmed_sent", decision=None, *, pii=False, business=False):
    event = ScanEvent(
        username="tester", status=status, original_input="public contract", sanitized_input="public contract",
        assistant_raw_output="done" if status == "confirmed_sent" else None,
        has_sensitive_data=pii, business_sensitive_result_json={"contains_business_sensitive": business},
        scanners_json=[], created_at=datetime.now(),
    )
    console.db.add(event)
    console.db.flush()
    if decision:
        console.db.add(ChatLog(
            scan_event_id=event.id, username=event.username, decision=decision,
            original_sensitive_content=event.sanitized_input,
        ))
        console.db.flush()
    return event


def test_automatic_send_is_counted_as_traffic_only(console):
    add_scan(console, decision="allowed")
    dashboard = console.get_management_dashboard()
    assert dashboard.total_requests == 1
    assert dashboard.review_required_requests == dashboard.confirmed_sensitive_sends == 0
    assert dashboard.top_risk_users[0].review_events == 0
    assert sum(day.needs_review for day in dashboard.trend) == 0
    assert all(window.needs_review == window.risk_count == 0 for window in dashboard.request_windows)
    assert next(case for case in dashboard.use_cases if case.key == "sales_ops").review_needed == 0
    assert not dashboard.incidents and not dashboard.intervention_types and not dashboard.intervention_trend
    usage = console.get_token_usage_monitoring().users[0]
    assert usage.request_count == 1 and usage.review_count == 0
    assert usage.input_tokens > 0 and usage.output_tokens > 0


def test_token_totals_count_blocked_inputs_and_only_compare_single_inputs_to_the_limit(console, monkeypatch):
    monkeypatch.setattr(console, "_count_tokens", lambda text, model: len(text))
    sent = add_scan(console, decision="allowed")
    sent.original_input = "raw"
    sent.sanitized_input = "masked"
    sent.assistant_raw_output = "a" * 5000
    blocked = add_scan(console, status="blocked", decision="blocked")
    blocked.original_input = ""
    blocked.sanitized_input = "b" * 4096
    console.db.flush()

    report = console.get_token_usage_monitoring()
    usage = report.users[0]
    assert (usage.input_tokens, usage.output_tokens, usage.total_tokens) == (4099, 5000, 9099)
    assert usage.max_input_tokens == report.token_limit == 4096
    assert usage.over_limit_events == 1


def test_pending_and_confirmed_reviews_include_attachment_only_review(console):
    # Attachment findings can require confirmation even with a clean text scan.
    add_scan(console, decision="review")
    add_scan(console, "needs_confirmation", "review", pii=True)
    add_scan(console, "blocked", "blocked")
    add_scan(console, "send_failed", "review")
    add_scan(console, decision="allowed")
    dashboard = console.get_management_dashboard()
    assert dashboard.total_requests == 5
    assert dashboard.review_required_requests == dashboard.confirmed_sensitive_sends == 1
    assert dashboard.blocked_requests == 1
    assert dashboard.top_risk_users[0].review_events == 2
    assert sum(day.needs_review for day in dashboard.trend) == 2
    assert all(window.needs_review == 2 and window.risk_count == 3 for window in dashboard.request_windows)
    assert len(dashboard.incidents) == 3
    assert sum(item.count for item in dashboard.intervention_types) == 3
    assert sum(sum(series.points) for series in dashboard.intervention_trend) == 3
    usage = console.get_token_usage_monitoring().users[0]
    assert (usage.request_count, usage.blocked_count, usage.review_count) == (5, 1, 2)


def test_missing_logs_only_infer_review_from_sensitive_findings(console):
    add_scan(console)
    add_scan(console, pii=True)
    add_scan(console, business=True)
    dashboard = console.get_management_dashboard()
    assert dashboard.confirmed_sensitive_sends == 2
    assert dashboard.request_windows[0].needs_review == dashboard.request_windows[0].risk_count == 2
    assert console.get_token_usage_monitoring().users[0].review_count == 2


def test_use_cases_fall_back_to_sanitized_text_without_retaining_originals(console):
    event = add_scan(console, status="blocked", decision="blocked")
    event.original_input = ""
    event.sanitized_input = "请起草一份招聘广告。"
    hr = next(item for item in console.get_management_dashboard().use_cases if item.key == "hr_ops")
    assert (hr.total, hr.blocked, hr.review_needed) == (1, 1, 0)


def test_document_counts_separate_local_blocks_from_confirmations(console):
    files = [
        UploadedFile(original_filename="通知.pdf", status="completed", created_at=datetime.now(),
                     uploaded_by="tester", review_result_json=review)
        for review in [
            {"risk_level": "low", "review_decision": "block", "pii_result": {"status": "blocked"}},
            {"risk_level": "high", "review_decision": "block"},
            {"risk_level": "low", "review_decision": "needs_confirmation"},
            {"risk_level": "low", "review_decision": "allow"},
            {"risk_level": "medium"},
        ]
    ]
    counts = {item.key: item for item in console._build_use_case_summary([], files, set())}
    documents = counts["document_review"]
    assert (documents.total, documents.blocked, documents.review_needed) == (5, 2, 2)
    assert counts["privacy_ops"].blocked == 1
    assert console._build_intervention_types([], files)[0].count == 4
    statuses = sorted(incident.status for incident in console._build_incidents([], files, []))
    assert statuses == ["blocked", "blocked", "needs_confirmation", "needs_confirmation"]


def test_review_decision_survives_separate_log_limit_and_duplicate_logs(console, monkeypatch):
    monkeypatch.setattr(console.settings, "admin_query_max_rows", 1)
    event = add_scan(console, decision="review")
    console.db.add_all([
        ChatLog(scan_event_id=event.id, decision="review", original_sensitive_content="duplicate"),
        ChatLog(scan_event_id=None, decision="allowed", original_sensitive_content="unrelated"),
    ])
    console.db.flush()
    dashboard = console.get_management_dashboard()
    assert dashboard.total_requests == dashboard.confirmed_sensitive_sends == 1
    assert dashboard.governance.audit_logs == 1
    assert console.get_token_usage_monitoring().users[0].review_count == 1
