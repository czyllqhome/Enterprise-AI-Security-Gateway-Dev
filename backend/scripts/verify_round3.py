"""PostgreSQL round 3 audit. Run from backend with python -m scripts.verify_round3.

Defaults to R3QA markers. Explicit test ID lists replace marker matching, never
the cutoffs (session > 13, file > 39). An empty list excludes that scope.
Repeat --contains SCAN_ID TEXT for literal case-sensitive reply checks,
including whether the entire answer matches the requested passage.
Only their order and booleans are printed, never the search text or replies.
"""
import argparse
from collections import Counter

from sqlalchemy import text

from scripts.verify_round2 import report as base_report, run_read_only


def report(db, args, settings):
    data = base_report(db, args, settings, session_floor=13, file_floor=39, marker="R3QA")
    sessions = [s["id"] for s in data["sessions"]]
    files = [f["id"] for f in data["files"]]

    def rows(query, **params):
        return [dict(row) for row in db.execute(text(query), params).mappings()]

    # A send failure persists the user message and leaves an unknown snapshot.
    # Blocked previews have no snapshot. Unconfirmed previews remain ready.
    checks = rows("""
        SELECT e.id,
               count(*) = 1 AND bool_and(
                   l.id IS NOT NULL AND l.original_sensitive_content = e.sanitized_input
                   AND l.message_id IS NOT DISTINCT FROM s.user_message_id
                   AND CASE e.status WHEN 'blocked' THEN l.decision = 'blocked'
                                     WHEN 'clean' THEN l.decision = 'allowed'
                                     WHEN 'needs_confirmation' THEN l.decision = 'review'
                                     ELSE l.decision IN ('allowed', 'review') END
               ) AS log_ok,
               count(*) = 1 AND bool_and(CASE WHEN e.status = 'blocked' THEN s.id IS NULL ELSE
                   s.id IS NOT NULL AND (s.provider, s.model) = (e.provider, e.model)
                   AND s.sanitized_prompt = e.sanitized_input
                   AND s.state = CASE e.status WHEN 'confirmed_sent' THEN 'completed'
                                               WHEN 'send_failed' THEN 'unknown'
                                               WHEN 'sending' THEN 'running' ELSE 'ready' END
               END) AS snapshot_ok,
               bool_and(CASE WHEN e.status IN ('confirmed_sent', 'send_failed', 'sending')
                   THEN u.id IS NOT NULL AND u.role = 'user' AND u.used_content = e.sanitized_input
                   ELSE s.user_message_id IS NULL END
                   AND CASE WHEN e.status = 'confirmed_sent'
                   THEN a.id IS NOT NULL AND a.role = 'assistant' AND coalesce(e.assistant_raw_output, '') <> ''
                        AND a.used_content = e.assistant_raw_output AND a.sanitized_content = e.assistant_display_output
                   ELSE s.assistant_message_id IS NULL AND coalesce(e.assistant_raw_output, '') = '' END
               ) AS messages_ok
        FROM scan_events e
        LEFT JOIN chat_logs l ON (l.session_id, l.scan_event_id) = (e.session_id, e.id)
        LEFT JOIN chat_send_snapshots s ON (s.session_id, s.scan_event_id) = (e.session_id, e.id)
        LEFT JOIN chat_messages u ON u.id = s.user_message_id AND u.session_id = e.session_id
        LEFT JOIN chat_messages a ON a.id = s.assistant_message_id AND a.session_id = e.session_id
        WHERE e.session_id = ANY(:sessions) GROUP BY e.id ORDER BY e.id
    """, sessions=sessions)
    data["audit_mismatches"] = {
        key: [row["id"] for row in checks if not row[f"{key}_ok"]]
        for key in ("log", "snapshot", "messages")
    }
    data["model_mismatches"] = {
        group: [row.get("scan_event_id", row.get("id")) for row in data[group]
                if (row["provider"], row["model"]) != (args.provider, args.model)]
        for group in ("sessions", "scans", "snapshots")
    }
    data["missing_test_ids"] = {
        "sessions": sorted(set(args.session_ids or []) - set(sessions)),
        "files": sorted(set(args.file_ids or []) - set(files)),
    }
    data["log_decision"] = Counter(row["decision"] for row in data["logs"])
    data["snapshot_state"] = Counter(row["state"] for row in data["snapshots"])
    data["message_role"] = Counter(row["role"] for row in data["messages"])
    data["send_outcomes"] = {
        status: [scan["id"] for scan in data["scans"] if scan["status"] == status]
        for status in ("confirmed_sent", "send_failed", "sending")
    }

    # Compare the four stored byte digests in PostgreSQL. No file contents,
    # filenames, digest values, or snapshot tokens are included in the report.
    data["attachments"] = rows("""
        SELECT m.session_id, m.id AS message_id, ma.file_id, s.scan_event_id, s.state,
               ma.filename = f.original_filename AS filename_ok,
               coalesce(ma.sha256 = i.sha256 AND i.sha256 = i.reviewed_sha256
                        AND b.entry->>'sha256' = i.sha256, false) AS hashes_ok,
               coalesce(f.status = 'completed' AND i.decision IN ('allow', 'needs_confirmation')
                        AND b.entry->>'review_decision' = i.decision
                        AND f.review_result_json->>'review_decision' = i.decision
                        AND f.review_result_json#>>'{pii_result,status}' = 'passed', false) AS review_ok
        FROM message_attachments ma JOIN chat_messages m ON ma.message_id = m.id
        JOIN uploaded_files f ON f.id = ma.file_id
        LEFT JOIN attachment_identities i ON i.file_id = f.id
        LEFT JOIN chat_send_snapshots s ON s.user_message_id = m.id AND s.session_id = m.session_id
        LEFT JOIN LATERAL json_array_elements(s.attachments_json) b(entry)
            ON b.entry->>'file_id' = ma.file_id::text
        WHERE m.session_id = ANY(:sessions) AND f.id = ANY(:files)
        ORDER BY m.id, ma.file_id
    """, sessions=sessions, files=files)
    data["missing_message_attachments"] = rows("""
        SELECT s.scan_event_id, s.user_message_id, f.id AS file_id
        FROM chat_send_snapshots s CROSS JOIN LATERAL json_array_elements(s.attachments_json) b(entry)
        JOIN uploaded_files f ON b.entry->>'file_id' = f.id::text
        LEFT JOIN message_attachments ma ON ma.message_id = s.user_message_id AND ma.file_id = f.id
        WHERE s.session_id = ANY(:sessions) AND f.id = ANY(:files)
          AND s.user_message_id IS NOT NULL AND ma.file_id IS NULL ORDER BY s.scan_event_id
    """, sessions=sessions, files=files)
    data["same_content_different_names"] = rows("""
        SELECT array_agg(f.id ORDER BY f.id) AS file_ids,
               count(DISTINCT f.original_filename) AS distinct_names,
               count(DISTINCT i.decision) = 1 AS same_decision
        FROM uploaded_files f JOIN attachment_identities i ON i.file_id = f.id
        WHERE f.id = ANY(:files) GROUP BY i.sha256
        HAVING count(DISTINCT f.original_filename) > 1 ORDER BY min(f.id)
    """, files=files)
    data["counts"]["distinct_file_hashes"] = len({
        f["first_file_with_same_content"] for f in data["files"] if f["first_file_with_same_content"] is not None
    })
    data["counts"]["verified_files"] = sum(f["hash_verified"] is True for f in data["files"])
    data["counts"]["verified_message_attachments"] = sum(
        bool(a["hashes_ok"] and a["filename_ok"] and a["review_ok"]) for a in data["attachments"]
    )

    data["reply_checks"] = rows("""
        SELECT r.ordinal, r.id AS scan_event_id, e.id IS NOT NULL AS in_scope,
               strpos(coalesce(e.assistant_raw_output, ''), r.term) > 0 AS raw_match,
               strpos(coalesce(e.assistant_display_output, ''), r.term) > 0 AS display_match,
               coalesce(e.assistant_raw_output, '') = r.term AS raw_exact,
               coalesce(e.assistant_display_output, '') = r.term AS display_exact
        FROM unnest(CAST(:ids AS int[]), CAST(:terms AS text[])) WITH ORDINALITY r(id, term, ordinal)
        LEFT JOIN scan_events e ON e.id = r.id AND e.session_id = ANY(:sessions)
        ORDER BY r.ordinal
    """, ids=[int(i) for i, _ in args.contains], terms=[t for _, t in args.contains], sessions=sessions)
    if args.summary:
        for group in ("sessions", "scans", "logs", "messages", "snapshots", "files", "attachments"):
            del data[group]
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-ids", type=int, nargs="*")
    parser.add_argument("--file-ids", type=int, nargs="*")
    parser.add_argument("--tokens", action="store_true")
    parser.add_argument("--summary", action="store_true", help="Omit individual table rows")
    parser.add_argument("--provider", default="openrouter")
    parser.add_argument("--model", default="qwen/qwen3.8-flash")
    parser.add_argument("--contains", action="append", nargs=2, default=[], metavar=("SCAN_ID", "TEXT"))
    args = parser.parse_args()
    if any(not i.isdecimal() or not t for i, t in args.contains):
        parser.error("--contains requires a numeric scan ID and nonempty text")
    run_read_only(args, report)


if __name__ == "__main__":
    main()
