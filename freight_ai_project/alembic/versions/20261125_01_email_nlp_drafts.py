"""Add broker-reviewed RFQ email NLP drafts.

Revision ID: 20261125_01
Revises: 20261123_01
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261125_01"
down_revision = "20261123_01"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    rfq_id_type = sa.String(36).with_variant(postgresql.UUID(as_uuid=False), "postgresql")

    if "nlp_extraction_drafts" not in tables:
        op.create_table(
            "nlp_extraction_drafts",
            sa.Column("id", sa.String(36), nullable=False),
            # rfq_records.id is UUID on PostgreSQL and VARCHAR(36) on SQLite.
            sa.Column("rfq_id", rfq_id_type, nullable=False),
            sa.Column("tenant_id", sa.String(128), nullable=False),
            sa.Column("subject", sa.Text()),
            sa.Column("sender", sa.String(512)),
            sa.Column("message_id", sa.String(998)),
            sa.Column("original_date_header", sa.String(512)),
            sa.Column("parsed_message_at", sa.DateTime(timezone=True)),
            sa.Column("received_at", sa.DateTime(timezone=True)),
            sa.Column("body_text", sa.Text(), nullable=False),
            sa.Column("original_eml", sa.LargeBinary()),
            sa.Column("attachment_metadata", json_type, nullable=False),
            sa.Column("source_segments", json_type, nullable=False),
            sa.Column("extraction", json_type, nullable=False),
            sa.Column("review_version", sa.Integer(), nullable=False),
            sa.Column("confirmed_version", sa.Integer()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["rfq_id"], ["rfq_records.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("nlp_extraction_drafts")}
    if "ix_nlp_extraction_drafts_rfq_id" not in indexes:
        op.create_index("ix_nlp_extraction_drafts_rfq_id", "nlp_extraction_drafts", ["rfq_id"])
    if "ix_nlp_extraction_drafts_tenant_id" not in indexes:
        op.create_index("ix_nlp_extraction_drafts_tenant_id", "nlp_extraction_drafts", ["tenant_id"])

    tables = set(sa.inspect(bind).get_table_names())
    if "nlp_extraction_review_audit" not in tables:
        op.create_table(
            "nlp_extraction_review_audit",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("draft_id", sa.String(36), nullable=False),
            sa.Column("field_name", sa.String(64), nullable=False),
            sa.Column("old_value", json_type),
            sa.Column("new_value", json_type),
            sa.Column("user_id", sa.String(128), nullable=False),
            sa.Column("review_version", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["draft_id"], ["nlp_extraction_drafts.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("nlp_extraction_review_audit")}
    if "ix_nlp_extraction_review_audit_draft_id" not in indexes:
        op.create_index("ix_nlp_extraction_review_audit_draft_id", "nlp_extraction_review_audit", ["draft_id"])


def downgrade():
    op.drop_index("ix_nlp_extraction_review_audit_draft_id", table_name="nlp_extraction_review_audit")
    op.drop_table("nlp_extraction_review_audit")
    op.drop_index("ix_nlp_extraction_drafts_tenant_id", table_name="nlp_extraction_drafts")
    op.drop_index("ix_nlp_extraction_drafts_rfq_id", table_name="nlp_extraction_drafts")
    op.drop_table("nlp_extraction_drafts")
