import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, JSON, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.database import Base
from app.models.rfq import GUID_TYPE

json_type = JSON().with_variant(JSONB, "postgresql")


def _uuid():
    return str(uuid.uuid4())


class QuotationCalculation(Base):
    """Immutable calculation snapshots with review/send state on each version."""
    __tablename__ = "quotation_calculations"
    __table_args__ = (
        Index("ix_quotation_calculations_rfq_created", "rfq_id", "created_at"),
        Index("ix_quotation_calculations_status", "status"),
    )

    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    rfq_id = Column(GUID_TYPE(), ForeignKey("rfq_records.id", ondelete="CASCADE"), nullable=False, index=True)
    parent_calculation_id = Column(GUID_TYPE(), ForeignKey("quotation_calculations.id", ondelete="SET NULL"), nullable=True)
    calculation_version = Column(String(32), nullable=False)
    status = Column(String(32), nullable=False, default="PENDING_REVIEW")
    input_snapshot = Column(json_type, nullable=False, default=dict)
    result = Column(json_type, nullable=False, default=dict)
    recommended_amount = Column(Numeric(12, 2), nullable=True)
    approved_amount = Column(Numeric(12, 2), nullable=True)
    carrier_cost_amount = Column(Numeric(12, 2), nullable=True)
    currency = Column(String(3), nullable=False, default="USD")
    broker_notes = Column(Text, nullable=True)
    automatic_send = Column(Boolean, nullable=False, default=False)
    approval_hash = Column(String(64), nullable=True, index=True)
    outbound_message_id = Column(String(998), nullable=True)
    delivery_error = Column(Text, nullable=True)
    calculated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    rfq = relationship("RFQRecord", back_populates="quotation_calculations")
    audit_logs = relationship("QuotationAuditLog", back_populates="quotation", cascade="all, delete-orphan")


class QuotationAuditLog(Base):
    __tablename__ = "quotation_audit_logs"
    __table_args__ = (Index("ix_quotation_audit_logs_quotation_created", "quotation_id", "created_at"),)

    id = Column(GUID_TYPE(), primary_key=True, default=_uuid)
    quotation_id = Column(GUID_TYPE(), ForeignKey("quotation_calculations.id", ondelete="CASCADE"), nullable=False)
    action = Column(String(32), nullable=False)
    details = Column(json_type, nullable=False, default=dict)
    actor = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)

    quotation = relationship("QuotationCalculation", back_populates="audit_logs")
