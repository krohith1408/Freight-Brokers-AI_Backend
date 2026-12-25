from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from sqlalchemy.orm import Session
from email.utils import parsedate_to_datetime

from app.config import settings
from app.database import get_db
from app.models.rfq import RFQRecord
from email_extractor.api.routes import protect
from email_extractor.models import ExtractionDraft, ExtractionReviewAudit
from email_extractor.schemas.nlp import ConfirmInput, EmailDraftInput, ReviewInput
from email_extractor.services.nlp.pipeline import extract
from email_extractor.services.parser import parse_email

router = APIRouter(prefix="/api/rfqs", tags=["Rule-based email extraction"], dependencies=[Depends(protect)])
ALLOWED_FIELDS = {"pickup_location", "delivery_location", "weight_value", "weight_unit", "equipment"}


def _tenant():
    if not settings.MAPS_TENANT_ID:
        raise HTTPException(503, "Configure MAPS_TENANT_ID for tenant-scoped RFQ drafts")
    return settings.MAPS_TENANT_ID


def _view(draft: ExtractionDraft):
    return {"rfq_id": draft.rfq_id, "extraction_id": draft.id,
            "status": "confirmed" if draft.confirmed_version else "needs_review",
            "review_version": draft.review_version, "confirmed_version": draft.confirmed_version,
            **draft.extraction, "attachments": draft.attachment_metadata or []}


def _create(db: Session, subject: str | None, sender: str | None, date_header: str | None,
            body: str, original_eml: bytes | None = None, attachments: list | None = None,
            message_id: str | None = None, parsed_message_at=None, received_at=None):
    tenant_id = _tenant()
    if not body or not body.strip():
        raise HTTPException(422, "Email body is empty or unreadable")
    if len(body) > settings.MAX_EMAIL_TEXT_CHARACTERS:
        raise HTTPException(413, "Email text exceeds MAX_EMAIL_TEXT_CHARACTERS")
    result = extract(subject or "", body)
    pickup = result["fields"]["pickup_location"].get("value")
    delivery = result["fields"]["delivery_location"].get("value")
    weight = result["fields"]["weight_value"].get("value")
    equipment = result["fields"]["equipment"].get("value")
    category = result["classification"]
    rfq = RFQRecord(tenant_id=tenant_id, source_type="PASTED_EMAIL_NLP", is_rfq=(category == "rfq"),
                    rfq_classification=category.upper(), status="PENDING_REVIEW",
                    origin_raw=pickup, from_address=pickup, destination_raw=delivery, to_address=delivery,
                    weight=weight, weight_lbs=(weight if result["fields"]["weight_unit"].get("value") == "lb" else None),
                    equipment_type=equipment, raw_text=body,
                    missing_fields=[name for name, item in result["fields"].items() if item["status"] == "missing"],
                    evidence_map=result["fields"])
    db.add(rfq)
    db.flush()
    draft = ExtractionDraft(rfq_id=rfq.id, tenant_id=tenant_id, subject=subject, sender=sender,
                            message_id=message_id, original_date_header=date_header,
                            parsed_message_at=parsed_message_at, received_at=received_at, body_text=body,
                            original_eml=original_eml, attachment_metadata=attachments or [],
                            source_segments={"email_subject": subject or "", "email_body": body,
                                             "email_metadata": {"sender": sender, "date_header": date_header}},
                            extraction=result)
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return _view(draft)


@router.post("", status_code=201)
def create_pasted_email(payload: EmailDraftInput, db: Session = Depends(get_db)):
    if len(payload.body_text) > settings.MAX_EMAIL_TEXT_CHARACTERS:
        raise HTTPException(413, "Email text exceeds MAX_EMAIL_TEXT_CHARACTERS")
    return _create(db, payload.subject, payload.sender, None, payload.body_text, received_at=payload.received_at)


@router.post("/upload-email", status_code=201)
async def upload_email(file: UploadFile = File(...), db: Session = Depends(get_db)):
    if not file.filename or not file.filename.lower().endswith(".eml"):
        raise HTTPException(415, "Only .eml email files are supported")
    raw = await file.read(settings.MAX_EMAIL_UPLOAD_BYTES + 1)
    if len(raw) > settings.MAX_EMAIL_UPLOAD_BYTES:
        raise HTTPException(413, "Email upload exceeds MAX_EMAIL_UPLOAD_BYTES")
    try:
        parsed = parse_email(raw)
    except Exception as exc:
        raise HTTPException(422, "Malformed or unreadable .eml file") from exc
    attachments = [{"filename": a.get("filename"), "mime_type": a.get("mime_type"),
                    "file_size": len(a.get("data") or b""), "processed": False} for a in parsed["attachments"]]
    date_header = str(parsed.get("raw_headers", {}).get("Date", "")) or None
    try:
        parsed_message_at = parsedate_to_datetime(date_header) if date_header else None
    except (TypeError, ValueError, OverflowError):
        parsed_message_at = None
    result = _create(db, parsed.get("subject"), parsed.get("sender_email"),
                     date_header,
                     parsed.get("body_text", ""), original_eml=raw, attachments=attachments,
                     message_id=parsed.get("message_id"), parsed_message_at=parsed_message_at,
                     received_at=parsed.get("received_at"))
    if attachments:
        result["issues"] = list(dict.fromkeys(result["issues"] + ["attachments_not_processed"]
                                             + (["references_unread_attachment"] if any("attach" in (parsed.get("body_text") or "").lower() for _ in [0]) else [])))
    return result


