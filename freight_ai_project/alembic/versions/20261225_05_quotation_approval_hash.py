"""Persist quote approval snapshots for send-time integrity checks."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_05"
down_revision = "20261225_04"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "quotation_calculations" not in sa.inspect(bind).get_table_names():
        return
    columns = {item["name"] for item in sa.inspect(bind).get_columns("quotation_calculations")}
    if "approval_hash" not in columns:
        op.add_column("quotation_calculations", sa.Column("approval_hash", sa.String(64), nullable=True))
        op.create_index("ix_quotation_calculations_approval_hash", "quotation_calculations", ["approval_hash"])


def downgrade():
    bind = op.get_bind()
    if "quotation_calculations" not in sa.inspect(bind).get_table_names():
        return
    columns = {item["name"] for item in sa.inspect(bind).get_columns("quotation_calculations")}
    if "approval_hash" in columns:
        op.drop_index("ix_quotation_calculations_approval_hash", table_name="quotation_calculations")
        op.drop_column("quotation_calculations", "approval_hash")
