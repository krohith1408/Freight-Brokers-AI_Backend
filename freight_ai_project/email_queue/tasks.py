"""Background tasks for customer mail delivery and reply ingestion."""
import base64
from datetime import datetime, timezone

from app.config import settings
from app.database import SessionLocal
from app.models.batch import BulkBatch, EmailOutbox
from app.models.operations import CommunicationDraft, LaneRateHistory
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
    bind=True,
    name="email_queue.deliver_quotation",
    autoretry_for=(MailSendError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
    rate_limit=settings.EMAIL_SEND_RATE_LIMIT,
)
def deliver_quotation(self, quotation_id: str, rfq_id: str):
    """Deliver a reviewed/auto-approved quotation in a worker and persist SMTP + outbox state."""
    from app.services.quotation_automation import deliver_approved_quotation

    with SessionLocal() as db:
        quote = db.query(QuotationCalculation).filter_by(id=quotation_id).with_for_update().first()
        rfq = db.query(RFQRecord).filter_by(id=rfq_id).first()
        outbox = db.query(EmailOutbox).filter_by(idempotency_key=f"quote:{quotation_id}").with_for_update().first()
        if not quote or not rfq:
            return {"sent": False, "reason": "quotation_or_rfq_missing"}
        if quote.status == "SENT" or (outbox is not None and outbox.status == "SENT"):
            return {"sent": True, "already_sent": True}
        if quote.status not in {"QUEUED", "APPROVED"}:
            return {"sent": False, "reason": "quotation_not_approved", "status": quote.status}
        quote.status = "APPROVED"
        db.commit()
        try:
            res = deliver_approved_quotation(db, quote, rfq)
        except MailSendError as exc:
            if outbox is not None:
                outbox.attempts = int(outbox.attempts or 0) + 1
                outbox.last_error = str(exc)[:2000]
                if self.request.retries >= self.max_retries:
                    outbox.status = "FAILED"
                    if outbox.batch_id:
                        batch = db.query(BulkBatch).filter_by(id=outbox.batch_id).with_for_update().first()
                        if batch:
                            batch.failed_count = int(batch.failed_count or 0) + 1
                db.commit()
            raise
        if outbox is not None:
            outbox.status = "SENT"
            outbox.sent_at = datetime.now(timezone.utc)
            outbox.last_error = None
            if outbox.batch_id:
                batch = db.query(BulkBatch).filter_by(id=outbox.batch_id).with_for_update().first()
                if batch:
                    batch.sent_count = int(batch.sent_count or 0) + 1
            db.commit()
        return res


@celery_app.task(name="email_queue.republish_pending_outbox")
def republish_pending_outbox(batch_limit: int = 500):
    """Republish PENDING outbox email jobs to the email_send queue so no email is lost."""
    republished = 0
    with SessionLocal() as db:
        pending = (
            db.query(EmailOutbox)
            .filter(EmailOutbox.status == "PENDING")
            .order_by(EmailOutbox.created_at.asc())
            .limit(batch_limit)
            .all()
        )
        for job in pending:
            job.status = "PUBLISHED"
            job.attempts = int(job.attempts or 0) + 1
            db.flush()
            try:
                deliver_quotation.apply_async(args=[job.quotation_id, job.rfq_id], queue="email_send")
                republished += 1
            except Exception as exc:
                job.status = "PENDING"
                job.last_error = str(exc)[:2000]
        db.commit()
    return {"republished": republished}


