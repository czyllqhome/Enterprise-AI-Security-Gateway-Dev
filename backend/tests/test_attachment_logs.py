import pytest

from test_file_review_permissions import auth_headers, client, create_uploaded_file, create_user, db_session


URL = "/api/logs/attachments"


@pytest.mark.parametrize("role", ["admin", "admin_demo"])
def test_attachment_audit_keeps_block_after_revocation_and_projects_only_safe_fields(client, db_session, role):
    create_user(db_session, "auditor", role=role)
    file = create_uploaded_file(db_session, uploaded_by="orphan", filename="private-mail@example.test.pdf")
    file.status = "deleted"
    file.review_result_json = {
        "review_decision": "block", "duration_ms": 132.5, "model": "private-model",
        "summary": "private-summary", "failed_locations": ["private-path"],
        "pii_result": {"findings": [
            {"type": "EMAIL_ADDRESS", "location": "private-sheet!Row 162", "masked": "private-mask"},
            {"type": "EMAIL_ADDRESS", "location": "word/private-name.xml"},
        ]},
        "hits": [
            {"category": "custom:内部项目代号", "matched_text": "private-keyword", "location": "Paragraph 2"},
            {"category": "safety:prompt_injection", "reason": "private-evidence", "location": "Page 7"},
            {"category": "pricing", "location": file.original_filename},
        ],
        "categories": ["pricing", "private-invalid"],
        "image_recognition": {"model": "private-model", "findings": [
            {"type": "VIOLENCE", "blocked": True}, {"type": "BUSINESS", "blocked": False},
        ]},
    }
    db_session.commit()
    result = client.get(URL, headers=auth_headers("auditor"), params={"decision": "block", "keyword": f"#{file.id}"})
    assert result.status_code == 200
    assert "private-" not in result.text and "reviewed text" not in result.text
    body = result.json()
    assert body["total"] == 1
    record = body["items"][0]
    assert record["status"] == "deleted" and record["decision"] == "block" and record["duration_ms"] == 132.5
    assert record["uploaded_by"] == "orphan" and record["display_name"] is None
    assert {hit["type"]: hit["location"] for hit in record["findings"]} == {
        "EMAIL_ADDRESS": "工作表第 162 行", "custom:内部项目代号": "第 2 段",
        "safety:prompt_injection": "第 7 页", "pricing": "", "image:VIOLENCE": "图片",
    }


def test_attachment_audit_filters_before_pagination_and_handles_unreviewed_rows(client, db_session):
    auditor = create_user(db_session, "auditor", role="admin")
    auditor.display_name = "审核专员"
    headers = auth_headers("auditor")
    first = create_uploaded_file(db_session, uploaded_by="auditor", filename="private-name.pdf")
    second = create_uploaded_file(db_session, uploaded_by="auditor", filename="two.pdf")
    third = create_uploaded_file(db_session, uploaded_by="auditor", filename="three.pdf")
    third.review_result_json = {"review_decision": "allow", "duration_ms": 0}
    db_session.commit()
    params = {"decision": "unknown", "keyword": "专员", "limit": 1}
    page = client.get(URL, headers=headers, params=params).json()
    assert page["total"] == 2 and page["items"][0]["id"] == second.id
    assert page["items"][0]["duration_ms"] is None and page["items"][0]["findings"] == []
    assert client.get(URL, headers=headers, params={**params, "offset": 1}).json()["items"][0]["id"] == first.id
    for term in ("private-name", "%", "#99999999999"):
        assert client.get(URL, headers=headers, params={"keyword": term}).json()["total"] == 0
    assert client.get(URL, headers=headers).json()["items"][0]["duration_ms"] == 0
    assert client.get(URL, headers=headers, params={"decision": "bad"}).status_code == 422


def test_attachment_audit_requires_an_admin(client, db_session):
    create_user(db_session, "member")
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=auth_headers("member")).status_code == 403
