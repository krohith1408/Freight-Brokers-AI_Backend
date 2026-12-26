"""Database models for Shared Truck Freight: Backend Logic (PDF Sections 1, 2, 3, 7)."""
import uuid
import secrets
from datetime import datetime
from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, text
)
from sqlalchemy.orm import relationship

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


class SharedTruckSettings(Base):
    __tablename__ = "shared_truck_settings"

    id = Column(Integer, primary_key=True, default=1)
    max_detour_km = Column(Float, default=30.0, nullable=False)
    max_empty_pickup_km = Column(Float, default=50.0, nullable=False)
    offer_expiry_seconds = Column(Integer, default=60, nullable=False)
    gps_max_age_seconds = Column(Integer, default=300, nullable=False)
    arrival_radius_meters = Column(Float, default=200.0, nullable=False)
    search_radius_km = Column(Float, default=50.0, nullable=False)
    wait_bonus_per_hour = Column(Float, default=50.0, nullable=False)
    avg_speed_kmh = Column(Float, default=55.0, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class LogisticsCompany(Base):
    """Fleet owner/operator that owns trucks offered to the shared-load pool."""
    __tablename__ = "logistics_companies"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    owner_user_id = Column(String(36), ForeignKey("agency_users.id", ondelete="SET NULL"), nullable=True, index=True)
    name = Column(String(255), nullable=False, index=True)
    registration_no = Column(String(100), nullable=True, unique=True)
    contact_name = Column(String(255), nullable=True)
    email = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    address = Column(String(500), nullable=True)
    status = Column(String(32), default="ONBOARDING", nullable=False, index=True)  # ONBOARDING, ACTIVE, SUSPENDED
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class TruckType(Base):
    """Reference directory of fleet/equipment configurations."""
    __tablename__ = "truck_types"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    code = Column(String(64), nullable=False, unique=True, index=True)
    name = Column(String(128), nullable=False)
    body_type = Column(String(64), nullable=False)
    wheel_count = Column(Integer, nullable=True)
    axle_count = Column(Integer, nullable=True)
    default_max_weight_kg = Column(Float, nullable=True)
    default_max_volume_m3 = Column(Float, nullable=True)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Truck(Base):
    __tablename__ = "trucks"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    reg_no = Column(String(64), nullable=False, unique=True, index=True)
    logistics_company_id = Column(String(36), ForeignKey("logistics_companies.id", ondelete="RESTRICT"), nullable=True, index=True)
    truck_type_id = Column(String(36), ForeignKey("truck_types.id", ondelete="SET NULL"), nullable=True, index=True)
    truck_type_code = Column(String(64), nullable=True, index=True)
    capacity_review_required = Column(Boolean, default=False, nullable=False)
    measured_payload_lb = Column(Float, nullable=True)
    measured_length_in = Column(Float, nullable=True)
    measured_width_in = Column(Float, nullable=True)
    measured_height_in = Column(Float, nullable=True)
    measured_door_width_in = Column(Float, nullable=True)
    measured_door_height_in = Column(Float, nullable=True)
    measured_bulk_cuft = Column(Float, nullable=True)
    tank_compartments_gal = Column(JSON, nullable=True)
    last_product = Column(String(128), nullable=True)
    cleaning_recorded = Column(Boolean, default=False, nullable=False)
    body_type = Column(String(64), nullable=False)  # DRY_VAN, REEFER, FLATBED, BOX_TRUCK, TANKER
    max_weight_kg = Column(Float, nullable=False)
    max_volume_m3 = Column(Float, nullable=False)
    cost_per_km = Column(Float, nullable=False)
    load_kg = Column(Float, default=0.0, nullable=False)
    load_m3 = Column(Float, default=0.0, nullable=False)
    current_lat = Column(Float, nullable=True)
    current_lng = Column(Float, nullable=True)
    last_gps_at = Column(DateTime, nullable=True)
    breakdown_lat = Column(Float, nullable=True)
    breakdown_lng = Column(Float, nullable=True)
    breakdown_at = Column(DateTime, nullable=True)
    documents_valid = Column(Boolean, default=True, nullable=False)
    status = Column(String(32), default="IDLE", nullable=False, index=True)  # OFFLINE, IDLE, ON_TRIP, BREAKDOWN
    lifecycle_status = Column(String(32), default="ONBOARDING", nullable=False, index=True)  # ONBOARDING, READY_TO_LOAD, UNDER_REPAIR, REPAIRED
    version = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Driver(Base):
    __tablename__ = "drivers"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    owner_user_id = Column(String(36), ForeignKey("agency_users.id", ondelete="SET NULL"), nullable=True, index=True)
    name = Column(String(255), nullable=False)
    phone = Column(String(50), nullable=False)
    licence_no = Column(String(100), nullable=False)
    licence_expiry = Column(String(32), nullable=False)  # YYYY-MM-DD
    email = Column(String(255), nullable=True, index=True)
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="SET NULL"), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class TruckDriverAssignment(Base):
    """Auditable truck/driver pairing history; Driver.truck_id remains the current shortcut."""
    __tablename__ = "truck_driver_assignments"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False, index=True)
    driver_id = Column(String(36), ForeignKey("drivers.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(24), default="ACTIVE", nullable=False, index=True)  # ACTIVE, ENDED
    assigned_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    ended_at = Column(DateTime, nullable=True)


class SharedCustomer(Base):
    __tablename__ = "shared_customers"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    owner_user_id = Column(String(36), ForeignKey("agency_users.id", ondelete="SET NULL"), nullable=True, index=True)
    name = Column(String(255), nullable=False)
    phone = Column(String(50), nullable=False)
    address = Column(String(500), nullable=True)
    gst_no = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class TruckCustomerAssignment(Base):
    """Customer/order assignment created when a shared-load offer is accepted."""
    __tablename__ = "truck_customer_assignments"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = Column(String(36), ForeignKey("shared_customers.id", ondelete="CASCADE"), nullable=False, index=True)
    booking_id = Column(String(36), ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    status = Column(String(24), default="ACTIVE", nullable=False, index=True)  # ACTIVE, COMPLETED, CANCELLED
    assigned_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    ended_at = Column(DateTime, nullable=True)


class Booking(Base):
    __tablename__ = "bookings"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    customer_id = Column(String(36), ForeignKey("shared_customers.id", ondelete="CASCADE"), nullable=False, index=True)
    pickup_lat = Column(Float, nullable=False)
    pickup_lng = Column(Float, nullable=False)
    drop_lat = Column(Float, nullable=False)
    drop_lng = Column(Float, nullable=False)
    weight_kg = Column(Float, nullable=False)
    volume_m3 = Column(Float, nullable=False)
    material_type = Column(String(64), nullable=False)  # FOOD, FROZEN, CHEMICAL, GENERAL, MACHINERY
    allow_sharing = Column(Boolean, default=True, server_default=text("true"), nullable=False)
    weight_lb = Column(Float, nullable=True)
    cargo_kind = Column(String(16), nullable=True)
    pieces = Column(Integer, nullable=True)
    piece_length_in = Column(Float, nullable=True)
    piece_width_in = Column(Float, nullable=True)
    piece_height_in = Column(Float, nullable=True)
    stackable = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    gallons = Column(Float, nullable=True)
    bulk_cuft = Column(Float, nullable=True)
    product = Column(String(128), nullable=True)
    capacity_review_required = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    price = Column(Float, nullable=False)
    ready_at = Column(DateTime, nullable=False)
    deliver_by = Column(DateTime, nullable=False)
    status = Column(String(32), default="NEW", nullable=False, index=True)  # NEW, WAITING, OFFERED, ASSIGNED, PICKED_UP, DELIVERED, CANCELLED, EXPIRED
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="SET NULL"), nullable=True, index=True)
    pickup_otp = Column(String(16), default=_otp, nullable=False)
    drop_otp = Column(String(16), default=_otp, nullable=False)
    pickup_otp_attempts = Column(Integer, default=0, server_default=text("0"), nullable=False)
    drop_otp_attempts = Column(Integer, default=0, server_default=text("0"), nullable=False)
    pickup_otp_sent_at = Column(DateTime, nullable=True)
    drop_otp_sent_at = Column(DateTime, nullable=True)
    transfer_handover_code = Column(String(16), nullable=True)
    transfer_handover_attempts = Column(Integer, default=0, server_default=text("0"), nullable=False)
    transfer_handover_photo = Column(String(512), nullable=True)
    transfer_from_truck_id = Column(String(36), nullable=True)
    transfer_to_truck_id = Column(String(36), nullable=True)
    transfer_code_expires_at = Column(DateTime, nullable=True)
    transfer_code_sent_at = Column(DateTime, nullable=True)
    transfer_code_window_start = Column(DateTime, nullable=True)
    transfer_code_hourly_count = Column(Integer, default=0, server_default=text("0"), nullable=False)
    actual_weight_kg = Column(Float, nullable=True)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        Index(
            "ix_one_active_trip_per_truck",
            "truck_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
            sqlite_where=text("status = 'ACTIVE'"),
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False, index=True)
    driver_id = Column(String(36), ForeignKey("drivers.id", ondelete="SET NULL"), nullable=True, index=True)
    status = Column(String(32), default="ACTIVE", nullable=False, index=True)  # ACTIVE, COMPLETED, CANCELLED
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    ended_at = Column(DateTime, nullable=True)

    stops = relationship("Stop", back_populates="trip", cascade="all, delete-orphan", order_by="Stop.seq")


class Stop(Base):
    __tablename__ = "stops"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    trip_id = Column(String(36), ForeignKey("trips.id", ondelete="CASCADE"), nullable=False, index=True)
    booking_id = Column(String(36), ForeignKey("bookings.id", ondelete="SET NULL"), nullable=True, index=True)
    type = Column(String(16), nullable=False)  # PICKUP, DROP, END
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    seq = Column(Integer, nullable=False)
    status = Column(String(24), default="PENDING", nullable=False)  # PENDING, ARRIVED, DONE, CANCELLED
    eta = Column(DateTime, nullable=True)
    ready_at = Column(DateTime, nullable=True)
    deliver_by = Column(DateTime, nullable=True)
    weight_kg = Column(Float, default=0.0, nullable=False)
    volume_m3 = Column(Float, default=0.0, nullable=False)
    service_time_min = Column(Integer, default=15, nullable=False)
    proof_photo = Column(String(512), nullable=True)

    trip = relationship("Trip", back_populates="stops")


class TruckLocation(Base):
    __tablename__ = "truck_locations"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False, index=True)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    speed = Column(Float, default=0.0, nullable=False)
    recorded_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        Index("ix_one_pending_offer_per_truck", "truck_id", unique=True, postgresql_where=text("status = 'PENDING'"), sqlite_where=text("status = 'PENDING'")),
        Index("ix_one_pending_offer_per_booking", "booking_id", unique=True, postgresql_where=text("status = 'PENDING'"), sqlite_where=text("status = 'PENDING'")),
    )

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    booking_id = Column(String(36), ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True)
    truck_id = Column(String(36), ForeignKey("trucks.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(24), default="PENDING", nullable=False, index=True)  # PENDING, ACCEPTED, REJECTED, EXPIRED
    expires_at = Column(DateTime, nullable=False)
    proposed_stops = Column(JSON, default=list, nullable=False)
    extra_km = Column(Float, default=0.0, nullable=False)
    extra_time_min = Column(Float, default=0.0, nullable=False)
    profit = Column(Float, default=0.0, nullable=False)
    truck_version = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
