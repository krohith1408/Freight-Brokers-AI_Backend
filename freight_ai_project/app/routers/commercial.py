"""Commercial, Demo, ROI, Trial, Lead Capture, Pilot, Usage Metering, and Feedback routes (FR-050..054, FR-074..078)."""
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.config import settings
from email_extractor.api.routes import protect
from app.auth import require_role
from app.models.operations import CustomerFeedback, LeadCapture, LoadRecord, PilotOnboarding
from app.models.quotation import QuotationCalculation
from app.models.rfq import RFQRecord
from app.services.freight_engine import FreightQuotationEngine
from app.services.local_nlp_rfq_extractor import extract as extract_local_rfq
from app.services.parsers.email_parser import EmailParser
from email_extractor.models import EmailRecord

router = APIRouter(prefix="/api/v1", tags=["Commercial & Growth"])
_require_broker = require_role("ADMIN", "BROKER")


class ROICalculatorRequest(BaseModel):
    monthly_rfqs: int = Field(ge=1, default=200)
    manual_minutes_per_rfq: float = Field(gt=0, default=15.0)
    ai_minutes_per_rfq: float = Field(ge=0, default=2.0)
    broker_hourly_cost_usd: float = Field(gt=0, default=45.0)
    avg_margin_per_won_load_usd: float = Field(gt=0, default=350.0)
    current_win_rate_pct: float = Field(ge=0, le=100, default=18.0)
    projected_win_rate_lift_pct: float = Field(ge=0, le=50, default=3.0)
    monthly_software_cost_usd: float = Field(ge=0, default=599.0)


class LeadCreateRequest(BaseModel):
    name: str
    email: str
    company: Optional[str] = None
    source: str = "website"
    referral_code: Optional[str] = None
    consent_given: bool = False


class PilotCreateRequest(BaseModel):
    company_name: str
    contact_email: str
    baseline_rfqs_per_month: int = 100
    baseline_minutes_per_rfq: float = 15.0
    success_criteria: Optional[str] = None


class FeedbackCreateRequest(BaseModel):
    task_name: str
    release_version: str = "MVP-1.0"
    rating: int = Field(ge=1, le=5)
    comments: Optional[str] = None
    submitted_by: Optional[str] = None


@router.post("/demo/run-synthetic")
def run_synthetic_demo():
    """FR-050: Run synthetic sample RFQs without signup to demonstrate extraction, vehicle match & draft quote."""
    sample_dir = Path(__file__).resolve().parent.parent.parent / "samples" / "rfq_simulator"
    files = sorted(sample_dir.glob("rfq-01[1-5]-*.eml"))[:3]
    demos = []
    for path in files:
        parsed = EmailParser.parse_eml_file(str(path))
        extracted = extract_local_rfq(parsed)
        quote = FreightQuotationEngine.calculate(extracted)
        demos.append({
            "sample_file": path.name,
            "commodity": extracted.get("commodity"),
            "recommended_vehicle": quote["shipment"].get("equipment_type"),
            "vehicle_selection_source": quote["shipment"].get("vehicle_selection_source"),
            "road_distance_miles": quote["route"].get("road_distance_miles"),
            "recommended_quote": quote["pricing"].get("recommended_quote"),
            "status": quote.get("status"),
        })
    return {"count": len(demos), "items": demos}


@router.post("/tools/roi-calculator")
def calculate_roi(payload: ROICalculatorRequest):
    """FR-052: Transparent ROI calculator with explicit assumptions."""
    minutes_saved_per_rfq = max(0.0, payload.manual_minutes_per_rfq - payload.ai_minutes_per_rfq)
    hours_saved = round((payload.monthly_rfqs * minutes_saved_per_rfq) / 60.0, 2)
    labor_savings_usd = round(hours_saved * payload.broker_hourly_cost_usd, 2)
    incremental_wins = round(payload.monthly_rfqs * (payload.projected_win_rate_lift_pct / 100.0), 2)
    margin_gain_usd = round(incremental_wins * payload.avg_margin_per_won_load_usd, 2)
    gross_benefit = round(labor_savings_usd + margin_gain_usd, 2)
    net_benefit = round(gross_benefit - payload.monthly_software_cost_usd, 2)
    roi_pct = round((net_benefit / payload.monthly_software_cost_usd) * 100.0, 1) if payload.monthly_software_cost_usd > 0 else None
    return {
        "hours_saved_per_month": hours_saved,
        "labor_savings_usd": labor_savings_usd,
        "incremental_won_loads": incremental_wins,
        "margin_gain_usd": margin_gain_usd,
        "gross_monthly_value_usd": gross_benefit,
        "net_monthly_value_usd": net_benefit,
        "roi_percent": roi_pct,
        "assumptions": payload.model_dump(),
    }


