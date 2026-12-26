"""Add breakdown location columns and transfer handover code binding/expiry/rate-limit columns."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_05"
down_revision = "20261226_04"
branch_labels = None
depends_on = None


def _add_if_missing(bind, table: str, column: sa.Column) -> None:
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns(table)}
    if column.name not in cols:
        op.add_column(table, column)


def _drop_if_exists(bind, table: str, name: str) -> None:
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return
    cols = {c["name"] for c in insp.get_columns(table)}
    if name in cols:
        op.drop_column(table, name)


def upgrade():
    bind = op.get_bind()
    _add_if_missing(bind, "trucks", sa.Column("breakdown_lat", sa.Float(), nullable=True))
    _add_if_missing(bind, "trucks", sa.Column("breakdown_lng", sa.Float(), nullable=True))
    _add_if_missing(bind, "trucks", sa.Column("breakdown_at", sa.DateTime(), nullable=True))

    _add_if_missing(bind, "bookings", sa.Column("transfer_from_truck_id", sa.String(length=36), nullable=True))
    _add_if_missing(bind, "bookings", sa.Column("transfer_to_truck_id", sa.String(length=36), nullable=True))
    _add_if_missing(bind, "bookings", sa.Column("transfer_code_expires_at", sa.DateTime(), nullable=True))
    _add_if_missing(bind, "bookings", sa.Column("transfer_code_sent_at", sa.DateTime(), nullable=True))
    _add_if_missing(bind, "bookings", sa.Column("transfer_code_window_start", sa.DateTime(), nullable=True))
    _add_if_missing(bind, "bookings", sa.Column("transfer_code_hourly_count", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    bind = op.get_bind()
    for name in (
        "transfer_code_hourly_count",
        "transfer_code_window_start",
        "transfer_code_sent_at",
        "transfer_code_expires_at",
        "transfer_to_truck_id",
        "transfer_from_truck_id",
    ):
        _drop_if_exists(bind, "bookings", name)
    for name in ("breakdown_at", "breakdown_lng", "breakdown_lat"):
        _drop_if_exists(bind, "trucks", name)
