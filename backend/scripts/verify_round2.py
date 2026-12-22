"""Run from backend with python -m scripts.verify_round2 [--tokens].

Defaults to R2QA-marked sessions and files. To include the original-name
controls, use the explicit session and file IDs listed in the run report.
Pass an empty list to skip either scope.
The pre-test ID floors always apply. Output contains audit metadata only.
"""
import argparse
import json
import os
from collections import Counter
from pathlib import Path

from sqlalchemy import create_engine, text

from app.core.config import get_settings


def token_summary(db, session_ids, settings):
    """Mirror the console estimate for these scans, including blocked previews."""
    import tiktoken

    os.environ["TIKTOKEN_CACHE_DIR"] = str(Path(settings.local_model_cache_dir) / "tiktoken")
    records = db.execute(text("""
        SELECT model, coalesce(nullif(original_input, ''), sanitized_input, ''),
               coalesce(assistant_raw_output, '')
        FROM scan_events WHERE session_id = ANY(:ids)
    """), {"ids": session_ids})
    inputs = outputs = over_limit = 0
    for model, prompt, answer in records:
        try:
            encoding = tiktoken.encoding_for_model(model or settings.default_model)
        except KeyError:
            encoding = tiktoken.get_encoding("cl100k_base")
        count = len(encoding.encode(prompt))
        inputs += count
        outputs += len(encoding.encode(answer))
        over_limit += count >= 4096
    return {"input": inputs, "output": outputs, "total": inputs + outputs, "over_limit": over_limit}


def report(db, args, settings, *, session_floor=12, file_floor=28, marker="R2QA"):
    def rows(query, **params):
        return [dict(row) for row in db.execute(text(query), params).mappings()]

    sessions = rows("""
        SELECT s.id, s.provider, s.model, s.created_at
        FROM chat_sessions s WHERE s.id > :floor AND
        CASE WHEN CAST(:ids AS int[]) IS NOT NULL THEN s.id = ANY(:ids)
        ELSE s.title LIKE :marker OR (
            SELECT coalesce(nullif(e.original_input, ''), e.sanitized_input) LIKE :marker
            FROM scan_events e WHERE e.session_id = s.id ORDER BY e.id LIMIT 1
        ) OR (
            SELECT coalesce(nullif(m.original_content, ''), nullif(m.sanitized_content, ''),
                            m.used_content) LIKE :marker
            FROM chat_messages m WHERE m.session_id = s.id AND m.role = 'user'
            ORDER BY m.id LIMIT 1
        ) END ORDER BY s.id
    """, ids=args.session_ids, floor=session_floor, marker=f"%{marker}%")
    session_ids = [s["id"] for s in sessions]

    files = rows("""
        SELECT f.id, f.extension, f.status, f.created_at, f.completed_at,
               a.decision, a.sha256 = a.reviewed_sha256 AS hash_verified,
               CASE WHEN a.sha256 IS NOT NULL THEN
                   min(f.id) OVER (PARTITION BY a.sha256) END AS first_file_with_same_content,
               j.state AS job_state, j.attempts,
               (SELECT count(*) FROM file_review_checkpoints c WHERE c.file_id = f.id) AS checkpoints,
               review_result_json->>'model' AS review_model,
               review_result_json->>'review_decision' AS review_decision,
               review_result_json->>'risk_level' AS risk,
               review_result_json->'categories' AS categories,
               review_result_json->'total_chunks' AS total_chunks,
               review_result_json->'reviewed_chunks' AS reviewed_chunks,
               review_result_json#>>'{pii_result,status}' AS pii_status,
               review_result_json#>>'{pii_result,engine}' AS pii_engine,
               review_result_json#>'{pii_result,hit_count}' AS pii_hits,
               jsonb_path_query_array(review_result_json::jsonb,
                                      '$.pii_result.findings[*].type') AS pii_types
        FROM uploaded_files f
        LEFT JOIN attachment_identities a ON a.file_id = f.id
        LEFT JOIN file_review_jobs j ON j.file_id = f.id
        WHERE f.id > :floor AND CASE WHEN CAST(:ids AS int[]) IS NOT NULL
            THEN f.id = ANY(:ids) ELSE f.original_filename LIKE :marker END ORDER BY f.id
    """, ids=args.file_ids, floor=file_floor, marker=f"{marker}%")
    file_ids = [f["id"] for f in files]

    scans = rows("""
        SELECT id, session_id, created_at, provider, model, status,
               coalesce(assistant_raw_output, '') <> '' AS has_reply,
               pii_metadata_json->>'actual_engine' AS pii_engine, pii_hit_count,
               custom_regex_hit_count, entity_types_json AS entity_types,
               business_sensitive_result_json->>'risk_level' AS risk,
               jsonb_path_query_array(business_sensitive_result_json::jsonb,
                                      '$.categories[*].name') AS categories,
               scanner_timings_json#>>'{business_sensitive,status}' AS business_status,
               degraded_scanners_json AS degraded, round(scan_duration_ms) AS scan_ms
        FROM scan_events WHERE session_id = ANY(:ids) ORDER BY id
    """, ids=session_ids)
    messages = rows("""
        SELECT id, session_id, role FROM chat_messages WHERE session_id = ANY(:ids) ORDER BY id
    """, ids=session_ids)
    logs = rows("""
        SELECT id, session_id, scan_event_id, message_id, decision
        FROM chat_logs WHERE session_id = ANY(:ids) ORDER BY id
    """, ids=session_ids)
    snapshots = rows("""
        SELECT session_id, scan_event_id, state, provider, model, user_message_id, assistant_message_id
        FROM chat_send_snapshots WHERE session_id = ANY(:ids) ORDER BY scan_event_id
    """, ids=session_ids)
    links = rows("""
        SELECT m.session_id, m.id AS message_id, a.file_id
        FROM message_attachments a JOIN chat_messages m ON m.id = a.message_id
        WHERE m.session_id = ANY(:sessions) AND a.file_id = ANY(:files) ORDER BY m.id, a.file_id
    """, sessions=session_ids, files=file_ids)

    data = dict(sessions=sessions, files=files, scans=scans, messages=messages,
                logs=logs, snapshots=snapshots, attachments=links)
    data["counts"] = {key: len(value) for key, value in data.items()}
    data["scan_status"] = Counter(s["status"] for s in scans)
    data["file_status"] = Counter(f["status"] for f in files)
    data["file_decision"] = Counter(f["decision"] or "unresolved" for f in files)
    decisions = {log["scan_event_id"]: log["decision"] for log in logs}
    data["sent_by_decision"] = Counter(
        decisions.get(scan["id"], "unknown") for scan in scans if scan["status"] == "confirmed_sent"
    )
    if args.tokens:
        data["estimated_tokens"] = token_summary(db, session_ids, settings)
    return data


def run_read_only(args, build_report):
    try:
        settings = get_settings()
        engine = create_engine(settings.database_url, hide_parameters=True, connect_args={"connect_timeout": 5})
        with engine.connect() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            data = build_report(db, args, settings)
    except Exception as exc:
        # Database and configuration exceptions may contain credentials or input data.
        raise SystemExit(f"Read-only verification failed ({type(exc).__name__})") from None
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-ids", type=int, nargs="*")
    parser.add_argument("--file-ids", type=int, nargs="*")
    parser.add_argument("--tokens", action="store_true")
    run_read_only(parser.parse_args(), report)


if __name__ == "__main__":
    main()
