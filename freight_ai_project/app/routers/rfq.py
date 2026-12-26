import os
import math
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, or_
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pydantic import BaseModel, Field

from app.database import get_db
from app.config import settings
from app.models.rfq import RFQDocument, RFQRecord
from app.models.quotation import QuotationAuditLog, QuotationCalculation
from app.models.operations import CustomerPricingRule
from app.schemas.rfq import RFQResponse, RFQListResponse, RFQUpdateQuoteRequest, RFQDashboardResponse
from app.services.file_storage import FileStorageService
from app.services.parsers.email_parser import EmailParser
from app.services.parsers.pdf_parser import PDFParser
from app.services.parsers.ocr_service import OCRService
from app.services.extractor import RFQExtractor
from app.services.quote_service import QuoteService
from app.utils.identifiers import require_uuid
from email_extractor.api.routes import protect
from email_extractor.services.smtp_service import send_email, MailSendError
from email_extractor.models import EmailRecord
from app.services.llm_rfq_extractor import active_provider as llm_provider, configured as llm_configured, extract as extract_rfq_with_llm
from app.services.local_nlp_rfq_extractor import extract as extract_rfq_with_local_nlp
from app.auth import require_role
from app.services.quotation_automation import quote_approval_hash, missing_approval_fields

router = APIRouter(prefix="/rfq", tags=["RFQ Upload & Management"], dependencies=[Depends(protect)])
_require_broker = require_role("ADMIN", "BROKER")
RFQ_DOCUMENT_EXTENSIONS = {".eml", ".msg", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp", ".txt"}
RFQ_CSV_COLUMNS = {
    "customer_name", "customer_email", "customer_phone", "customer_company",
    "origin_city", "origin_state", "origin_zip", "destination_city", "destination_state",
    "destination_zip", "pickup_date", "delivery_date", "equipment_type", "commodity",
    "weight_lbs", "weight", "pallet_count", "pallets", "special_requirements",
}


def _parse_import_date(value):
    text = (value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        for fmt in ("%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                continue
    raise ValueError(f"Invalid date: {text}")


class QuoteOutcomeUpdate(BaseModel):
    outcome: str = Field(pattern="^(WON|LOST|PENDING)$")
    notes: Optional[str] = None


def _require_minimum_margin(quote_amount, carrier_cost, min_margin_percent=None):
    if quote_amount is None:
        raise HTTPException(422, "A quote amount is required before approval or delivery")
    if carrier_cost is None or float(carrier_cost) <= 0:
        raise HTTPException(422, "A positive carrier cost is required before approval or delivery")
    amount = Decimal(str(quote_amount))
    cost = Decimal(str(carrier_cost))
    threshold = Decimal(str(min_margin_percent if min_margin_percent is not None else settings.MIN_MARGIN_PERCENT))
    margin = ((amount - cost) / amount * Decimal("100")) if amount > 0 else Decimal("-100")
    if margin < threshold:
        raise HTTPException(422, f"Quote margin {margin:.2f}% is below the required {threshold:.2f}% floor")

@router.post("/upload", response_model=RFQResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(_require_broker)])
async def upload_rfq_file(
    file: UploadFile = File(..., description="Upload email (.eml, .msg), PDF, or image file"),
    db: Session = Depends(get_db),
    source_type: str = "MANUAL_UPLOAD"
):
    """
    Manual upload endpoint for RFQ files (emails, PDFs, images).
    - Stores file securely on disk
    - Generates and persists Document row with UUID
    - Parses text, metadata, and OCR if needed
    - Classifies RFQ, extracts customer and load details
    - Captures exact evidence for every extracted field
    - Flags missing fields without guessing
    - Computes draft quote for broker review
    - Persists RFQ record with UUID
    """
    # 1. Save uploaded file securely
    doc_meta = await FileStorageService.save_upload_file(file, RFQ_DOCUMENT_EXTENSIONS)

    # 2. Persist Document Record in Database with UUID
    doc_record = RFQDocument(
        id=doc_meta["id"],
        original_filename=doc_meta["original_filename"],
        stored_path=doc_meta["stored_path"],
        file_size_bytes=doc_meta["file_size_bytes"],
        mime_type=doc_meta["mime_type"],
        file_hash_sha256=doc_meta["file_hash_sha256"]
    )
    db.add(doc_record)
    db.commit()
    db.refresh(doc_record)

    # 3. Parse content based on file extension
    ext = doc_meta["extension"].lower()
    file_path = doc_meta["stored_path"]
    parsed_content = {
        "full_text": "",
        "subject": "",
        "sender_name": None,
        "sender_email": None,
        "body": ""
    }

    if ext == ".eml":
        parsed_content = EmailParser.parse_eml_file(file_path)
    elif ext == ".msg":
        parsed_content = EmailParser.parse_msg_file(file_path)
    elif ext == ".pdf":
        pdf_res = PDFParser.parse_pdf_file(file_path)
        parsed_content["full_text"] = pdf_res["full_text"]
        parsed_content["body"] = pdf_res["full_text"]
    elif ext in {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}:
        ocr_res = OCRService.extract_text_from_image(file_path, page_num=1)
        parsed_content["full_text"] = ocr_res["text"]
        parsed_content["body"] = ocr_res["text"]
    elif ext == ".txt":
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
        parsed_content["full_text"] = txt
        parsed_content["body"] = txt

    # 4. Extract RFQ Data & Customer Details
    extracted = RFQExtractor.extract_all(parsed_content)
    if extracted["is_rfq"]:
        from app.services.customer_service import enrich_customer_from_history
        extracted = enrich_customer_from_history(db, extracted)

    # 5. Compute automated draft quote
    draft_quote = QuoteService.calculate_draft_quote(extracted)
    quote_breakdown = QuoteService.calculate_detailed_quote(extracted) or {}

    # 6. Store RFQ row in database with UUID
    rfq_record = RFQRecord(
        tenant_id=settings.MAPS_TENANT_ID or None,
        document_id=doc_record.id,
        source_type=source_type,
        is_rfq=extracted["is_rfq"],
        rfq_classification=extracted["rfq_classification"],
        confidence_score=extracted["confidence_score"],
        
        # Customer
        customer_name=extracted["customer_name"],
        customer_email=extracted["customer_email"],
        customer_phone=extracted["customer_phone"],
        phone_number=extracted["customer_phone"],
        customer_company=extracted["customer_company"],

        # Load Details / Locations
        from_address=extracted["origin_raw"] or (f"{extracted['origin_city']}, {extracted['origin_state']} {extracted.get('origin_zip') or ''}".strip() if extracted.get("origin_city") else None),
        origin_city=extracted["origin_city"],
        origin_state=extracted["origin_state"],
        origin_zip=extracted["origin_zip"],
        origin_raw=extracted["origin_raw"],
        to_address=extracted["destination_raw"] or (f"{extracted['destination_city']}, {extracted['destination_state']} {extracted.get('destination_zip') or ''}".strip() if extracted.get("destination_city") else None),
        destination_city=extracted["destination_city"],
        destination_state=extracted["destination_state"],
        destination_zip=extracted["destination_zip"],
        destination_raw=extracted["destination_raw"],
        pickup_date=extracted["pickup_date"],
        pickup_time_window=extracted["pickup_time_window"],
        delivery_date=extracted["delivery_date"],
        delivery_time_window=extracted["delivery_time_window"],
        equipment_type=extracted["equipment_type"],
        item_transport=extracted["commodity"],
        commodity=extracted["commodity"],
        weight_lbs=extracted["weight_lbs"],
        weight=extracted["weight_lbs"],
        pallet_count=extracted["pallet_count"],
        dimensions=extracted["dimensions"],
        special_requirements=extracted["special_requirements"],

        # Verification & Transparency
        missing_fields=extracted["missing_fields"],
        evidence_map=extracted["evidence_map"],
        raw_text=extracted["raw_text"],

        # Quoting
        status="PENDING_REVIEW",
        draft_quote_amount=draft_quote,
        quote_breakdown=quote_breakdown,
        quote_currency="USD"
    )

    db.add(rfq_record)
    db.commit()
    db.refresh(rfq_record)

    return rfq_record


@router.post("/upload-and-send", status_code=status.HTTP_201_CREATED, dependencies=[Depends(_require_broker)])
async def upload_rfq_file_and_send(
    file: UploadFile = File(..., description="Upload PDF, email (.eml/.msg), text, or image file"),
    recipient_email: Optional[str] = Form(None, description="Optional override email (defaults to email found inside the document)"),
    auto_send: bool = Form(False, description="Deprecated; quotes require broker approval before sending"),
    db: Session = Depends(get_db),
):
    """Upload a shipment request, extract and price it, then hold it for broker review."""
    from app.services.customer_service import enrich_customer_from_history
    from app.services.llm_rfq_extractor import extract_hybrid as extract_rfq_hybrid
    from app.services.quotation_automation import create_inbox_quotation, deliver_approved_quotation
    from email_extractor.services.smtp_service import MailSendError

    doc_meta = await FileStorageService.save_upload_file(file, RFQ_DOCUMENT_EXTENSIONS)
    doc_record = RFQDocument(
        id=doc_meta["id"],
        original_filename=doc_meta["original_filename"],
        stored_path=doc_meta["stored_path"],
        file_size_bytes=doc_meta["file_size_bytes"],
        mime_type=doc_meta["mime_type"],
        file_hash_sha256=doc_meta["file_hash_sha256"],
    )
    db.add(doc_record)
    db.commit()
    db.refresh(doc_record)

    ext = doc_meta["extension"].lower()
    file_path = doc_meta["stored_path"]
    parsed_content = {"full_text": "", "subject": "", "sender_name": None, "sender_email": None, "body": ""}
    ocr_status = None
    if ext == ".eml":
        parsed_content = EmailParser.parse_eml_file(file_path)
    elif ext == ".msg":
        parsed_content = EmailParser.parse_msg_file(file_path)
    elif ext == ".pdf":
        pdf_res = PDFParser.parse_pdf_file(file_path)
        parsed_content["full_text"] = pdf_res["full_text"]
        parsed_content["body"] = pdf_res["full_text"]
        parsed_content["pages"] = pdf_res.get("pages") or []
    elif ext in {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}:
        ocr_res = OCRService.extract_text_from_image(file_path, page_num=1)
        parsed_content["full_text"] = ocr_res["text"]
        parsed_content["body"] = ocr_res["text"]
        ocr_status = ocr_res.get("status")
    elif ext == ".txt":
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
        parsed_content["full_text"] = txt
        parsed_content["body"] = txt

    extracted, provider = extract_rfq_hybrid(parsed_content)
    extracted.setdefault("evidence_map", {})["_extraction"] = {"provider": provider}
    if extracted.get("is_rfq", True):
        extracted = enrich_customer_from_history(db, extracted)
    if recipient_email and recipient_email.strip():
        extracted["customer_email"] = recipient_email.strip()

    rfq_record = RFQRecord(
        tenant_id=settings.MAPS_TENANT_ID or None,
        document_id=doc_record.id,
        source_type="MANUAL_UPLOAD",
        is_rfq=bool(extracted.get("is_rfq", True)),
        rfq_classification=extracted.get("rfq_classification") or "SPOT_QUOTE",
        confidence_score=float(extracted.get("confidence_score") or 0.9),
        customer_name=extracted.get("customer_name"),
        customer_email=extracted.get("customer_email"),
        customer_phone=extracted.get("customer_phone"),
        phone_number=extracted.get("customer_phone"),
        customer_company=extracted.get("customer_company"),
        from_address=extracted.get("origin_raw"),
        origin_city=extracted.get("origin_city"),
        origin_state=extracted.get("origin_state"),
        origin_zip=extracted.get("origin_zip"),
        origin_raw=extracted.get("origin_raw"),
        to_address=extracted.get("destination_raw"),
        destination_city=extracted.get("destination_city"),
        destination_state=extracted.get("destination_state"),
        destination_zip=extracted.get("destination_zip"),
        destination_raw=extracted.get("destination_raw"),
        pickup_date=extracted.get("pickup_date"),
        pickup_time_window=extracted.get("pickup_time_window"),
        delivery_date=extracted.get("delivery_date"),
        delivery_time_window=extracted.get("delivery_time_window"),
        equipment_type=extracted.get("equipment_type"),
        item_transport=extracted.get("commodity"),
        commodity=extracted.get("commodity"),
        weight_lbs=extracted.get("weight_lbs"),
        weight=extracted.get("weight_lbs"),
        pallet_count=extracted.get("pallet_count"),
        dimensions=extracted.get("dimensions"),
        special_requirements=extracted.get("special_requirements") or [],
        missing_fields=extracted.get("missing_fields") or [],
        evidence_map=extracted.get("evidence_map") or {},
        raw_text=extracted.get("raw_text") or parsed_content.get("full_text"),
        status="PENDING_REVIEW",
        quote_currency="USD",
    )
    db.add(rfq_record)
    db.flush()

    quotation, eligible_to_send = create_inbox_quotation(db, rfq_record, allow_auto_send=auto_send)
    db.commit()
    db.refresh(rfq_record)

    sent = False
    delivery_error = None
    if eligible_to_send and auto_send:
        try:
            deliver_approved_quotation(db, quotation, rfq_record)
            sent = True
        except MailSendError as exc:
            delivery_error = str(exc)

    return {
        "rfq_id": rfq_record.id,
        "document_id": doc_record.id,
        "quotation_id": quotation.id,
        "rfq_status": rfq_record.status,
        "quotation_status": quotation.status,
        "extraction_provider": provider,
        "ocr_status": ocr_status,
        "recommended_vehicle": rfq_record.equipment_type,
        "quote_amount": float(quotation.approved_amount or quotation.recommended_amount) if (quotation.approved_amount or quotation.recommended_amount) is not None else None,
        "recipient_email": rfq_record.customer_email,
        "sent": sent,
        "delivery_error": delivery_error,
        "mandatory_missing_fields": (quotation.result.get("automatic_workflow") or {}).get("mandatory_missing_fields") or [],
    }


@router.post("/upload-csv-and-send", status_code=status.HTTP_201_CREATED, dependencies=[Depends(_require_broker)])
async def upload_csv_rfqs_and_send(
    file: UploadFile = File(..., description="Upload CSV file with customer RFQ rows"),
    recipient_email: Optional[str] = Form(None, description="Optional override destination email for all rows"),
    auto_send: bool = Form(False, description="Deprecated; quotes require broker approval before sending"),
    db: Session = Depends(get_db),
):
    """Upload a CSV of RFQ records, calculate draft quotes, and hold them for broker review."""
    from app.services.csv_upload import read_validated_csv
    from app.services.quotation_automation import create_inbox_quotation, deliver_approved_quotation
    from email_extractor.services.smtp_service import MailSendError

    _, rows = await read_validated_csv(
        file,
        allowed_columns=RFQ_CSV_COLUMNS,
        require_any_columns={"customer_email", "origin_city", "origin_zip", "destination_city", "destination_zip"},
    )
    results = []
    for idx, row in enumerate(rows, start=1):
        target_email = (recipient_email or row.get("customer_email") or "").strip() or None
        weight_raw = row.get("weight_lbs") or row.get("weight")
        pallets_raw = row.get("pallet_count") or row.get("pallets")
        try:
            weight_val = float(weight_raw) if weight_raw not in (None, "") else None
            if weight_val is not None and (not math.isfinite(weight_val) or weight_val <= 0):
                raise ValueError("weight_lbs must be a positive finite number")
            pallets_val = int(float(pallets_raw)) if pallets_raw not in (None, "") else None
            if pallets_val is not None and pallets_val < 0:
                raise ValueError("pallet_count cannot be negative")
            pickup_date = _parse_import_date(row.get("pickup_date"))
            delivery_date = _parse_import_date(row.get("delivery_date"))
        except (TypeError, ValueError, OverflowError) as exc:
            results.append({"row": idx, "sent": False, "error": str(exc)})
            continue
        reqs_raw = (row.get("special_requirements") or "").strip()
        special_reqs = [s.strip() for s in reqs_raw.split("|") if s.strip()] if reqs_raw else []

        rfq_record = RFQRecord(
            tenant_id=settings.MAPS_TENANT_ID or None,
            source_type="MANUAL_UPLOAD",
            is_rfq=True,
            rfq_classification="SPOT_QUOTE",
            confidence_score=1.0,
            customer_name=(row.get("customer_name") or "").strip() or None,
            customer_email=target_email,
            customer_phone=(row.get("customer_phone") or "").strip() or None,
            phone_number=(row.get("customer_phone") or "").strip() or None,
            customer_company=(row.get("customer_company") or "").strip() or None,
            origin_city=(row.get("origin_city") or "").strip() or None,
            origin_state=(row.get("origin_state") or "").strip() or None,
            origin_zip=(row.get("origin_zip") or "").strip() or None,
            destination_city=(row.get("destination_city") or "").strip() or None,
            destination_state=(row.get("destination_state") or "").strip() or None,
            destination_zip=(row.get("destination_zip") or "").strip() or None,
            pickup_date=pickup_date,
            delivery_date=delivery_date,
            equipment_type=(row.get("equipment_type") or "").strip() or None,
            commodity=(row.get("commodity") or "").strip() or None,
            item_transport=(row.get("commodity") or "").strip() or None,
            weight_lbs=weight_val,
            weight=weight_val,
            pallet_count=pallets_val,
            special_requirements=special_reqs,
            missing_fields=[],
            evidence_map={"_extraction": {"provider": "csv_upload", "row": idx}},
            raw_text=str(dict(row)),
            status="PENDING_REVIEW",
            quote_currency="USD",
        )
        db.add(rfq_record)
        db.flush()

        quotation, eligible = create_inbox_quotation(db, rfq_record, allow_auto_send=auto_send)
        db.commit()
        db.refresh(rfq_record)

        sent = False
        delivery_error = None
        if eligible and auto_send:
            try:
                deliver_approved_quotation(db, quotation, rfq_record)
                sent = True
            except MailSendError as exc:
                delivery_error = str(exc)

        results.append({
            "row": idx,
            "rfq_id": rfq_record.id,
            "quotation_id": quotation.id,
            "recipient_email": rfq_record.customer_email,
            "recommended_vehicle": rfq_record.equipment_type,
            "quote_amount": float(quotation.approved_amount or quotation.recommended_amount) if (quotation.approved_amount or quotation.recommended_amount) is not None else None,
            "quotation_status": quotation.status,
            "sent": sent,
            "delivery_error": delivery_error,
        })
    return {"processed_rows": len(results), "sent_count": sum(1 for r in results if r["sent"]), "results": results}


@router.post("/inbox/sync", dependencies=[Depends(protect)])
async def sync_inbox(db: Session = Depends(get_db)):
    """Compatibility endpoint; uses the RFQ-only configured mailbox sync."""
    from app.config import settings
    from email_extractor.services.imap_service import sync_mailbox, MailboxError
    try:
        folders = [name.strip() for name in settings.EMAIL_SYNC_FOLDERS.split(",") if name.strip()]
        results = [sync_mailbox(db, folder=folder) for folder in folders]
        return {
            "processed_count": sum(item["processed_count"] for item in results),
            "rfq_count": sum(item["rfq_count"] for item in results),
            "skipped_non_rfq_count": sum(item.get("skipped_non_rfq_count", 0) for item in results),
            "folders": results,
        }
    except MailboxError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Inbox sync failed: {exc}") from exc


@router.get("/customer-history", dependencies=[Depends(protect)])
def customer_rfq_history(
    email: str = Query(..., min_length=3, max_length=320),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Find a customer's separate RFQs by normalized email address."""
    normalized_email = email.strip().lower()
    customer_query = db.query(RFQRecord).filter(
        RFQRecord.is_rfq.is_(True), func.lower(RFQRecord.customer_email) == normalized_email
    )
    total = customer_query.count()
    records = customer_query.order_by(RFQRecord.created_at.desc()).limit(limit).all()
    return {
        "customer_email": normalized_email,
        "rfq_count": total,
        "returned_count": len(records),
        "items": [
            {
                "rfq_id": row.id,
                "source_email_id": row.source_email_id,
                "customer_name": row.customer_name,
                "customer_company": row.customer_company,
                "status": row.status,
                "customer_response_status": row.customer_response_status,
                "customer_reply_email_id": row.customer_reply_email_id,
                "customer_replied_at": row.customer_replied_at,
                "created_at": row.created_at,
                "lane": {
                    "origin_city": row.origin_city,
                    "origin_state": row.origin_state,
                    "destination_city": row.destination_city,
                    "destination_state": row.destination_state,
                },
                "pickup_date": row.pickup_date,
                "delivery_date": row.delivery_date,
                "commodity": row.commodity or row.item_transport,
                "equipment_type": row.equipment_type,
                "quote_amount": row.draft_quote_amount,
                "quote_currency": row.quote_currency,
            }
            for row in records
        ],
    }


@router.get("/dashboard", response_model=RFQDashboardResponse, dependencies=[Depends(protect)])
def rfq_dashboard(
    period: str = Query("day", pattern="^(day|month|year)$"),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    source_type: str | None = Query(None),
    db: Session = Depends(get_db),
):
    """SQL-aggregated RFQ and quote dashboard. Unsupported domains stay null/unavailable."""
    today = date.today()
    end = date_to or today
    start = date_from or (end - timedelta(days=29))
    if end < start:
        raise HTTPException(status_code=422, detail="date_to must be on or after date_from")
    from app.services.rfq_dashboard_service import build_rfq_dashboard
    return build_rfq_dashboard(db, period, start, end, source_type)

@router.get("", response_model=RFQListResponse)
def list_rfqs(
    status_filter: Optional[str] = Query(None, alias="status", description="Filter by status (e.g. PENDING_REVIEW, APPROVED)"),
    is_rfq: Optional[bool] = Query(None, description="Filter by is_rfq"),
    source_type: Optional[str] = Query(None, description="Filter by source (MANUAL_UPLOAD or SHARED_INBOX)"),
    customer_response_status: Optional[str] = Query(None, description="Filter by customer response state"),
    search: Optional[str] = Query(None, min_length=2, max_length=120, description="Search customer, city, state, ZIP, or load reference"),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db)
):
    """List all RFQs with filtering and pagination."""
    query = db.query(RFQRecord)
    if status_filter:
        query = query.filter(RFQRecord.status == status_filter.upper())
    if is_rfq is not None:
        query = query.filter(RFQRecord.is_rfq == is_rfq)
    if source_type:
        query = query.filter(RFQRecord.source_type == source_type.upper())
    if customer_response_status:
        query = query.filter(RFQRecord.customer_response_status == customer_response_status.upper())
    if search:
        pattern = f"%{search.strip()}%"
        query = query.filter(or_(
            RFQRecord.customer_name.ilike(pattern), RFQRecord.customer_company.ilike(pattern),
            RFQRecord.customer_email.ilike(pattern), RFQRecord.origin_city.ilike(pattern),
            RFQRecord.origin_state.ilike(pattern), RFQRecord.origin_zip.ilike(pattern),
            RFQRecord.destination_city.ilike(pattern), RFQRecord.destination_state.ilike(pattern),
            RFQRecord.destination_zip.ilike(pattern), RFQRecord.id.ilike(pattern),
        ))

    total = query.count()
    items = query.order_by(RFQRecord.created_at.desc()).offset(skip).limit(limit).all()

    return RFQListResponse(total=total, items=items)


@router.patch("/{rfq_id}/outcome", dependencies=[Depends(_require_broker)])
def update_quote_outcome(rfq_id: str, payload: QuoteOutcomeUpdate, db: Session = Depends(get_db)):
    """FR-005: Let a broker record a quote as won, lost, or still pending."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if rfq is None:
        raise HTTPException(status_code=404, detail="RFQ not found")
    response_status = {"WON": "ACCEPTED", "LOST": "DECLINED", "PENDING": "AWAITING_REPLY"}[payload.outcome]
    rfq.customer_response_status = response_status
    rfq.closed_at = datetime.now(timezone.utc) if payload.outcome in {"WON", "LOST"} else None
    if payload.notes is not None:
        rfq.broker_notes = payload.notes
    latest = (db.query(QuotationCalculation)
              .filter(QuotationCalculation.rfq_id == rfq.id)
              .order_by(QuotationCalculation.created_at.desc())
              .first())
    if latest:
        db.add(QuotationAuditLog(
            quotation_id=latest.id,
            action="OUTCOME_RECORDED",
            actor="broker",
            details={"outcome": payload.outcome, "notes": payload.notes},
        ))
    db.commit()
    return {"rfq_id": rfq.id, "outcome": payload.outcome, "customer_response_status": response_status}

@router.get("/{rfq_id}", response_model=RFQResponse)
def get_rfq(rfq_id: str, db: Session = Depends(get_db)):
    """Retrieve full details, customer information, evidence map, and draft quote for a specific RFQ."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RFQ with ID '{rfq_id}' not found."
        )
    return rfq


def _apply_email_extraction(rfq: RFQRecord, data: dict, provider: str):
    rfq.rfq_classification = data["rfq_classification"]
    rfq.confidence_score = data["confidence_score"]
    for name in ("customer_name", "customer_email", "customer_phone", "customer_company", "origin_city", "origin_state", "origin_zip", "origin_raw", "destination_city", "destination_state", "destination_zip", "destination_raw", "pickup_date", "pickup_time_window", "delivery_date", "delivery_time_window", "equipment_type", "commodity", "weight_lbs", "pallet_count", "dimensions", "special_requirements", "missing_fields", "evidence_map", "raw_text"):
        setattr(rfq, name, data.get(name))
    rfq.from_address = data.get("origin_raw")
    rfq.to_address = data.get("destination_raw")
    rfq.item_transport = data.get("commodity")
    rfq.weight = data.get("weight_lbs")
    rfq.phone_number = data.get("customer_phone")
    rfq.evidence_map = {**(rfq.evidence_map or {}), "_extraction": {"provider": provider}}


@router.post("/{rfq_id}/extract-nlp", response_model=RFQResponse, dependencies=[Depends(_require_broker)])
def reextract_rfq_with_nlp(rfq_id: str, db: Session = Depends(get_db)):
    """Re-run local NLP extraction for an already stored inbox RFQ; no API key needed."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter_by(id=rfq_id).first()
    if not rfq:
        raise HTTPException(404, "RFQ not found")
    if not rfq.source_email_id:
        raise HTTPException(409, "RFQ has no linked source email")
    email = db.query(EmailRecord).filter_by(id=rfq.source_email_id).first()
    if not email:
        raise HTTPException(404, "Source email not found")
    body = email.body_text or email.body_html or ""
    full_text = "\n".join((email.subject or "", f"From: {email.sender_name or ''} <{email.sender_email or ''}>", body))
    try:
        data = extract_rfq_with_local_nlp({
            "full_text": full_text, "body": body, "subject": email.subject or "",
            "sender_email": email.sender_email, "sender_name": email.sender_name,
        })
    except Exception as exc:
        raise HTTPException(500, "Local NLP extraction failed; the existing RFQ data was left unchanged") from exc
    if not data.get("is_rfq"):
        raise HTTPException(422, "Local NLP did not classify the source message as a freight RFQ")
    _apply_email_extraction(rfq, data, "local_nlp")
    db.commit()
    db.refresh(rfq)
    return rfq


@router.post("/{rfq_id}/extract-llm", response_model=RFQResponse, dependencies=[Depends(_require_broker)])
def reextract_rfq_with_llm(rfq_id: str, db: Session = Depends(get_db)):
    """Re-run grounded OpenAI extraction for an already stored inbox RFQ."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    if not llm_configured():
        raise HTTPException(503, "Set OLLAMA_BASE_URL or OPENAI_API_KEY before using LLM RFQ extraction")
    rfq = db.query(RFQRecord).filter_by(id=rfq_id).first()
    if not rfq:
        raise HTTPException(404, "RFQ not found")
    if not rfq.source_email_id:
        raise HTTPException(409, "RFQ has no linked source email")
    email = db.query(EmailRecord).filter_by(id=rfq.source_email_id).first()
    if not email:
        raise HTTPException(404, "Source email not found")
    body = email.body_text or email.body_html or ""
    full_text = "\n".join((email.subject or "", f"From: {email.sender_name or ''} <{email.sender_email or ''}>", body))
    try:
        data = extract_rfq_with_llm({
            "full_text": full_text, "body": body, "subject": email.subject or "",
            "sender_email": email.sender_email, "sender_name": email.sender_name,
        })
    except Exception as exc:
        raise HTTPException(502, "LLM extraction failed; the existing RFQ data was left unchanged") from exc
    if not data.get("is_rfq"):
        raise HTTPException(422, "LLM did not classify the source message as a freight RFQ")
    _apply_email_extraction(rfq, data, f"{llm_provider() or 'openai'}_llm")
    db.commit()
    db.refresh(rfq)
    return rfq

@router.put("/{rfq_id}/quote", response_model=RFQResponse, dependencies=[Depends(_require_broker)])
def update_broker_quote(
    rfq_id: str,
    update_data: RFQUpdateQuoteRequest,
    db: Session = Depends(get_db)
):
    """
    Broker review endpoint:
    - Adjust draft quote amount
    - Edit/correct customer info or load details
    - Approve, reject, or mark as quoted
    - Automatically updates missing fields list if fields were resolved
    """
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RFQ with ID '{rfq_id}' not found."
        )

    if rfq.status == "QUOTED":
        supplied_fields = set(update_data.model_dump(exclude_unset=True))
        if supplied_fields - {"broker_notes"}:
            raise HTTPException(status_code=409, detail="This quote was already sent. Keep its sent RFQ snapshot unchanged; create a new RFQ for revised load details or pricing.")

    supplied_fields = set(update_data.model_dump(exclude_unset=True))
    material_edit = bool(supplied_fields - {"broker_notes", "status"})
    was_approved = rfq.status == "APPROVED"

    # Update quote fields
    if update_data.draft_quote_amount is not None:
        rfq.draft_quote_amount = update_data.draft_quote_amount
    if update_data.quote_currency:
        rfq.quote_currency = update_data.quote_currency
    if update_data.status:
        requested_status = update_data.status.upper()
        allowed_statuses = {"PENDING_REVIEW", "APPROVED", "REJECTED", "QUOTED"}
        if requested_status not in allowed_statuses:
            raise HTTPException(status_code=422, detail=f"Status must be one of: {', '.join(sorted(allowed_statuses))}.")
        if requested_status == "QUOTED":
            raise HTTPException(status_code=409, detail="Set status to APPROVED, then use POST /api/v1/rfq/{rfq_id}/send-quote to send and mark it QUOTED.")
        if rfq.status == "QUOTED" and requested_status != "QUOTED":
            raise HTTPException(status_code=409, detail="A sent quote cannot be moved to another status. Create a new RFQ for a new customer request.")
        rfq.status = requested_status
        rfq.closed_at = datetime.now(timezone.utc) if requested_status == "REJECTED" else None
    if update_data.broker_notes is not None:
        rfq.broker_notes = update_data.broker_notes

    # Update editable customer fields
    if update_data.customer_name is not None:
        rfq.customer_name = update_data.customer_name
    if update_data.customer_email is not None:
        rfq.customer_email = update_data.customer_email
    if update_data.customer_phone is not None:
        rfq.customer_phone = update_data.customer_phone
        rfq.phone_number = update_data.customer_phone
    if update_data.customer_company is not None:
        rfq.customer_company = update_data.customer_company

    # Update load fields
    if update_data.origin_city is not None:
        rfq.origin_city = update_data.origin_city
    if update_data.origin_state is not None:
        rfq.origin_state = update_data.origin_state
    if update_data.origin_zip is not None:
        rfq.origin_zip = update_data.origin_zip
    if update_data.origin_raw is not None:
        rfq.origin_raw = update_data.origin_raw
        rfq.from_address = update_data.origin_raw
    if update_data.from_address is not None:
        rfq.from_address = update_data.from_address
        rfq.origin_raw = update_data.from_address
    if update_data.destination_city is not None:
        rfq.destination_city = update_data.destination_city
    if update_data.destination_state is not None:
        rfq.destination_state = update_data.destination_state
    if update_data.destination_zip is not None:
        rfq.destination_zip = update_data.destination_zip
    if update_data.destination_raw is not None:
        rfq.destination_raw = update_data.destination_raw
        rfq.to_address = update_data.destination_raw
    if update_data.to_address is not None:
        rfq.to_address = update_data.to_address
        rfq.destination_raw = update_data.to_address
    if update_data.pickup_date is not None:
        rfq.pickup_date = update_data.pickup_date
    if update_data.delivery_date is not None:
        rfq.delivery_date = update_data.delivery_date
    if update_data.equipment_type is not None:
        rfq.equipment_type = update_data.equipment_type
    if update_data.weight_lbs is not None:
        rfq.weight_lbs = update_data.weight_lbs
        rfq.weight = update_data.weight_lbs
    if update_data.commodity is not None:
        rfq.commodity = update_data.commodity
        rfq.item_transport = update_data.commodity
    if update_data.special_requirements is not None:
        rfq.special_requirements = update_data.special_requirements

    # Recalculate missing fields based on current values
    new_missing = []
    if not rfq.customer_email or "@" not in rfq.customer_email:
        new_missing.append("customer_email")
    phone_digits = "".join(char for char in (rfq.customer_phone or rfq.phone_number or "") if char.isdigit())
    if len(phone_digits) < 7:
        new_missing.append("customer_phone")
    if not (rfq.origin_zip or (rfq.origin_city and rfq.origin_state) or rfq.origin_raw or rfq.from_address):
        new_missing.append("origin")
    if not (rfq.destination_zip or (rfq.destination_city and rfq.destination_state) or rfq.destination_raw or rfq.to_address):
        new_missing.append("destination")
    if not rfq.pickup_date:
        new_missing.append("pickup_date")
    if not (rfq.commodity or rfq.item_transport):
        new_missing.append("commodity")
    if not rfq.equipment_type:
        new_missing.append("equipment_type")
    if not rfq.weight_lbs:
        new_missing.append("weight_lbs")
    rfq.missing_fields = new_missing

    recalculated_breakdown = QuoteService.calculate_detailed_quote({
        "origin_city": rfq.origin_city, "origin_state": rfq.origin_state, "origin_zip": rfq.origin_zip,
        "destination_city": rfq.destination_city, "destination_state": rfq.destination_state,
        "destination_zip": rfq.destination_zip, "equipment_type": rfq.equipment_type,
        "commodity": rfq.commodity or rfq.item_transport,
        "weight_lbs": rfq.weight_lbs or rfq.weight,
        "pallet_count": rfq.pallet_count, "dimensions": rfq.dimensions,
        "special_requirements": rfq.special_requirements or [], "missing_fields": rfq.missing_fields or [],
    })
    if recalculated_breakdown:
        rfq.quote_breakdown = recalculated_breakdown
        if update_data.draft_quote_amount is None:
            rfq.draft_quote_amount = recalculated_breakdown["pricing_recommendations"]["recommended_quote"]

    if was_approved and material_edit:
        if not (update_data.status and update_data.status.upper() == "APPROVED"):
            rfq.status = "PENDING_REVIEW"
            rfq.closed_at = None
        breakdown_copy = dict(rfq.quote_breakdown or {})
        breakdown_copy.pop("approval_hash", None)
        rfq.quote_breakdown = breakdown_copy
        if latest_quote := (db.query(QuotationCalculation)
                            .filter(QuotationCalculation.rfq_id == rfq.id)
                            .order_by(QuotationCalculation.created_at.desc())
                            .first()):
            if latest_quote.status not in {"SENT", "SUPERSEDED"}:
                latest_quote.status = "SUPERSEDED"
                latest_quote.approval_hash = None

    if update_data.status and update_data.status.upper() == "APPROVED":
        pricing_result = (rfq.quote_breakdown or {}).get("pricing_recommendations") or {}
        rule = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == (rfq.customer_email or "").strip().casefold()).first()
        _require_minimum_margin(
            rfq.draft_quote_amount,
            (rfq.quote_breakdown or {}).get("carrier_cost_total"),
            rule.min_margin_percent if rule else pricing_result.get("min_margin_percent"),
        )
        missing = missing_approval_fields(rfq)
        if missing:
            raise HTTPException(status_code=422, detail={"message": "Required shipment fields are missing", "missing_fields": missing})
        breakdown_copy = dict(rfq.quote_breakdown or {})
        pricing_copy = dict(breakdown_copy.get("pricing_recommendations") or {})
        expiry_hours = rule.quote_expiry_hours if rule else settings.DEFAULT_QUOTE_EXPIRY_HOURS
        pricing_copy["valid_until"] = (datetime.now(timezone.utc) + timedelta(hours=expiry_hours)).strftime("%Y-%m-%d %H:%M UTC")
        pricing_copy["min_margin_percent"] = rule.min_margin_percent if rule else settings.MIN_MARGIN_PERCENT
        breakdown_copy["pricing_recommendations"] = pricing_copy
        breakdown_copy["approval_hash"] = quote_approval_hash(
            rfq, rfq.draft_quote_amount, breakdown_copy.get("carrier_cost_total"),
        )
        rfq.quote_breakdown = breakdown_copy
        rfq.closed_at = None

    latest_quote = (db.query(QuotationCalculation)
                    .filter(QuotationCalculation.rfq_id == rfq.id)
                    .order_by(QuotationCalculation.created_at.desc())
                    .first())
    if latest_quote:
        db.add(QuotationAuditLog(
            quotation_id=latest_quote.id,
            action="RFQ_REVIEW_EDITED",
            actor="broker",
            details={"fields": list(update_data.model_dump(exclude_unset=True)), "rfq_status": rfq.status},
        ))

    db.commit()
    db.refresh(rfq)
    return rfq

