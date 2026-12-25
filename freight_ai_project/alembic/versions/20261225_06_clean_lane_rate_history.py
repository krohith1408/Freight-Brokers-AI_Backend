"""Remove previously stored invalid lane-rate rows."""
from datetime import date
import math

from alembic import op
import sqlalchemy as sa


revision = "20261225_06"
down_revision = "20261225_05"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "lane_rate_history" not in sa.inspect(bind).get_table_names():
        return
    rows = bind.execute(sa.text(
        "SELECT id, origin_zip, destination_zip, origin_city, origin_state, "
        "destination_city, destination_state, carrier_cost, customer_rate, effective_date "
        "FROM lane_rate_history"
    )).mappings().all()
    invalid = []
    for row in rows:
        lane_ok = (
            bool((row["origin_zip"] or "").strip() and (row["destination_zip"] or "").strip())
            or bool((row["origin_city"] or "").strip() and (row["origin_state"] or "").strip()
                    and (row["destination_city"] or "").strip() and (row["destination_state"] or "").strip())
        )
        try:
            amounts_ok = all(math.isfinite(float(row[key])) and float(row[key]) > 0 for key in ("carrier_cost", "customer_rate"))
        except (TypeError, ValueError, OverflowError):
            amounts_ok = False
        effective = row["effective_date"]
        date_ok = True
        if effective:
            try:
                date.fromisoformat(str(effective)[:10])
            except ValueError:
                date_ok = False
        if not lane_ok or not amounts_ok or not date_ok:
            invalid.append(row["id"])
    for row_id in invalid:
        bind.execute(sa.text("DELETE FROM lane_rate_history WHERE id = :row_id"), {"row_id": row_id})


def downgrade():
    # Invalid operational data cannot be reconstructed safely.
    pass
