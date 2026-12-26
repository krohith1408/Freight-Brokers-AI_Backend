"""MVP Operations routes: Rate CSV import, Customer Rules, Exceptions, Drafts, RBAC, Retention, and CSV Export."""
import csv
import math
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from app.services.csv_upload import read_validated_csv
from app.models.operations import (
    AgencySettings,
    AgencyUser,
    CarrierRecord,
    CommunicationDraft,
    CustomerPricingRule,
    CustomerContact,
    LaneRateHistory,
    LoadRecord,
)
from app.models.quotation import QuotationCalculation
from app.models.rfq import RFQRecord
from app.services.quotation_automation import deliver_approved_quotation
from email_extractor.services.smtp_service import MailSendError, send_email
from email_extractor.api.routes import protect
from app.auth import issue_user_token, require_role

router = APIRouter(prefix="/api/v1", tags=["Operations & Platform"], dependencies=[Depends(protect)])


class CustomerRuleUpsert(BaseModel):
    customer_email: str
    company_name: Optional[str] = None
    min_margin_percent: float = Field(default=8.0, ge=0, lt=100)
    default_markup_percent: float = Field(default=12.0, ge=0, le=500)
    quote_expiry_hours: int = Field(default=48, ge=1, le=8760)
    email_template: Optional[str] = None
    assumptions_text: Optional[str] = None


class DraftCreate(BaseModel):
    rfq_id: Optional[str] = None
    load_id: Optional[str] = None
    draft_type: str = Field(pattern="^(FOLLOW_UP|CUSTOMER_STATUS|CARRIER_OUTREACH|ESCALATION)$")
    recipient_email: str
    subject: Optional[str] = None
    body: Optional[str] = None
    exception_reason: Optional[str] = None
    assigned_owner: Optional[str] = None


class AgencySetupRequest(BaseModel):
    company_name: str
    admin_email: str
    admin_name: str
    retention_days: int = Field(default=365, ge=1, le=3650)
    min_margin_percent: float = Field(default=8.0, ge=0, lt=100)
    default_quote_expiry_hours: int = Field(default=48, ge=1, le=8760)


class AgencyUserCreate(BaseModel):
    email: str
    name: str
    role: str = Field(pattern="^(ADMIN|BROKER|VIEWER|DRIVER)$")


class RetentionUpdate(BaseModel):
    retention_days: int = Field(ge=1, le=3650)


class CustomerContactUpsert(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=255)
    phone: Optional[str] = None
    title: Optional[str] = None
    is_primary: bool = False


_require_admin = require_role("ADMIN")
_require_broker = require_role("ADMIN", "BROKER")


