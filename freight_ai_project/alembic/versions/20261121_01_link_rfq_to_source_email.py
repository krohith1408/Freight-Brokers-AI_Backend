"""Link extracted quote requests to their source email."""
from alembic import op
import sqlalchemy as sa

revision = "20261121_01"
down_revision = "20261120_01"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rfq_records", sa.Column("source_email_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        "fk_rfq_records_source_email_id_emails", "rfq_records", "emails",
        ["source_email_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index("ix_rfq_records_source_email_id", "rfq_records", ["source_email_id"], unique=True)


def downgrade():
    op.drop_index("ix_rfq_records_source_email_id", table_name="rfq_records")
    op.drop_constraint("fk_rfq_records_source_email_id_emails", "rfq_records", type_="foreignkey")
    op.drop_column("rfq_records", "source_email_id")
