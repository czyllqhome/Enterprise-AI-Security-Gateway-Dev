"""Generate local bootstrap files for an empty Compose volume."""
import secrets
from pathlib import Path


if __name__ == "__main__":
    directory = Path(__file__).resolve().parents[2] / ".gateway-db"
    directory.mkdir(exist_ok=True)
    password = secrets.token_hex(32)
    with (directory / "admin_password").open("x", encoding="ascii") as admin:
        admin.write(secrets.token_hex(32))
    with (directory / "bootstrap.sql").open("x", encoding="ascii") as sql:
        sql.write(f"CREATE ROLE ai_guard_user LOGIN PASSWORD '{password}';\n"
                  "CREATE DATABASE ai_guard OWNER ai_guard_user;\n"
                  "ALTER DATABASE ai_guard SET timezone TO 'Asia/Shanghai';\n")
    with (directory / "database.env").open("x", encoding="ascii") as env:
        env.write(f"DATABASE_URL=postgresql+psycopg://ai_guard_user:{password}@127.0.0.1:55433/ai_guard\n")
