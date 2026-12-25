"""Add driver email identity for authenticated trip stop access."""
from alembic import op
import sqlalchemy as sa


revision = "20261225_08"
down_revision = "20261225_07"
branch_labels = None
depends_on = None


def upgrade():
    if "drivers" in sa.inspect(op.get_bind()).get_table_names():
        columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("drivers")}
        if "email" not in columns:
            op.add_column("drivers", sa.Column("email", sa.String(length=255), nullable=True))
            op.create_index("ix_drivers_email", "drivers", ["email"])


def downgrade():
    if "drivers" in sa.inspect(op.get_bind()).get_table_names():
        columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("drivers")}
        if "email" in columns:
            op.drop_index("ix_drivers_email", table_name="drivers")
            op.drop_column("drivers", "email")
