"""Background tasks for customer mail delivery and reply ingestion."""
import base64
from datetime import datetime, timezone

from app.config import settings
from app.database import SessionLocal
from app.models.operations import CommunicationDraft
from app.models.quotation import QuotationCalculation
from app.models.rfq import RFQRecord
from email_extractor.models import EmailRecord
from email_extractor.services.background_sync import sync_configured_folders
from email_extractor.services.smtp_service import MailSendError, send_email
from email_queue.celery_app import celery_app


@celery_app.task(name="email_queue.sync_customer_replies")
def sync_customer_replies():
    """Use existing UID/thread matching logic to ingest customer replies."""
    return sync_configured_folders()


@celery_app.task(
    bind=True, name="email_queue.send_outbound_email", autoretry_for=(MailSendError,),
    retry_backoff=True, retry_backoff_max=300, retry_jitter=True, max_retries=5,
)
def send_outbound_email(self, recipients, subject, body, html, cc, bcc, attachments, message_id):
    decoded = [
        {"filename": a["filename"], "mime_type": a["mime_type"],
         "content": base64.b64decode(a["content_base64"], validate=True)}
        for a in attachments
    ]
    receipt = send_email(
        recipients, subject, body, html=html, cc=cc, bcc=bcc,
        attachments=decoded, message_id=message_id,
    )
    with SessionLocal() as db:
        row = EmailRecord(
            account_email=settings.EMAIL_ADDRESS,
            uid=f"outbound:{receipt['message_id']}", message_id=receipt["message_id"],
            sender_email=settings.EMAIL_ADDRESS, recipient_email=recipients,
            cc=cc, bcc=bcc, subject=subject, body_text=body, body_html=html,
            sent_at=datetime.now(timezone.utc), folder="Sent", is_read=1,
            attachment_count=len(decoded),
        )
        db.add(row)
        db.commit()
        return {**receipt, "email_id": row.id}


@celery_app.task(
    bind=True, name="email_queue.deliver_quotation", autoretry_for=(MailSendError,),
    retry_backoff=True, retry_backoff_max=300, retry_jitter=True, max_retries=5,
)
def deliver_quotation(self, quotation_id: str, rfq_id: str):
    """Deliver a reviewed quotation in a worker and persist SMTP delivery state."""
    from app.services.quotation_automation import deliver_approved_quotation

    with SessionLocal() as db:
        quote = db.query(QuotationCalculation).filter_by(id=quotation_id).with_for_update().first()
        rfq = db.query(RFQRecord).filter_by(id=rfq_id).first()
        if not quote or not rfq:
            return {"sent": False, "reason": "quotation_or_rfq_missing"}
        if quote.status == "SENT":
            return {"sent": True, "already_sent": True}
        if quote.status not in {"QUEUED", "APPROVED"}:
            return {"sent": False, "reason": "quotation_not_approved", "status": quote.status}
        quote.status = "APPROVED"
        db.commit()
        return deliver_approved_quotation(db, quote, rfq)


@celery_app.task(
    bind=True, name="email_queue.send_communication_draft", autoretry_for=(MailSendError,),
    retry_backoff=True, retry_backoff_max=300, retry_jitter=True, max_retries=5,
)
def send_communication_draft(self, draft_id: str):
    with SessionLocal() as db:
        draft = db.query(CommunicationDraft).filter_by(id=draft_id).with_for_update().first()
        if not draft:
            return {"sent": False, "reason": "draft_missing"}
        if draft.status == "SENT":
            return {"sent": True, "already_sent": True}
        if draft.status not in {"QUEUED", "APPROVED"}:
            return {"sent": False, "reason": "draft_not_queued", "status": draft.status}
        send_email([draft.recipient_email], draft.subject, draft.body)
        draft.status = "SENT"
        draft.sent_at = datetime.now(timezone.utc)
        db.commit()
        return {"sent": True, "draft_id": draft.id}


@celery_app.task(bind=True, name="email_queue.send_rfq_quote", max_retries=5)
def send_rfq_quote(self, rfq_id, recipient, subject, body, in_reply_to, message_id, amount, breakdown):
    """Send the legacy customer quote email and record reply-tracking status."""
    with SessionLocal() as db:
        rfq = db.query(RFQRecord).filter_by(id=rfq_id).with_for_update().first()
        if not rfq:
            return {"sent": False, "reason": "rfq_missing"}
        if rfq.customer_response_status == "AWAITING_REPLY":
            return {"sent": True, "already_sent": True}
        if rfq.customer_response_status not in {"SEND_QUEUED", "NOT_SENT", "FAILED"}:
            return {"sent": False, "reason": "rfq_not_queued", "status": rfq.customer_response_status}
        from app.services.quotation_automation import quote_approval_hash
        approved_hash = (rfq.quote_breakdown or {}).get("approval_hash")
        expected_hash = quote_approval_hash(rfq, amount, breakdown.get("carrier_cost_total"))
        if rfq.status != "APPROVED" or not approved_hash or approved_hash != expected_hash:
            rfq.customer_response_status = "NOT_SENT"
            rfq.status = "PENDING_REVIEW"
            db.commit()
            return {"sent": False, "reason": "rfq_changed_after_approval"}
        valid_until = (((rfq.quote_breakdown or {}).get("pricing_recommendations") or {}).get("valid_until"))
        if valid_until:
            try:
                expires = datetime.strptime(valid_until, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                expires = datetime.min.replace(tzinfo=timezone.utc)
            if expires <= datetime.now(timezone.utc):
                rfq.customer_response_status = "NOT_SENT"
                rfq.status = "PENDING_REVIEW"
                db.commit()
                return {"sent": False, "reason": "rfq_quote_expired"}
        try:
            receipt = send_email([recipient], subject, body, in_reply_to=in_reply_to, message_id=message_id)
        except MailSendError as exc:
            if self.request.retries < self.max_retries:
                raise self.retry(exc=exc, countdown=min(300, 2 ** (self.request.retries + 1)))
            rfq.customer_response_status = "FAILED"
            db.commit()
            raise
        now = datetime.now(timezone.utc)
        rfq.draft_quote_amount = amount
        rfq.quote_breakdown = breakdown
        rfq.customer_price_amount = amount
        rfq.carrier_cost_amount = float(breakdown["carrier_cost_total"])
        rfq.quote_sent_at = now
        rfq.customer_response_status = "AWAITING_REPLY"
        rfq.status = "QUOTED"
        db.commit()
        return {"sent": True, "rfq_id": rfq.id, "message_id": receipt.get("message_id")}
