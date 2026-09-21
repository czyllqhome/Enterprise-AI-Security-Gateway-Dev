"""Add independent Microsoft users and browser-bound authentication transactions."""
from alembic import op
import sqlalchemy as sa

revision = "20260921_0002"
down_revision = "20260911_0005"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("auth_source", sa.String(16), server_default="local", nullable=False))
        batch.alter_column("password_hash", existing_type=sa.String(255), nullable=True)
        batch.create_check_constraint("ck_users_auth_source", "(auth_source = 'local' AND password_hash IS NOT NULL) OR (auth_source = 'microsoft' AND password_hash IS NULL)")
    op.create_table("microsoft_identities",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("object_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "object_id", name="uq_microsoft_identity"))
    op.create_table("microsoft_auth_transactions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("flow", sa.JSON(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("code_hash", sa.String(64), unique=True, nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True))
    op.create_index("ix_microsoft_auth_transactions_expires_at", "microsoft_auth_transactions", ["expires_at"])


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT count(*) FROM users WHERE auth_source = 'microsoft'")).scalar():
        raise RuntimeError("Microsoft users exist; disable the feature instead of discarding their identities.")
    op.drop_table("microsoft_auth_transactions")
    op.drop_table("microsoft_identities")
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_auth_source", type_="check")
        batch.alter_column("password_hash", existing_type=sa.String(255), nullable=False)
        batch.drop_column("auth_source")
