import imaplib
import httpx
import json
import logging
import re
import socket
from contextlib import contextmanager
from email_extractor.services.parser import parse_email
from email_extractor.services.attachments import store_attachment
from email_extractor.services.extraction import extract_attachment_bytes, extract_email_fields
from email_extractor.models import EmailRecord, EmailAttachment, ExtractedEmailData, EmailSyncState
from app.models.rfq import RFQRecord
from app.services.extractor import RFQExtractor
from app.services.llm_rfq_extractor import extract_hybrid as extract_rfq_hybrid
from app.services.local_nlp_rfq_extractor import extract as extract_rfq_with_local_nlp
from app.services.customer_service import enrich_customer_from_history
from app.config import settings
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

class MailboxError(RuntimeError): pass

@contextmanager
def connected_mailbox():
    client = None
    try:
        if settings.IMAP_USE_SSL:
            client = imaplib.IMAP4_SSL(settings.IMAP_HOST, settings.IMAP_PORT, timeout=30)
        else:
            client = imaplib.IMAP4(settings.IMAP_HOST, settings.IMAP_PORT, timeout=30)
            client.starttls()
        if settings.EMAIL_AUTH_METHOD == "oauth2":
            if not settings.EMAIL_OAUTH_ACCESS_TOKEN:
                raise MailboxError("EMAIL_OAUTH_ACCESS_TOKEN is required for oauth2 authentication")
            auth = f"user={settings.EMAIL_ADDRESS}\x01auth=Bearer {settings.EMAIL_OAUTH_ACCESS_TOKEN}\x01\x01".encode()
            client.authenticate("XOAUTH2", lambda _: auth)
        else:
            if not settings.EMAIL_APP_PASSWORD:
                raise MailboxError("EMAIL_APP_PASSWORD is not configured")
            client.login(settings.EMAIL_ADDRESS, settings.EMAIL_APP_PASSWORD)
        yield client
    except (imaplib.IMAP4.error, OSError, socket.timeout) as exc:
        raise MailboxError("Unable to connect or authenticate to the configured IMAP server") from exc
    finally:
        if client:
            try: client.logout()
            except Exception: pass

def check_connection():
    with connected_mailbox() as client:
        folders = [name.strip() for name in settings.EMAIL_SYNC_FOLDERS.split(",") if name.strip()]
        checked = []
        for folder in folders:
            status, _ = client.select(folder, readonly=True)
            if status != "OK":
                raise MailboxError(f"Could not open mailbox folder '{folder}'. Check the provider's IMAP folder name and visibility settings.")
            checked.append(folder)
        return {"provider": settings.EMAIL_PROVIDER, "account_email": settings.EMAIL_ADDRESS, "folders": checked, "connected": True}

