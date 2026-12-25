"""MVP Operations routes: Rate CSV import, Customer Rules, Exceptions, Drafts, RBAC, Retention, and CSV Export."""
import csv
from datetime import datetime, timedelta, timezone
from io import StringIO
from typing import Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.models.operations import (
    AgencySettings,
    AgencyUser,
    CarrierRecord,
    CommunicationDraft,
    CustomerPricingRule,
    LaneRateHistory,
    LoadRecord,
)
from app.models.quotation import QuotationCalculation
from app.models.rfq import RFQRecord
from app.services.quotation_automation import deliver_approved_quotation
from email_extractor.services.smtp_service import MailSendError, send_email

router = APIRouter(prefix="/api/v1", tags=["Operations & Platform"])


class CustomerRuleUpsert(BaseModel):
    customer_email: str
    company_name: Optional[str] = None
    min_margin_percent: float = 8.0
    default_markup_percent: float = 12.0
    quote_expiry_hours: int = 48
    email_template: Optional[str] = None
    assumptions_text: Optional[str] = None


class DraftCreate(BaseModel):
    rfq_id: Optional[str] = None
    load_id: Optional[str] = None
    draft_type: str = Field(pattern="^(FOLLOW_UP|CUSTOMER_STATUS|CARRIER_OUTREACH|ESCALATION)$")
    recipient_email: str
    subject: str
    body: str
    exception_reason: Optional[str] = None
    assigned_owner: Optional[str] = None


class AgencySetupRequest(BaseModel):
    company_name: str
    admin_email: str
    admin_name: str
    retention_days: int = 365
    min_margin_percent: float = 8.0
    default_quote_expiry_hours: int = 48


class AgencyUserCreate(BaseModel):
    email: str
    name: str
    role: str = Field(pattern="^(ADMIN|BROKER|VIEWER)$")


class RetentionUpdate(BaseModel):
    retention_days: int = Field(ge=1, le=3650)


def _require_admin(x_user_role: Optional[str] = Header(default=None, alias="X-User-Role")):
    if x_user_role and x_user_role.upper() not in {"ADMIN"}:
        raise HTTPException(403, "Admin role required for this action")


@router.post("/rates/import-csv")
async def import_lane_rates_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """FR-014: Import and validate broker historical lane rates CSV."""
    content = (await file.read()).decode("utf-8", errors="replace")
    reader = csv.DictReader(StringIO(content))
    imported = 0
    errors = []
    for idx, row in enumerate(reader, start=2):
        try:
            equipment = (row.get("equipment_type") or "").strip()
            carrier_cost = float(row["carrier_cost"])
            customer_rate = float(row["customer_rate"])
            if not equipment or carrier_cost <= 0 or customer_rate <= 0:
                raise ValueError("equipment_type, carrier_cost > 0, and customer_rate > 0 are required")
            db.add(LaneRateHistory(
                origin_zip=(row.get("origin_zip") or "").strip() or None,
                destination_zip=(row.get("destination_zip") or "").strip() or None,
                origin_city=(row.get("origin_city") or "").strip() or None,
                origin_state=(row.get("origin_state") or "").strip() or None,
                destination_city=(row.get("destination_city") or "").strip() or None,
                destination_state=(row.get("destination_state") or "").strip() or None,
                equipment_type=equipment,
                carrier_cost=carrier_cost,
                customer_rate=customer_rate,
                effective_date=(row.get("effective_date") or "").strip() or None,
            ))
            imported += 1
        except (KeyError, ValueError, TypeError) as exc:
            errors.append(f"Row {idx}: {exc}")
    db.commit()
    return {"imported_count": imported, "error_count": len(errors), "errors": errors[:20]}


@router.get("/rates/history")
def list_lane_rates(db: Session = Depends(get_db)):
    return db.query(LaneRateHistory).order_by(LaneRateHistory.created_at.desc()).limit(200).all()


