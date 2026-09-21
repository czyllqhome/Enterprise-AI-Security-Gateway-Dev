"""Exercise pre-created ORM tables on SQLite and optional isolated PostgreSQL schemas."""
import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


@pytest.fixture(params=["sqlite", "postgresql"])
def connection(request):
    if request.param == "postgresql":
        if os.environ.get("USER_AUDIT_TEST_POSTGRES") != "1":
            pytest.skip("Set USER_AUDIT_TEST_POSTGRES=1 to test a temporary schema in configured PostgreSQL")
        from app.core.config import get_settings
        engine = sa.create_engine(get_settings().database_url)
        assert engine.dialect.name == "postgresql"
    else:
        engine = sa.create_engine("sqlite://")
    with engine.connect() as conn:
        transaction = conn.begin()
        if request.param == "postgresql":
            # Both the temporary schema and all test rows disappear on rollback.
            schema = "audit_migration_test_" + uuid4().hex
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
        try:
            yield conn
        finally:
            transaction.rollback()
    engine.dispose()


@pytest.fixture
def migration(connection):
    path = Path(__file__).parents[1] / "alembic/versions/20260921_0003_user_management_audit.py"
    spec = importlib.util.spec_from_file_location("audit_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = Operations(MigrationContext.configure(connection))
    connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, auth_source VARCHAR(16) NOT NULL, password_hash VARCHAR(255), CONSTRAINT ck_users_auth_source CHECK ((auth_source = 'local' AND password_hash IS NOT NULL) OR (auth_source = 'microsoft' AND password_hash IS NULL)))"))
    connection.execute(sa.text("INSERT INTO users VALUES (1, 'local', 'existing-hash')"))
    return module


def existing_audit(connection):
    from app.models.user_management_log import UserManagementLog
    table = UserManagementLog.__table__
    table.create(connection)
    connection.execute(table.insert().values(action="user_created", result="success", actor_username="admin",
        actor_display_name="Admin", target_username="historical", target_display_name="Historical",
        auth_source="local", reason="completed"))


@pytest.mark.parametrize("state", ["absent", "existing", "missing_index", "deleted_at_exists"])
def test_upgrade_retains_history_and_is_repeatable(connection, migration, state):
    if state != "absent":
        existing_audit(connection)
    if state == "missing_index":
        connection.execute(sa.text("DROP INDEX ix_user_management_logs_created"))
    if state == "deleted_at_exists":
        migration.op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    migration.upgrade()
    migration.upgrade()
    inspector = sa.inspect(connection)
    assert "deleted_at" in {c["name"] for c in inspector.get_columns("users")}
    assert set(migration.AUDIT_INDEXES).issubset({i["name"] for i in inspector.get_indexes("user_management_logs")})
    assert connection.execute(sa.text("SELECT password_hash FROM users WHERE id = 1")).scalar_one() == "existing-hash"
    if state != "absent":
        assert connection.execute(sa.text("SELECT target_username FROM user_management_logs")).scalars().all() == ["historical"]
    connection.execute(sa.text("UPDATE users SET deleted_at = CURRENT_TIMESTAMP, password_hash = NULL WHERE id = 1"))
    assert connection.execute(sa.text("SELECT password_hash FROM users WHERE id = 1")).scalar_one() is None


def test_incompatible_table_fails_before_user_changes(connection, migration):
    connection.execute(sa.text("CREATE TABLE user_management_logs (id INTEGER PRIMARY KEY, legacy VARCHAR(20))"))
    connection.execute(sa.text("INSERT INTO user_management_logs VALUES (1, 'retained')"))
    with pytest.raises(RuntimeError, match="incompatible columns"):
        migration.upgrade()
    assert "deleted_at" not in {c["name"] for c in sa.inspect(connection).get_columns("users")}
    assert connection.execute(sa.text("SELECT legacy FROM user_management_logs")).scalar_one() == "retained"


def test_incompatible_index_is_not_silently_skipped(connection, migration):
    existing_audit(connection)
    connection.execute(sa.text("DROP INDEX ix_user_management_logs_created"))
    connection.execute(sa.text("CREATE INDEX ix_user_management_logs_created ON user_management_logs (action)"))
    with pytest.raises(RuntimeError, match="index.*incompatible"):
        migration.upgrade()
    assert "deleted_at" not in {c["name"] for c in sa.inspect(connection).get_columns("users")}
