from datetime import UTC, datetime

from test_file_review_permissions import auth_headers, client, create_uploaded_file, create_user, db_session

from app.models.chat_log import ChatLog
from app.models.chat_session import ChatSession
from app.models.microsoft_auth import MicrosoftIdentity
from app.models.scan_event import ScanEvent
from app.models.user import User
from app.models.user_management_log import UserManagementLog


def fetch(client, path="/api/logs", **params):
    if "keyword" in params:
        params.pop("paged", None)
        page = {name: params.pop(name) for name in ("limit", "offset") if name in params}
        response = client.post(path + "/search", headers=auth_headers("auditor"), params=page, json=params)
    else:
        response = client.get(path, headers=auth_headers("auditor"), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_prompt_search_precedes_pagination_and_counts_unique_logs(client, db_session):
    create_user(db_session, "auditor", role="admin_demo")
    db_session.add_all([
        User(username="ms_sample", auth_source="microsoft", display_name="示例用户", password_hash=None),
        ChatSession(id=7, created_by="ms_sample"),
    ])
    db_session.flush()
    for i in range(3):
        event = ScanEvent(
            username="ms_sample", session_id=7, status="blocked", original_input="",
            sanitized_input=f"masked 20%_ {i}",
        )
        db_session.add(event)
        db_session.flush()
        db_session.add(ChatLog(
            username="ms_sample", decision="blocked", session_id=7,
            scan_event_id=event.id, original_sensitive_content=event.sanitized_input,
            detected_entity_types=["BAN_TOPIC:politics", "BAN_TOPIC:drugs", "BUSINESS_SENSITIVE:pricing",
                                   "BUSINESS_SENSITIVE:custom:内部代号"],
        ))
    db_session.add(ChatLog(username="orphan", original_sensitive_content="masked 200", detected_entity_types=None))
    db_session.add_all(ChatLog(username="auditor", original_sensitive_content="recent") for _ in range(105))
    db_session.commit()

    legacy = fetch(client)
    assert isinstance(legacy, list) and len(legacy) == 100
    assert all(log["username"] == "auditor" for log in legacy)
    for keyword in ("示例", "MS_SAMPLE", "Microsoft SSO", "20%_", "政治话题", "毒品", "ban_topic",
                    "价格与折扣", "内部代号", "自定义商务", "#7"):
        page = fetch(client, paged=True, keyword=keyword, offset=1, limit=1)
        assert page["total"] == 3 and len(page["items"]) == 1
        assert page["items"][0]["sanitized_content"] == "masked 20%_ 1"
        assert "original_sensitive_content" not in page["items"][0]
    assert fetch(client, paged=True, keyword="账密登录")["total"] == 105
    assert fetch(client, paged=True, keyword="登录方式未知")["total"] == 1
    assert fetch(client, paged=True, auth_source="local", decision="blocked")["total"] == 0
    assert fetch(client, paged=True, auth_source="microsoft", session_id=7, offset=3) == {"items": [], "total": 3}
    assert fetch(client, paged=True, keyword="#9999999999")["total"] == 0


def test_unverified_historical_content_is_neither_searchable_nor_exposed(client, db_session):
    create_user(db_session, "auditor", role="admin")
    db_session.add_all(ChatLog(
        decision=decision, username="former", message_id=1 if decision == "review" else None,
        original_sensitive_content="private-legacy-input", scan_event_id=None,
    ) for decision in ("blocked", "review"))
    db_session.commit()
    for page in (fetch(client), fetch(client, paged=True)["items"], fetch(client, keyword="former")["items"]):
        assert len(page) == 2 and "private-legacy-input" not in str(page)
        assert all("未保留脱敏内容" in row["sanitized_content"] for row in page)
    assert fetch(client, keyword="private-legacy-input") == {"items": [], "total": 0}
    dashboard = fetch(client, "/api/console/dashboard")
    assert "private-legacy-input" not in str(dashboard)
    assert any("未保留脱敏内容" in item["summary"] for item in dashboard["incidents"])


def test_users_fetched_by_page_and_identity_join_excludes_deleted_users(client, db_session):
    create_user(db_session, "auditor", role="admin")
    db_session.add_all(User(username=f"local{i:03}", display_name="项目成员", password_hash="unused")
                       for i in range(110))
    db_session.add(User(username="former", display_name="项目成员", deleted_at=datetime.now(UTC)))
    member = User(username="ms_member", display_name="项目成员", auth_source="microsoft")
    db_session.add(member)
    db_session.flush()
    db_session.add(MicrosoftIdentity(user_id=member.id, tenant_id="tenant", object_id="object"))
    db_session.commit()
    path = "/api/admin/users"
    assert len(fetch(client, path)) == 100
    page = fetch(client, path, paged=True, auth_source="local", keyword=" 成员 ", offset=100, limit=20)
    assert page["total"] == 110 and len(page["items"]) == 10
    assert page["items"][0]["username"] == "local100"
    page = fetch(client, path, paged=True, auth_source="microsoft", keyword="ms_")
    assert page["total"] == 1
    assert page["items"][0]["object_id"] == "object" and "password_hash" not in page["items"][0]
    assert fetch(client, path, paged=True, keyword="%")["total"] == 0


def test_user_audit_uses_historical_source_and_attachments_use_uploader_identity(client, db_session):
    create_user(db_session, "auditor", role="admin")
    db_session.add(User(username="ms_member", auth_source="microsoft", display_name="Member"))
    for source in ("local", "microsoft", "microsoft"):
        db_session.add(UserManagementLog(
            actor_username="former", actor_display_name="Former", target_username="former",
            target_display_name="Former", auth_source=source, result="success", action="login", reason="completed",
        ))
    db_session.commit()
    create_uploaded_file(db_session, uploaded_by="auditor", filename="private-local.pdf")
    create_uploaded_file(db_session, uploaded_by="ms_member", filename="private-member.pdf")
    audit = fetch(client, "/api/logs/user-management", auth_source="microsoft", keyword="former",
                  action="login", result="success", offset=1, limit=1)
    assert audit["total"] == 2 and len(audit["items"]) == 1
    assert audit["items"][0]["auth_source"] == "microsoft"
    attachments = fetch(client, "/api/logs/attachments", auth_source="local")
    assert attachments["total"] == 1 and attachments["items"][0]["uploaded_by"] == "auditor"
    assert fetch(client, "/api/logs/attachments", auth_source="local", keyword="auditor") == attachments
    assert "private-" not in str(attachments)


def test_admin_lists_reject_invalid_filters_and_non_admins(client, db_session):
    create_user(db_session, "auditor", role="admin")
    create_user(db_session, "member")
    for path in ("/api/logs", "/api/logs/attachments", "/api/logs/user-management", "/api/admin/users"):
        assert client.get(path, headers=auth_headers("member"), params={"paged": True}).status_code == 403
        assert client.post(path + "/search", headers=auth_headers("member"), json={"keyword": "auditor"}).status_code == 403
        for invalid in ({"offset": -1}, {"limit": 1001}, {"auth_source": "other"}):
            assert client.get(path, headers=auth_headers("auditor"), params=invalid).status_code == 422
            if "auth_source" not in invalid:
                assert client.post(path + "/search", headers=auth_headers("auditor"), params=invalid,
                                   json={"keyword": "public"}).status_code == 422
        for keyword in ("", "  ", "a" * 129, "a\x00b"):
            result = client.post(path + "/search", headers=auth_headers("auditor"), json={"keyword": keyword})
            assert result.status_code == 422
