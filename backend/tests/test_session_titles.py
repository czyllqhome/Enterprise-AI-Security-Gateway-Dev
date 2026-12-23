import io
import json
from http.client import IncompleteRead
from unittest.mock import Mock

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import create_engine, inspect, text

from app.main import ensure_schema_compatibility
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.schemas.guardrail import GuardrailEntity
from app.services.guardrails.business_sensitive_scanner import BusinessSensitiveResult
from app.services.session_title import summarize_question
from test_attachment_migration import load_revision
from test_chat_original_files import chat, confirmation, preview
from test_file_review_permissions import auth_headers, client, create_user, db_session


@pytest.fixture
def untitled(chat, client, monkeypatch):
    client.headers.update(auth_headers("alice"))
    created = client.post("/api/sessions", json={"provider": "openai", "title": ""}).json()
    assert created["title"] == "新对话"
    chat.session = chat.db.get(ChatSession, created["id"])
    monkeypatch.setattr(chat.service.settings, "session_title_model", "local-test")
    monkeypatch.setattr(chat.service.settings, "business_sensitive_ollama_url", "http://127.0.0.1:11434")
    return chat


def test_first_confirm_sets_fallback_and_owner_can_summarize_it_only_once(untitled, client, monkeypatch):
    chat = untitled
    sid = chat.session.id
    url = f"/api/sessions/{sid}/title"
    summarize = Mock(return_value="会议安排")
    monkeypatch.setattr("app.services.session_service.summarize_question", summarize)
    question = "请问怎么安排\n 下周的会议？"
    request = confirmation(preview(chat, question))
    assert client.post(url).json() == {"title": "新对话"}
    chat.model.stream_chat = Mock(return_value=["好的"])
    events = client.post("/api/chat/confirm/stream", json=request.model_dump()).text.splitlines()
    reply = json.loads(events[-1])["response"]
    assert reply["session_title_pending"] and reply["session_title"] == "请问怎么安排 下周的会议？"
    assert chat.session.title == reply["session_title"]
    summarize.assert_not_called()
    create_user(chat.db, "bob")
    assert client.post(url, headers=auth_headers("bob")).status_code == 404
    second = chat.service.confirm_message(confirmation(preview(chat, "再问一个问题", file=False)), "alice")
    assert second.session_title_pending and second.session_title == reply["session_title"]
    assert chat.service.confirm_message(request, "alice").session_title_pending
    updated = chat.session.updated_at
    assert client.post(url).json() == client.post(url).json() == {"title": "会议安排"}
    summarize.assert_called_once_with(reply["session_title"], chat.service.settings)
    assert chat.session.updated_at == updated
    assert client.get(f"/api/sessions/{sid}").json()["title"] == "会议安排"
    replay = chat.service.confirm_message(request, "alice")
    assert replay.session_title == "会议安排" and not replay.session_title_pending
    assert chat.model.stream_chat.call_count == chat.model.chat.call_count == 1


def test_summarizer_receives_only_redacted_question_no_history_or_attachment(untitled, client, monkeypatch):
    chat = untitled
    guard = chat.service.guardrail_service
    original_scan = guard.scan_text

    def scan(text, **kwargs):
        result = original_scan(text, **kwargs)
        result.entities = [GuardrailEntity(type="PERSON", original="Lee", masked="L**",
            replacement="[REDACTED_PERSON_1]", start=0, end=3, source="privacy_filter")]
        result.sanitized_text = text.replace("Lee", "[REDACTED_PERSON_1]")
        result.has_sensitive_data = True
        return result

    guard.scan_text = scan
    reply = chat.service.confirm_message(confirmation(preview(chat, "Lee 的简历怎么写？")), "alice")
    assert reply.session_title == "（已脱敏） 的简历怎么写？"
    opener = Mock()
    opener.open.return_value = io.BytesIO(json.dumps(
        {"done": True, "message": {"content": "“简历写作建议”"}},
    ).encode())
    monkeypatch.setattr("app.services.session_title.request.build_opener", lambda *args: opener)
    assert client.post(f"/api/sessions/{chat.session.id}/title").json() == {"title": "简历写作建议"}
    req = opener.open.call_args.args[0]
    assert req.full_url == "http://127.0.0.1:11434/api/chat"
    payload = json.loads(req.data)
    assert payload["model"] == "local-test"
    assert payload["messages"][1:] == [{"role": "user", "content": reply.session_title}]
    assert "Lee" not in str(payload) and "file.pdf" not in str(payload)


