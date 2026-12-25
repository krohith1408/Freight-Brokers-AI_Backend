"""Database models for MVP P0 operations: Carriers, Loads, Rate History, Rules, Drafts, and Agency RBAC."""
import uuid
from datetime import datetime
from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
)
from sqlalchemy.orm import relationship

from app.database import Base
from app.models.rfq import GUID_TYPE


def _uuid() -> str:
    return str(uuid.uuid4())


class CarrierRecord(Base):
    __tablename__ = "carriers"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    name = Column(String(255), nullable=False)
    mc_number = Column(String(64), nullable=False, index=True)
    dot_number = Column(String(64), nullable=True, index=True)
    email = Column(String(255), nullable=True)
    phone = Column(String(50), nullable=True)
    verification_status = Column(String(32), default="UNVERIFIED", nullable=False)  # UNVERIFIED, VERIFIED, REJECTED
    fmcsa_checked_at = Column(DateTime, nullable=True)
    fmcsa_notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class LoadRecord(Base):
    __tablename__ = "loads"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    rfq_id = Column(GUID_TYPE(), ForeignKey("rfq_records.id", ondelete="SET NULL"), nullable=True, index=True)
    quotation_id = Column(GUID_TYPE(), ForeignKey("quotation_calculations.id", ondelete="SET NULL"), nullable=True, index=True)
    carrier_id = Column(String(36), ForeignKey("carriers.id", ondelete="SET NULL"), nullable=True, index=True)
    status = Column(String(32), default="DRAFT", nullable=False, index=True)  # DRAFT, TENDERED, DISPATCHED, IN_TRANSIT, DELIVERED, POD_RECEIVED, EXCEPTION
    closed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    origin = Column(String(255), nullable=True)
    destination = Column(String(255), nullable=True)
    pickup_date = Column(String(50), nullable=True)
    delivery_date = Column(String(50), nullable=True)
    equipment_type = Column(String(100), nullable=True)
    commodity = Column(String(255), nullable=True)
    weight_lbs = Column(Float, nullable=True)
    customer_rate = Column(Float, nullable=True)
    carrier_rate = Column(Float, nullable=True)
    currency = Column(String(10), default="USD", nullable=False)
    pod_filename = Column(String(255), nullable=True)
    pod_path = Column(String(512), nullable=True)
    pod_mismatch_flag = Column(Boolean, default=False, nullable=False)
    pod_notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    activities = relationship("LoadActivityLog", back_populates="load", cascade="all, delete-orphan")


class LoadActivityLog(Base):
    __tablename__ = "load_activity_logs"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    load_id = Column(String(36), ForeignKey("loads.id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String(64), nullable=False)
    actor = Column(String(100), default="system", nullable=False)
    details = Column(JSON, default=dict, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    load = relationship("LoadRecord", back_populates="activities")


class LaneRateHistory(Base):
    __tablename__ = "lane_rate_history"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    origin_zip = Column(String(20), nullable=True, index=True)
    destination_zip = Column(String(20), nullable=True, index=True)
    origin_city = Column(String(100), nullable=True)
    origin_state = Column(String(50), nullable=True)
    destination_city = Column(String(100), nullable=True)
    destination_state = Column(String(50), nullable=True)
    equipment_type = Column(String(100), nullable=False)
    carrier_cost = Column(Float, nullable=False)
    customer_rate = Column(Float, nullable=False)
    effective_date = Column(String(50), nullable=True)
    source = Column(String(100), default="CSV_IMPORT", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CustomerPricingRule(Base):
    __tablename__ = "customer_pricing_rules"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    customer_email = Column(String(255), nullable=False, unique=True, index=True)
    company_name = Column(String(255), nullable=True)
    min_margin_percent = Column(Float, default=8.0, nullable=False)
    default_markup_percent = Column(Float, default=12.0, nullable=False)
    quote_expiry_hours = Column(Integer, default=48, nullable=False)
    email_template = Column(Text, nullable=True)
    assumptions_text = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CustomerContact(Base):
    __tablename__ = "customer_contacts"
    __table_args__ = (UniqueConstraint("customer_rule_id", "email", name="uq_customer_contact_rule_email"),)

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    customer_rule_id = Column(String(36), ForeignKey("customer_pricing_rules.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False)
    phone = Column(String(50), nullable=True)
    title = Column(String(100), nullable=True)
    is_primary = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CommunicationDraft(Base):
    __tablename__ = "communication_drafts"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    rfq_id = Column(GUID_TYPE(), ForeignKey("rfq_records.id", ondelete="SET NULL"), nullable=True, index=True)
    load_id = Column(String(36), ForeignKey("loads.id", ondelete="SET NULL"), nullable=True, index=True)
    draft_type = Column(String(32), nullable=False)  # FOLLOW_UP, CUSTOMER_STATUS, CARRIER_OUTREACH, ESCALATION
    recipient_email = Column(String(255), nullable=True)
    subject = Column(String(255), nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String(32), default="DRAFT", nullable=False)  # DRAFT, APPROVED, SENT
    exception_reason = Column(String(255), nullable=True)
    assigned_owner = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    sent_at = Column(DateTime, nullable=True)


class AgencySettings(Base):
    __tablename__ = "agency_settings"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    company_name = Column(String(255), default="FreightIQ Brokerage", nullable=False)
    retention_days = Column(Integer, default=365, nullable=False)
    min_margin_percent = Column(Float, default=8.0, nullable=False)
    default_quote_expiry_hours = Column(Integer, default=48, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AgencyUser(Base):
    __tablename__ = "agency_users"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    email = Column(String(255), nullable=False, unique=True, index=True)
    name = Column(String(255), nullable=False)
    role = Column(String(32), default="BROKER", nullable=False)  # ADMIN, BROKER, VIEWER
    credential_hash = Column(String(64), nullable=True, unique=True, index=True)
    credential_expires_at = Column(DateTime(timezone=True), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class LeadCapture(Base):
    __tablename__ = "lead_captures"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    name = Column(String(255), nullable=False)
    email = Column(String(255), nullable=False, index=True)
    company = Column(String(255), nullable=True)
    source = Column(String(100), default="website", nullable=False)
    referral_code = Column(String(100), nullable=True)
    consent_given = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class PilotOnboarding(Base):
    __tablename__ = "pilot_onboardings"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    company_name = Column(String(255), nullable=False)
    contact_email = Column(String(255), nullable=False)
    baseline_rfqs_per_month = Column(Integer, default=0, nullable=False)
    baseline_minutes_per_rfq = Column(Float, default=15.0, nullable=False)
    success_criteria = Column(Text, nullable=True)
    status = Column(String(32), default="ACTIVE", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CustomerFeedback(Base):
    __tablename__ = "customer_feedback"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    task_name = Column(String(100), nullable=False)
    release_version = Column(String(50), default="MVP-1.0", nullable=False)
    rating = Column(Integer, nullable=False)
    comments = Column(Text, nullable=True)
    submitted_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
