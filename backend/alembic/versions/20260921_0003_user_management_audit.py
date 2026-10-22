"""Retain deleted user history and add user management audit events."""
from alembic import op
import sqlalchemy as sa

revision = "20260921_0003"
down_revision = "20260921_0002"
branch_labels = None
depends_on = None


AUDIT_INDEXES = {
    "ix_user_management_logs_created": ["created_at", "id"],
    "ix_user_management_logs_action_result": ["action", "result"],
}


def audit_columns():
    return [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("actor_username", sa.String(128), nullable=False),
        sa.Column("actor_display_name", sa.String(128), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.Column("target_username", sa.String(128), nullable=False),
        sa.Column("target_display_name", sa.String(128), nullable=False),
        sa.Column("auth_source", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64), nullable=False),
    ]


def validate_existing_audit_table(inspector):
    # create_all may already have created this table before Alembic reached
    # this revision. Reuse only a compatible table; never drop audit history.
    existing = {column["name"]: column for column in inspector.get_columns("user_management_logs")}
    expected = audit_columns()
    if set(existing) != {column.name for column in expected}:
        raise RuntimeError("Existing user_management_logs has incompatible columns; migration stopped without discarding logs.")
    for column in expected:
        actual = existing[column.name]
        compatible_type = isinstance(actual["type"], type(column.type))
        if isinstance(column.type, sa.String):
            compatible_type &= actual["type"].length == column.type.length
        if isinstance(column.type, sa.DateTime) and inspector.bind.dialect.name == "postgresql":
            compatible_type &= bool(getattr(actual["type"], "timezone", False))
        if not compatible_type or actual["nullable"] != column.nullable:
            raise RuntimeError(f"Existing user_management_logs.{column.name} is incompatible; migration stopped.")
    if inspector.get_pk_constraint("user_management_logs")["constrained_columns"] != ["id"]:
        raise RuntimeError("Existing user_management_logs has an incompatible primary key.")
    if not existing["created_at"].get("default"):
        raise RuntimeError("Existing user_management_logs.created_at has no default.")
    if inspector.bind.dialect.name == "postgresql" and not (
        existing["id"].get("default") or existing["id"].get("identity")
    ):
        raise RuntimeError("Existing user_management_logs.id is not automatically generated.")
    if inspector.get_foreign_keys("user_management_logs"):
        raise RuntimeError("Existing user_management_logs has foreign keys that could remove audit history.")
    indexes = {index["name"]: index for index in inspector.get_indexes("user_management_logs")}
    for name, columns in AUDIT_INDEXES.items():
        if name in indexes and (indexes[name]["column_names"] != columns or indexes[name]["unique"]):
            raise RuntimeError(f"Existing audit index {name} is incompatible; migration stopped.")
    return indexes


def upgrade():
    inspector = sa.inspect(op.get_bind())
    audit_exists = inspector.has_table("user_management_logs")
    indexes = validate_existing_audit_table(inspector) if audit_exists else {}
    user_columns = {column["name"]: column for column in inspector.get_columns("users")}
    if "deleted_at" in user_columns:
        column = user_columns["deleted_at"]
        valid_type = isinstance(column["type"], sa.DateTime)
        if inspector.bind.dialect.name == "postgresql":
            valid_type &= bool(getattr(column["type"], "timezone", False))
        if not valid_type or not column["nullable"]:
            raise RuntimeError("Existing users.deleted_at is incompatible; migration stopped.")
    checks = {check["name"] for check in inspector.get_check_constraints("users")}
    with op.batch_alter_table("users") as batch:
        if "deleted_at" not in user_columns:
            batch.add_column(sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        if "ck_users_auth_source" in checks:
            batch.drop_constraint("ck_users_auth_source", type_="check")
        batch.create_check_constraint("ck_users_auth_source", "(auth_source = 'local' AND (password_hash IS NOT NULL OR deleted_at IS NOT NULL)) OR (auth_source = 'microsoft' AND password_hash IS NULL)")
    if not audit_exists:
        op.create_table("user_management_logs", *audit_columns())
    for name, columns in AUDIT_INDEXES.items():
        if name not in indexes:
            op.create_index(name, "user_management_logs", columns)


def downgrade():
    if op.get_bind().execute(sa.text("SELECT count(*) FROM users WHERE deleted_at IS NOT NULL")).scalar():
        raise RuntimeError("Deleted users exist; downgrading would restore login eligibility without credentials.")
    op.drop_table("user_management_logs")
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint("ck_users_auth_source", type_="check")
        batch.drop_column("deleted_at")
        batch.create_check_constraint("ck_users_auth_source", "(auth_source = 'local' AND password_hash IS NOT NULL) OR (auth_source = 'microsoft' AND password_hash IS NULL)")
