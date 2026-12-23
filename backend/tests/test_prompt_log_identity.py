from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import ChatLog, User
from app.schemas.logs import LogEntryResponse
from app.services.log_service import LogService


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def add_log(db, username, decision="allowed"):
    log = ChatLog(
        username=username, decision=decision,
        original_sensitive_content="safe prompt", detected_entity_types=[],
    )
    db.add(log)
    db.flush()
    return log


def serialize(log):
    return LogEntryResponse.model_validate(log).model_dump()


def test_logs_show_names_and_actual_account_sources_without_changing_identity(db):
    # Legacy local accounts can use an ms_ prefix; it is not proof of SSO.
    db.add_all([
        User(username="ms_legacy_local", display_name="同名用户",
             auth_source="local", password_hash="unused"),
        User(username="ms_sso", display_name="同名用户",
             auth_source="microsoft", password_hash=None),
    ])
    add_log(db, "ms_legacy_local")
    add_log(db, "ms_sso", "blocked")
    db.commit()

    logs = {entry.username: serialize(entry) for entry in LogService(db).list_logs()}
    assert len(logs) == 2
    assert logs["ms_legacy_local"]["display_name"] == "同名用户"
    assert logs["ms_legacy_local"]["auth_source"] == "local"
    assert logs["ms_sso"]["display_name"] == "同名用户"
    assert logs["ms_sso"]["auth_source"] == "microsoft"
    assert logs["ms_sso"]["username"] == "ms_sso"
    assert logs["ms_sso"]["decision"] == "blocked"


def test_deleted_microsoft_users_keep_readable_history(db):
    db.add(User(
        username="ms_deleted", display_name="历史用户",
        auth_source="microsoft", password_hash=None,
        is_active=False, deleted_at=datetime.now(UTC),
    ))
    add_log(db, "ms_deleted")
    db.commit()

    entry = serialize(LogService(db).list_logs()[0])
    assert entry["display_name"] == "历史用户"
    assert entry["auth_source"] == "microsoft"


def test_orphaned_logs_remain_visible_with_unknown_source_and_pagination(db):
    add_log(db, "ms_unknown", "blocked")
    add_log(db, "missing_local", "blocked")
    add_log(db, "another_user", "allowed")
    db.commit()

    service = LogService(db)
    entries = service.list_logs(decision="blocked", limit=1, offset=1)
    assert len(entries) == 1
    entry = serialize(entries[0])
    assert entry["username"] == "ms_unknown"
    assert entry["display_name"] is None
    assert entry["auth_source"] is None
    assert len(service.list_logs()) == 3


def test_session_filter_precedes_pagination_and_combines_with_decision(db):
    first = add_log(db, "admin", "blocked")
    first.session_id = 11
    add_log(db, "admin").session_id = 11
    add_log(db, "admin", "blocked").session_id = 12
    db.commit()

    service = LogService(db)
    assert service.list_logs(session_id=11, decision="blocked", limit=1) == [first]
    assert len(service.list_logs(session_id=11)) == 2
    assert service.list_logs(session_id=13) == []