@router.post("/rates/import-csv", dependencies=[Depends(_require_broker)])
async def import_lane_rates_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """FR-014: Import and validate broker historical lane rates CSV."""
    _, rows = await read_validated_csv(
        file,
        allowed_columns={
            "origin_zip", "destination_zip", "origin_city", "origin_state", "destination_city",
            "destination_state", "equipment_type", "carrier_cost", "customer_rate", "effective_date",
        },
        required_columns={"equipment_type", "carrier_cost", "customer_rate"},
        require_any_columns={"origin_zip", "destination_zip", "origin_city", "destination_city"},
    )
    imported = 0
    errors = []
    seen = set()
    for idx, row in enumerate(rows, start=2):
        try:
            equipment = (row.get("equipment_type") or "").strip()
            carrier_cost = float(row["carrier_cost"])
            customer_rate = float(row["customer_rate"])
            if not math.isfinite(carrier_cost) or not math.isfinite(customer_rate) or not equipment or carrier_cost <= 0 or customer_rate <= 0:
                raise ValueError("equipment_type, carrier_cost > 0, and customer_rate > 0 are required")
            origin_zip = (row.get("origin_zip") or "").strip() or None
            destination_zip = (row.get("destination_zip") or "").strip() or None
            origin_city = (row.get("origin_city") or "").strip() or None
            origin_state = (row.get("origin_state") or "").strip() or None
            destination_city = (row.get("destination_city") or "").strip() or None
            destination_state = (row.get("destination_state") or "").strip() or None
            if not ((origin_zip and destination_zip) or (origin_city and origin_state and destination_city and destination_state)):
                raise ValueError("A complete origin and destination lane is required")
            effective_date = (row.get("effective_date") or "").strip() or None
            if effective_date:
                effective_date = date.fromisoformat(effective_date).isoformat()
            lane_key = (
                origin_zip, destination_zip, (origin_city or "").casefold(), (origin_state or "").casefold(),
                (destination_city or "").casefold(), (destination_state or "").casefold(),
                equipment.casefold().replace(" ", "_"), effective_date,
            )
            if lane_key in seen:
                continue
            seen.add(lane_key)
            duplicate = db.query(LaneRateHistory).filter(
                LaneRateHistory.origin_zip == origin_zip,
                LaneRateHistory.destination_zip == destination_zip,
                func.lower(func.coalesce(LaneRateHistory.origin_city, "")) == (origin_city or "").casefold(),
                func.lower(func.coalesce(LaneRateHistory.origin_state, "")) == (origin_state or "").casefold(),
                func.lower(func.coalesce(LaneRateHistory.destination_city, "")) == (destination_city or "").casefold(),
                func.lower(func.coalesce(LaneRateHistory.destination_state, "")) == (destination_state or "").casefold(),
                func.lower(LaneRateHistory.equipment_type) == equipment.casefold(),
                LaneRateHistory.effective_date == effective_date,
            ).first()
            if duplicate:
                continue
            db.add(LaneRateHistory(
                origin_zip=origin_zip,
                destination_zip=destination_zip,
                origin_city=origin_city,
                origin_state=origin_state,
                destination_city=destination_city,
                destination_state=destination_state,
                equipment_type=equipment,
                carrier_cost=carrier_cost,
                customer_rate=customer_rate,
                effective_date=effective_date,
            ))
            imported += 1
        except (KeyError, ValueError, TypeError) as exc:
            errors.append(f"Row {idx}: {exc}")
    db.commit()
    return {"imported_count": imported, "error_count": len(errors), "errors": errors[:20]}


@router.get("/rates/history")
def list_lane_rates(db: Session = Depends(get_db)):
    return db.query(LaneRateHistory).order_by(LaneRateHistory.created_at.desc()).limit(200).all()


@router.post("/customer-rules", status_code=201, dependencies=[Depends(_require_broker)])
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


@router.get("/customers/{customer_email}/contacts", dependencies=[Depends(protect)])
def list_customer_contacts(customer_email: str, db: Session = Depends(get_db)):
    rule = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == customer_email.strip().casefold()).first()
    if not rule:
        raise HTTPException(404, "Customer not found")
    return db.query(CustomerContact).filter_by(customer_rule_id=rule.id).order_by(CustomerContact.is_primary.desc(), CustomerContact.name.asc()).all()


@router.post("/customers/{customer_email}/contacts", status_code=201, dependencies=[Depends(_require_broker)])
def add_customer_contact(customer_email: str, payload: CustomerContactUpsert, db: Session = Depends(get_db)):
    rule = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == customer_email.strip().casefold()).first()
    if not rule:
        raise HTTPException(404, "Customer not found; create its customer rule first")
    email_norm = payload.email.strip().casefold()
    contact = db.query(CustomerContact).filter_by(customer_rule_id=rule.id, email=email_norm).first()
    if contact:
        raise HTTPException(409, "Customer contact email already exists")
    if payload.is_primary:
        db.query(CustomerContact).filter_by(customer_rule_id=rule.id, is_primary=True).update({"is_primary": False})
    contact = CustomerContact(customer_rule_id=rule.id, email=email_norm, **payload.model_dump(exclude={"email"}))
    db.add(contact)
    db.commit()
    db.refresh(contact)
    return contact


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
    execution_loads = db.query(LoadRecord).filter(LoadRecord.status.notin_(("POD_RECEIVED", "CANCELLED"))).all()
    late_pickups = []
    missing_pods = []
    unknown_etas = []
    today = date.today()
    for load in execution_loads:
        pickup = None
        try:
            pickup = date.fromisoformat(str(load.pickup_date)[:10]) if load.pickup_date else None
        except ValueError:
            for fmt in ("%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y"):
                try:
                    pickup = datetime.strptime(str(load.pickup_date), fmt).date()
                    break
                except (ValueError, TypeError):
                    continue
        if pickup and pickup < today and load.status in {"DRAFT", "TENDERED", "DISPATCHED"}:
            late_pickups.append({"load_id": load.id, "pickup_date": load.pickup_date, "status": load.status})
        if load.status == "DELIVERED" and not load.pod_path:
            missing_pods.append({"load_id": load.id, "status": load.status})
        if load.status == "IN_TRANSIT" and not load.delivery_date:
            unknown_etas.append({"load_id": load.id, "status": load.status})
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
        "late_pickups": late_pickups,
        "missing_pods": missing_pods,
        "unknown_etas": unknown_etas,
    }