@router.post("/customer-rules", status_code=201)
def upsert_customer_rule(payload: CustomerRuleUpsert, db: Session = Depends(get_db)):
    """FR-018, FR-019, FR-020: Configure per-customer margin, expiry, template, and assumptions."""
    email_norm = payload.customer_email.strip().casefold()
    rule = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == email_norm).first()
    if rule:
        rule.company_name = payload.company_name
        rule.min_margin_percent = payload.min_margin_percent
        rule.default_markup_percent = payload.default_markup_percent
        rule.quote_expiry_hours = payload.quote_expiry_hours
        rule.email_template = payload.email_template
        rule.assumptions_text = payload.assumptions_text
    else:
        rule = CustomerPricingRule(
            customer_email=email_norm,
            company_name=payload.company_name,
            min_margin_percent=payload.min_margin_percent,
            default_markup_percent=payload.default_markup_percent,
            quote_expiry_hours=payload.quote_expiry_hours,
            email_template=payload.email_template,
            assumptions_text=payload.assumptions_text,
        )
        db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


@router.get("/customer-rules")
def list_customer_rules(db: Session = Depends(get_db)):
    return db.query(CustomerPricingRule).order_by(CustomerPricingRule.created_at.desc()).all()


@router.get("/exceptions")
def get_exception_inbox(follow_up_hours: int = 24, db: Session = Depends(get_db)):
    """FR-030, FR-033, FR-034: Surface unanswered quotes, pending escalations, and POD exceptions."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=follow_up_hours)
    unanswered = (
        db.query(RFQRecord)
        .filter(
            RFQRecord.status == "QUOTED",
            RFQRecord.customer_response_status == "AWAITING_REPLY",
            RFQRecord.quote_sent_at != None,  # noqa: E711
            RFQRecord.quote_sent_at <= cutoff,
        )
        .all()
    )
    escalations = db.query(RFQRecord).filter(RFQRecord.status == "PENDING_REVIEW").all()
    load_exceptions = (
        db.query(LoadRecord)
        .filter((LoadRecord.status == "EXCEPTION") | (LoadRecord.pod_mismatch_flag.is_(True)))
        .all()
    )
    return {
        "follow_up_reminders": [{"rfq_id": r.id, "customer_email": r.customer_email, "quote_sent_at": r.quote_sent_at} for r in unanswered],
        "broker_escalations": [
            {
                "rfq_id": r.id,
                "customer_email": r.customer_email,
                "reasons": ((r.quote_breakdown or {}).get("automatic_workflow") or {}).get("mandatory_missing_fields") or r.missing_fields,
            }
            for r in escalations
        ],
        "load_exceptions": [{"load_id": l.id, "status": l.status, "pod_mismatch_flag": l.pod_mismatch_flag} for l in load_exceptions],
    }


@router.post("/communications/draft", status_code=201)
def create_communication_draft(payload: DraftCreate, db: Session = Depends(get_db)):
    """FR-031, FR-032, FR-034: Create an approval-required follow-up, customer, carrier, or escalation draft."""
    draft = CommunicationDraft(
        rfq_id=payload.rfq_id,
        load_id=payload.load_id,
        draft_type=payload.draft_type,
        recipient_email=payload.recipient_email,
        subject=payload.subject,
        body=payload.body,
        exception_reason=payload.exception_reason,
        assigned_owner=payload.assigned_owner,
        status="DRAFT",
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


@router.post("/communications/{draft_id}/approve-send")
def approve_and_send_draft(draft_id: str, db: Session = Depends(get_db)):
    """FR-031, FR-032, FR-049: Human approval required before sending communication draft."""
    draft = db.query(CommunicationDraft).filter_by(id=draft_id).first()
    if not draft:
        raise HTTPException(404, "Draft not found")
    if draft.status == "SENT":
        raise HTTPException(409, "Draft already sent")
    if not draft.recipient_email:
        raise HTTPException(422, "Draft has no recipient_email")
    if settings.EMAIL_CELERY_ENABLED:
        from email_queue.tasks import send_communication_draft
        if draft.status == "QUEUED":
            raise HTTPException(409, "Draft is already queued for delivery")
        draft.status = "QUEUED"
        db.commit()
        try:
            send_communication_draft.delay(draft.id)
        except Exception as exc:
            draft.status = "APPROVED"
            db.commit()
            raise HTTPException(503, "Email queue is unavailable; draft remains approved") from exc
        db.refresh(draft)
        return draft
    try:
        send_email([draft.recipient_email], draft.subject, draft.body)
    except MailSendError as exc:
        raise HTTPException(502, str(exc)) from exc
    draft.status = "SENT"
    draft.sent_at = datetime.utcnow()
    db.commit()
    db.refresh(draft)
    return draft


@router.post("/agency/setup", status_code=201)
def setup_agency(payload: AgencySetupRequest, db: Session = Depends(get_db)):
    """FR-035: Agency onboarding (company settings + initial admin user)."""
    agency = db.query(AgencySettings).first()
    if not agency:
        agency = AgencySettings(
            company_name=payload.company_name,
            retention_days=payload.retention_days,
            min_margin_percent=payload.min_margin_percent,
            default_quote_expiry_hours=payload.default_quote_expiry_hours,
        )
        db.add(agency)
    else:
        agency.company_name = payload.company_name
        agency.retention_days = payload.retention_days
        agency.min_margin_percent = payload.min_margin_percent
        agency.default_quote_expiry_hours = payload.default_quote_expiry_hours

    admin_email = payload.admin_email.strip().casefold()
    admin = db.query(AgencyUser).filter(func.lower(AgencyUser.email) == admin_email).first()
    if not admin:
        admin = AgencyUser(email=admin_email, name=payload.admin_name, role="ADMIN")
        db.add(admin)
    db.commit()
    db.refresh(agency)
    return agency


@router.post("/agency/users", status_code=201, dependencies=[Depends(_require_admin)])
def create_agency_user(payload: AgencyUserCreate, db: Session = Depends(get_db)):
    """FR-036: Add team member with ADMIN, BROKER, or VIEWER role."""
    email_norm = payload.email.strip().casefold()
    if db.query(AgencyUser).filter(func.lower(AgencyUser.email) == email_norm).first():
        raise HTTPException(409, "User email already exists")
    user = AgencyUser(email=email_norm, name=payload.name, role=payload.role)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.get("/agency/users")
def list_agency_users(db: Session = Depends(get_db)):
    return db.query(AgencyUser).order_by(AgencyUser.created_at.asc()).all()


@router.patch("/agency/retention", dependencies=[Depends(_require_admin)])
def update_retention_settings(payload: RetentionUpdate, db: Session = Depends(get_db)):
    """FR-041: Configure data retention period."""
    agency = db.query(AgencySettings).first()
    if not agency:
        agency = AgencySettings(retention_days=payload.retention_days)
        db.add(agency)
    else:
        agency.retention_days = payload.retention_days
    db.commit()
    db.refresh(agency)
    return agency


@router.get("/export/quotes.csv")
def export_quotes_csv(db: Session = Depends(get_db)):
    """FR-043: Export quotations to CSV."""
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["quotation_id", "rfq_id", "status", "recommended_amount", "approved_amount", "carrier_cost_amount", "currency", "created_at"])
    for q in db.query(QuotationCalculation).order_by(QuotationCalculation.created_at.desc()).all():
        writer.writerow([q.id, q.rfq_id, q.status, q.recommended_amount, q.approved_amount, q.carrier_cost_amount, q.currency, q.created_at.isoformat()])
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="quotes_export.csv"'},
    )


@router.get("/export/loads.csv")
def export_loads_csv(db: Session = Depends(get_db)):
    """FR-043: Export loads to CSV."""
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["load_id", "rfq_id", "quotation_id", "status", "origin", "destination", "equipment_type", "customer_rate", "carrier_rate", "pod_mismatch_flag"])
    for l in db.query(LoadRecord).order_by(LoadRecord.created_at.desc()).all():
        writer.writerow([l.id, l.rfq_id, l.quotation_id, l.status, l.origin, l.destination, l.equipment_type, l.customer_rate, l.carrier_rate, l.pod_mismatch_flag])
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="loads_export.csv"'},
    )


@router.post("/quotations/retry-failed")
def retry_failed_quote_deliveries(db: Session = Depends(get_db)):
    """FR-042: Retry APPROVED quotations whose SMTP delivery previously failed, without creating duplicates."""
    failed = (
        db.query(QuotationCalculation)
        .filter(QuotationCalculation.status == "APPROVED", QuotationCalculation.delivery_error != None)  # noqa: E711
        .all()
    )
    retried = []
    for quote in failed:
        rfq = db.query(RFQRecord).filter_by(id=quote.rfq_id).first()
        if not rfq:
            continue
        if settings.EMAIL_CELERY_ENABLED:
            from email_queue.tasks import deliver_quotation
            quote.status = "QUEUED"
            db.commit()
            try:
                deliver_quotation.delay(quote.id, rfq.id)
                retried.append({"quotation_id": quote.id, "status": "QUEUED"})
            except Exception as exc:
                quote.status = "APPROVED"
                quote.delivery_error = f"Email queue unavailable: {exc}"[:2000]
                db.commit()
                retried.append({"quotation_id": quote.id, "status": "FAILED_TO_QUEUE"})
            continue
        try:
            deliver_approved_quotation(db, quote, rfq)
            retried.append({"quotation_id": quote.id, "status": "SENT"})
        except MailSendError as exc:
            retried.append({"quotation_id": quote.id, "status": "FAILED", "error": str(exc)})
    return {"retried_count": len(retried), "results": retried}


@router.get("/analytics/lane-win-loss")
def get_lane_win_loss_analytics(db: Session = Depends(get_db)):
    """FR-065: Win rate by lane with sample size."""
    rfqs = db.query(RFQRecord).filter(RFQRecord.status == "QUOTED").all()
    lanes: dict[str, dict] = {}
    for r in rfqs:
        origin = f"{r.origin_city or ''}, {r.origin_state or ''}".strip(", ") or "Unknown"
        dest = f"{r.destination_city or ''}, {r.destination_state or ''}".strip(", ") or "Unknown"
        key = f"{origin} -> {dest}"
        bucket = lanes.setdefault(key, {"lane": key, "quoted_count": 0, "accepted": 0, "declined": 0, "awaiting": 0})
        bucket["quoted_count"] += 1
        if r.customer_response_status == "ACCEPTED":
            bucket["accepted"] += 1
        elif r.customer_response_status == "DECLINED":
            bucket["declined"] += 1
        else:
            bucket["awaiting"] += 1
    items = []
    for bucket in lanes.values():
        decided = bucket["accepted"] + bucket["declined"]
        bucket["win_rate_percent"] = round((bucket["accepted"] / decided) * 100.0, 1) if decided else None
        items.append(bucket)
    return {"lanes": items}


class CarrierOfferItem(BaseModel):
    carrier_id: Optional[str] = None
    carrier_name: str
    quoted_rate: float
    available_date: Optional[str] = None


@router.post("/loads/{load_id}/carrier-offers/compare")
def compare_carrier_offers(load_id: str, offers: list[CarrierOfferItem], db: Session = Depends(get_db)):
    """FR-066: Compare carrier offers side by side with FMCSA verification status and margin."""
    load = db.query(LoadRecord).filter_by(id=load_id).first()
    if not load:
        raise HTTPException(404, "Load not found")
    compared = []
    for offer in offers:
        carrier = db.query(CarrierRecord).filter_by(id=offer.carrier_id).first() if offer.carrier_id else None
        margin = round(float(load.customer_rate) - offer.quoted_rate, 2) if load.customer_rate is not None else None
        compared.append({
            "carrier_id": offer.carrier_id,
            "carrier_name": offer.carrier_name,
            "quoted_rate": offer.quoted_rate,
            "available_date": offer.available_date,
            "verification_status": carrier.verification_status if carrier else "UNVERIFIED",
            "estimated_margin_usd": margin,
        })
    compared.sort(key=lambda item: (item["verification_status"] != "VERIFIED", item["quoted_rate"]))
    return {"load_id": load.id, "customer_rate": load.customer_rate, "offers": compared}


class InvoiceReconcileRequest(BaseModel):
    invoice_number: str
    invoice_amount: float


@router.post("/loads/{load_id}/reconcile-invoice")
def reconcile_invoice_vs_rate_con(load_id: str, payload: InvoiceReconcileRequest, db: Session = Depends(get_db)):
    """FR-063: Reconcile carrier invoice against agreed Rate Confirmation amount."""
    load = db.query(LoadRecord).filter_by(id=load_id).first()
    if not load:
        raise HTTPException(404, "Load not found")
    if load.carrier_rate is None:
        raise HTTPException(409, "Load has no agreed carrier_rate on Rate Confirmation")
    variance = round(payload.invoice_amount - float(load.carrier_rate), 2)
    status = "MATCHED" if abs(variance) <= 0.01 else "VARIANCE_FLAGGED"
    return {
        "load_id": load.id,
        "invoice_number": payload.invoice_number,
        "agreed_carrier_rate": load.carrier_rate,
        "invoice_amount": payload.invoice_amount,
        "variance_amount": variance,
        "status": status,
    }


@router.post("/customers/import-csv")
async def import_customers_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Upload customer data & pricing rules CSV (customer_email, company_name, min_margin_percent, default_markup_percent, quote_expiry_hours)."""
    content = (await file.read()).decode("utf-8", errors="replace")
    reader = csv.DictReader(StringIO(content))
    imported = 0
    errors = []
    for idx, row in enumerate(reader, start=2):
        try:
            email_norm = (row.get("customer_email") or "").strip().casefold()
            if not email_norm or "@" not in email_norm:
                raise ValueError("Valid customer_email is required")
            min_margin = float(row.get("min_margin_percent") or 8.0)
            markup = float(row.get("default_markup_percent") or 12.0)
            expiry = int(float(row.get("quote_expiry_hours") or 48))
            existing = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == email_norm).first()
            if existing:
                existing.company_name = (row.get("company_name") or "").strip() or existing.company_name
                existing.min_margin_percent = min_margin
                existing.default_markup_percent = markup
                existing.quote_expiry_hours = expiry
                if row.get("assumptions_text"):
                    existing.assumptions_text = row["assumptions_text"].strip()
            else:
                db.add(CustomerPricingRule(
                    customer_email=email_norm,
                    company_name=(row.get("company_name") or "").strip() or None,
                    min_margin_percent=min_margin,
                    default_markup_percent=markup,
                    quote_expiry_hours=expiry,
                    assumptions_text=(row.get("assumptions_text") or "").strip() or None,
                ))
            imported += 1
        except (ValueError, TypeError) as exc:
            errors.append(f"Row {idx}: {exc}")
    db.commit()
    return {"imported_count": imported, "error_count": len(errors), "errors": errors[:20]}


