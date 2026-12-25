"""Persist quote send time and numeric price/cost facts for dashboard aggregation."""
from alembic import op
import sqlalchemy as sa

revision = "20261121_03"
down_revision = "20261121_02"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rfq_records", sa.Column("customer_price_amount", sa.Float(), nullable=True))
    op.add_column("rfq_records", sa.Column("carrier_cost_amount", sa.Float(), nullable=True))
    op.add_column("rfq_records", sa.Column("quote_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_rfq_records_quote_sent_at", "rfq_records", ["quote_sent_at"])
    op.create_index("ix_rfq_dashboard_date_source", "rfq_records", ["is_rfq", "created_at", "source_type"])

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("""
            UPDATE rfq_records
            SET customer_price_amount = draft_quote_amount,
                carrier_cost_amount = CASE
                    WHEN jsonb_typeof(quote_breakdown::jsonb->'carrier_cost_total') = 'number'
                    THEN (quote_breakdown::jsonb->>'carrier_cost_total')::double precision
                    ELSE NULL
                END
            WHERE upper(status) = 'QUOTED'
        """))
    elif bind.dialect.name == "sqlite":
        bind.execute(sa.text("""
            UPDATE rfq_records
            SET customer_price_amount = draft_quote_amount,
                carrier_cost_amount = CAST(json_extract(quote_breakdown, '$.carrier_cost_total') AS REAL)
            WHERE upper(status) = 'QUOTED'
        """))


def downgrade():
    op.drop_index("ix_rfq_dashboard_date_source", table_name="rfq_records")
    op.drop_index("ix_rfq_records_quote_sent_at", table_name="rfq_records")
    op.drop_column("rfq_records", "quote_sent_at")
    op.drop_column("rfq_records", "carrier_cost_amount")
    op.drop_column("rfq_records", "customer_price_amount")