def _owned(db: Session, rfq_id: str, tenant_id: str):
    draft = db.query(ExtractionDraft).filter_by(rfq_id=rfq_id, tenant_id=tenant_id).first()
    if not draft:
        raise HTTPException(404, "RFQ extraction not found")
    return draft


@router.get("/{rfq_id}")
def get_draft(rfq_id: str, db: Session = Depends(get_db)):
    return _view(_owned(db, rfq_id, _tenant()))


@router.post("/{rfq_id}/extract-nlp")
def rerun_extraction(rfq_id: str, db: Session = Depends(get_db)):
    draft = _owned(db, rfq_id, _tenant())
    if draft.confirmed_version is not None:
        raise HTTPException(409, "Confirmed extraction cannot be replaced")
    result = extract(draft.subject or "", draft.body_text)
    draft.extraction = result
    draft.review_version += 1
    db.commit()
    db.refresh(draft)
    return _view(draft)


@router.get("/{rfq_id}/extractions/{extraction_id}")
def get_extraction(rfq_id: str, extraction_id: str, db: Session = Depends(get_db)):
    draft = _owned(db, rfq_id, _tenant())
    if draft.id != extraction_id:
        raise HTTPException(404, "Extraction not found")
    return _view(draft)


@router.patch("/{rfq_id}/review")
def review(rfq_id: str, payload: ReviewInput, db: Session = Depends(get_db),
           x_user_id: str | None = Header(default=None)):
    draft = _owned(db, rfq_id, _tenant())
    if draft.confirmed_version is not None:
        raise HTTPException(409, "Confirmed shipment cannot be edited")
    if payload.expected_version != draft.review_version:
        raise HTTPException(409, "Review version is outdated")
    unknown = set(payload.corrections) - ALLOWED_FIELDS
    if unknown:
        raise HTTPException(422, f"Unsupported correction fields: {', '.join(sorted(unknown))}")
    for name, value in payload.corrections.items():
        if name == "weight_value" and value is not None and (not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0):
            raise HTTPException(422, "weight_value must be a positive number")
        if name == "weight_unit" and value is not None and (not isinstance(value, str) or value.lower() not in {"lb", "kg"}):
            raise HTTPException(422, "weight_unit must be lb or kg")
        if name in {"pickup_location", "delivery_location", "equipment"} and value is not None and not isinstance(value, str):
            raise HTTPException(422, f"{name} must be text")
    # This app's current API-key auth does not expose an authenticated user principal.
    user_id = "api-key-broker"
    for name, value in payload.corrections.items():
        field = draft.extraction["fields"][name]
        db.add(ExtractionReviewAudit(draft_id=draft.id, field_name=name, old_value=field.get("value"),
                                     new_value=value, user_id=user_id, review_version=draft.review_version + 1))
        field.update(value=value, source_value=None, status="matched" if value is not None else "missing", evidence=[])
    draft.review_version += 1
    draft.extraction = dict(draft.extraction)
    db.commit()
    db.refresh(draft)
    return _view(draft)


@router.post("/{rfq_id}/confirm")
def confirm(rfq_id: str, payload: ConfirmInput, db: Session = Depends(get_db)):
    draft = _owned(db, rfq_id, _tenant())
    if payload.reviewed_version != draft.review_version:
        raise HTTPException(409, "Confirmation references an outdated review version")
    rfq = db.query(RFQRecord).filter_by(id=draft.rfq_id, tenant_id=draft.tenant_id).first()
    if rfq is None:
        raise HTTPException(404, "RFQ not found")
    fields = draft.extraction["fields"]
    rfq.origin_raw = rfq.from_address = fields["pickup_location"].get("value")
    rfq.destination_raw = rfq.to_address = fields["delivery_location"].get("value")
    rfq.equipment_type = fields["equipment"].get("value")
    weight_value = fields["weight_value"].get("value")
    weight_unit = fields["weight_unit"].get("value")
    rfq.weight = weight_value
    # Convert kg to pounds for the existing RFQ compatibility column.
    rfq.weight_lbs = (weight_value * 2.2046226218 if weight_unit == "kg" else weight_value) if weight_value is not None else None
    draft.confirmed_version = payload.reviewed_version
    db.commit()
    db.refresh(draft)
    return _view(draft)
