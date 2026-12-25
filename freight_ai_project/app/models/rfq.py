import uuid
from datetime import datetime
from sqlalchemy import (
    Column, String, Integer, Float, Boolean, Text, DateTime, ForeignKey, JSON
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy import Index
from sqlalchemy.orm import relationship
from app.database import Base

def generate_uuid() -> str:
    return str(uuid.uuid4())

def GUID_TYPE():
    """Cross-dialect GUID: PostgreSQL UUID, SQLite VARCHAR(36)"""
    return String(36).with_variant(PG_UUID(as_uuid=False), "postgresql")

class RFQDocument(Base):
    __tablename__ = "rfq_documents"

    id = Column(GUID_TYPE(), primary_key=True, default=generate_uuid, index=True)
    original_filename = Column(String(255), nullable=False)
    stored_path = Column(String(512), nullable=False)
    file_size_bytes = Column(Integer, nullable=False)
    mime_type = Column(String(100), nullable=True)
    file_hash_sha256 = Column(String(64), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    # Relationships
    rfqs = relationship("RFQRecord", back_populates="document", cascade="all, delete-orphan")


class RFQRecord(Base):
    __tablename__ = "rfq_records"
    __table_args__ = (Index("ix_rfq_dashboard_date_source", "is_rfq", "created_at", "source_type"),)

    id = Column(GUID_TYPE(), primary_key=True, default=generate_uuid, index=True)
    document_id = Column(GUID_TYPE(), ForeignKey("rfq_documents.id"), nullable=True, index=True)
    source_email_id = Column(String(36), ForeignKey("emails.id", ondelete="SET NULL"), nullable=True, unique=True, index=True)
    
    # Source & Classification
    source_type = Column(String(50), default="MANUAL_UPLOAD", nullable=False)  # MANUAL_UPLOAD or SHARED_INBOX
    is_rfq = Column(Boolean, default=True, nullable=False)
    rfq_classification = Column(String(100), default="SPOT_QUOTE", nullable=False)
    confidence_score = Column(Float, default=1.0, nullable=False)

    # Customer Details
    customer_name = Column(String(255), nullable=True)
    customer_email = Column(String(255), nullable=True, index=True)
    customer_phone = Column(String(50), nullable=True)
    phone_number = Column(String(50), nullable=True, index=True)
    customer_company = Column(String(255), nullable=True)
    # Tenant owner is assigned by authenticated ingestion/admin workflows.
    tenant_id = Column(String(128), nullable=True, index=True)

    # Location From Address (Origin / Pickup)
    from_address = Column(String(500), nullable=True)
    origin_city = Column(String(100), nullable=True)
    origin_state = Column(String(50), nullable=True)
    origin_zip = Column(String(20), nullable=True)
    origin_raw = Column(String(255), nullable=True)

    # Location To Address (Destination / Delivery)
    to_address = Column(String(500), nullable=True)
    destination_city = Column(String(100), nullable=True)
    destination_state = Column(String(50), nullable=True)
    destination_zip = Column(String(20), nullable=True)
    destination_raw = Column(String(255), nullable=True)

    # Schedule & Equipment
    pickup_date = Column(String(50), nullable=True)
    pickup_time_window = Column(String(100), nullable=True)
    delivery_date = Column(String(50), nullable=True)
    delivery_time_window = Column(String(100), nullable=True)
    equipment_type = Column(String(100), nullable=True)  # Dry Van, Reefer, Flatbed, etc.

    # Item Transport & Cargo Details
    item_transport = Column(String(255), nullable=True)
    commodity = Column(String(255), nullable=True)
    weight_lbs = Column(Float, nullable=True)
    weight = Column(Float, nullable=True)
    pallet_count = Column(Integer, nullable=True)
    dimensions = Column(String(100), nullable=True)
    special_requirements = Column(JSON, default=list, nullable=False)

    # Missing fields flag (Never guess; flag if missing)
    missing_fields = Column(JSON, default=list, nullable=False)

    # Evidence Map: field -> {value, snippet, source_location, confidence}
    evidence_map = Column(JSON, default=dict, nullable=False)

    # Raw extracted text
    raw_text = Column(Text, nullable=True)

    # Workflow & Quote
    status = Column(String(50), default="PENDING_REVIEW", nullable=False)  # PENDING_REVIEW, APPROVED, REJECTED, QUOTED
    draft_quote_amount = Column(Float, nullable=True)
    quote_breakdown = Column(JSON, default=dict, nullable=False)
    quote_currency = Column(String(10), default="USD", nullable=False)
    # Analytics facts are persisted at send time; null means historical data unavailable.
    customer_price_amount = Column(Float, nullable=True)
    carrier_cost_amount = Column(Float, nullable=True)
    quote_sent_at = Column(DateTime(timezone=True), nullable=True, index=True)
    customer_response_status = Column(String(32), default="NOT_SENT", nullable=False, index=True)
    customer_reply_email_id = Column(String(36), ForeignKey("emails.id", ondelete="SET NULL"), nullable=True)
    customer_replied_at = Column(DateTime(timezone=True), nullable=True)
    closed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    broker_notes = Column(Text, nullable=True)

    # Timestamps
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Relationships
    document = relationship("RFQDocument", back_populates="rfqs")
    source_email = relationship("EmailRecord", back_populates="rfq", foreign_keys=[source_email_id])
    customer_reply_email = relationship("EmailRecord", foreign_keys=[customer_reply_email_id])
    quotation_calculations = relationship("QuotationCalculation", back_populates="rfq", cascade="all, delete-orphan")
