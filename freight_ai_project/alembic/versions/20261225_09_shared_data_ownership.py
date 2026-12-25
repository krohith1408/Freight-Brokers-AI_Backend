"""Associate shared fleet and customer data with its creating agency user."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_09"
down_revision = "20261225_08"
branch_labels = None
depends_on = None


def _add_owner(table):
    bind = op.get_bind()
    if table not in sa.inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in sa.inspect(bind).get_columns(table)}
    if "owner_user_id" not in columns:
        op.add_column(table, sa.Column("owner_user_id", sa.String(length=36), nullable=True))
        op.create_index(f"ix_{table}_owner_user_id", table, ["owner_user_id"])


def upgrade():
    _add_owner("logistics_companies")
    _add_owner("shared_customers")
    _add_owner("drivers")


def downgrade():
    bind = op.get_bind()
    for table in ("drivers", "shared_customers", "logistics_companies"):
        if table in sa.inspect(bind).get_table_names():
            columns = {column["name"] for column in sa.inspect(bind).get_columns(table)}
            if "owner_user_id" in columns:
                op.drop_index(f"ix_{table}_owner_user_id", table_name=table)
                op.drop_column(table, "owner_user_id")
