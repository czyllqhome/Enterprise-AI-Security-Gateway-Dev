"""Add PII engine metadata without relabelling historical scans."""
import json
from alembic import op
import sqlalchemy as sa

revision = "20261022_0001"
down_revision = "20260921_0003"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("scan_events", sa.Column("pii_hit_count", sa.Integer(), nullable=True))
    op.add_column("scan_events", sa.Column("presidio_hit_count", sa.Integer(), nullable=True))
    op.add_column("scan_events", sa.Column("pii_metadata_json", sa.JSON(), nullable=True))
    connection = op.get_bind()
    settings = sa.table("system_settings", sa.column("key", sa.String), sa.column("value", sa.Text))
    row = connection.execute(sa.select(settings.c.value).where(settings.c.key == "guardrail.enabled_scanners")).scalar()
    if row:
        enabled = json.loads(row)
        if isinstance(enabled, list):
            enabled = list(dict.fromkeys("pii" if name == "privacy_filter" else name for name in enabled))
            connection.execute(settings.update().where(settings.c.key == "guardrail.enabled_scanners").values(value=json.dumps(enabled)))


def downgrade():
    connection = op.get_bind()
    settings = sa.table("system_settings", sa.column("key", sa.String), sa.column("value", sa.Text))
    row = connection.execute(sa.select(settings.c.value).where(settings.c.key == "guardrail.enabled_scanners")).scalar()
    if row:
        enabled = json.loads(row)
        if isinstance(enabled, list):
            connection.execute(settings.update().where(settings.c.key == "guardrail.enabled_scanners").values(
                value=json.dumps(list(dict.fromkeys("privacy_filter" if name == "pii" else name for name in enabled)))))
    op.drop_column("scan_events", "pii_metadata_json")
    op.drop_column("scan_events", "presidio_hit_count")
    op.drop_column("scan_events", "pii_hit_count")