def sync_mailbox(db, limit=None, folder=None):
    """Persist UID batches transactionally; never changes server read/unread state."""
    batch_size = max(1, min(limit or settings.EMAIL_LIMIT, 500))
    account, folder = settings.EMAIL_ADDRESS, folder or settings.EMAIL_FOLDER
    if not account: raise MailboxError("EMAIL_ADDRESS is not configured")
    state = db.query(EmailSyncState).filter_by(account_email=account, folder=folder).first()
    last_uid = int(state.last_uid) if state else 0
    count = 0
    skipped_non_rfq = 0
    synced_messages = []
    try:
        with connected_mailbox() as client:
            if client.select(folder, readonly=True)[0] != "OK":
                raise MailboxError(f"Could not open mailbox folder '{folder}'. Check the configured IMAP folder name and visibility.")
            criterion = "UNSEEN" if settings.FETCH_UNREAD_ONLY else "ALL"
            status, data = client.uid("search", None, criterion)
            if status != "OK": raise MailboxError("Mailbox search failed")
            # Sync is incremental even in unread-only mode. This also remembers
            # skipped messages without storing their content or extracting fields.
            uids = [int(value) for value in data[0].split() if value.isdigit() and int(value) > last_uid]
            uids = sorted(uids)[:batch_size]
            for uid in uids:
                status, parts = client.uid("fetch", str(uid), "(BODY.PEEK[] FLAGS)")
                if status != "OK": break
                raw = next((part[1] for part in parts if isinstance(part, tuple) and isinstance(part[1], bytes)), None)
                meta = next((part[0] for part in parts if isinstance(part, tuple) and isinstance(part[0], bytes)), b"")
                if raw is None: break
                exists = db.query(EmailRecord.id).filter_by(account_email=account, folder=folder, uid=str(uid)).first()
                if exists:
                    if state is None:
                        state = EmailSyncState(account_email=account, folder=folder, last_uid=str(uid))
                        db.add(state)
                    else:
                        state.last_uid = str(uid)
                    state.last_synced_at = datetime.now(timezone.utc)
                    db.commit()
                    last_uid = uid
                    continue
                parsed = parse_email(raw)
                parsed_fields = {k: v for k, v in parsed.items() if k != "attachments"}
                duplicate_message = parsed["message_id"] and db.query(EmailRecord.id).filter_by(
                    account_email=account, folder=folder, message_id=parsed["message_id"]
                ).first()
                if duplicate_message:
                    if state is None:
                        state = EmailSyncState(account_email=account, folder=folder, last_uid=str(uid))
                        db.add(state)
                    else:
                        state.last_uid = str(uid)
                    state.last_synced_at = datetime.now(timezone.utc)
                    db.commit()
                    last_uid = uid
                    continue

                # A customer response to a sent quote is stored and associated
                # before normal RFQ classification (the reply may not contain a new RFQ).
                from app.services.quotation_automation import record_quote_thread_reply
                quote_reply = record_quote_thread_reply(
                    db, account, folder, str(uid), parsed_fields,
                    bool(re.search(rb"\\Seen", meta)),
                )
                if quote_reply:
                    if state is None:
                        state = EmailSyncState(account_email=account, folder=folder, last_uid=str(uid))
                        db.add(state)
                    else:
                        state.last_uid = str(uid)
                    state.last_synced_at = datetime.now(timezone.utc)
                    state.last_error = None
                    db.commit()
                    count += 1
                    last_uid = uid
                    sent_followup = False
                    if quote_reply.get("is_rfq_followup") and quote_reply.get("auto_send"):
                        from app.models.quotation import QuotationCalculation
                        from app.services.quotation_automation import deliver_approved_quotation
                        from email_extractor.services.smtp_service import MailSendError
                        fq = db.get(QuotationCalculation, quote_reply["quotation_id"])
                        fr = db.get(RFQRecord, quote_reply["rfq_id"])
                        if fq and fr:
                            if settings.EMAIL_CELERY_ENABLED:
                                from email_queue.tasks import deliver_quotation
                                deliver_quotation.delay(fq.id, fr.id)
                            else:
                                for attempt in range(max(1, settings.AUTO_SEND_MAX_SMTP_RETRIES)):
                                    try:
                                        res = deliver_approved_quotation(db, fq, fr)
                                        sent_followup = bool(res.get("sent"))
                                        break
                                    except MailSendError as exc:
                                        logger.error("Follow-up quote send attempt %s failed for RFQ %s: %s", attempt + 1, fr.id, exc)
                    synced_messages.append({
                        "uid": str(uid),
                        "email_id": quote_reply["email_id"],
                        "rfq_id": quote_reply["rfq_id"],
                        "quotation_id": quote_reply["quotation_id"],
                        "is_rfq": bool(quote_reply.get("is_rfq_followup")),
                        "is_quote_reply": True,
                        "sent": sent_followup,
                        "customer_response_status": quote_reply["customer_response_status"],
                    })
                    continue

                # Inspect document text in memory first. Non-RFQ messages and
                # their attachments are never written to the database or disk.
                preview_attachments = []
                for item in parsed["attachments"]:
                    if len(item["data"]) > settings.ATTACHMENT_MAX_BYTES:
                        continue
                    content = extract_attachment_bytes(item["filename"], item["data"])
                    if content:
                        preview_attachments.append((item["filename"], content))
                text_for_extract = "\n".join((parsed_fields.get("subject") or "", parsed_fields.get("body_text") or "", parsed_fields.get("body_html") or ""))
                preview_attachment_text = "\n".join(content for _, content in preview_attachments)
                full_text = "\n".join((parsed_fields.get("subject") or "", f"From: {parsed_fields.get('sender_name') or ''} <{parsed_fields.get('sender_email') or ''}>", text_for_extract, preview_attachment_text))
                body_for_classification = (parsed_fields.get("body_text") or "") + "\n" + preview_attachment_text
                is_rfq, _, _, _ = RFQExtractor._classify_rfq(
                    parsed_fields.get("subject") or "", body_for_classification, full_text
                )
                if not is_rfq:
                    if state is None:
                        state = EmailSyncState(account_email=account, folder=folder, last_uid=str(uid))
                        db.add(state)
                    else:
                        state.last_uid = str(uid)
                    state.last_synced_at = datetime.now(timezone.utc)
                    state.last_error = None
                    db.commit()
                    last_uid = uid
                    skipped_non_rfq += 1
                    continue

                # Full customer/load extraction runs only after RFQ classification.
                extraction_input = {
                    "full_text": full_text, "body": body_for_classification,
                    "subject": parsed_fields.get("subject") or "", "sender_email": parsed_fields.get("sender_email"),
                    "sender_name": parsed_fields.get("sender_name"),
                }
                try:
                    rfq_data, extraction_provider = extract_rfq_hybrid(extraction_input)
                except (httpx.HTTPError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                    logger.exception("Hybrid LLM RFQ extraction failed for email UID %s; using local NLP", uid)
                    rfq_data = extract_rfq_with_local_nlp(extraction_input)
                    extraction_provider = "local_nlp"
                if not rfq_data.get("is_rfq", True):
                    # A message may match lexical pre-classification but the LLM
                    # can reject it. Advance UID without writing a false RFQ.
                    if state is None:
                        state = EmailSyncState(account_email=account, folder=folder, last_uid=str(uid))
                        db.add(state)
                    else:
                        state.last_uid = str(uid)
                    state.last_synced_at = datetime.now(timezone.utc)
                    state.last_error = None
                    db.commit()
                    last_uid = uid
                    skipped_non_rfq += 1
                    continue
                rfq_data["evidence_map"]["_extraction"] = {"provider": extraction_provider}
                rfq_data = enrich_customer_from_history(db, rfq_data)

                record = EmailRecord(account_email=account, uid=str(uid), folder=folder,
                    is_read=1 if re.search(rb"\\Seen", meta) else 0,
                    attachment_count=0, **parsed_fields)
                indexed_attachments = []
                if settings.DOWNLOAD_ATTACHMENTS:
                    for item in parsed["attachments"]:
                        saved = store_attachment(item["filename"], item["data"], item["mime_type"])
                        if saved:
                            record.attachments.append(EmailAttachment(**saved))
                            # Use text already inspected in memory; no second parser pass.
                            content = next((text for name, text in preview_attachments if name == item["filename"]), "")
                            indexed_attachments.append((saved["filename"], content))
                record.attachment_count = len(record.attachments)
                record.extraction = ExtractedEmailData(extracted_fields=extract_email_fields(text_for_extract, indexed_attachments))
                db.add(record)
                db.flush()
                rfq_record = None
                rfq_record = RFQRecord(
                        tenant_id=settings.MAPS_TENANT_ID or None,
                        source_email_id=record.id,
                        source_type="SHARED_INBOX", is_rfq=True,
                        rfq_classification=rfq_data["rfq_classification"], confidence_score=rfq_data["confidence_score"],
                        customer_name=rfq_data["customer_name"], customer_email=rfq_data["customer_email"],
                        customer_phone=rfq_data["customer_phone"], phone_number=rfq_data["customer_phone"],
                        customer_company=rfq_data["customer_company"],
                        from_address=rfq_data["origin_raw"], origin_city=rfq_data["origin_city"], origin_state=rfq_data["origin_state"],
                        origin_zip=rfq_data["origin_zip"], origin_raw=rfq_data["origin_raw"],
                        to_address=rfq_data["destination_raw"], destination_city=rfq_data["destination_city"],
                        destination_state=rfq_data["destination_state"], destination_zip=rfq_data["destination_zip"],
                        destination_raw=rfq_data["destination_raw"], pickup_date=rfq_data["pickup_date"],
                        pickup_time_window=rfq_data["pickup_time_window"], delivery_date=rfq_data["delivery_date"],
                        delivery_time_window=rfq_data["delivery_time_window"], equipment_type=rfq_data["equipment_type"],
                        item_transport=rfq_data["commodity"], commodity=rfq_data["commodity"],
                        weight_lbs=rfq_data["weight_lbs"], weight=rfq_data["weight_lbs"],
                        pallet_count=rfq_data["pallet_count"], dimensions=rfq_data["dimensions"],
                        special_requirements=rfq_data["special_requirements"], missing_fields=rfq_data["missing_fields"],
                        evidence_map=rfq_data["evidence_map"], raw_text=full_text,
                        status="PENDING_REVIEW", draft_quote_amount=None,
                        quote_breakdown={}, quote_currency="USD",
                )
                db.add(rfq_record)
                db.flush()
                from app.services.quotation_automation import (
                    create_inbox_quotation,
                    deliver_approved_quotation,
                    is_automated_email,
                    send_missing_details_reply,
                )
                from email_extractor.services.smtp_service import MailSendError
                is_spam_folder = any(word in folder.casefold() for word in ("spam", "junk", "trash"))
                is_auto_sender = is_automated_email(
                    parsed_fields.get("sender_email"),
                    subject=parsed_fields.get("subject"),
                    headers=parsed_fields.get("raw_headers"),
                    body_text=parsed_fields.get("body_text"),
                )
                quotation, auto_send = create_inbox_quotation(
                    db, rfq_record,
                    allow_auto_send=(not is_spam_folder and not is_auto_sender),
                )
                # UID advancement and the email record commit atomically per message.
                if state is None:
                    state = EmailSyncState(account_email=account, folder=folder, last_uid=str(uid))
                    db.add(state)
                else: state.last_uid = str(uid)
                state.last_synced_at = datetime.now(timezone.utc)
                db.commit()
                count += 1
                last_uid = uid
                quote_delivery = None
                if auto_send:
                    from app.models.batch import EmailOutbox
                    idem_key = f"quote:{quotation.id}"
                    if not db.query(EmailOutbox.id).filter_by(idempotency_key=idem_key).first():
                        db.add(EmailOutbox(
                            idempotency_key=idem_key,
                            quotation_id=quotation.id,
                            rfq_id=rfq_record.id,
                            recipient_email=rfq_record.customer_email or "",
                            status="PENDING",
                        ))
                        db.commit()
                    if settings.EMAIL_CELERY_ENABLED:
                        from email_queue.tasks import deliver_quotation
                        try:
                            deliver_quotation.apply_async(args=[quotation.id, rfq_record.id], queue="email_send")
                        except Exception as exc:
                            logger.error("Failed to publish auto-send job for RFQ %s; outbox will republish: %s", rfq_record.id, exc)
                    else:
                        for attempt in range(max(1, settings.AUTO_SEND_MAX_SMTP_RETRIES)):
                            try:
                                quote_delivery = deliver_approved_quotation(db, quotation, rfq_record)
                                break
                            except MailSendError as exc:
                                logger.error(
                                    "Automatic quotation delivery attempt %s/%s failed for RFQ %s: %s",
                                    attempt + 1, settings.AUTO_SEND_MAX_SMTP_RETRIES, rfq_record.id, exc,
                                )
                elif (
                    settings.AUTO_SEND_COMPLETE_RFQ_QUOTES
                    and not is_spam_folder
                    and not is_auto_sender
                    and not ((quotation.result or {}).get("automatic_workflow") or {}).get("duplicate_of_rfq_id")
                ):
                    missing_fields = ((quotation.result or {}).get("automatic_workflow") or {}).get("mandatory_missing_fields") or []
                    try:
                        send_missing_details_reply(db, rfq_record, quotation, missing_fields)
                    except MailSendError as exc:
                        logger.error("Missing-details reply failed for RFQ %s: %s", rfq_record.id, exc)
                synced_messages.append({
                    "uid": str(uid), "email_id": record.id,
                    "rfq_id": rfq_record.id if rfq_record else None,
                    "is_rfq": bool(rfq_record),
                    "quotation_id": quotation.id,
                    "quotation_status": quotation.status,
                    "customer_response_status": rfq_record.customer_response_status,
                    "automatic_send": auto_send,
                    "sent": bool(quote_delivery and quote_delivery.get("sent")),
                })
        return {
            "processed_count": count,
            "rfq_count": sum(1 for item in synced_messages if item["is_rfq"]),
            "skipped_non_rfq_count": skipped_non_rfq,
            "messages": synced_messages,
            "last_uid": str(last_uid), "account_email": account, "folder": folder,
        }
    except Exception as exc:
        db.rollback()
        if state:
            state.last_error = str(exc)[:2000]
            db.commit()
        raise

def fetch_uid(uid: int):
    """Read one IMAP UID without changing its read flag."""
    with connected_mailbox() as client:
        if client.select(settings.EMAIL_FOLDER, readonly=True)[0] != "OK":
            raise MailboxError("Could not select configured folder")
        status, parts = client.uid("fetch", str(uid), "(BODY.PEEK[] FLAGS)")
        if status != "OK": return None
        raw = next((part[1] for part in parts if isinstance(part, tuple) and isinstance(part[1], bytes)), None)
        if raw is None: return None
        return parse_email(raw)


def fetch_date_range(start_date, end_date, limit=None):
    """Fetch a bounded date range using IMAP SINCE/BEFORE (end date is inclusive)."""
    if end_date < start_date: raise ValueError("end_date must be on or after start_date")
    batch = max(1, min(limit or settings.EMAIL_LIMIT, 500))
    since = start_date.strftime("%d-%b-%Y")
    before = end_date.strftime("%d-%b-%Y")
    # IMAP BEFORE excludes its date, so advance one calendar day for inclusive end.
    from datetime import timedelta
    before = (end_date + timedelta(days=1)).strftime("%d-%b-%Y")
    with connected_mailbox() as client:
        if client.select(settings.EMAIL_FOLDER, readonly=True)[0] != "OK":
            raise MailboxError("Could not select configured folder")
        status, data = client.uid("search", None, "SINCE", since, "BEFORE", before)
        if status != "OK": raise MailboxError("Date-range mailbox search failed")
        output = []
        for uid in data[0].split()[-batch:]:
            result, parts = client.uid("fetch", uid, "(BODY.PEEK[] FLAGS)")
            raw = next((part[1] for part in parts if result == "OK" and isinstance(part, tuple) and isinstance(part[1], bytes)), None)
            if raw: output.append({"uid": uid.decode("ascii", errors="ignore"), **parse_email(raw)})
        return output
