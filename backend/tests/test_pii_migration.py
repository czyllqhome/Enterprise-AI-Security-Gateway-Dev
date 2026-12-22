import importlib.util
import json
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa


def test_pii_migration_round_trip_preserves_history_and_scanner_state():
    path = Path(__file__).parents[1] / "alembic/versions/20261022_0001_pii_engines.py"
    spec = importlib.util.spec_from_file_location("pii_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE scan_events (id INTEGER PRIMARY KEY, privacy_filter_hit_count INTEGER)"))
        connection.execute(sa.text("INSERT INTO scan_events VALUES (1, 3)"))
        connection.execute(sa.text("CREATE TABLE system_settings (key TEXT PRIMARY KEY, value TEXT)"))
        connection.execute(sa.text("INSERT INTO system_settings VALUES ('guardrail.enabled_scanners', :value)"),
                           {"value": json.dumps(["privacy_filter", "custom_regex"])})
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        assert connection.execute(sa.text("SELECT pii_hit_count, presidio_hit_count, pii_metadata_json FROM scan_events")).one() == (None, None, None)
        assert connection.execute(sa.text("SELECT privacy_filter_hit_count FROM scan_events")).scalar() == 3
        assert json.loads(connection.execute(sa.text("SELECT value FROM system_settings")).scalar()) == ["pii", "custom_regex"]
        migration.downgrade()
        assert json.loads(connection.execute(sa.text("SELECT value FROM system_settings")).scalar()) == ["privacy_filter", "custom_regex"]
        assert "pii_metadata_json" not in {column["name"] for column in sa.inspect(connection).get_columns("scan_events")}
