#!/usr/bin/env python3
"""Re-extract and process all PENDING_REVIEW RFQs in the database."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.database import SessionLocal
from app.models.rfq import RFQRecord
from app.services.llm_rfq_extractor import extract_hybrid
from app.services.quotation_automation import create_inbox_quotation, deliver_approved_quotation
from email_extractor.models import EmailRecord


def main():
    with SessionLocal() as db:
        pending = db.query(RFQRecord).filter(RFQRecord.status == "PENDING_REVIEW").order_by(RFQRecord.created_at.desc()).all()
        print(f"Found {len(pending)} PENDING_REVIEW RFQ(s).")
        for rfq in pending:
            source_email = db.query(EmailRecord).filter_by(id=rfq.source_email_id).first() if rfq.source_email_id else None
            if source_email or rfq.raw_text:
                body = (source_email.body_text or source_email.body_html or "") if source_email else (rfq.raw_text or "")
                subject = (source_email.subject or "") if source_email else ""
                full_text = rfq.raw_text or "\n".join((subject, body))
                extracted, provider = extract_hybrid({
                    "full_text": full_text,
                    "body": body,
                    "subject": subject,
                    "sender_email": source_email.sender_email if source_email else rfq.customer_email,
                    "sender_name": source_email.sender_name if source_email else rfq.customer_name,
                })
                for field in (
                    "customer_name", "customer_email", "customer_phone", "customer_company",
                    "origin_raw", "origin_city", "origin_state", "origin_zip",
                    "destination_raw", "destination_city", "destination_state", "destination_zip",
                    "pickup_date", "pickup_time_window", "delivery_date", "delivery_time_window",
                    "equipment_type", "commodity", "weight_lbs", "pallet_count", "dimensions",
                ):
                    if extracted.get(field) is not None:
                        setattr(rfq, field, extracted[field])
                if extracted.get("commodity") and not rfq.item_transport:
                    rfq.item_transport = extracted["commodity"]
                if extracted.get("weight_lbs") is not None:
                    rfq.weight = extracted["weight_lbs"]
                if extracted.get("special_requirements"):
                    rfq.special_requirements = extracted["special_requirements"]
                rfq.missing_fields = extracted.get("missing_fields") or []
                rfq.evidence_map = {**(extracted.get("evidence_map") or {}), "_extraction": {"provider": provider}}
                db.flush()

            quote, auto_send = create_inbox_quotation(db, rfq, allow_auto_send=True)
            db.commit()
            if auto_send:
                try:
                    delivery = deliver_approved_quotation(db, quote, rfq)
                    print(f"[SENT] RFQ {rfq.id} -> Vehicle: {rfq.equipment_type} | Quote: ${quote.approved_amount} -> {delivery['recipient']}")
                except Exception as exc:
                    print(f"[APPROVED / SEND FAILED] RFQ {rfq.id}: {exc}")
            else:
                missing = (quote.result.get("automatic_workflow") or {}).get("mandatory_missing_fields")
                print(f"[PENDING_REVIEW] RFQ {rfq.id} -> Missing: {missing}")


if __name__ == "__main__":
    main()
