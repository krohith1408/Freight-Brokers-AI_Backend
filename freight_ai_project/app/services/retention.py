"""Scheduled deletion of expired operational records and their uploaded files."""
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.operations import (
    AgencySettings, CommunicationDraft, CustomerContact, CustomerFeedback,
    CustomerPricingRule, LaneRateHistory, LeadCapture, LoadRecord, PilotOnboarding,
)
from app.models.rfq import RFQDocument, RFQRecord
from email_extractor.models import EmailRecord

logger = logging.getLogger(__name__)


def purge_expired_data(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """Delete records older than the configured agency retention window."""
    now = now or datetime.utcnow()
    agency = db.query(AgencySettings).order_by(AgencySettings.updated_at.desc()).first()
    retention_days = agency.retention_days if agency else 365
    cutoff = now - timedelta(days=retention_days)
    file_paths: set[str] = set()

    old_rfqs = db.query(RFQRecord).filter(RFQRecord.created_at < cutoff).all()
    for rfq in old_rfqs:
        if rfq.document and rfq.document.stored_path:
            file_paths.add(rfq.document.stored_path)
        db.delete(rfq)

    # Also remove expired uploaded documents that no longer have an RFQ.
    old_documents = (
        db.query(RFQDocument)
        .filter(RFQDocument.created_at < cutoff, ~RFQDocument.rfqs.any())
        .all()
    )
    for document in old_documents:
        if document.stored_path:
            file_paths.add(document.stored_path)
        db.delete(document)

    aware_cutoff = cutoff.replace(tzinfo=timezone.utc)
    old_emails = db.query(EmailRecord).filter(
        EmailRecord.created_at < aware_cutoff,
        ~EmailRecord.rfq.has(),
        ~db.query(RFQRecord.id).filter(RFQRecord.customer_reply_email_id == EmailRecord.id).exists(),
    ).all()
    for email in old_emails:
        file_paths.update(a.file_path for a in email.attachments if a.file_path)
        db.delete(email)

    old_loads = db.query(LoadRecord).filter(LoadRecord.created_at < cutoff).all()
    for load in old_loads:
        if load.pod_path:
            file_paths.add(load.pod_path)
        db.delete(load)

    old_rules = db.query(CustomerPricingRule).filter(CustomerPricingRule.created_at < cutoff).all()
    old_rule_ids = [rule.id for rule in old_rules]
    if old_rule_ids:
        db.query(CustomerContact).filter(CustomerContact.customer_rule_id.in_(old_rule_ids)).delete(synchronize_session=False)
    for rule in old_rules:
        db.delete(rule)

    draft_count = db.query(CommunicationDraft).filter(CommunicationDraft.created_at < cutoff).delete(synchronize_session=False)
    contact_count = db.query(CustomerContact).filter(CustomerContact.created_at < cutoff).delete(synchronize_session=False)
    rate_count = db.query(LaneRateHistory).filter(LaneRateHistory.created_at < cutoff).delete(synchronize_session=False)
    lead_count = db.query(LeadCapture).filter(LeadCapture.created_at < cutoff).delete(synchronize_session=False)
    pilot_count = db.query(PilotOnboarding).filter(PilotOnboarding.created_at < cutoff).delete(synchronize_session=False)
    feedback_count = db.query(CustomerFeedback).filter(CustomerFeedback.created_at < cutoff).delete(synchronize_session=False)
    counts = {
        "rfqs": len(old_rfqs),
        "documents": len(old_documents),
        "emails": len(old_emails),
        "loads": len(old_loads),
        "communication_drafts": draft_count,
        "customer_contacts": contact_count,
        "customer_rules": len(old_rules),
        "lane_rates": rate_count,
        "leads": lead_count,
        "pilot_onboardings": pilot_count,
        "feedback": feedback_count,
    }
    db.commit()

    removed_files = 0
    for stored_path in file_paths:
        try:
            Path(stored_path).unlink(missing_ok=True)
            removed_files += 1
        except OSError:
            logger.exception("Could not remove expired upload %s", stored_path)
    counts["files"] = removed_files
    return counts
