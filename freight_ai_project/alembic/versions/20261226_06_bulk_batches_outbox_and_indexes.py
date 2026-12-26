"""Create bulk_batches and email_outbox tables and duplicate-check index on rfq_records."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_06"
down_revision = "20261226_05"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())

    if "bulk_batches" not in tables:
        op.create_table(
            "bulk_batches",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("filename", sa.String(length=255), nullable=False),
            sa.Column("stored_path", sa.String(length=512), nullable=False),
            sa.Column("recipient_email_override", sa.String(length=255), nullable=True),
            sa.Column("auto_send", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="QUEUED"),
            sa.Column("total_rows", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("processed_rows", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_bulk_batches_status", "bulk_batches", ["status"])

    if "email_outbox" not in tables:
        op.create_table(
            "email_outbox",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("idempotency_key", sa.String(length=128), nullable=False, unique=True),
            sa.Column("batch_id", sa.String(length=36), nullable=True),
            sa.Column("quotation_id", sa.String(length=36), nullable=False),
            sa.Column("rfq_id", sa.String(length=36), nullable=False),
            sa.Column("recipient_email", sa.String(length=255), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_email_outbox_idempotency_key", "email_outbox", ["idempotency_key"], unique=True)
        op.create_index("ix_email_outbox_batch_id", "email_outbox", ["batch_id"])
        op.create_index("ix_email_outbox_status_created", "email_outbox", ["status", "created_at"])

    if "rfq_records" in tables:
        idx_names = {idx["name"] for idx in insp.get_indexes("rfq_records")}
        if "ix_rfq_duplicate_lookup" not in idx_names:
            op.create_index(
                "ix_rfq_duplicate_lookup",
                "rfq_records",
                ["customer_email", "origin_city", "destination_city", "pickup_date"],
            )


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    if "rfq_records" in tables:
        idx_names = {idx["name"] for idx in insp.get_indexes("rfq_records")}
        if "ix_rfq_duplicate_lookup" in idx_names:
            op.drop_index("ix_rfq_duplicate_lookup", table_name="rfq_records")
    if "email_outbox" in tables:
        op.drop_table("email_outbox")
    if "bulk_batches" in tables:
        op.drop_table("bulk_batches")