@router.get("/{rfq_id}/download")
def download_original_file(rfq_id: str, db: Session = Depends(get_db)):
    """Downloads the original uploaded file for audit / verification."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq or not rfq.document:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document or RFQ record not found."
        )

    file_path = rfq.document.stored_path
    if not os.path.exists(file_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="File on disk was not found."
        )

    return FileResponse(
        path=file_path,
        filename=rfq.document.original_filename,
        media_type=rfq.document.mime_type or "application/octet-stream"
    )

@router.get("/{rfq_id}/matched-carriers")
def get_matched_carriers(
    rfq_id: str,
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db)
):
    """
    Finds vetted motor carriers from the carrier database matching this RFQ's
    lane (origin/destination states), equipment type (e.g. Reefer, Flatbed), and cargo.
    """
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RFQ record '{rfq_id}' not found."
        )

    try:
        from data_pipeline.carrier_service import CarrierService
        matched = CarrierService.match_carriers_for_rfq(
            origin_state=rfq.origin_state,
            destination_state=rfq.destination_state,
            equipment_type=rfq.equipment_type,
            commodity=rfq.commodity or rfq.item_transport,
            limit=limit
        )
    except Exception:
        matched = []

    origin_display = f"{rfq.origin_city}, {rfq.origin_state}" if rfq.origin_city and rfq.origin_state else (rfq.origin_raw or "Unspecified")
    dest_display = f"{rfq.destination_city}, {rfq.destination_state}" if rfq.destination_city and rfq.destination_state else (rfq.destination_raw or "Unspecified")

    return {
        "rfq_id": rfq.id,
        "lane": f"{origin_display} -> {dest_display}",
        "origin_state": rfq.origin_state,
        "destination_state": rfq.destination_state,
        "equipment_type": rfq.equipment_type,
        "matched_carriers_count": len(matched),
        "carriers": matched
    }

@router.get("/{rfq_id}/quote-breakdown", dependencies=[Depends(protect)])
def get_quote_breakdown(rfq_id: str, db: Session = Depends(get_db)):
    """
    Returns the complete, transparent cost and quote calculation breakdown
    for an RFQ: fuel, driver pay, operational overhead, terrain climb,
    equipment surcharges, broker margin, and floor/recommended/ceiling price tiers.
    """
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RFQ record '{rfq_id}' not found."
        )

    rfq_data = {
        "origin_city": rfq.origin_city,
        "origin_state": rfq.origin_state,
        "origin_zip": rfq.origin_zip,
        "destination_city": rfq.destination_city,
        "destination_state": rfq.destination_state,
        "destination_zip": rfq.destination_zip,
        "equipment_type": rfq.equipment_type,
        "commodity": rfq.commodity or rfq.item_transport,
        "weight_lbs": rfq.weight_lbs or rfq.weight,
        "pallet_count": rfq.pallet_count,
        "dimensions": rfq.dimensions,
        "special_requirements": rfq.special_requirements or [],
        "missing_fields": rfq.missing_fields or []
    }

    breakdown = QuoteService.calculate_detailed_quote(rfq_data)
    if not breakdown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot calculate quote: origin and destination must be resolvable and OSRM must return a road route. Check the location details and OSRM availability."
        )

    return {
        "rfq_id": rfq.id,
        "customer_name": rfq.customer_name,
        "customer_company": rfq.customer_company,
        "item_transport": rfq.item_transport or rfq.commodity,
        "weight_lbs": rfq.weight_lbs or rfq.weight,
        "breakdown": breakdown
    }


def _customer_quote_email(rfq: RFQRecord, breakdown: dict) -> dict:
    if not rfq.customer_email or "@" not in rfq.customer_email:
        raise HTTPException(status_code=422, detail="This RFQ has no valid customer email address.")
    source = rfq.source_email
    original_subject = (source.subject or "").strip() if source else ""
    if original_subject:
        subject = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"
    else:
        subject = f"Freight quote: {breakdown['lane']}"

    amount = (rfq.draft_quote_amount if rfq.status in {"APPROVED", "QUOTED"} and rfq.draft_quote_amount is not None
              else breakdown["pricing_recommendations"]["recommended_quote"])
    miles = breakdown["road_miles"]
    rate = round(amount / miles, 2) if miles else 0.0
    customer_name = rfq.customer_name or "there"
    lines = [
        f"Hello {customer_name},",
        "",
        "Thank you for your freight quote request. Here is our quote based on the load details provided:",
        f"Route: {breakdown['lane']}",
        f"Estimated road distance: {breakdown['road_miles']:,.0f} miles",
    ]
    if rfq.pickup_date:
        lines.append(f"Pickup date: {rfq.pickup_date}")
    if rfq.delivery_date:
        lines.append(f"Delivery date: {rfq.delivery_date}")
    if rfq.equipment_type:
        lines.append(f"Equipment: {rfq.equipment_type}")
    lines.extend([
        f"Rate: ${rate:,.2f} per mile",
        f"Total quote: ${amount:,.2f} {rfq.quote_currency or 'USD'}",
        "",
        "Please reply to this email if you would like to proceed or if any load details need to be corrected.",
        "",
        "Regards,",
        "Freight Quotes Team",
    ])
    return {
        "to": rfq.customer_email,
        "subject": subject,
        "text": "\n".join(lines),
        "amount": amount,
        "rate_per_mile": rate,
        "in_reply_to": source.message_id if source else None,
    }


@router.get("/{rfq_id}/quote-preview", dependencies=[Depends(protect)])
def preview_customer_quote(rfq_id: str, db: Session = Depends(get_db)):
    """Preview the customer-facing quote email without sending it."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    rfq_data = {
        "origin_city": rfq.origin_city, "origin_state": rfq.origin_state, "origin_zip": rfq.origin_zip,
        "destination_city": rfq.destination_city, "destination_state": rfq.destination_state,
        "destination_zip": rfq.destination_zip, "equipment_type": rfq.equipment_type,
        "commodity": rfq.commodity or rfq.item_transport,
        "weight_lbs": rfq.weight_lbs or rfq.weight, "special_requirements": rfq.special_requirements or [],
        "pallet_count": rfq.pallet_count, "dimensions": rfq.dimensions,
        "missing_fields": rfq.missing_fields or [],
    }
    breakdown = QuoteService.calculate_detailed_quote(rfq_data)
    if not breakdown:
        raise HTTPException(status_code=422, detail="Cannot prepare quote: origin and destination are required.")
    draft = _customer_quote_email(rfq, breakdown)
    return {"rfq_id": rfq.id, "status": rfq.status, "pricing_source": breakdown["pricing_source"],
            "recipient": draft["to"], "subject": draft["subject"], "message": draft["text"],
            "quote_amount": draft["amount"], "distance_miles": breakdown["road_miles"],
            "distance_source": breakdown["distance_source"]}


