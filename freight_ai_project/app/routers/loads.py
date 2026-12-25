"""Load & Carrier execution routes (FR-023 to FR-029)."""
from datetime import datetime, timezone
from datetime import date
from io import BytesIO
from pathlib import Path
import re
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import or_
from PIL import Image

from app.config import settings
from app.database import get_db
from app.models.operations import AgencySettings, CarrierRecord, LoadActivityLog, LoadRecord
from app.models.quotation import QuotationCalculation
from app.models.rfq import RFQRecord
from app.services.load_service import build_rate_confirmation_pdf, log_load_activity
from app.services.parsers.ocr_service import OCRService
from app.services.parsers.pdf_parser import PDFParser
from app.auth import require_role
from email_extractor.api.routes import protect

router = APIRouter(prefix="/api/v1", tags=["Loads & Carriers"], dependencies=[Depends(protect)])
_require_broker = require_role("ADMIN", "BROKER")


def _iso_date(value):
    if not value:
        return None
    text = str(value).strip()
    for parser in (date.fromisoformat,):
        try:
            return parser(text[:10]).isoformat()
        except ValueError:
            pass
    for fmt in ("%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


class CarrierCreate(BaseModel):
    name: str
    mc_number: str
    dot_number: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None


class FMCSAVerifyRequest(BaseModel):
    verification_status: str = Field(pattern="^(VERIFIED|REJECTED|UNVERIFIED)$")
    fmcsa_notes: Optional[str] = None
    verified_by: str = "broker"


class LoadStatusUpdate(BaseModel):
    status: str = Field(pattern="^(DRAFT|TENDERED|DISPATCHED|IN_TRANSIT|DELIVERED|POD_RECEIVED|EXCEPTION)$")
    carrier_id: Optional[str] = None
    carrier_rate: Optional[float] = Field(default=None, gt=0)
    actor: str = "broker"


@router.post("/carriers", status_code=201, dependencies=[Depends(_require_broker)])
def create_carrier(payload: CarrierCreate, db: Session = Depends(get_db)):
    """FR-026: Create carrier record with MC/DOT; defaults to UNVERIFIED (no AI auto-approval)."""
    carrier = CarrierRecord(
        name=payload.name.strip(),
        mc_number=payload.mc_number.strip(),
        dot_number=payload.dot_number.strip() if payload.dot_number else None,
        email=payload.email,
        phone=payload.phone,
        verification_status="UNVERIFIED",
    )
    db.add(carrier)
    db.commit()
    db.refresh(carrier)
    return carrier


@router.get("/carriers")
def list_carriers(db: Session = Depends(get_db)):
    return db.query(CarrierRecord).order_by(CarrierRecord.created_at.desc()).all()


@router.post("/carriers/{carrier_id}/verify-fmcsa", dependencies=[Depends(_require_broker)])
def verify_carrier_fmcsa(carrier_id: str, payload: FMCSAVerifyRequest, db: Session = Depends(get_db)):
    """FR-027: Record manual/registry FMCSA verification check."""
    carrier = db.query(CarrierRecord).filter_by(id=carrier_id).first()
    if not carrier:
        raise HTTPException(404, "Carrier not found")
    carrier.verification_status = payload.verification_status
    carrier.fmcsa_checked_at = datetime.utcnow()
    carrier.fmcsa_notes = f"[{payload.verified_by}] {payload.fmcsa_notes or ''}".strip()
    db.commit()
    db.refresh(carrier)
    return carrier


@router.post("/loads/from-quote/{quotation_id}", status_code=201, dependencies=[Depends(_require_broker)])
def create_load_from_quote(quotation_id: str, db: Session = Depends(get_db)):
    """FR-023: Convert an approved/sent quote into a Load preserving all confirmed fields."""
    quote = db.query(QuotationCalculation).filter_by(id=quotation_id).first()
    if not quote:
        raise HTTPException(404, "Quotation not found")
    if quote.status not in {"APPROVED", "SENT"}:
        raise HTTPException(409, "Only APPROVED or SENT quotes can be converted to a load")
    if db.query(LoadRecord.id).filter_by(quotation_id=quote.id).first():
        raise HTTPException(409, "This quotation already has a load")

    rfq = db.query(RFQRecord).filter_by(id=quote.rfq_id).first()
    shipment = (quote.result or {}).get("shipment") or {}
    load = LoadRecord(
        rfq_id=quote.rfq_id,
        quotation_id=quote.id,
        status="DRAFT",
        origin=shipment.get("origin") or (rfq.origin_raw if rfq else None),
        destination=shipment.get("destination") or (rfq.destination_raw if rfq else None),
        pickup_date=_iso_date(shipment.get("pickup_date") or (rfq.pickup_date if rfq else None)),
        delivery_date=_iso_date(shipment.get("delivery_date") or (rfq.delivery_date if rfq else None)),
        equipment_type=shipment.get("equipment_type") or (rfq.equipment_type if rfq else None),
        commodity=shipment.get("commodity") or (rfq.commodity if rfq else None),
        weight_lbs=shipment.get("weight_lbs") or (rfq.weight_lbs if rfq else None),
        customer_rate=float(quote.approved_amount or quote.recommended_amount or 0),
        carrier_rate=float(quote.carrier_cost_amount) if quote.carrier_cost_amount is not None else None,
        currency=quote.currency or "USD",
    )
    db.add(load)
    db.flush()
    log_load_activity(db, load.id, "LOAD_CREATED_FROM_QUOTE", "broker", {"quotation_id": quote.id})
    db.commit()
    db.refresh(load)
    return load


@router.get("/loads")
def list_loads(status: Optional[str] = None, search: Optional[str] = None, db: Session = Depends(get_db)):
    """FR-024: Load status board."""
    q = db.query(LoadRecord).outerjoin(RFQRecord, RFQRecord.id == LoadRecord.rfq_id)
    if status:
        q = q.filter(LoadRecord.status == status)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        q = q.filter(or_(
            LoadRecord.id.ilike(pattern), LoadRecord.rfq_id.ilike(pattern),
            LoadRecord.origin.ilike(pattern), LoadRecord.destination.ilike(pattern),
            LoadRecord.equipment_type.ilike(pattern), LoadRecord.commodity.ilike(pattern),
            RFQRecord.customer_name.ilike(pattern), RFQRecord.customer_company.ilike(pattern),
            RFQRecord.customer_email.ilike(pattern),
        ))
    return q.order_by(LoadRecord.created_at.desc()).all()


@router.patch("/loads/{load_id}/status", dependencies=[Depends(_require_broker)])
def update_load_status(load_id: str, payload: LoadStatusUpdate, db: Session = Depends(get_db)):
    """FR-024: Transition load status and optionally assign verified carrier."""
    load = db.query(LoadRecord).filter_by(id=load_id).first()
    if not load:
        raise HTTPException(404, "Load not found")
    allowed = {
        "DRAFT": {"DRAFT", "TENDERED", "EXCEPTION"},
        "TENDERED": {"TENDERED", "DISPATCHED", "EXCEPTION"},
        "DISPATCHED": {"DISPATCHED", "IN_TRANSIT", "EXCEPTION"},
        "IN_TRANSIT": {"IN_TRANSIT", "DELIVERED", "EXCEPTION"},
        "DELIVERED": {"DELIVERED", "EXCEPTION"},
        "POD_RECEIVED": {"POD_RECEIVED"},
        "EXCEPTION": {"EXCEPTION", "TENDERED", "DISPATCHED", "IN_TRANSIT"},
    }
    if payload.status == "POD_RECEIVED":
        raise HTTPException(409, "POD_RECEIVED is set by a valid POD upload")
    if payload.status not in allowed.get(load.status, set()):
        raise HTTPException(409, f"Load cannot move from {load.status} to {payload.status}")
    if payload.carrier_id:
        carrier = db.query(CarrierRecord).filter_by(id=payload.carrier_id).first()
        if not carrier:
            raise HTTPException(404, "Carrier not found")
        if carrier.verification_status != "VERIFIED" and payload.status in {"TENDERED", "DISPATCHED"}:
            raise HTTPException(409, "Carrier must pass FMCSA verification before tendering or dispatching")
        load.carrier_id = carrier.id
    if payload.status in {"TENDERED", "DISPATCHED"}:
        if not load.carrier_id:
            raise HTTPException(409, "Assign a verified carrier before tendering or dispatching")
        assigned_carrier = db.query(CarrierRecord).filter_by(id=load.carrier_id).first()
        if not assigned_carrier or assigned_carrier.verification_status != "VERIFIED":
            raise HTTPException(409, "The load's assigned carrier must pass FMCSA verification before tendering or dispatching")
    if payload.carrier_rate is not None:
        load.carrier_rate = payload.carrier_rate
    old_status = load.status
    load.status = payload.status
    log_load_activity(db, load.id, "STATUS_CHANGED", payload.actor, {
        "from": old_status,
        "to": payload.status,
        "carrier_id": load.carrier_id,
        "carrier_rate": load.carrier_rate,
    })
    db.commit()
    db.refresh(load)
    return load


@router.get("/loads/{load_id}/rate-confirmation.pdf", dependencies=[Depends(_require_broker)])
def download_rate_confirmation(load_id: str, db: Session = Depends(get_db)):
    """FR-025: Generate Rate Confirmation PDF."""
    load = db.query(LoadRecord).filter_by(id=load_id).first()
    if not load:
        raise HTTPException(404, "Load not found")
    carrier = db.query(CarrierRecord).filter_by(id=load.carrier_id).first() if load.carrier_id else None
    if not carrier or carrier.verification_status != "VERIFIED":
        raise HTTPException(409, "A verified carrier is required before generating the rate confirmation")
    if load.carrier_rate is None or load.carrier_rate <= 0:
        raise HTTPException(409, "A positive agreed carrier rate is required before generating the rate confirmation")
    rfq = db.query(RFQRecord).filter_by(id=load.rfq_id).first() if load.rfq_id else None
    agency = db.query(AgencySettings).first()
    pdf_bytes = build_rate_confirmation_pdf(
        load,
        carrier,
        broker_name=agency.company_name if agency else None,
        shipper_name=(rfq.customer_company or rfq.customer_name) if rfq else None,
    )
    log_load_activity(db, load.id, "RATE_CON_GENERATED", "broker")
    db.commit()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="rate-confirmation-{load.id}.pdf"'},
    )


