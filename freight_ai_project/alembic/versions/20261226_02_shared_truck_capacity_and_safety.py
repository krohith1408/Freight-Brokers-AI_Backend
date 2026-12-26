"""Add US truck capacity fields, OTP attempt counters, and one-active-trip index."""
from alembic import op
import sqlalchemy as sa


revision = "20261226_02"
down_revision = "20261226_01"
branch_labels = None
depends_on = None


def _add_col_if_missing(bind, table: str, column: sa.Column) -> None:
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return
    existing = {c["name"] for c in insp.get_columns(table)}
    if column.name not in existing:
        op.add_column(table, column)


def _drop_col_if_exists(bind, table: str, name: str) -> None:
    insp = sa.inspect(bind)
    if table not in insp.get_table_names():
        return
    existing = {c["name"] for c in insp.get_columns(table)}
    if name in existing:
        op.drop_column(table, name)


def upgrade():
    bind = op.get_bind()

    truck_columns = [
        sa.Column("truck_type_code", sa.String(length=64), nullable=True),
        sa.Column("capacity_review_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("measured_payload_lb", sa.Float(), nullable=True),
        sa.Column("measured_length_in", sa.Float(), nullable=True),
        sa.Column("measured_width_in", sa.Float(), nullable=True),
        sa.Column("measured_height_in", sa.Float(), nullable=True),
        sa.Column("measured_door_width_in", sa.Float(), nullable=True),
        sa.Column("measured_door_height_in", sa.Float(), nullable=True),
        sa.Column("measured_bulk_cuft", sa.Float(), nullable=True),
        sa.Column("tank_compartments_gal", sa.JSON(), nullable=True),
        sa.Column("last_product", sa.String(length=128), nullable=True),
        sa.Column("cleaning_recorded", sa.Boolean(), nullable=False, server_default=sa.false()),
    ]
    for col in truck_columns:
        _add_col_if_missing(bind, "trucks", col)

    booking_columns = [
        sa.Column("weight_lb", sa.Float(), nullable=True),
        sa.Column("cargo_kind", sa.String(length=16), nullable=True),
        sa.Column("pieces", sa.Integer(), nullable=True),
        sa.Column("piece_length_in", sa.Float(), nullable=True),
        sa.Column("piece_width_in", sa.Float(), nullable=True),
        sa.Column("piece_height_in", sa.Float(), nullable=True),
        sa.Column("stackable", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("gallons", sa.Float(), nullable=True),
        sa.Column("bulk_cuft", sa.Float(), nullable=True),
        sa.Column("product", sa.String(length=128), nullable=True),
        sa.Column("capacity_review_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("pickup_otp_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("drop_otp_attempts", sa.Integer(), nullable=False, server_default="0"),
    ]
    for col in booking_columns:
        _add_col_if_missing(bind, "bookings", col)

    insp = sa.inspect(bind)
    if "trips" in insp.get_table_names():
        idx_names = {idx["name"] for idx in insp.get_indexes("trips")}
        if "ix_one_active_trip_per_truck" not in idx_names:
            op.create_index(
                "ix_one_active_trip_per_truck",
                "trips",
                ["truck_id"],
                unique=True,
                postgresql_where=sa.text("status = 'ACTIVE'"),
                sqlite_where=sa.text("status = 'ACTIVE'"),
            )


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "trips" in insp.get_table_names():
        idx_names = {idx["name"] for idx in insp.get_indexes("trips")}
        if "ix_one_active_trip_per_truck" in idx_names:
            op.drop_index("ix_one_active_trip_per_truck", table_name="trips")

    for name in (
        "drop_otp_attempts",
        "pickup_otp_attempts",
        "capacity_review_required",
        "product",
        "bulk_cuft",
        "gallons",
        "stackable",
        "piece_height_in",
        "piece_width_in",
        "piece_length_in",
        "pieces",
        "cargo_kind",
        "weight_lb",
    ):
        _drop_col_if_exists(bind, "bookings", name)

    for name in (
        "cleaning_recorded",
        "last_product",
        "tank_compartments_gal",
        "measured_bulk_cuft",
        "measured_door_height_in",
        "measured_door_width_in",
        "measured_height_in",
        "measured_width_in",
        "measured_length_in",
        "measured_payload_lb",
        "capacity_review_required",
        "truck_type_code",
    ):
        _drop_col_if_exists(bind, "trucks", name)