@router.post("/exceptions/notify", dependencies=[Depends(_require_broker)])
def send_exception_notification(follow_up_hours: int = 24, db: Session = Depends(get_db)):
    """FR-030: Send the configured broker an on-demand reminder digest."""
    recipient = settings.BROKER_NOTIFICATION_EMAIL.strip()
    if not recipient:
        raise HTTPException(503, "Set BROKER_NOTIFICATION_EMAIL to enable broker reminder notifications")
    inbox = get_exception_inbox(follow_up_hours=follow_up_hours, db=db)
    lines = ["FreightIQ operational reminder digest", ""]
    for label, key in (
        ("Customer follow-ups", "follow_up_reminders"),
        ("Broker escalations", "broker_escalations"),
        ("Load exceptions", "load_exceptions"),
        ("Late pickups", "late_pickups"),
        ("Missing PODs", "missing_pods"),
        ("Loads with unknown ETA", "unknown_etas"),
    ):
        items = inbox.get(key) or []
        lines.append(f"{label}: {len(items)}")
        for item in items:
            lines.append(f"- {item}")
    try:
        send_email([recipient], "FreightIQ reminder digest", "\n".join(lines))
    except MailSendError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"sent": True, "recipient": recipient, "reminder_counts": {key: len(inbox.get(key) or []) for key in (
        "follow_up_reminders", "broker_escalations", "load_exceptions", "late_pickups", "missing_pods", "unknown_etas",
    )}}


