"""Add map routing, caches, audit, and RFQ tenant ownership.

The application historically ran SQLAlchemy create_all at startup, so routing
relations may predate this Alembic revision. This migration reconciles that
existing schema and is safe to retry after transactional DDL failures.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261123_01"
down_revision = "20261121_05"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    guid = postgresql.UUID(as_uuid=False) if bind.dialect.name == "postgresql" else sa.String(36)
    json_type = postgresql.JSONB() if bind.dialect.name == "postgresql" else sa.JSON()

    rfq_columns = {column["name"] for column in inspector.get_columns("rfq_records")}
    if "tenant_id" not in rfq_columns:
        op.add_column("rfq_records", sa.Column("tenant_id", sa.String(128), nullable=True))
    _ensure_index("ix_rfq_records_tenant_id", "rfq_records", ["tenant_id"])

    if "rfq_routes" not in tables:
        op.create_table("rfq_routes",
            sa.Column("id", guid, primary_key=True), sa.Column("rfq_id", guid, sa.ForeignKey("rfq_records.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("pickup_label", sa.Text(), nullable=False), sa.Column("pickup_lat", sa.Numeric(10,7), nullable=False), sa.Column("pickup_lon", sa.Numeric(10,7), nullable=False),
            sa.Column("delivery_label", sa.Text(), nullable=False), sa.Column("delivery_lat", sa.Numeric(10,7), nullable=False), sa.Column("delivery_lon", sa.Numeric(10,7), nullable=False),
            sa.Column("distance_meters", sa.Numeric(14,2), nullable=False), sa.Column("distance_miles", sa.Numeric(12,2), nullable=False), sa.Column("distance_km", sa.Numeric(12,2), nullable=False),
            sa.Column("duration_seconds", sa.Integer(), nullable=False), sa.Column("duration_minutes", sa.Integer(), nullable=False), sa.Column("route_geometry", json_type, nullable=False),
            sa.Column("route_provider", sa.String(32), nullable=False, server_default="osrm"), sa.Column("geocode_provider", sa.String(32), nullable=False, server_default="nominatim"),
            sa.Column("calculated_at", sa.DateTime(timezone=True), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))
    _ensure_index("ix_rfq_routes_rfq_id", "rfq_routes", ["rfq_id"])

    if "geocode_cache" not in tables:
        op.create_table("geocode_cache", sa.Column("id", guid, primary_key=True), sa.Column("input_address_normalized", sa.Text(), nullable=False, unique=True), sa.Column("label", sa.Text(), nullable=False), sa.Column("lat", sa.Numeric(10,7), nullable=False), sa.Column("lon", sa.Numeric(10,7), nullable=False), sa.Column("provider", sa.String(32), nullable=False, server_default="nominatim"), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    _ensure_index("ix_geocode_cache_input_address_normalized", "geocode_cache", ["input_address_normalized"], unique=True)

    if "route_cache" not in tables:
        op.create_table("route_cache", sa.Column("id", guid, primary_key=True), sa.Column("pickup_lat", sa.Numeric(10,7), nullable=False), sa.Column("pickup_lon", sa.Numeric(10,7), nullable=False), sa.Column("delivery_lat", sa.Numeric(10,7), nullable=False), sa.Column("delivery_lon", sa.Numeric(10,7), nullable=False), sa.Column("distance_meters", sa.Numeric(14,2), nullable=False), sa.Column("duration_seconds", sa.Integer(), nullable=False), sa.Column("route_geometry", json_type, nullable=False), sa.Column("provider", sa.String(32), nullable=False, server_default="osrm"), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    _ensure_index("ix_route_cache_coordinates", "route_cache", ["pickup_lat", "pickup_lon", "delivery_lat", "delivery_lon"], unique=True)

    if "rfq_route_audit" not in tables:
        op.create_table("rfq_route_audit", sa.Column("id", guid, primary_key=True), sa.Column("rfq_id", guid, sa.ForeignKey("rfq_records.id", ondelete="CASCADE"), nullable=False), sa.Column("action", sa.String(32), nullable=False), sa.Column("route_snapshot", json_type, nullable=False), sa.Column("actor", sa.String(128)), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    _ensure_index("ix_rfq_route_audit_rfq_id", "rfq_route_audit", ["rfq_id"])

    if "map_activity_audit" not in tables:
        op.create_table("map_activity_audit", sa.Column("id", guid, primary_key=True), sa.Column("tenant_id", sa.String(128), nullable=False), sa.Column("action", sa.String(32), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    _ensure_index("ix_map_activity_audit_tenant_id", "map_activity_audit", ["tenant_id"])


def _ensure_index(name, table, columns, unique=False):
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"] for index in inspector.get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=unique)


def downgrade():
    op.drop_index("ix_map_activity_audit_tenant_id", table_name="map_activity_audit"); op.drop_table("map_activity_audit")
    op.drop_index("ix_rfq_route_audit_rfq_id", table_name="rfq_route_audit"); op.drop_table("rfq_route_audit")
    op.drop_index("ix_route_cache_coordinates", table_name="route_cache"); op.drop_table("route_cache")
    op.drop_index("ix_geocode_cache_input_address_normalized", table_name="geocode_cache"); op.drop_table("geocode_cache")
    op.drop_index("ix_rfq_routes_rfq_id", table_name="rfq_routes"); op.drop_table("rfq_routes")
    op.drop_index("ix_rfq_records_tenant_id", table_name="rfq_records"); op.drop_column("rfq_records", "tenant_id")
