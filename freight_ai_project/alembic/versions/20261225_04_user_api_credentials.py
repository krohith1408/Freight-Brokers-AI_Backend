"""Add per-user bearer credentials and expiry to agency users."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_04"
down_revision = "20261225_03"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "agency_users" not in tables:
        op.create_table(
            "agency_users",
            sa.Column("id", sa.String(36), primary_key=True, nullable=False),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("role", sa.String(32), nullable=False, server_default="BROKER"),
            sa.Column("credential_hash", sa.String(64), nullable=True),
            sa.Column("credential_expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_agency_users_id", "agency_users", ["id"])
        op.create_index("ix_agency_users_email", "agency_users", ["email"], unique=True)
    else:
        columns = {item["name"] for item in inspector.get_columns("agency_users")}
        if "credential_hash" not in columns:
            op.add_column("agency_users", sa.Column("credential_hash", sa.String(64), nullable=True))
        if "credential_expires_at" not in columns:
            op.add_column("agency_users", sa.Column("credential_expires_at", sa.DateTime(timezone=True), nullable=True))
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("agency_users")}
    if "ix_agency_users_credential_hash" not in indexes:
        op.create_index("ix_agency_users_credential_hash", "agency_users", ["credential_hash"], unique=True)


def downgrade():
    bind = op.get_bind()
    if "agency_users" not in sa.inspect(bind).get_table_names():
        return
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("agency_users")}
    if "ix_agency_users_credential_hash" in indexes:
        op.drop_index("ix_agency_users_credential_hash", table_name="agency_users")
    columns = {item["name"] for item in sa.inspect(bind).get_columns("agency_users")}
    if "credential_expires_at" in columns:
        op.drop_column("agency_users", "credential_expires_at")
    if "credential_hash" in columns:
        op.drop_column("agency_users", "credential_hash")
