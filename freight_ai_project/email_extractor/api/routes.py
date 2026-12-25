import os
import base64
import binascii
from email.utils import make_msgid
from datetime import date, datetime, timezone
from pathlib import Path
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, joinedload
from app.config import settings
from app.database import get_db
from email_extractor.models import EmailRecord, EmailAttachment
from email_extractor.schemas.email import EmailView, PaginatedEmails, SendEmailRequest
from email_extractor.services.imap_service import check_connection, sync_mailbox, fetch_uid, fetch_date_range, MailboxError
from email_extractor.services.smtp_service import send_email, MailSendError

router = APIRouter(tags=["Email"])

@router.get("/api/health")
def email_api_health():
    return {"status": "healthy", "service": "email-extractor"}

def protect(x_api_key: str | None = Header(default=None)):
    if not settings.API_SECRET_KEY:
        raise HTTPException(503, "Set API_SECRET_KEY before using email endpoints")
    if not x_api_key:
        raise HTTPException(401, "X-API-Key header is required")
    if not __import__("hmac").compare_digest(x_api_key.strip(), settings.API_SECRET_KEY.strip()):
        raise HTTPException(401, "Invalid X-API-Key")

def _view(row):
    return EmailView(id=row.id, account_email=row.account_email, uid=row.uid, message_id=row.message_id,
        sender_name=row.sender_name, sender_email=row.sender_email, recipient_email=row.recipient_email or [],
        cc=row.cc or [], bcc=row.bcc or [], subject=row.subject, body_text=row.body_text, body_html=row.body_html,
        received_at=row.received_at, sent_at=row.sent_at, folder=row.folder, is_read=bool(row.is_read),
        attachment_count=row.attachment_count, attachments=row.attachments,
        extracted_fields=row.extraction.extracted_fields if row.extraction else {})

@router.post("/api/email/connect", dependencies=[Depends(protect)])
def connect():
    try: return check_connection()
    except MailboxError as exc: raise HTTPException(502, str(exc)) from exc

@router.post("/api/email/sync", dependencies=[Depends(protect)])
def sync(limit: int | None = Query(default=None, ge=1, le=500), db: Session = Depends(get_db)):
    try:
        folders = [name.strip() for name in settings.EMAIL_SYNC_FOLDERS.split(",") if name.strip()]
        results = []
        for folder in folders:
            try:
                results.append(sync_mailbox(db, limit, folder=folder))
            except MailboxError as exc:
                results.append({"folder": folder, "error": str(exc), "processed_count": 0, "rfq_count": 0, "messages": []})
        return {
            "processed_count": sum(result["processed_count"] for result in results),
            "rfq_count": sum(result["rfq_count"] for result in results),
            "skipped_non_rfq_count": sum(result.get("skipped_non_rfq_count", 0) for result in results),
            "folders": results,
        }
    except MailboxError as exc: raise HTTPException(502, str(exc)) from exc
    except Exception as exc: raise HTTPException(502, "Email synchronization failed; previously committed messages are retained") from exc

@router.get("/api/email/fetch/{uid}", dependencies=[Depends(protect)])
def fetch_one(uid: int):
    try:
        result = fetch_uid(uid)
        if result is None: raise HTTPException(404, "Email UID not found in configured folder")
        raw_attachments = result.pop("attachments", [])
        result["attachment_count"] = len(raw_attachments)
        result["attachments"] = [{"filename": x["filename"], "mime_type": x["mime_type"], "file_size": len(x["data"])} for x in raw_attachments]
        return result
    except MailboxError as exc: raise HTTPException(502, str(exc)) from exc

@router.get("/api/email/by-date", dependencies=[Depends(protect)])
def fetch_by_date(start: date, end: date, limit: int = Query(100, ge=1, le=500)):
    try:
        messages = fetch_date_range(start, end, limit)
        for message in messages:
            items = message.pop("attachments", [])
            message["attachment_count"] = len(items)
            message["attachments"] = [{"filename": x["filename"], "mime_type": x["mime_type"], "file_size": len(x["data"])} for x in items]
        return {"messages": messages}
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    except MailboxError as exc: raise HTTPException(502, str(exc)) from exc

@router.get("/api/emails", response_model=PaginatedEmails, dependencies=[Depends(protect)])
def list_emails(skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200), q: str | None = None, db: Session = Depends(get_db)):
    query = db.query(EmailRecord).options(joinedload(EmailRecord.attachments), joinedload(EmailRecord.extraction))
    if q: query = query.filter((EmailRecord.subject.ilike(f"%{q}%")) | (EmailRecord.sender_email.ilike(f"%{q}%")) | (EmailRecord.body_text.ilike(f"%{q}%")))
    total = query.count()
    rows = query.order_by(EmailRecord.received_at.desc().nullslast(), EmailRecord.created_at.desc()).offset(skip).limit(limit).all()
    return PaginatedEmails(total=total, items=[_view(row) for row in rows])

