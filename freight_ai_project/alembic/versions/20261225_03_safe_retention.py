"""Add explicit closure timestamps used by safe data retention."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_03"
down_revision = "20261225_02"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "rfq_records" in inspector.get_table_names():
        columns = {item["name"] for item in inspector.get_columns("rfq_records")}
        if "closed_at" not in columns:
            op.add_column("rfq_records", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
            op.create_index("ix_rfq_records_closed_at", "rfq_records", ["closed_at"])
    if "loads" in inspector.get_table_names():
        columns = {item["name"] for item in inspector.get_columns("loads")}
        if "closed_at" not in columns:
            op.add_column("loads", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
            op.create_index("ix_loads_closed_at", "loads", ["closed_at"])


def downgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "loads" in inspector.get_table_names() and "closed_at" in {item["name"] for item in inspector.get_columns("loads")}:
        op.drop_index("ix_loads_closed_at", table_name="loads")
        op.drop_column("loads", "closed_at")
    if "rfq_records" in inspector.get_table_names() and "closed_at" in {item["name"] for item in inspector.get_columns("rfq_records")}:
        op.drop_index("ix_rfq_records_closed_at", table_name="rfq_records")
        op.drop_column("rfq_records", "closed_at")
