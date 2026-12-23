"""Local Windows QA profile. Only the dedicated PostgreSQL cluster is ever used.

Run with the backend Python, from backend: python -m scripts.run_gateway_qa
--verify reads an existing run through the browser. --serve opens the audit UI.
Neither option reruns the cases or changes scanner settings.
--uat exercises the existing QA profile using administrator and employee browser sessions.
"""
import argparse
import json
import os
from contextlib import ExitStack
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.request import urlopen

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
WORK = ROOT / ".gateway-db" / "review-qa"
FIXTURES = ROOT / "test_documents" / "gateway_qa"
FRONTEND = ROOT / "frontend"
MODEL = "qwen3.5:4b"
UI = "http://127.0.0.1:5265"
API = "http://127.0.0.1:8065"
OLLAMA = "http://127.0.0.1:11545"


def secret(name):
    path = WORK / name
    if not path.exists():
        with path.open("x", encoding="ascii") as stream:
            stream.write(secrets.token_hex(32) + "\n")
    return path.read_text(encoding="ascii").strip()


def configure():
    os.environ.update(
        PYTHONUTF8="1", PYTHONUNBUFFERED="1", APP_ENV="test",
        DATABASE_URL=f"postgresql+psycopg://review_qa:{secret('pg-password')}@127.0.0.1:55563/postgres",
        DEFAULT_ADMIN_USERNAME="review_qa", DEFAULT_ADMIN_DISPLAY_NAME="附件回归测试",
        DEFAULT_ADMIN_PASSWORD=secret("login"), MICROSOFT_LOGIN_ENABLED="false",
        JWT_SECRET_KEY=secrets.token_hex(32), SCAN_PROOF_SECRET=secrets.token_hex(32),
        CORS_ORIGINS=UI, VITE_API_BASE_URL=API, OPENAI_API_KEY="", BUSINESS_SENSITIVE_QWEN_API_KEY="",
        DEFAULT_PROVIDER="ollama", DEFAULT_MODEL=MODEL, QWEN3GUARD_ENABLED="false",
        OLLAMA_HOST="127.0.0.1:11545", OLLAMA_NO_CLOUD="1", OLLAMA_NOPRUNE="1", OLLAMA_KEEP_ALIVE="15m",
        BUSINESS_SENSITIVE_OLLAMA_URL=OLLAMA, BUSINESS_SENSITIVE_PROVIDER="ollama",
        BUSINESS_SENSITIVE_MODEL=MODEL, BUSINESS_SENSITIVE_ENABLED="true",
        BUSINESS_SENSITIVE_TIMEOUT_MS="100000", BUSINESS_SENSITIVE_TIMEOUT_SECONDS="100",
        SCANNER_TOTAL_DEADLINE_MS="110000", FILE_REVIEW_WORKER_MODE="embedded",
        FILE_REVIEW_WORKER_POLL_SECONDS="0.15", FILE_REVIEW_WINDOWS_STORAGE_PATH=str(WORK / "uploads"),
        FILE_REVIEW_ACTIVE_STORAGE_PROFILE="windows", FILE_OCR_DEVICE="cpu", OMP_NUM_THREADS="3",
        MKL_NUM_THREADS="3", TOKENIZERS_PARALLELISM="false", HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1", NO_ALBUMENTATIONS_UPDATE="1",
    )


def start(stack, name, command, endpoint, cwd=BACKEND):
    log = stack.enter_context((WORK / f"{name}.log").open("w", encoding="utf-8"))
    process = subprocess.Popen(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)

    def stop():
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=20)

    stack.callback(stop)
    deadline = time.monotonic() + 120
    while process.poll() is None and time.monotonic() < deadline:
        try:
            with urlopen(endpoint, timeout=2) as response:
                return response.read()
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"{name} did not start. See {log.name}")


def set_up_scanners():
    from app.core.db import configure_database, SessionLocal
    from app.schemas.providers import ProviderCredentialUpsertRequest
    from app.services.provider_credential_service import ProviderCredentialService
    from app.services.system_setting_service import SystemSettingService

    configure_database()
    with SessionLocal() as db:
        ProviderCredentialService(db).upsert_provider(
            ProviderCredentialUpsertRequest(provider="ollama", base_url=OLLAMA)
        )
        settings = SystemSettingService(db)
        settings.update_scanners(["pii", "custom_regex", "business_sensitive"], strict_mode=True)
        if settings.get_business_sensitive_config() != {"provider": "ollama", "model": MODEL}:
            raise RuntimeError("QA requires the local Ollama model.")
        if settings.get_saved_image_recognition_config() is not None:
            raise RuntimeError("QA requires the local OCR pipeline.")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="Reconcile existing audit IDs in Chrome")
    mode.add_argument("--serve", action="store_true", help="Serve the existing audit UI until Ctrl+C")
    mode.add_argument("--uat", action="store_true", help="Run the two-role Chrome UAT after the initial QA run")
    mode.add_argument("--verify-uat", nargs="+", metavar="USER", help="Check saved UAT records and disabled accounts in Chrome")
    args = cli.parse_args()
    archive = args.serve or args.verify or bool(args.verify_uat)
    if (archive or args.uat) and not (WORK / "pg" / "PG_VERSION").exists():
        cli.error("No QA cluster found. Run once without arguments first.")
    if args.verify and not (FIXTURES / "results-full.json").exists():
        cli.error("No browser results found for verification.")
    WORK.mkdir(parents=True, exist_ok=True)
    configure()
    if not (WORK / "pg" / "PG_VERSION").exists():
        subprocess.run(["initdb", "-D", str(WORK / "pg"), "--username=review_qa",
                        f"--pwfile={WORK / 'pg-password'}", "-A", "scram-sha-256", "-E", "UTF8", "--locale=C"],
                       check=True)
    if args.uat and not (FIXTURES / "manifest.json").exists():
        cli.error("Run the QA profile once before UAT.")
    if not archive and not args.uat:
        from scripts.generate_gateway_qa import main as generate
        generate()

    with ExitStack() as stack:
        pg = ["pg_ctl", "-D", str(WORK / "pg"), "-w"]
        subprocess.run([*pg, "-l", str(WORK / "pg.log"), "-o",
                        "-h 127.0.0.1 -p 55563 -c timezone=Asia/Shanghai -c shared_buffers=32MB", "start"], check=True)
        stack.callback(subprocess.run, [*pg, "-m", "fast", "stop"], check=True)
        if not archive:
            tags = start(stack, "ollama", ["ollama", "serve"], OLLAMA + "/api/tags")
            if MODEL not in {item["name"] for item in json.loads(tags)["models"]}:
                raise RuntimeError(f"Ollama model {MODEL} must be installed locally.")
        start(stack, "vite", ["node", "node_modules/vite/bin/vite.js", "--host", "127.0.0.1",
                             "--port", "5265", "--strictPort"], UI + "/login", cwd=FRONTEND)
        start(stack, "api", [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                            "--port", "8065"], API + "/")
        if args.serve:
            print(f"{UI}/admin/logs   review_qa   Password file: {WORK / 'login'}   Ctrl+C to stop.", flush=True)
            while True:
                time.sleep(1)
        if args.uat or args.verify_uat:
            subprocess.run(["node", "integration/gateway-uat.cjs", *(args.verify_uat or [])], cwd=FRONTEND, check=True)
            return
        if not args.verify:
            set_up_scanners()
        subprocess.run(["node", "integration/gateway-review.cjs", "verify" if args.verify else "full"],
                       cwd=FRONTEND, check=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