@router.post("/loads/{load_id}/pod", dependencies=[Depends(_require_broker)])
async def upload_pod(
    load_id: str,
    file: UploadFile = File(...),
    delivered_weight_lbs: Optional[float] = Form(None),
    notes: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    """FR-028: Upload Proof of Delivery (POD) and flag weight/delivery mismatches."""
    load = db.query(LoadRecord).filter_by(id=load_id).first()
    if not load:
        raise HTTPException(404, "Load not found")

    pod_dir = Path(settings.UPLOAD_DIR) / "pods"
    pod_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "pod.pdf").name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}:
        raise HTTPException(415, "POD must be a PDF or supported image")
    content = await file.read()
    if not content:
        raise HTTPException(400, "POD file is empty")
    if suffix == ".pdf" and not content.startswith(b"%PDF-"):
        raise HTTPException(415, "POD file does not contain a valid PDF header")
    if suffix != ".pdf":
        try:
            image = Image.open(BytesIO(content))
            image.verify()
        except Exception as exc:
            raise HTTPException(415, "POD image is invalid or unreadable") from exc
    dest = pod_dir / f"{load.id}_{safe_name}"
    dest.write_bytes(content)

    inferred_weight = None
    if delivered_weight_lbs is None:
        try:
            suffix = dest.suffix.lower()
            if suffix == ".pdf":
                pod_text = PDFParser.parse_pdf_file(str(dest)).get("full_text", "")
            elif suffix in {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".bmp"}:
                pod_text = OCRService.extract_text_from_image(str(dest)).get("text", "")
            else:
                pod_text = ""
            match = re.search(
                r"\b(?:delivered\s+weight|actual\s+weight|gross\s+weight|weight)\s*[:#-]?\s*([\d,]+(?:\.\d+)?)\s*(?:lbs?|pounds?)\b",
                pod_text,
                re.IGNORECASE,
            )
            if match:
                inferred_weight = float(match.group(1).replace(",", ""))
        except Exception:
            # A damaged/unreadable POD is retained for broker review; it must
            # not prevent the upload from being recorded.
            inferred_weight = None
    delivered_weight_lbs = delivered_weight_lbs if delivered_weight_lbs is not None else inferred_weight

    mismatch = False
    if delivered_weight_lbs is not None and load.weight_lbs is not None:
        if abs(float(delivered_weight_lbs) - float(load.weight_lbs)) > (0.05 * float(load.weight_lbs)):
            mismatch = True

    load.pod_filename = safe_name
    load.pod_path = str(dest)
    load.pod_mismatch_flag = mismatch
    load.pod_notes = notes
    load.status = "EXCEPTION" if mismatch else "POD_RECEIVED"
    load.closed_at = datetime.now(timezone.utc) if not mismatch else None
    log_load_activity(db, load.id, "POD_UPLOADED", "broker", {
        "filename": safe_name,
        "mismatch": mismatch,
        "delivered_weight_lbs": delivered_weight_lbs,
        "weight_source": "manual" if inferred_weight is None else "document_ocr",
        "notes": notes,
    })
    db.commit()
    db.refresh(load)
    return load


@router.get("/loads/{load_id}/timeline")
def get_load_timeline(load_id: str, db: Session = Depends(get_db)):
    """FR-029: Load activity audit timeline."""
    load = db.query(LoadRecord).filter_by(id=load_id).first()
    if not load:
        raise HTTPException(404, "Load not found")
    return (
        db.query(LoadActivityLog)
        .filter_by(load_id=load_id)
        .order_by(LoadActivityLog.created_at.asc())
        .all()
    )
