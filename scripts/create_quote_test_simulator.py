#!/usr/bin/env python3
"""Create one fully populated RFQ quote simulator; optionally deliver its quote.

Run from the project root after PostgreSQL is running and migrations are applied:
    python3 scripts/create_quote_test_simulator.py
    python3 scripts/create_quote_test_simulator.py --send

The send option delivers one real email to the explicitly configured test recipient.
The normal API continues to block all simulator sends.
"""
import argparse
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RECIPIENT = "rohithkumar09@gmail.com"
SIMULATOR_ACCOUNT = "rfq-simulator@freightiq.local"
SIMULATOR_FOLDER = "SIMULATOR_TEST"
SIMULATOR_UID = "rfq-quote-delivery-test-001"
SAMPLE_FILE = ROOT / "samples" / "rfq_simulator" / "rfq-quote-delivery-test.eml"


def build_message() -> bytes:
    message = EmailMessage()
    message["From"] = f"Rohith Kumar <{RECIPIENT}>"
    message["To"] = SIMULATOR_ACCOUNT
    message["Subject"] = "[SIMULATOR TEST] Freight quote request: Dallas TX to Chicago IL"
    message["Date"] = format_datetime(datetime(2026, 11, 22, 9, 0, tzinfo=timezone.utc))
    message["Message-ID"] = "<rfq-quote-delivery-test-001@freightiq-simulator.local>"
    message["X-FreightIQ-Simulator"] = "true"
    message.set_content(
        "Please quote this freight load.\n"
        "Origin: Dallas, TX 75201\n"
        "Destination: Chicago, IL 60601\n"
        "Pickup Date: 12/02/2026\n"
        "Delivery Date: 12/04/2026\n"
        "Equipment: 53 ft Dry Van\n"
        "Commodity: Packaged groceries\n"
        "Weight: 38,000 lbs\n"
        "Pallets: 24\n"
        "Company: FreightIQ Quote Simulator\n"
        "Phone: 312-555-0101\n\n"
        "This is a test RFQ for the FreightIQ quotation workflow."
    )
    return message.as_bytes()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--send", action="store_true",
        help=f"send the calculated quote by SMTP to {RECIPIENT}",
    )
    args = parser.parse_args()
    SAMPLE_FILE.parent.mkdir(parents=True, exist_ok=True)
    SAMPLE_FILE.write_bytes(build_message())

    from app.database import SessionLocal
    from app.models.quotation import QuotationCalculation
    from app.models.rfq import RFQRecord
    from app.services.quotation_automation import create_inbox_quotation, deliver_approved_quotation
    from email_extractor.models import EmailRecord, ExtractedEmailData
    from email_extractor.services.extraction import extract_email_fields
    from email_extractor.services.parser import parse_email

    db = SessionLocal()
    try:
        email = db.query(EmailRecord).filter_by(
            account_email=SIMULATOR_ACCOUNT,
            folder=SIMULATOR_FOLDER,
            uid=SIMULATOR_UID,
        ).first()
        if email is None:
            parsed = parse_email(SAMPLE_FILE.read_bytes())
            email = EmailRecord(
                account_email=SIMULATOR_ACCOUNT,
                folder=SIMULATOR_FOLDER,
                uid=SIMULATOR_UID,
                is_read=1,
                attachment_count=0,
                **{key: value for key, value in parsed.items() if key != "attachments"},
            )
            email.extraction = ExtractedEmailData(
                extracted_fields=extract_email_fields(parsed.get("body_text") or "", [])
            )
            db.add(email)
            db.flush()

        rfq = db.query(RFQRecord).filter_by(source_email_id=email.id).first()
        if rfq is None:
            parsed = parse_email(SAMPLE_FILE.read_bytes())
            from app.services.extractor import RFQExtractor

            text = "\n".join((parsed.get("subject") or "", parsed.get("body_text") or ""))
            extracted = RFQExtractor.extract_all({
                **parsed, "full_text": text, "body": parsed.get("body_text") or "",
            })
            rfq = RFQRecord(
                source_email_id=email.id,
                source_type="SIMULATOR",
                is_rfq=True,
                rfq_classification=extracted["rfq_classification"],
                confidence_score=extracted["confidence_score"],
                customer_name="Rohith Kumar",
                customer_email=RECIPIENT,
                customer_phone="312-555-0101",
                phone_number="312-555-0101",
                customer_company="FreightIQ Quote Simulator",
                from_address="Dallas, TX 75201",
                origin_city="Dallas", origin_state="TX", origin_zip="75201", origin_raw="Dallas, TX 75201",
                to_address="Chicago, IL 60601",
                destination_city="Chicago", destination_state="IL", destination_zip="60601",
                destination_raw="Chicago, IL 60601",
                pickup_date="12/02/2026", delivery_date="12/04/2026",
                equipment_type="53 ft Dry Van",
                item_transport="Packaged groceries", commodity="Packaged groceries",
                weight_lbs=38000, weight=38000, pallet_count=24,
                special_requirements=[], missing_fields=[],
                evidence_map=extracted.get("evidence_map") or {}, raw_text=text,
                status="PENDING_REVIEW", quote_currency="USD",
            )
            db.add(rfq)
            db.flush()
        elif rfq.customer_response_status == "NOT_SENT":
            # Keep an existing unsent simulator RFQ aligned with the explicitly
            # configured test recipient. Sent RFQs remain immutable.
            rfq.customer_email = RECIPIENT
        db.commit()

        latest = (db.query(QuotationCalculation)
                  .filter(QuotationCalculation.rfq_id == rfq.id)
                  .order_by(QuotationCalculation.created_at.desc(), QuotationCalculation.id.desc())
                  .first())
        should_send = False
        if latest is None:
            latest, should_send = create_inbox_quotation(db, rfq, allow_auto_send=True)
            db.commit()
            db.refresh(latest)
        result = latest.result or {}
        amount = latest.approved_amount or latest.recommended_amount
        missing = (result.get("automatic_workflow") or {}).get("mandatory_missing_fields") or []
        if not amount or missing:
            print({"rfq_id": rfq.id, "status": latest.status, "quote_ready": False, "missing": missing})
            return 2

        if args.send:
            if latest.status == "SENT":
                print({"rfq_id": rfq.id, "status": latest.status, "sent": False, "reason": "already_sent"})
                return 0
            receipt = deliver_approved_quotation(
                db,
                latest,
                rfq,
                allow_simulator_test=True,
                simulator_test_recipient=RECIPIENT,
            )
            print({"rfq_id": rfq.id, "quotation_id": latest.id, "sent": receipt["sent"], "recipient": RECIPIENT})
        else:
            print({
                "rfq_id": rfq.id,
                "quotation_id": latest.id,
                "status": latest.status,
                "quote_ready": True,
                "quote_amount": float(amount),
                "currency": latest.currency,
                "recipient": RECIPIENT,
                "sample_file": str(SAMPLE_FILE.relative_to(ROOT)),
                "send_with": "python3 scripts/create_quote_test_simulator.py --send",
            })
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