@router.get("/vehicles")
def list_transport_vehicles():
    """Return all transport vehicles from master_data/transport_vehicles.csv."""
    from app.services.freight_engine.vehicle import VehicleCostService
    return {"vehicles": VehicleCostService.load_vehicles()}


@router.post("/vehicles/import-csv")
async def import_transport_vehicles_csv(file: UploadFile = File(...)):
    """Upload transport vehicles CSV to update master_data/transport_vehicles.csv and refresh cache."""
    from app.services.freight_engine.vehicle import VEHICLE_MASTER_CSV, VehicleCostService

    content = (await file.read()).decode("utf-8", errors="replace")
    reader = csv.DictReader(StringIO(content))
    rows = list(reader)
    if not rows:
        raise HTTPException(422, "Uploaded CSV contains no vehicle rows")

    required_cols = {"vehicle_code", "vehicle_name", "max_payload_lbs"}
    if not required_cols.issubset(set(reader.fieldnames or [])):
        raise HTTPException(422, f"CSV must include columns: {sorted(required_cols)}")

    existing = {v["vehicle_code"]: v for v in VehicleCostService.load_vehicles()}
    fieldnames = list(existing[next(iter(existing))].keys()) if existing else list(reader.fieldnames)
    fieldnames = [f for f in fieldnames if f != "parsed_aliases"]

    added_or_updated = 0
    for row in rows:
        code = (row.get("vehicle_code") or "").strip().upper()
        if not code:
            continue
        merged = {col: (row.get(col) if row.get(col) is not None else (existing.get(code, {}).get(col, ""))) for col in fieldnames}
        merged["vehicle_code"] = code
        existing[code] = merged
        added_or_updated += 1

    VEHICLE_MASTER_CSV.parent.mkdir(parents=True, exist_ok=True)
    with VEHICLE_MASTER_CSV.open(mode="w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for v in existing.values():
            writer.writerow({col: v.get(col, "") for col in fieldnames})

    vehicles = VehicleCostService.load_vehicles(force_reload=True)
    return {"updated_count": added_or_updated, "total_vehicles": len(vehicles)}
