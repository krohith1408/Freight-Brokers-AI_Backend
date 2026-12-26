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
    """Process a chunk of CSV RFQ rows: load lane rates once, bulk insert RFQs/quotes/outbox rows."""
    import math
    from decimal import Decimal
    from app.services.quotation_automation import quote_approval_hash

    with SessionLocal() as db:
        batch = db.query(BulkBatch).filter_by(id=batch_id).with_for_update().first()
        if not batch:
            return {"processed": 0, "failed": 0}
        batch.status = "PROCESSING"
        db.flush()

        # Load lane rates ONCE per chunk for O(1) lookup instead of N queries.
        rate_map: dict[tuple[str, str], LaneRateHistory] = {}
        for rate in db.query(LaneRateHistory).order_by(LaneRateHistory.created_at.desc()).all():
            oz = (rate.origin_zip or "").strip()
            dz = (rate.destination_zip or "").strip()
            if oz and dz and (oz, dz) not in rate_map:
                rate_map[(oz, dz)] = rate

        now = datetime.now(timezone.utc)
        rfqs: list[RFQRecord] = []
        quotes: list[QuotationCalculation] = []
        outboxes: list[EmailOutbox] = []
        processed = 0
        failed = 0

        for row in rows:
            try:
                email = (recipient_override or row.get("customer_email") or "").strip() or None
                weight_raw = row.get("weight_lbs") or row.get("weight")
                weight_val = float(weight_raw) if weight_raw not in (None, "") else None
                if weight_val is not None and (not math.isfinite(weight_val) or weight_val <= 0):
                    raise ValueError("weight_lbs must be positive")
                rfq = RFQRecord(
                    tenant_id=settings.MAPS_TENANT_ID or None,
                    source_type="MANUAL_UPLOAD",
                    is_rfq=True,
                    rfq_classification="SPOT_QUOTE",
                    confidence_score=1.0,
                    customer_name=(row.get("customer_name") or "").strip() or None,
                    customer_email=email,
                    customer_phone=(row.get("customer_phone") or "").strip() or None,
                    origin_city=(row.get("origin_city") or "").strip() or None,
                    origin_state=(row.get("origin_state") or "").strip() or None,
                    origin_zip=(row.get("origin_zip") or "").strip() or None,
                    destination_city=(row.get("destination_city") or "").strip() or None,
                    destination_state=(row.get("destination_state") or "").strip() or None,
                    destination_zip=(row.get("destination_zip") or "").strip() or None,
                    pickup_date=(row.get("pickup_date") or "").strip() or None,
                    delivery_date=(row.get("delivery_date") or "").strip() or None,
                    equipment_type=(row.get("equipment_type") or "").strip() or "Dry Van",
                    commodity=(row.get("commodity") or "").strip() or None,
                    item_transport=(row.get("commodity") or "").strip() or None,
                    weight_lbs=weight_val,
                    weight=weight_val,
                    status="PENDING_REVIEW",
                    quote_currency="USD",
                )
                rate = rate_map.get((rfq.origin_zip or "", rfq.destination_zip or ""))
                rfqs.append(rfq)
                processed += 1
                if rate is not None and email:
                    rec_amt = Decimal(str(rate.customer_rate)).quantize(Decimal("0.01"))
                    cost_amt = Decimal(str(rate.carrier_cost)).quantize(Decimal("0.01"))
                    eligible = bool(auto_send and settings.AUTO_SEND_COMPLETE_RFQ_QUOTES)
                    rfq.status = "APPROVED" if eligible else "PENDING_REVIEW"
                    rfq._pending_quote = (rec_amt, cost_amt, eligible, email)
                else:
                    rfq._pending_quote = None
            except Exception:
                failed += 1

        db.add_all(rfqs)
        db.flush()

        for rfq in rfqs:
            pq = getattr(rfq, "_pending_quote", None)
            if not pq:
                continue
            rec_amt, cost_amt, eligible, email = pq
            q = QuotationCalculation(
                rfq_id=rfq.id,
                calculation_version="1.1.0",
                status="APPROVED" if eligible else "PENDING_REVIEW",
                input_snapshot={"origin_zip": rfq.origin_zip, "destination_zip": rfq.destination_zip},
                result={"pricing": {"recommended_quote": float(rec_amt), "rate_source": "lane_rate_history_csv"}},
                recommended_amount=rec_amt,
                approved_amount=rec_amt if eligible else None,
                carrier_cost_amount=cost_amt,
                currency="USD",
                automatic_send=eligible,
                approved_at=now if eligible else None,
                calculated_at=now,
            )
            if eligible:
                q.approval_hash = quote_approval_hash(rfq, rec_amt, cost_amt)
            quotes.append(q)
            q._outbox_email = email if eligible else None
            q._outbox_rfq_id = rfq.id

        if quotes:
            db.add_all(quotes)
            db.flush()
            for q in quotes:
                if q._outbox_email:
                    outboxes.append(EmailOutbox(
                        idempotency_key=f"quote:{q.id}",
                        batch_id=batch.id,
                        quotation_id=q.id,
                        rfq_id=q._outbox_rfq_id,
                        recipient_email=q._outbox_email,
                        status="PENDING",
                    ))
            if outboxes:
                db.add_all(outboxes)

        batch.processed_rows = int(batch.processed_rows or 0) + processed
        batch.failed_count = int(batch.failed_count or 0) + failed
        if batch.processed_rows + batch.failed_count >= batch.total_rows:
            batch.status = "COMPLETED"
        db.commit()
        return {"batch_id": batch.id, "processed": processed, "failed": failed, "outbox_created": len(outboxes)}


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
