"""Track automated quote delivery and customer responses."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261121_05"
down_revision = "20261121_04"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    rfq_columns = {item["name"] for item in inspector.get_columns("rfq_records")}
    guid = postgresql.UUID(as_uuid=False) if bind.dialect.name == "postgresql" else sa.String(36)

    if "customer_response_status" not in rfq_columns:
        op.add_column("rfq_records", sa.Column(
            "customer_response_status", sa.String(32), nullable=False, server_default="NOT_SENT"
        ))
        op.create_index("ix_rfq_records_customer_response_status", "rfq_records", ["customer_response_status"])
        op.execute(
            "UPDATE rfq_records SET customer_response_status = 'AWAITING_REPLY' "
            "WHERE upper(status) = 'QUOTED' AND quote_sent_at IS NOT NULL"
        )
    if "customer_reply_email_id" not in rfq_columns:
        op.add_column("rfq_records", sa.Column("customer_reply_email_id", sa.String(36), nullable=True))
        op.create_foreign_key(
            "fk_rfq_records_customer_reply_email_id_emails", "rfq_records", "emails",
            ["customer_reply_email_id"], ["id"], ondelete="SET NULL",
        )
    if "customer_replied_at" not in rfq_columns:
        op.add_column("rfq_records", sa.Column("customer_replied_at", sa.DateTime(timezone=True), nullable=True))

    quotation_columns = {item["name"] for item in sa.inspect(bind).get_columns("quotation_calculations")}
    if "automatic_send" not in quotation_columns:
        op.add_column("quotation_calculations", sa.Column(
            "automatic_send", sa.Boolean(), nullable=False, server_default=sa.false()
        ))
    if "outbound_message_id" not in quotation_columns:
        op.add_column("quotation_calculations", sa.Column("outbound_message_id", sa.String(998), nullable=True))
    if "delivery_error" not in quotation_columns:
        op.add_column("quotation_calculations", sa.Column("delivery_error", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("quotation_calculations", "delivery_error")
    op.drop_column("quotation_calculations", "outbound_message_id")
    op.drop_column("quotation_calculations", "automatic_send")
    op.drop_constraint("fk_rfq_records_customer_reply_email_id_emails", "rfq_records", type_="foreignkey")
    op.drop_column("rfq_records", "customer_replied_at")
    op.drop_column("rfq_records", "customer_reply_email_id")
    op.drop_index("ix_rfq_records_customer_response_status", table_name="rfq_records")
    op.drop_column("rfq_records", "customer_response_status")
