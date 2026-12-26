"""Allow a booking to reserve a truck exclusively."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_01"
down_revision = "20261225_09"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "bookings" not in sa.inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in sa.inspect(bind).get_columns("bookings")}
    if "allow_sharing" not in columns:
        op.add_column(
            "bookings",
            sa.Column("allow_sharing", sa.Boolean(), nullable=False, server_default=sa.true()),
        )


def downgrade():
    bind = op.get_bind()
    if "bookings" in sa.inspect(bind).get_table_names():
        columns = {column["name"] for column in sa.inspect(bind).get_columns("bookings")}
        if "allow_sharing" in columns:
            op.drop_column("bookings", "allow_sharing")
