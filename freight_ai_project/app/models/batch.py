"""Database models for async bulk CSV batches and transactional email outbox."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class BulkBatch(Base):
    __tablename__ = "bulk_batches"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    filename = Column(String(255), nullable=False)
    stored_path = Column(String(512), nullable=False)
    recipient_email_override = Column(String(255), nullable=True)
    auto_send = Column(Boolean, default=False, nullable=False)
    status = Column(String(32), default="QUEUED", nullable=False, index=True)  # QUEUED, PROCESSING, COMPLETED, FAILED
    total_rows = Column(Integer, default=0, nullable=False)
    processed_rows = Column(Integer, default=0, nullable=False)
    sent_count = Column(Integer, default=0, nullable=False)
    failed_count = Column(Integer, default=0, nullable=False)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class EmailOutbox(Base):
    """Transactional outbox: saved in DB before publishing to RabbitMQ so no quote is lost or duplicated."""
    __tablename__ = "email_outbox"
    __table_args__ = (
        Index("ix_email_outbox_status_created", "status", "created_at"),
    )

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    idempotency_key = Column(String(128), nullable=False, unique=True, index=True)
    batch_id = Column(String(36), nullable=True, index=True)
    quotation_id = Column(String(36), nullable=False, index=True)
    rfq_id = Column(String(36), nullable=False, index=True)
    recipient_email = Column(String(255), nullable=False)
    status = Column(String(24), default="PENDING", nullable=False, index=True)  # PENDING, PUBLISHED, SENT, FAILED
    attempts = Column(Integer, default=0, nullable=False)
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
    sent_at = Column(DateTime(timezone=True), nullable=True)
