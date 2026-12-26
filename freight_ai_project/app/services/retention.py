"""Safe retention for closed RFQs and completed loads."""
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.operations import AgencySettings, CommunicationDraft, LoadRecord
from app.models.rfq import RFQDocument, RFQRecord
from email_extractor.models import EmailRecord

logger = logging.getLogger(__name__)


def purge_expired_data(db: Session, *, now: datetime | None = None, dry_run: bool = True) -> dict[str, int | bool]:
    """Preview or purge records only after they were explicitly closed and aged out.

    Active loads and reusable customer/pricing records are never retention targets.
    Dry run is the default so accidental callers cannot delete data.
    """
    now = now or datetime.now(timezone.utc)
    agency = db.query(AgencySettings).order_by(AgencySettings.updated_at.desc()).first()
    retention_days = agency.retention_days if agency else 365
    cutoff = now - timedelta(days=retention_days)

    closed_loads = db.query(LoadRecord).filter(
        LoadRecord.status == "POD_RECEIVED",
        LoadRecord.closed_at.isnot(None),
        LoadRecord.closed_at < cutoff,
    ).all()
    closed_load_ids = {load.id for load in closed_loads}
    active_load_query = db.query(LoadRecord.rfq_id).filter(LoadRecord.rfq_id.isnot(None))
    if closed_load_ids:
        active_load_query = active_load_query.filter(LoadRecord.id.notin_(closed_load_ids))
    linked_active_rfq_ids = {load.rfq_id for load in active_load_query.all()}

    closed_rfq_query = db.query(RFQRecord).filter(
        RFQRecord.closed_at.isnot(None),
        RFQRecord.closed_at < cutoff,
    )
    if linked_active_rfq_ids:
        closed_rfq_query = closed_rfq_query.filter(RFQRecord.id.notin_(linked_active_rfq_ids))
    closed_rfqs = closed_rfq_query.all()
    closed_rfq_ids = {rfq.id for rfq in closed_rfqs}

    source_email_ids = {rfq.source_email_id for rfq in closed_rfqs if rfq.source_email_id}
    reply_email_ids = {rfq.customer_reply_email_id for rfq in closed_rfqs if rfq.customer_reply_email_id}
    emails = []
    if source_email_ids or reply_email_ids:
        emails = db.query(EmailRecord).filter(EmailRecord.id.in_(source_email_ids | reply_email_ids)).all()

    document_ids = {rfq.document_id for rfq in closed_rfqs if rfq.document_id}
    documents = db.query(RFQDocument).filter(RFQDocument.id.in_(document_ids)).all() if document_ids else []
    # A document shared with any RFQ outside this closed set must be preserved.
    documents = [doc for doc in documents if not any(link.id not in closed_rfq_ids for link in doc.rfqs)]

    sent_drafts = db.query(CommunicationDraft).filter(
        CommunicationDraft.status == "SENT",
        CommunicationDraft.sent_at.isnot(None),
        CommunicationDraft.sent_at < cutoff,
    ).all()
    counts: dict[str, int | bool] = {
        "closed_rfqs": len(closed_rfqs),
        "completed_loads": len(closed_loads),
        "documents": len(documents),
        "closed_emails": len(emails),
        "sent_drafts": len(sent_drafts),
        "dry_run": dry_run,
        "deleted": False,
    }
    if dry_run:
        return counts

    file_paths: set[str] = set()
    for document in documents:
        if document.stored_path:
            file_paths.add(document.stored_path)
        db.delete(document)
    for rfq in closed_rfqs:
        db.delete(rfq)
    for load in closed_loads:
        if load.pod_path:
            file_paths.add(load.pod_path)
        db.delete(load)
    for email in emails:
        file_paths.update(item.file_path for item in email.attachments if item.file_path)
        db.delete(email)
    for draft in sent_drafts:
        db.delete(draft)
    db.commit()

    removed_files = 0
    for stored_path in file_paths:
        try:
            Path(stored_path).unlink(missing_ok=True)
            removed_files += 1
        except OSError:
            logger.exception("Could not remove expired upload %s", stored_path)
    counts["files"] = removed_files
    counts["dry_run"] = False
    counts["deleted"] = True
    return counts
