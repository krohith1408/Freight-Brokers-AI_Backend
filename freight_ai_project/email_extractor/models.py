"""Persistent mailbox records; credentials are intentionally not modeled here."""
import uuid
from datetime import datetime
from sqlalchemy import Column, DateTime, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint, Index
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON
from sqlalchemy.orm import relationship
from app.database import Base

json_type = JSON().with_variant(JSONB, "postgresql")

def _uuid():
    return str(uuid.uuid4())

def _rfq_uuid_type():
    """Match rfq_records.id: PostgreSQL UUID and SQLite VARCHAR(36)."""
    return String(36).with_variant(PG_UUID(as_uuid=False), "postgresql")

class EmailRecord(Base):
    __tablename__ = "emails"
    __table_args__ = (
        UniqueConstraint("account_email", "folder", "uid", name="uq_email_account_folder_uid"),
        UniqueConstraint("account_email", "folder", "message_id", name="uq_email_account_folder_message"),
        Index("ix_emails_message_id", "message_id"),
    )
    id = Column(String(36), primary_key=True, default=_uuid)
    account_email = Column(String(320), nullable=False, index=True)
    uid = Column(String(64), nullable=False)
    message_id = Column(String(998))
    sender_name = Column(String(255))
    sender_email = Column(String(320))
    recipient_email = Column(json_type, nullable=False, default=list)
    cc = Column(json_type, nullable=False, default=list)
    bcc = Column(json_type, nullable=False, default=list)
    subject = Column(Text)
    body_text = Column(Text)
    body_html = Column(Text)
    received_at = Column(DateTime(timezone=True))
    sent_at = Column(DateTime(timezone=True))
    folder = Column(String(255), nullable=False, default="INBOX")
    is_read = Column(Integer, nullable=False, default=0)
    attachment_count = Column(Integer, nullable=False, default=0)
    raw_headers = Column(json_type, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    attachments = relationship("EmailAttachment", back_populates="email", cascade="all, delete-orphan")
    extraction = relationship("ExtractedEmailData", back_populates="email", uselist=False, cascade="all, delete-orphan")
    rfq = relationship(
        "RFQRecord", back_populates="source_email", uselist=False,
        foreign_keys="RFQRecord.source_email_id",
    )

class EmailAttachment(Base):
    __tablename__ = "email_attachments"
    id = Column(String(36), primary_key=True, default=_uuid)
    email_id = Column(String(36), ForeignKey("emails.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = Column(String(512), nullable=False)
    stored_filename = Column(String(255), nullable=False)
    file_path = Column(String(1024), nullable=False)
    mime_type = Column(String(255))
    file_size = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    email = relationship("EmailRecord", back_populates="attachments")

class ExtractedEmailData(Base):
    __tablename__ = "extracted_email_data"
    id = Column(String(36), primary_key=True, default=_uuid)
    email_id = Column(String(36), ForeignKey("emails.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    extracted_fields = Column(json_type, nullable=False, default=dict)
    extraction_status = Column(String(32), nullable=False, default="complete")
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    email = relationship("EmailRecord", back_populates="extraction")

class EmailSyncState(Base):
    __tablename__ = "email_sync_state"
    id = Column(Integer, primary_key=True, autoincrement=True)
    account_email = Column(String(320), nullable=False)
    folder = Column(String(255), nullable=False)
    last_uid = Column(String(64), nullable=False, default="0")
    last_synced_at = Column(DateTime(timezone=True))
    last_error = Column(Text)
    __table_args__ = (UniqueConstraint("account_email", "folder", name="uq_sync_account_folder"),)


class ExtractionDraft(Base):
    """Broker-reviewed local NLP draft; linked to the existing RFQ row."""
    __tablename__ = "nlp_extraction_drafts"
    id = Column(String(36), primary_key=True, default=_uuid)
    rfq_id = Column(_rfq_uuid_type(), ForeignKey("rfq_records.id", ondelete="CASCADE"), nullable=False, index=True)
    tenant_id = Column(String(128), nullable=False, index=True)
    subject = Column(Text)
    sender = Column(String(512))
    message_id = Column(String(998))
    original_date_header = Column(String(512))
    parsed_message_at = Column(DateTime(timezone=True))
    received_at = Column(DateTime(timezone=True))
    body_text = Column(Text, nullable=False)
    original_eml = Column(LargeBinary)
    attachment_metadata = Column(json_type, nullable=False, default=list)
    source_segments = Column(json_type, nullable=False, default=dict)
    extraction = Column(json_type, nullable=False, default=dict)
    review_version = Column(Integer, nullable=False, default=1)
    confirmed_version = Column(Integer)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class ExtractionReviewAudit(Base):
    __tablename__ = "nlp_extraction_review_audit"
    id = Column(String(36), primary_key=True, default=_uuid)
    draft_id = Column(String(36), ForeignKey("nlp_extraction_drafts.id", ondelete="CASCADE"), nullable=False, index=True)
    field_name = Column(String(64), nullable=False)
    old_value = Column(json_type)
    new_value = Column(json_type)
    user_id = Column(String(128), nullable=False)
    review_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
