"""Persist the master-data-based quote calculation on each RFQ."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261121_02"
down_revision = "20261121_01"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    op.add_column(
        "rfq_records",
        sa.Column("quote_breakdown", JSON, nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade():
    op.drop_column("rfq_records", "quote_breakdown")