@router.get("/api/emails/unread", response_model=PaginatedEmails, dependencies=[Depends(protect)])
def unread(skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    query = db.query(EmailRecord).options(joinedload(EmailRecord.attachments), joinedload(EmailRecord.extraction)).filter(EmailRecord.is_read == 0)
    total = query.count(); rows = query.order_by(EmailRecord.created_at.desc()).offset(skip).limit(limit).all()
    return PaginatedEmails(total=total, items=[_view(row) for row in rows])

@router.get("/api/emails/search", response_model=PaginatedEmails, dependencies=[Depends(protect)])
def search_emails(q: str = Query(min_length=1), skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    return list_emails(skip, limit, q, db)

@router.get("/api/emails/{email_id}", response_model=EmailView, dependencies=[Depends(protect)])
def get_email(email_id: str, db: Session = Depends(get_db)):
    row = db.query(EmailRecord).options(joinedload(EmailRecord.attachments), joinedload(EmailRecord.extraction)).filter_by(id=email_id).first()
    if not row: raise HTTPException(404, "Email not found")
    return _view(row)

@router.get("/api/emails/{email_id}/attachments", dependencies=[Depends(protect)])
def list_attachments(email_id: str, db: Session = Depends(get_db)):
    if not db.query(EmailRecord.id).filter_by(id=email_id).first(): raise HTTPException(404, "Email not found")
    rows = db.query(EmailAttachment).filter_by(email_id=email_id).all()
    return [{"id": x.id, "filename": x.filename, "mime_type": x.mime_type, "file_size": x.file_size} for x in rows]

@router.get("/api/attachments/{attachment_id}/download", dependencies=[Depends(protect)])
def download_attachment(attachment_id: str, db: Session = Depends(get_db)):
    row = db.query(EmailAttachment).filter_by(id=attachment_id).first()
    if not row: raise HTTPException(404, "Attachment not found")
    root = os.path.abspath(settings.ATTACHMENT_DIRECTORY); path = os.path.abspath(row.file_path)
    if os.path.commonpath([root, path]) != root or not os.path.isfile(path): raise HTTPException(404, "Attachment file unavailable")
    return FileResponse(path, filename=row.filename, media_type=row.mime_type or "application/octet-stream")

@router.get("/api/extracted-data", dependencies=[Depends(protect)])
def extracted_data(skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    from email_extractor.models import ExtractedEmailData
    return [{"email_id": x.email_id, "extracted_fields": x.extracted_fields, "status": x.extraction_status} for x in db.query(ExtractedEmailData).offset(skip).limit(limit).all()]

@router.post("/api/email/send", dependencies=[Depends(protect)])
def send(payload: SendEmailRequest, db: Session = Depends(get_db)):
    attachments = []
    try:
        for item in payload.attachments:
            content = base64.b64decode(item.content_base64, validate=True)
            if len(content) > settings.ATTACHMENT_MAX_BYTES:
                raise HTTPException(413, "Outgoing attachment exceeds configured size limit")
            attachments.append({"filename": item.filename, "mime_type": item.mime_type, "content": content})
        if settings.EMAIL_CELERY_ENABLED:
            from email_queue.tasks import send_outbound_email
            message_id = make_msgid()
            queued_attachments = [
                {"filename": item["filename"], "mime_type": item["mime_type"],
                 "content_base64": base64.b64encode(item["content"]).decode("ascii")}
                for item in attachments
            ]
            try:
                result = send_outbound_email.delay(
                    [str(x) for x in payload.to], payload.subject, payload.text, payload.html,
                    [str(x) for x in payload.cc], [str(x) for x in payload.bcc], queued_attachments, message_id,
                )
            except Exception as exc:
                raise HTTPException(503, "Email queue is unavailable; message was not sent") from exc
            return {"queued": True, "sent": False, "task_id": result.id, "message_id": message_id}
        receipt = send_email([str(x) for x in payload.to], payload.subject, payload.text, payload.html, [str(x) for x in payload.cc], [str(x) for x in payload.bcc], attachments)
        sent_at = datetime.now(timezone.utc)
        row = EmailRecord(
            account_email=settings.EMAIL_ADDRESS,
            uid=f"outbound:{receipt['message_id']}",
            message_id=receipt["message_id"],
            sender_email=settings.EMAIL_ADDRESS,
            recipient_email=[str(x) for x in payload.to],
            cc=[str(x) for x in payload.cc],
            bcc=[str(x) for x in payload.bcc],
            subject=payload.subject,
            body_text=payload.text,
            body_html=payload.html,
            sent_at=sent_at,
            folder="Sent",
            is_read=1,
            attachment_count=len(attachments),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {**receipt, "email": _view(row).model_dump(mode="json")}
    except binascii.Error as exc:
        raise HTTPException(422, "Invalid base64 attachment content") from exc
    except MailSendError as exc: raise HTTPException(502, str(exc)) from exc


@router.get("/api/email/tasks/{task_id}", dependencies=[Depends(protect)])
def email_task_status(task_id: str):
    """Inspect queued outbound email state without blocking for SMTP delivery."""
    from email_queue.celery_app import celery_app

    result = celery_app.AsyncResult(task_id)
    return {
        "task_id": task_id,
        "status": result.status,
        "ready": result.ready(),
        "successful": result.successful() if result.ready() else None,
        "result": result.result if result.successful() else None,
        "error": str(result.result) if result.failed() else None,
    }
