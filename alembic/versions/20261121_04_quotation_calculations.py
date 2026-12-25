"""Persist versioned freight quotation calculations and review audit events."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261121_04"
down_revision = "20261121_03"
branch_labels = None
depends_on = None

json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())
    guid = postgresql.UUID(as_uuid=False) if bind.dialect.name == "postgresql" else sa.String(36)
    if "quotation_calculations" not in existing_tables:
        op.create_table(
            "quotation_calculations",
            sa.Column("id", guid, nullable=False),
            sa.Column("rfq_id", guid, nullable=False),
            sa.Column("parent_calculation_id", guid, nullable=True),
            sa.Column("calculation_version", sa.String(32), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("input_snapshot", json_type, nullable=False),
            sa.Column("result", json_type, nullable=False),
            sa.Column("recommended_amount", sa.Numeric(12, 2), nullable=True),
            sa.Column("approved_amount", sa.Numeric(12, 2), nullable=True),
            sa.Column("carrier_cost_amount", sa.Numeric(12, 2), nullable=True),
            sa.Column("currency", sa.String(3), nullable=False, server_default="USD"),
            sa.Column("broker_notes", sa.Text(), nullable=True),
            sa.Column("calculated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["rfq_id"], ["rfq_records.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["parent_calculation_id"], ["quotation_calculations.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
    calculation_indexes = {index["name"] for index in sa.inspect(bind).get_indexes("quotation_calculations")}
    for name, columns in (
        ("ix_quotation_calculations_rfq_id", ["rfq_id"]),
        ("ix_quotation_calculations_rfq_created", ["rfq_id", "created_at"]),
        ("ix_quotation_calculations_status", ["status"]),
    ):
        if name not in calculation_indexes:
            op.create_index(name, "quotation_calculations", columns)
    existing_tables = set(sa.inspect(bind).get_table_names())
    if "quotation_audit_logs" not in existing_tables:
        op.create_table(
            "quotation_audit_logs",
            sa.Column("id", guid, nullable=False),
            sa.Column("quotation_id", guid, nullable=False),
            sa.Column("action", sa.String(32), nullable=False),
            sa.Column("details", json_type, nullable=False),
            sa.Column("actor", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["quotation_id"], ["quotation_calculations.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    audit_indexes = {index["name"] for index in sa.inspect(bind).get_indexes("quotation_audit_logs")}
    if "ix_quotation_audit_logs_quotation_created" not in audit_indexes:
        op.create_index("ix_quotation_audit_logs_quotation_created", "quotation_audit_logs", ["quotation_id", "created_at"])


def downgrade():
    op.drop_index("ix_quotation_audit_logs_quotation_created", table_name="quotation_audit_logs")
    op.drop_table("quotation_audit_logs")
    op.drop_index("ix_quotation_calculations_status", table_name="quotation_calculations")
    op.drop_index("ix_quotation_calculations_rfq_created", table_name="quotation_calculations")
    op.drop_index("ix_quotation_calculations_rfq_id", table_name="quotation_calculations")
    op.drop_table("quotation_calculations")
