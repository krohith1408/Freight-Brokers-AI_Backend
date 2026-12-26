"""Add transfer handover code, attempts counter, and photo proof columns."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_04"
down_revision = "20261226_03"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "bookings" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("bookings")}
    if "transfer_handover_code" not in cols:
        op.add_column("bookings", sa.Column("transfer_handover_code", sa.String(length=16), nullable=True))
    if "transfer_handover_attempts" not in cols:
        op.add_column("bookings", sa.Column("transfer_handover_attempts", sa.Integer(), nullable=False, server_default="0"))
    if "transfer_handover_photo" not in cols:
        op.add_column("bookings", sa.Column("transfer_handover_photo", sa.String(length=512), nullable=True))


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "bookings" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("bookings")}
    for name in ("transfer_handover_photo", "transfer_handover_attempts", "transfer_handover_code"):
        if name in cols:
            op.drop_column("bookings", name)
