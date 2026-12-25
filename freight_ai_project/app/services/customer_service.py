from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.rfq import RFQRecord


def enrich_customer_from_history(db: Session, extracted: dict) -> dict:
    """Fill missing contact fields from the latest RFQ for the exact sender email.

    Shipment fields are deliberately never copied. Existing RFQs remain immutable
    snapshots of their own request; the new RFQ records where inherited contacts came from.
    """
    email = (extracted.get("customer_email") or "").strip().lower()
    if not email:
        return extracted

    previous = (
        db.query(RFQRecord)
        .filter(RFQRecord.is_rfq.is_(True), func.lower(RFQRecord.customer_email) == email)
        .order_by(RFQRecord.created_at.desc())
        .first()
    )
    if not previous:
        return extracted

    evidence = extracted.setdefault("evidence_map", {})
    for field, prior_field in (
        ("customer_name", "customer_name"),
        ("customer_company", "customer_company"),
        ("customer_phone", "customer_phone"),
    ):
        if not extracted.get(field) and getattr(previous, prior_field, None):
            value = getattr(previous, prior_field)
            extracted[field] = value
            evidence[field] = {
                "value": value,
                "evidence_snippet": f"Reused from prior RFQ {previous.id} for {email}",
                "source_location": "prior_customer_rfq",
                "source_rfq_id": previous.id,
                "confidence": 0.85,
            }
    return extracted