@pytest.mark.parametrize("error", [TimeoutError(), IncompleteRead(b"{}")])
def test_ollama_failure_keeps_persisted_short_title(untitled, client, monkeypatch, error):
    chat = untitled
    request = confirmation(preview(chat, "较长的问题" * 12, file=False))
    reply = chat.service.confirm_message(request, "alice")
    assert reply.session_title.endswith("…") and len(reply.session_title) <= 28
    opener = Mock()
    opener.open.side_effect = error
    monkeypatch.setattr("app.services.session_title.request.build_opener", lambda *args: opener)
    url = f"/api/sessions/{chat.session.id}/title"
    assert client.post(url).json() == client.post(url).json() == {"title": reply.session_title}
    opener.open.assert_called_once()
    assert chat.session.title == reply.session_title and not chat.session.title_pending
    monkeypatch.setattr(chat.service.settings, "business_sensitive_ollama_url", "https://example.org")
    assert summarize_question("question", chat.service.settings) is None
    opener.open.assert_called_once()


def test_business_sensitive_question_does_not_become_title(untitled, client, monkeypatch):
    chat = untitled
    guard = chat.service.guardrail_service
    original_scan = guard.scan_text

    def scan(text, **kwargs):
        result = original_scan(text, **kwargs)
        result.business_sensitive_result = BusinessSensitiveResult(contains_business_sensitive=True, risk_level="medium")
        return result

    guard.scan_text = scan
    summarize = Mock()
    monkeypatch.setattr("app.services.session_service.summarize_question", summarize)
    reply = chat.service.confirm_message(confirmation(preview(chat, "未公开的报价", file=False)), "alice")
    assert not reply.session_title_pending and reply.session_title == "商务内容咨询"
    assert client.post(f"/api/sessions/{chat.session.id}/title").json() == {"title": "商务内容咨询"}
    summarize.assert_not_called()


def test_custom_title_survives_even_when_it_matches_legacy_pattern(chat, client):
    title = "alice · Chat 1"
    chat.session = chat.service.session_service.create_session(username="alice", title=title)
    reply = chat.service.confirm_message(confirmation(preview(chat, "hello", file=False)), "alice")
    assert not reply.session_title_pending and reply.session_title == title
    assert client.post(f"/api/sessions/{chat.session.id}/title", headers=auth_headers("alice")).json() == {"title": title}


def test_legacy_default_uses_first_redacted_question_on_all_read_paths(chat, client):
    client.headers.update(auth_headers("alice"))
    chat.session.title = "alice · Chat 1"
    chat.db.add(ChatSession(title="alice · Chat 2", created_by="alice"))
    chat.db.add(ChatMessage(session_id=chat.session.id, role="user", original_content="私人信息",
                            sanitized_content="早期问题", used_content="早期问题"))
    chat.db.commit()
    url = f"/api/sessions/{chat.session.id}"
    assert {item["title"] for item in client.get("/api/sessions").json()} == {"早期问题", "新对话"}
    assert client.get(url).json()["title"] == "早期问题"
    assert client.patch(url + "/settings", json={"provider": "openai"}).json()["title"] == "早期问题"
    request = confirmation(preview(chat, "新问题", file=False))
    for _ in range(2):
        answer = chat.service.confirm_message(request, "alice")
        assert answer.session_title == "早期问题" and not answer.session_title_pending
    assert chat.session.title == "alice · Chat 1"


def test_title_migration_is_compatible_with_startup_and_preserves_legacy_data():
    engine = create_engine("sqlite://")
    migration = load_revision("20261223_0001_session_titles.py")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE chat_sessions (id INTEGER PRIMARY KEY, title TEXT, created_by TEXT)"))
        connection.execute(text("INSERT INTO chat_sessions VALUES (1, 'alice · Chat 1', 'alice')"))
    ensure_schema_compatibility(engine)
    ensure_schema_compatibility(engine)
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        migration.upgrade()
        assert connection.execute(text("SELECT title, title_pending FROM chat_sessions")).one() == ("alice · Chat 1", None)
        migration.downgrade()
        assert "title_pending" not in {col["name"] for col in inspect(connection).get_columns("chat_sessions")}
        migration.upgrade()
        assert connection.execute(text("SELECT title_pending FROM chat_sessions")).one() == (None,)
