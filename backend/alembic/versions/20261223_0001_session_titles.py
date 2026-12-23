"""Track which sessions still need their first question summarized."""
from alembic import op
import sqlalchemy as sa

revision = "20261223_0001"
down_revision = "20261022_0001"
branch_labels = None
depends_on = None


def _has_title_pending():
    return any(column["name"] == "title_pending"
               for column in sa.inspect(op.get_bind()).get_columns("chat_sessions"))


def upgrade():
    if not _has_title_pending():
        op.add_column("chat_sessions", sa.Column("title_pending", sa.Boolean(), nullable=True))


def downgrade():
    if _has_title_pending():
        op.drop_column("chat_sessions", "title_pending")
