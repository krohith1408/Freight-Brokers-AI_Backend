"""Load execution, Rate Confirmation PDF generation, and POD matching helpers (FR-023 to FR-029)."""
from datetime import datetime
from io import BytesIO
from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy.orm import Session

from app.models.operations import CarrierRecord, LoadActivityLog, LoadRecord


def log_load_activity(db: Session, load_id: str, action: str, actor: str = "system", details: dict | None = None) -> None:
    db.add(LoadActivityLog(load_id=load_id, action=action, actor=actor, details=details or {}))


def build_rate_confirmation_pdf(
    load: LoadRecord,
    carrier: CarrierRecord | None = None,
    *,
    broker_name: str | None = None,
    shipper_name: str | None = None,
) -> bytes:
    """FR-025: Generate standard Rate Confirmation PDF for carrier tender."""
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=letter)
    _, height = letter
    y = height - 60

    page.setTitle(f"Rate Confirmation - Load {load.id}")
    page.setFont("Helvetica-Bold", 18)
    page.drawString(50, y, "Carrier Rate Confirmation")
    y -= 28

    page.setFont("Helvetica", 10)
    rows = [
        ("Load ID", load.id),
        ("Status", load.status),
        ("Carrier", carrier.name if carrier else "Unassigned"),
        ("Carrier MC#", carrier.mc_number if carrier else "Pending"),
        ("Broker", broker_name or "Not specified"),
        ("Shipper", shipper_name or "Not specified"),
        ("FMCSA Verification", carrier.verification_status if carrier else "UNVERIFIED"),
        ("Origin", load.origin or "Not specified"),
        ("Destination", load.destination or "Not specified"),
        ("Pickup Date", load.pickup_date or "Not specified"),
        ("Delivery Date", load.delivery_date or "Not specified"),
        ("Equipment", load.equipment_type or "Not specified"),
        ("Commodity", load.commodity or "Not specified"),
        ("Weight (lbs)", str(load.weight_lbs or "Not specified")),
        ("Agreed Carrier Rate", f"{load.currency} {load.carrier_rate:,.2f}" if load.carrier_rate is not None else "Pending"),
    ]
    for label, value in rows:
        page.drawString(50, y, f"{label}:")
        page.drawString(190, y, str(value)[:80])
        y -= 20

    y -= 15
    page.setFont("Helvetica", 9)
    page.drawString(50, y, "Instructions: Driver must check call at pickup/delivery and submit signed POD upon delivery.")
    page.save()
    return output.getvalue()
