"""Add mailbox email extraction tables."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261120_01"
down_revision = "6b36de9186ab"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade():
    op.create_table(
        "emails",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("account_email", sa.String(320), nullable=False),
        sa.Column("uid", sa.String(64), nullable=False),
        sa.Column("message_id", sa.String(998)),
        sa.Column("sender_name", sa.String(255)),
        sa.Column("sender_email", sa.String(320)),
        sa.Column("recipient_email", JSON, nullable=False),
        sa.Column("cc", JSON, nullable=False),
        sa.Column("bcc", JSON, nullable=False),
        sa.Column("subject", sa.Text()),
        sa.Column("body_text", sa.Text()),
        sa.Column("body_html", sa.Text()),
        sa.Column("received_at", sa.DateTime(timezone=True)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("folder", sa.String(255), nullable=False),
        sa.Column("is_read", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attachment_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("raw_headers", JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_email", "folder", "uid", name="uq_email_account_folder_uid"),
        sa.UniqueConstraint("account_email", "folder", "message_id", name="uq_email_account_folder_message"),
    )
    op.create_index("ix_emails_account_email", "emails", ["account_email"])
    op.create_index("ix_emails_message_id", "emails", ["message_id"])
    op.create_table(
        "email_attachments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email_id", sa.String(36), sa.ForeignKey("emails.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(512), nullable=False),
        sa.Column("stored_filename", sa.String(255), nullable=False),
        sa.Column("file_path", sa.String(1024), nullable=False),
        sa.Column("mime_type", sa.String(255)),
        sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_email_attachments_email_id", "email_attachments", ["email_id"])
    op.create_table(
        "extracted_email_data",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email_id", sa.String(36), sa.ForeignKey("emails.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("extracted_fields", JSON, nullable=False),
        sa.Column("extraction_status", sa.String(32), nullable=False, server_default="complete"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_extracted_email_data_email_id", "extracted_email_data", ["email_id"])
    op.create_table(
        "email_sync_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("account_email", sa.String(320), nullable=False),
        sa.Column("folder", sa.String(255), nullable=False),
        sa.Column("last_uid", sa.String(64), nullable=False, server_default="0"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.UniqueConstraint("account_email", "folder", name="uq_sync_account_folder"),
    )


def downgrade():
    op.drop_table("email_sync_state")
    op.drop_index("ix_extracted_email_data_email_id", table_name="extracted_email_data")
    op.drop_table("extracted_email_data")
    op.drop_index("ix_email_attachments_email_id", table_name="email_attachments")
    op.drop_table("email_attachments")
    op.drop_index("ix_emails_message_id", table_name="emails")
    op.drop_index("ix_emails_account_email", table_name="emails")
    op.drop_table("emails")