@router.get("/tools/rfq-checklist")
def get_rfq_checklist():
    """FR-053: Downloadable practical Freight RFQ checklist."""
    return {
        "title": "Freight Broker Spot RFQ Verification Checklist",
        "required_fields": [
            "Customer contact name, email, and phone",
            "Origin city, state, and 5-digit ZIP",
            "Destination city, state, and 5-digit ZIP",
            "Pickup date & appointment window",
            "Delivery date & receiving hours",
            "Commodity / material description & packaging (pallets/crates)",
            "Total weight (lbs) & dimensions",
            "Equipment / vehicle requirement (or material specs for AI selection)",
            "Special requirements (Liftgate, Tarping, Hazmat, Temperature Control, Team Drivers)",
        ],
    }


@router.get("/tools/rfq-checklist.txt")
def download_rfq_checklist():
    checklist = get_rfq_checklist()
    content = "\n".join([checklist["title"], ""] + [f"[ ] {item}" for item in checklist["required_fields"]])
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="freight-rfq-checklist.txt"'},
    )


@router.get("/trial-terms")
def get_trial_terms():
    """FR-054: Transparent trial limits, billing, and privacy terms."""
    return {
        "trial_days": 14,
        "included_rfqs": 100,
        "credit_card_required": False,
        "starter_plan_usd_per_month": 599,
        "privacy_terms": "Inbox data is tenant-isolated, never used to train public models, and requires human or rule-gated approval before outbound send.",
    }


@router.post("/leads", status_code=201)
def capture_lead(payload: LeadCreateRequest, db: Session = Depends(get_db)):
    """FR-074, FR-077: Consent-based demo lead capture with referral attribution."""
    if not payload.consent_given:
        raise HTTPException(status_code=422, detail="Explicit consent is required before saving lead details")
    lead = LeadCapture(**payload.model_dump())
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return lead


@router.post("/pilots", status_code=201, dependencies=[Depends(_require_broker)])
def onboard_pilot(payload: PilotCreateRequest, db: Session = Depends(get_db)):
    """FR-075: Customer pilot onboarding with baseline metrics and success criteria."""
    pilot = PilotOnboarding(**payload.model_dump())
    db.add(pilot)
    db.commit()
    db.refresh(pilot)
    return pilot


@router.get("/usage/metering", dependencies=[Depends(protect)])
def get_usage_metering(db: Session = Depends(get_db)):
    """FR-076: Usage metering (emails synced, RFQs, quotes calculated/sent, loads created, unit AI cost)."""
    emails_count = db.query(EmailRecord).count()
    rfq_count = db.query(RFQRecord).count()
    quotes_count = db.query(QuotationCalculation).count()
    sent_quotes_count = db.query(QuotationCalculation).filter(QuotationCalculation.status == "SENT").count()
    loads_count = db.query(LoadRecord).count()
    # Evidence-backed RFQs are counted here; cost remains a configured estimate until provider token usage is recorded.
    ollama_quotes = db.query(RFQRecord).filter(RFQRecord.evidence_map.isnot(None)).count()
    return {
        "emails_synced": emails_count,
        "rfqs_processed": rfq_count,
        "quotes_calculated": quotes_count,
        "quotes_sent": sent_quotes_count,
        "loads_created": loads_count,
        "estimated_ai_cost_per_quote_usd": settings.ESTIMATED_AI_COST_PER_QUOTE_USD,
        "estimated_ai_cost_total_usd": round(quotes_count * settings.ESTIMATED_AI_COST_PER_QUOTE_USD, 2),
        "ai_cost_basis": "configured_estimate_not_provider_billing",
        "active_rfq_records_with_evidence": ollama_quotes,
    }


@router.post("/feedback", status_code=201, dependencies=[Depends(_require_broker)])
def submit_feedback(payload: FeedbackCreateRequest, db: Session = Depends(get_db)):
    """FR-078: Customer feedback capture tied to task and release."""
    fb = CustomerFeedback(**payload.model_dump())
    db.add(fb)
    db.commit()
    db.refresh(fb)
    return fb
