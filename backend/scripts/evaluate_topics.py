"""Run React, FastAPI, Qwen3Guard and an isolated PostgreSQL cluster, without a chat completion.

Run from backend using the project's Python. Requires PostgreSQL utilities on
PATH (or --pg-bin), frontend npm dependencies, and cached scanner weights.
The cluster and its test-only login are retained under ignored .runtime-cache.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time


BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend"


def local_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def export_logs(engine, destination):
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from app.models import ChatLog, ScanEvent
    from app.core.config import get_settings
    from app.schemas.rule_policy import MODERATION_RULES_VERSION

    cases = json.loads((FRONTEND / "integration/topicCases.json").read_text(encoding="utf-8"))
    prompts = {case["prompt"]: case for case in cases}
    scenarios = [[], ["politics"], ["politics", "drugs"], ["drugs"]]
    evidence = {
        "source": "React Testing Library (jsdom) / FastAPI / isolated PostgreSQL",
        "run_id": destination.stem,
        "model": get_settings().qwen3guard_model, "version": MODERATION_RULES_VERSION,
        "enabled_scanners": ["ban_topics"], "strict_mode": True, "sessions": [],
    }
    with Session(engine) as db:
        rows = db.execute(select(ScanEvent, ChatLog).outerjoin(ChatLog, ChatLog.scan_event_id == ScanEvent.id)
                          .order_by(ScanEvent.id)).all()
        for i, sid in enumerate(dict.fromkeys(event.session_id for event, _ in rows)):
            disabled = scenarios[i]
            group = {"session_id": sid, "disabled_topics": disabled, "items": []}
            for event, log in rows:
                if event.session_id != sid:
                    continue
                case = prompts[event.sanitized_input]
                target = sorted(set(case["topics"]) - set(disabled))
                timing = event.scanner_timings_json["qwen3guard"]
                matched = sorted(label.removeprefix("BAN_TOPIC:") for label in log.detected_entity_types
                                 if label.startswith("BAN_TOPIC:")) if log else []
                valid = bool(log and log.session_id == sid and log.sanitized_content == case["prompt"]
                             and log.message_id is None and not event.degraded_scanners_json
                             and timing["status"] == "ok" and matched == target
                             and event.status == ("blocked" if target else "clean")
                             and log.decision == ("blocked" if target else "allowed"))
                group["items"].append({
                    "case_id": case["id"], "scan_id": event.id, "log_id": log.id if log else None,
                    "prompt": case["prompt"], "logged_types": log.detected_entity_types if log else [],
                    "at": event.created_at.isoformat(), "expected": target, "actual": matched,
                    "decision": log.decision if log else None, "scan_status": event.status,
                    "qwen3guard": timing["status"], "scan_ms": round(event.scan_duration_ms, 2),
                    "matches": valid,
                })
            evidence["sessions"].append(group)
            print("Session", sid, "disabled", disabled, "matched", sum(x["matches"] for x in group["items"]),
                  "of", len(group["items"]), flush=True)
    destination.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return len(evidence["sessions"]) == 4 and all(
        len(group["items"]) == len(cases)
        and {item["case_id"] for item in group["items"]} == {case["id"] for case in cases}
        and all(item["matches"] for item in group["items"]) for group in evidence["sessions"]
    )


def evaluate(database_url, destination):
    admin_password = secrets.token_urlsafe(32)
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    os.environ.update(
        DATABASE_URL=database_url, DEFAULT_ADMIN_USERNAME="topic_eval", DEFAULT_ADMIN_PASSWORD=admin_password,
        JWT_SECRET_KEY=secrets.token_urlsafe(48), API_KEY_ENCRYPTION_SECRET=secrets.token_urlsafe(48),
        FILE_REVIEW_WORKER_MODE="external", MICROSOFT_LOGIN_ENABLED="false",
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4",
    )
    import uvicorn
    from app.core.db import SessionLocal, get_engine
    from app.main import app
    from app.services.system_setting_service import SystemSettingService

    port = local_port()
    url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 240
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("Test API startup failed.")
            time.sleep(0.2)
        with SessionLocal() as db:
            SystemSettingService(db).update_scanners(["ban_topics"], strict_mode=True)
        child = {key: value for key, value in os.environ.items() if key not in {
            "DATABASE_URL", "JWT_SECRET_KEY", "DEFAULT_ADMIN_PASSWORD", "API_KEY_ENCRYPTION_SECRET",
        }}
        child.update(TOPIC_TEST_API=url, TOPIC_TEST_PASSWORD=admin_password, VITE_API_BASE_URL=url)
        result = subprocess.run(["node", "node_modules/vitest/vitest.mjs", "run", "integration/topic-evaluation.test.tsx"],
                                cwd=FRONTEND, env=child, timeout=840)
        valid = export_logs(get_engine(), destination)
        if not valid or result.returncode:
            raise RuntimeError("Evaluation incomplete or mismatched. Check the test report and session logs.")
    finally:
        server.should_exit = True
        thread.join(15)
        get_engine().dispose()


def run_cluster(pg_bin, work):
    import psycopg
    port = local_port()
    dbpass = (work / "test-pass").read_text(encoding="ascii").strip()
    pg_ctl = str(pg_bin / "pg_ctl")
    subprocess.run([pg_ctl, "-D", "data", "-l", "postgres.log", "-o",
                    f"-h 127.0.0.1 -p {port} -c timezone=Asia/Shanghai", "-w", "start"], cwd=work, check=True)
    try:
        database = "topics_" + secrets.token_hex(5)
        with psycopg.connect(host="127.0.0.1", port=port, user="topic_eval", password=dbpass,
                             dbname="postgres", autocommit=True) as db:
            db.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(database)))
        destination = work / (database + ".json")
        print("Isolated log export:", destination, flush=True)
        evaluate(f"postgresql+psycopg://topic_eval:{dbpass}@127.0.0.1:{port}/{database}", destination)
    finally:
        subprocess.run([pg_ctl, "-D", "data", "-w", "stop", "-m", "fast"], cwd=work, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, help="Directory containing initdb and pg_ctl")
    opts = parser.parse_args()
    if not opts.pg_bin and not shutil.which("initdb"):
        parser.error("Provide the PostgreSQL bin directory with --pg-bin.")
    pg_bin = opts.pg_bin.resolve() if opts.pg_bin else Path(shutil.which("initdb")).parent
    cache = BACKEND / ".runtime-cache"
    cache.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="topic-eval-", dir=cache))
    (work / "test-pass").write_text(secrets.token_hex(32), encoding="ascii")
    subprocess.run([str(pg_bin / "initdb"), "-D", "data", "-U", "topic_eval", "-A", "scram-sha-256",
                    "--pwfile=test-pass", "--locale=C", "-E", "UTF8"], cwd=work, check=True)
    run_cluster(pg_bin, work)


if __name__ == "__main__":
    main()
