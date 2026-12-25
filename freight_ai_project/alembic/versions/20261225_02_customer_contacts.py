"""Add contacts to customer directory records."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_02"
down_revision = "20261225_01"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "customer_pricing_rules" not in tables:
        op.create_table(
            "customer_pricing_rules",
            sa.Column("id", sa.String(36), primary_key=True, nullable=False),
            sa.Column("customer_email", sa.String(255), nullable=False),
            sa.Column("company_name", sa.String(255)),
            sa.Column("min_margin_percent", sa.Float(), nullable=False, server_default="8.0"),
            sa.Column("default_markup_percent", sa.Float(), nullable=False, server_default="12.0"),
            sa.Column("quote_expiry_hours", sa.Integer(), nullable=False, server_default="48"),
            sa.Column("email_template", sa.Text()),
            sa.Column("assumptions_text", sa.Text()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_customer_pricing_rules_id", "customer_pricing_rules", ["id"])
        op.create_index("ix_customer_pricing_rules_customer_email", "customer_pricing_rules", ["customer_email"], unique=True)
    if "customer_contacts" in tables:
        return
    op.create_table(
        "customer_contacts",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("customer_rule_id", sa.String(36), sa.ForeignKey("customer_pricing_rules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(50)),
        sa.Column("title", sa.String(100)),
        sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("customer_rule_id", "email", name="uq_customer_contact_rule_email"),
    )
    op.create_index("ix_customer_contacts_id", "customer_contacts", ["id"])
    op.create_index("ix_customer_contacts_customer_rule_id", "customer_contacts", ["customer_rule_id"])


def downgrade():
    op.drop_index("ix_customer_contacts_customer_rule_id", table_name="customer_contacts")
    op.drop_index("ix_customer_contacts_id", table_name="customer_contacts")
    op.drop_table("customer_contacts")