@router.post("/communications/draft", status_code=201, dependencies=[Depends(_require_broker)])
def create_communication_draft(payload: DraftCreate, db: Session = Depends(get_db)):
    """FR-031, FR-032, FR-034: Create an approval-required follow-up, customer, carrier, or escalation draft."""
    rfq = db.query(RFQRecord).filter_by(id=payload.rfq_id).first() if payload.rfq_id else None
    load = db.query(LoadRecord).filter_by(id=payload.load_id).first() if payload.load_id else None
    subject = payload.subject
    body = payload.body
    if not body:
        if payload.draft_type == "CARRIER_OUTREACH" and load:
            subject = subject or f"Carrier offer request: {load.origin or 'Origin'} to {load.destination or 'Destination'}"
            body = (
                f"Please provide availability and your rate for load {load.id}.\n"
                f"Lane: {load.origin or 'Not specified'} to {load.destination or 'Not specified'}\n"
                f"Pickup: {load.pickup_date or 'Not specified'}; delivery: {load.delivery_date or 'Not specified'}\n"
                f"Equipment: {load.equipment_type or 'Not specified'}; commodity: {load.commodity or 'Not specified'}; "
                f"weight: {load.weight_lbs or 'Not specified'} lbs."
            )
        elif rfq:
            lane = f"{rfq.origin_city or rfq.origin_raw or 'Not specified'} to {rfq.destination_city or rfq.destination_raw or 'Not specified'}"
            if payload.draft_type == "ESCALATION":
                missing = ", ".join(rfq.missing_fields or []) or "Broker review requested"
                subject = subject or f"Broker review needed for RFQ {rfq.id}"
                body = f"Please review RFQ {rfq.id} for {lane}. Current review flags: {missing}."
            elif payload.draft_type == "FOLLOW_UP":
                subject = subject or f"Following up on your freight quote {rfq.id}"
                body = f"Hello {rfq.customer_name or 'there'},\n\nFollowing up on the quote for {lane}. Please let us know if you would like to proceed or need any changes."
            else:
                subject = subject or f"Shipment status update: {rfq.id}"
                body = f"Hello {rfq.customer_name or 'there'},\n\nYour shipment request for {lane} is currently {rfq.status}. We will share another update when its status changes."
        elif load:
            subject = subject or f"Shipment status update: load {load.id}"
            body = f"Load {load.id} from {load.origin or 'Not specified'} to {load.destination or 'Not specified'} is currently {load.status}."
        else:
            raise HTTPException(422, "Generated drafts require a linked RFQ or load; provide a body for standalone drafts")
    draft = CommunicationDraft(
        rfq_id=payload.rfq_id,
        load_id=payload.load_id,
        draft_type=payload.draft_type,
        recipient_email=payload.recipient_email,
        subject=subject or f"{payload.draft_type.replace('_', ' ').title()} update",
        body=body,
        exception_reason=payload.exception_reason,
        assigned_owner=payload.assigned_owner,
        status="DRAFT",
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


@router.post("/rfq/{rfq_id}/missing-info-draft", status_code=201, dependencies=[Depends(_require_broker)])
def draft_missing_info_request(rfq_id: str, db: Session = Depends(get_db)):
    """FR-008: Prepare a customer clarification email from the RFQ's missing fields."""
    rfq = db.query(RFQRecord).filter_by(id=rfq_id).first()
    if not rfq:
        raise HTTPException(404, "RFQ not found")
    if not rfq.customer_email:
        raise HTTPException(422, "RFQ has no customer email; add a valid contact before requesting missing details")
    missing = list(rfq.missing_fields or [])
    if not missing:
        if not rfq.origin_city and not rfq.origin_zip:
            missing.append("origin")
        if not rfq.destination_city and not rfq.destination_zip:
            missing.append("destination")
        if not rfq.pickup_date:
            missing.append("pickup date")
        if not rfq.equipment_type:
            missing.append("equipment type")
        if not rfq.weight_lbs and not rfq.weight:
            missing.append("shipment weight")
        if not rfq.commodity and not rfq.item_transport:
            missing.append("commodity")
    if not missing:
        raise HTTPException(409, "RFQ has no missing shipment details to request")
    labels = [item.replace("_", " ").strip().capitalize() for item in missing]
    body = (
        f"Hello {rfq.customer_name or 'there'},\n\n"
        "We are preparing your freight quote and need a few details to price it accurately:\n"
        + "\n".join(f"- {label}" for label in labels)
        + "\n\nPlease reply with the available information. We will hold the quote for review until then."
    )
    draft = CommunicationDraft(
        rfq_id=rfq.id,
        draft_type="CUSTOMER_STATUS",
        recipient_email=rfq.customer_email,
        subject=f"Details needed for freight request {rfq.id}",
        body=body,
        status="DRAFT",
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


@router.post("/communications/{draft_id}/approve-send", dependencies=[Depends(_require_broker)])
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


@router.post("/agency/setup", status_code=201, dependencies=[Depends(_require_admin)])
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
    api_token = None
    if not admin:
        admin = AgencyUser(email=admin_email, name=payload.admin_name, role="ADMIN")
        api_token = issue_user_token(admin)
        db.add(admin)
    db.commit()
    db.refresh(agency)
    return {"agency": agency, "admin_user": admin, "api_token": api_token}


@router.post("/agency/users", status_code=201, dependencies=[Depends(_require_admin)])
def create_agency_user(payload: AgencyUserCreate, db: Session = Depends(get_db)):
    """FR-036: Add team member with ADMIN, BROKER, or VIEWER role."""
    email_norm = payload.email.strip().casefold()
    if db.query(AgencyUser).filter(func.lower(AgencyUser.email) == email_norm).first():
        raise HTTPException(409, "User email already exists")
    user = AgencyUser(email=email_norm, name=payload.name, role=payload.role)
    api_token = issue_user_token(user)
    db.add(user)
    db.commit()
    db.refresh(user)
    return {"user": user, "api_token": api_token}


@router.get("/agency/users", dependencies=[Depends(protect)])
def list_agency_users(db: Session = Depends(get_db)):
    return db.query(AgencyUser).order_by(AgencyUser.created_at.asc()).all()


@router.post("/agency/users/{user_id}/rotate-token", dependencies=[Depends(_require_admin)])
def rotate_agency_user_token(user_id: str, db: Session = Depends(get_db)):
    user = db.query(AgencyUser).filter_by(id=user_id, is_active=True).first()
    if not user:
        raise HTTPException(404, "Active user not found")
    api_token = issue_user_token(user)
    db.commit()
    return {"user_id": user.id, "api_token": api_token, "expires_at": user.credential_expires_at}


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


@router.post("/agency/retention/run", dependencies=[Depends(_require_admin)])
def run_retention(dry_run: bool = True, db: Session = Depends(get_db)):
    """Preview expired closed records by default; deletion requires dry_run=false."""
    from app.services.retention import purge_expired_data
    return purge_expired_data(db, dry_run=dry_run)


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


@router.post("/quotations/retry-failed", dependencies=[Depends(_require_broker)])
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


@router.post("/loads/{load_id}/carrier-offers/compare", dependencies=[Depends(_require_broker)])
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


@router.post("/loads/{load_id}/reconcile-invoice", dependencies=[Depends(_require_broker)])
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


@router.post("/customers/import-csv", dependencies=[Depends(_require_broker)])
async def import_customers_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Upload customer data & pricing rules CSV (customer_email, company_name, min_margin_percent, default_markup_percent, quote_expiry_hours)."""
    _, rows = await read_validated_csv(
        file,
        allowed_columns={
            "customer_email", "company_name", "min_margin_percent", "default_markup_percent",
            "quote_expiry_hours", "assumptions_text", "email_template",
        },
        required_columns={"customer_email"},
    )
    imported = 0
    errors = []
    for idx, row in enumerate(rows, start=2):
        try:
            email_norm = (row.get("customer_email") or "").strip().casefold()
            if not email_norm or "@" not in email_norm:
                raise ValueError("Valid customer_email is required")
            min_margin = float(row.get("min_margin_percent") or 8.0)
            markup = float(row.get("default_markup_percent") or 12.0)
            expiry = int(float(row.get("quote_expiry_hours") or 48))
            if not math.isfinite(min_margin) or not 0 <= min_margin < 100:
                raise ValueError("min_margin_percent must be at least 0 and less than 100")
            if not math.isfinite(markup) or not 0 <= markup <= 500:
                raise ValueError("default_markup_percent must be between 0 and 500")
            if not 1 <= expiry <= 8760:
                raise ValueError("quote_expiry_hours must be between 1 and 8760")
            existing = db.query(CustomerPricingRule).filter(func.lower(CustomerPricingRule.customer_email) == email_norm).first()
            if existing:
                existing.company_name = (row.get("company_name") or "").strip() or existing.company_name
                existing.min_margin_percent = min_margin
                existing.default_markup_percent = markup
                existing.quote_expiry_hours = expiry
                if row.get("assumptions_text"):
                    existing.assumptions_text = row["assumptions_text"].strip()
                if row.get("email_template"):
                    existing.email_template = row["email_template"].strip()
            else:
                db.add(CustomerPricingRule(
                    customer_email=email_norm,
                    company_name=(row.get("company_name") or "").strip() or None,
                    min_margin_percent=min_margin,
                    default_markup_percent=markup,
                    quote_expiry_hours=expiry,
                    assumptions_text=(row.get("assumptions_text") or "").strip() or None,
                    email_template=(row.get("email_template") or "").strip() or None,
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


@router.post("/vehicles/import-csv", dependencies=[Depends(_require_broker)])
async def import_transport_vehicles_csv(file: UploadFile = File(...)):
    """Upload transport vehicles CSV to update master_data/transport_vehicles.csv and refresh cache."""
    from app.services.freight_engine.vehicle import VEHICLE_MASTER_CSV, VehicleCostService

    required_cols = {"vehicle_code", "vehicle_name", "max_payload_lbs"}
    existing = {v["vehicle_code"]: v for v in VehicleCostService.load_vehicles()}
    fieldnames = list(existing[next(iter(existing))].keys()) if existing else sorted(required_cols)
    fieldnames = [f for f in fieldnames if f != "parsed_aliases"]
    _, rows = await read_validated_csv(
        file, allowed_columns=set(fieldnames), required_columns=required_cols,
    )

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