@celery_app.task(name="email_queue.process_csv_chunk")
def process_csv_chunk(batch_id: str, rows: list[dict], auto_send: bool = False, recipient_override: str | None = None):
    """Process a chunk of CSV RFQ rows using the exact same create_inbox_quotation gates as inbox email."""
    import json
    import math
    from app.services.quotation_automation import create_inbox_quotation

    with SessionLocal() as db:
        batch = db.query(BulkBatch).filter_by(id=batch_id).with_for_update().first()
        if not batch:
            return {"processed": 0, "failed": 0, "outbox_created": 0, "row_errors": []}
        batch.status = "PROCESSING"
        db.flush()

        processed = 0
        failed = 0
        outbox_created = 0
        row_errors: list[dict] = []

        for idx, row in enumerate(rows, start=1):
            try:
                email = (recipient_override or row.get("customer_email") or "").strip() or None
                weight_raw = row.get("weight_lbs") or row.get("weight")
                weight_val = float(weight_raw) if weight_raw not in (None, "") else None
                if weight_val is not None and (not math.isfinite(weight_val) or weight_val <= 0):
                    raise ValueError("weight_lbs must be a positive finite number")
                pallets_raw = row.get("pallet_count") or row.get("pallets")
                pallets_val = int(float(pallets_raw)) if pallets_raw not in (None, "") else None
                if pallets_val is not None and pallets_val < 0:
                    raise ValueError("pallet_count cannot be negative")

                rfq = RFQRecord(
                    tenant_id=settings.MAPS_TENANT_ID or None,
                    source_type="MANUAL_UPLOAD",
                    is_rfq=True,
                    rfq_classification="SPOT_QUOTE",
                    confidence_score=1.0,
                    customer_name=(row.get("customer_name") or "").strip() or None,
                    customer_email=email,
                    customer_phone=(row.get("customer_phone") or "").strip() or None,
                    phone_number=(row.get("customer_phone") or "").strip() or None,
                    customer_company=(row.get("customer_company") or "").strip() or None,
                    origin_city=(row.get("origin_city") or "").strip() or None,
                    origin_state=(row.get("origin_state") or "").strip() or None,
                    origin_zip=(row.get("origin_zip") or "").strip() or None,
                    destination_city=(row.get("destination_city") or "").strip() or None,
                    destination_state=(row.get("destination_state") or "").strip() or None,
                    destination_zip=(row.get("destination_zip") or "").strip() or None,
                    pickup_date=(row.get("pickup_date") or "").strip() or None,
                    delivery_date=(row.get("delivery_date") or "").strip() or None,
                    equipment_type=(row.get("equipment_type") or "").strip() or None,
                    commodity=(row.get("commodity") or "").strip() or None,
                    item_transport=(row.get("commodity") or "").strip() or None,
                    weight_lbs=weight_val,
                    weight=weight_val,
                    pallet_count=pallets_val,
                    special_requirements=[],
                    missing_fields=[],
                    evidence_map={"_extraction": {"provider": "csv_upload", "row": idx}},
                    status="PENDING_REVIEW",
                    quote_currency="USD",
                )
                db.add(rfq)
                db.flush()

                quotation, eligible = create_inbox_quotation(db, rfq, allow_auto_send=bool(auto_send))
                processed += 1
                if eligible and auto_send:
                    idem_key = f"quote:{quotation.id}"
                    if not db.query(EmailOutbox.id).filter_by(idempotency_key=idem_key).first():
                        db.add(EmailOutbox(
                            idempotency_key=idem_key,
                            batch_id=batch.id,
                            quotation_id=quotation.id,
                            rfq_id=rfq.id,
                            recipient_email=rfq.customer_email or "",
                            status="PENDING",
                        ))
                        outbox_created += 1
                db.flush()
            except Exception as exc:
                failed += 1
                row_errors.append({"row": idx, "reason": str(exc)})

        batch.processed_rows = int(batch.processed_rows or 0) + processed
        batch.failed_count = int(batch.failed_count or 0) + failed
        if row_errors:
            existing = batch.error_message or ""
            snippet = json.dumps(row_errors[:50])
            batch.error_message = (existing + "\n" + snippet).strip()[:2000]
        if batch.processed_rows + batch.failed_count >= batch.total_rows:
            batch.status = "COMPLETED"
        db.commit()
        return {
            "batch_id": batch.id,
            "processed": processed,
            "failed": failed,
            "outbox_created": outbox_created,
            "row_errors": row_errors,
        }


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