@router.post("/{rfq_id}/send-quote", dependencies=[Depends(_require_broker)])
def send_customer_quote(rfq_id: str, db: Session = Depends(get_db)):
    """Send the reviewed freight quote as a reply to the customer's source email."""
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(status_code=404, detail="RFQ not found")
    if rfq.source_type == "SIMULATOR":
        raise HTTPException(status_code=409, detail="Simulator RFQs are sample data; external quote sending is disabled for them.")
    if rfq.status != "APPROVED":
        raise HTTPException(status_code=409, detail="Approve the quote first using PUT /api/v1/rfq/{rfq_id}/quote.")
    if rfq.customer_response_status == "SEND_QUEUED":
        raise HTTPException(status_code=409, detail="This customer quote is already queued for delivery.")
    if not rfq.customer_email or "@" not in rfq.customer_email:
        raise HTTPException(status_code=422, detail="This RFQ has no valid customer email address.")

    rfq_data = {
        "origin_city": rfq.origin_city, "origin_state": rfq.origin_state, "origin_zip": rfq.origin_zip,
        "destination_city": rfq.destination_city, "destination_state": rfq.destination_state,
        "destination_zip": rfq.destination_zip, "equipment_type": rfq.equipment_type,
        "commodity": rfq.commodity or rfq.item_transport,
        "weight_lbs": rfq.weight_lbs or rfq.weight, "special_requirements": rfq.special_requirements or [],
        "pallet_count": rfq.pallet_count, "dimensions": rfq.dimensions,
        "missing_fields": rfq.missing_fields or [],
    }
    breakdown = QuoteService.calculate_detailed_quote(rfq_data)
    if not breakdown:
        raise HTTPException(status_code=422, detail="Cannot send quote: origin and destination are required.")
    rule = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == (rfq.customer_email or "").strip().casefold()).first()
    _require_minimum_margin(rfq.draft_quote_amount, breakdown.get("carrier_cost_total"), rule.min_margin_percent if rule else None)
    approved_hash = (rfq.quote_breakdown or {}).get("approval_hash")
    expected_hash = quote_approval_hash(rfq, rfq.draft_quote_amount, breakdown.get("carrier_cost_total"))
    if not approved_hash or approved_hash != expected_hash:
        rfq.status = "PENDING_REVIEW"
        db.commit()
        raise HTTPException(status_code=409, detail="RFQ details changed after approval; review and approve the quote again")
    pricing_details = (rfq.quote_breakdown or {}).get("pricing_recommendations") or {}
    valid_until = pricing_details.get("valid_until")
    if valid_until:
        try:
            expires = datetime.strptime(valid_until, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            raise HTTPException(status_code=409, detail="Quote expiry is invalid; review the RFQ and approve it again")
        if expires <= datetime.now(timezone.utc):
            raise HTTPException(status_code=409, detail="Quote has expired; review the RFQ and approve it again")
    draft = _customer_quote_email(rfq, breakdown)
    if settings.EMAIL_CELERY_ENABLED:
        from email_queue.tasks import send_rfq_quote
        message_id = f"<rfq-{rfq.id}@freightiq.local>"
        rfq.customer_response_status = "SEND_QUEUED"
        db.commit()
        try:
            send_rfq_quote.delay(
                rfq.id, draft["to"], draft["subject"], draft["text"], draft["in_reply_to"],
                message_id, float(draft["amount"]), breakdown,
            )
        except Exception as exc:
            rfq.customer_response_status = "FAILED"
            db.commit()
            raise HTTPException(status_code=503, detail="Email queue is unavailable; quote was not sent") from exc
        return {"queued": True, "sent": False, "rfq_id": rfq.id, "recipient": draft["to"],
                "quote_amount": draft["amount"], "currency": rfq.quote_currency, "status": "QUEUED"}
    try:
        send_email([draft["to"]], draft["subject"], draft["text"], in_reply_to=draft["in_reply_to"])
    except MailSendError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    rfq.draft_quote_amount = draft["amount"]
    rfq.quote_breakdown = breakdown
    rfq.customer_price_amount = float(draft["amount"])
    rfq.carrier_cost_amount = float(breakdown["carrier_cost_total"])
    rfq.quote_sent_at = datetime.now(timezone.utc)
    rfq.customer_response_status = "AWAITING_REPLY"
    rfq.status = "QUOTED"
    db.commit()
    db.refresh(rfq)
    return {"sent": True, "rfq_id": rfq.id, "recipient": draft["to"],
            "quote_amount": draft["amount"], "currency": rfq.quote_currency,
            "status": rfq.status}
