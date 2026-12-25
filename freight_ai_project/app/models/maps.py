import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship
from app.database import Base
from app.models.rfq import GUID_TYPE
from sqlalchemy import JSON

json_type = JSON().with_variant(JSONB, "postgresql")
def _uuid(): return str(uuid.uuid4())
def _now(): return datetime.now(timezone.utc)

class RFQRoute(Base):
    __tablename__ = "rfq_routes"
    __table_args__ = (Index("ix_rfq_routes_rfq_id", "rfq_id"),)
    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    rfq_id = Column(GUID_TYPE(), ForeignKey("rfq_records.id", ondelete="CASCADE"), nullable=False, unique=True)
    pickup_label = Column(Text, nullable=False)
    pickup_lat = Column(Numeric(10, 7), nullable=False); pickup_lon = Column(Numeric(10, 7), nullable=False)
    delivery_label = Column(Text, nullable=False)
    delivery_lat = Column(Numeric(10, 7), nullable=False); delivery_lon = Column(Numeric(10, 7), nullable=False)
    distance_meters = Column(Numeric(14, 2), nullable=False); distance_miles = Column(Numeric(12, 2), nullable=False)
    distance_km = Column(Numeric(12, 2), nullable=False); duration_seconds = Column(Integer, nullable=False)
    duration_minutes = Column(Integer, nullable=False); route_geometry = Column(json_type, nullable=False)
    route_provider = Column(String(32), nullable=False, default="osrm")
    geocode_provider = Column(String(32), nullable=False, default="nominatim")
    calculated_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

class GeocodeCache(Base):
    __tablename__ = "geocode_cache"
    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    input_address_normalized = Column(Text, nullable=False, unique=True, index=True)
    label = Column(Text, nullable=False); lat = Column(Numeric(10, 7), nullable=False); lon = Column(Numeric(10, 7), nullable=False)
    provider = Column(String(32), nullable=False, default="nominatim")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

class RouteCache(Base):
    __tablename__ = "route_cache"
    __table_args__ = (Index("ix_route_cache_coordinates", "pickup_lat", "pickup_lon", "delivery_lat", "delivery_lon", unique=True),)
    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    pickup_lat = Column(Numeric(10, 7), nullable=False); pickup_lon = Column(Numeric(10, 7), nullable=False)
    delivery_lat = Column(Numeric(10, 7), nullable=False); delivery_lon = Column(Numeric(10, 7), nullable=False)
    distance_meters = Column(Numeric(14, 2), nullable=False); duration_seconds = Column(Integer, nullable=False)
    route_geometry = Column(json_type, nullable=False); provider = Column(String(32), nullable=False, default="osrm")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

class RFQRouteAudit(Base):
    __tablename__ = "rfq_route_audit"
    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    rfq_id = Column(GUID_TYPE(), ForeignKey("rfq_records.id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String(32), nullable=False)
    route_snapshot = Column(json_type, nullable=False)
    actor = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

class MapActivityAudit(Base):
    """Audits standalone map work without retaining submitted addresses or coordinates."""
    __tablename__ = "map_activity_audit"
    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    tenant_id = Column(String(128), nullable=False, index=True)
    action = Column(String(32), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
