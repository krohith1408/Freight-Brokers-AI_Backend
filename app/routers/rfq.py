import os
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.rfq import RFQDocument, RFQRecord
from app.schemas.rfq import RFQResponse, RFQListResponse, RFQUpdateQuoteRequest
from app.services.file_storage import FileStorageService
from app.services.parsers.email_parser import EmailParser
from app.services.parsers.pdf_parser import PDFParser
from app.services.parsers.ocr_service import OCRService
from app.services.extractor import RFQExtractor
from app.services.quote_service import QuoteService

router = APIRouter(prefix="/rfq", tags=["RFQ Upload & Management"])

@router.post("/upload", response_model=RFQResponse, status_code=status.HTTP_201_CREATED)
async def upload_rfq_file(
    file: UploadFile = File(..., description="Upload email (.eml, .msg), PDF, or image file"),
    db: Session = Depends(get_db)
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
    doc_meta = await FileStorageService.save_upload_file(file)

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

    # 5. Compute automated draft quote
    draft_quote = QuoteService.calculate_draft_quote(extracted)

    # 6. Store RFQ row in database with UUID
    rfq_record = RFQRecord(
        document_id=doc_record.id,
        source_type="MANUAL_UPLOAD",
        is_rfq=extracted["is_rfq"],
        rfq_classification=extracted["rfq_classification"],
        confidence_score=extracted["confidence_score"],
        
        # Customer
        customer_name=extracted["customer_name"],
        customer_email=extracted["customer_email"],
        customer_phone=extracted["customer_phone"],
        customer_company=extracted["customer_company"],

        # Load Details
        origin_city=extracted["origin_city"],
        origin_state=extracted["origin_state"],
        origin_zip=extracted["origin_zip"],
        origin_raw=extracted["origin_raw"],
        destination_city=extracted["destination_city"],
        destination_state=extracted["destination_state"],
        destination_zip=extracted["destination_zip"],
        destination_raw=extracted["destination_raw"],
        pickup_date=extracted["pickup_date"],
        pickup_time_window=extracted["pickup_time_window"],
        delivery_date=extracted["delivery_date"],
        delivery_time_window=extracted["delivery_time_window"],
        equipment_type=extracted["equipment_type"],
        weight_lbs=extracted["weight_lbs"],
        commodity=extracted["commodity"],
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
        quote_currency="USD"
    )

    db.add(rfq_record)
    db.commit()
    db.refresh(rfq_record)

    return rfq_record

@router.get("", response_model=RFQListResponse)
def list_rfqs(
    status_filter: Optional[str] = Query(None, alias="status", description="Filter by status (e.g. PENDING_REVIEW, APPROVED)"),
    is_rfq: Optional[bool] = Query(None, description="Filter by is_rfq"),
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

    total = query.count()
    items = query.order_by(RFQRecord.created_at.desc()).offset(skip).limit(limit).all()

    return RFQListResponse(total=total, items=items)

@router.get("/{rfq_id}", response_model=RFQResponse)
def get_rfq(rfq_id: str, db: Session = Depends(get_db)):
    """Retrieve full details, customer information, evidence map, and draft quote for a specific RFQ."""
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RFQ with ID '{rfq_id}' not found."
        )
    return rfq

@router.put("/{rfq_id}/quote", response_model=RFQResponse)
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
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if not rfq:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"RFQ with ID '{rfq_id}' not found."
        )

    # Update quote fields
    if update_data.draft_quote_amount is not None:
        rfq.draft_quote_amount = update_data.draft_quote_amount
    if update_data.quote_currency:
        rfq.quote_currency = update_data.quote_currency
    if update_data.status:
        rfq.status = update_data.status.upper()
    if update_data.broker_notes is not None:
        rfq.broker_notes = update_data.broker_notes

    # Update editable customer fields
    if update_data.customer_name is not None:
        rfq.customer_name = update_data.customer_name
    if update_data.customer_email is not None:
        rfq.customer_email = update_data.customer_email
    if update_data.customer_phone is not None:
        rfq.customer_phone = update_data.customer_phone
    if update_data.customer_company is not None:
        rfq.customer_company = update_data.customer_company

    # Update load fields
    if update_data.origin_city is not None:
        rfq.origin_city = update_data.origin_city
    if update_data.origin_state is not None:
        rfq.origin_state = update_data.origin_state
    if update_data.origin_zip is not None:
        rfq.origin_zip = update_data.origin_zip
    if update_data.destination_city is not None:
        rfq.destination_city = update_data.destination_city
    if update_data.destination_state is not None:
        rfq.destination_state = update_data.destination_state
    if update_data.destination_zip is not None:
        rfq.destination_zip = update_data.destination_zip
    if update_data.pickup_date is not None:
        rfq.pickup_date = update_data.pickup_date
    if update_data.delivery_date is not None:
        rfq.delivery_date = update_data.delivery_date
    if update_data.equipment_type is not None:
        rfq.equipment_type = update_data.equipment_type
    if update_data.weight_lbs is not None:
        rfq.weight_lbs = update_data.weight_lbs
    if update_data.commodity is not None:
        rfq.commodity = update_data.commodity

    # Recalculate missing fields based on current values
    new_missing = []
    if not (rfq.origin_city or rfq.origin_state or rfq.origin_raw):
        new_missing.append("origin")
    if not (rfq.destination_city or rfq.destination_state or rfq.destination_raw):
        new_missing.append("destination")
    if not rfq.pickup_date:
        new_missing.append("pickup_date")
    if not rfq.equipment_type:
        new_missing.append("equipment_type")
    if not rfq.weight_lbs:
        new_missing.append("weight_lbs")
    rfq.missing_fields = new_missing

    db.commit()
    db.refresh(rfq)
    return rfq

@router.get("/{rfq_id}/download")
def download_original_file(rfq_id: str, db: Session = Depends(get_db)):
    """Downloads the original uploaded file for audit / verification."""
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
