"""Replace legacy fixed stop OTPs with per-booking random codes."""
import secrets

from alembic import op
import sqlalchemy as sa


revision = "20261225_07"
down_revision = "20261225_06"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "bookings" not in sa.inspect(bind).get_table_names():
        return
    rows = bind.execute(sa.text("SELECT id FROM bookings")).mappings().all()
    for row in rows:
        bind.execute(
            sa.text("UPDATE bookings SET pickup_otp = :pickup, drop_otp = :drop WHERE id = :id"),
            {
                "id": row["id"],
                "pickup": f"{secrets.randbelow(1_000_000):06d}",
                "drop": f"{secrets.randbelow(1_000_000):06d}",
            },
        )


def downgrade():
    # Existing customer OTP values cannot be safely reconstructed.
    pass
