"""Add OTP resend timestamps for rate limiting."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_03"
down_revision = "20261226_02"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "bookings" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("bookings")}
    if "pickup_otp_sent_at" not in cols:
        op.add_column("bookings", sa.Column("pickup_otp_sent_at", sa.DateTime(), nullable=True))
    if "drop_otp_sent_at" not in cols:
        op.add_column("bookings", sa.Column("drop_otp_sent_at", sa.DateTime(), nullable=True))


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "bookings" not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns("bookings")}
    if "drop_otp_sent_at" in cols:
        op.drop_column("bookings", "drop_otp_sent_at")
    if "pickup_otp_sent_at" in cols:
        op.drop_column("bookings", "pickup_otp_sent_at")
