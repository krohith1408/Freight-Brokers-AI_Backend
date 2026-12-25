#!/usr/bin/env python3
"""Generate 10 synthetic RFQ .eml files and import them idempotently into PostgreSQL.

Run from the project root after applying migrations:
    python3 scripts/seed_sample_rfqs.py

Only synthetic .example.test senders are used. No message is sent to a mailbox.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SAMPLE_DIR = ROOT / "samples" / "rfq_simulator"
SIMULATOR_ACCOUNT = "rfq-simulator@freightiq.local"
SIMULATOR_FOLDER = "SAMPLE_RFQ"

SAMPLES = [
    {
        "key": "rfq-001", "name": "Jordan Lee", "company": "Northstar Foods LLC", "phone": "312-555-0101",
        "subject": "Freight RFQ: Dry Van Dallas TX to Chicago IL",
        "body": "Please quote this freight load.\nOrigin: Dallas, TX 75201\nDestination: Chicago, IL 60601\nPickup Date: 12/02/2026\nDelivery Date: 12/04/2026\nEquipment: 53 ft Dry Van\nCommodity: Packaged groceries\nWeight: 38,000 lbs\nPallets: 24\nCompany: Northstar Foods LLC\nPhone: 312-555-0101",
        "origin": "Dallas", "destination": "Chicago", "equipment": "Dry Van", "commodity": "Packaged groceries", "weight": 38000,
    },
    {
        "key": "rfq-002", "name": "Morgan Patel", "company": "Blue Harbor Seafood", "phone": "617-555-0102",
        "subject": "Quote request - refrigerated freight Atlanta to Boston",
        "body": "Could you please quote this refrigerated freight shipment?\nPickup: Atlanta, GA 30303\nDelivery: Boston, MA 02108\nPickup Date: 12/03/2026\nDelivery Date: 12/05/2026\nEquipment: Reefer, maintain  frozen at 0 F\nCommodity: Frozen seafood\nWeight: 34,500 lbs\nPallets: 22\nCompany: Blue Harbor Seafood\nPhone: 617-555-0102",
        "origin": "Atlanta", "destination": "Boston", "equipment": "Reefer", "commodity": "Frozen seafood", "weight": 34500,
    },
    {
        "key": "rfq-003", "name": "Taylor Brooks", "company": "Red Mesa Building Supply", "phone": "602-555-0103",
        "subject": "RFQ / Flatbed rate needed Phoenix AZ to Denver CO",
        "body": "Please provide a rate for this freight load.\nOrigin: Phoenix, AZ 85004\nDestination: Denver, CO 80202\nPickup Date: 12/04/2026\nDelivery Date: 12/06/2026\nEquipment: Flatbed with tarps\nCommodity: Building lumber\nWeight: 42,000 lbs\nPallets: 18\nSpecial requirement: Tarp required\nCompany: Red Mesa Building Supply\nPhone: 602-555-0103",
        "origin": "Phoenix", "destination": "Denver", "equipment": "Flatbed", "commodity": "Building lumber", "weight": 42000,
    },
    {
        "key": "rfq-004", "name": "Casey Nguyen", "company": "Evergreen Medical Distribution", "phone": "206-555-0104",
        "subject": "Freight quote request: Seattle WA to Sacramento CA",
        "body": "We need a quote for this freight shipment.\nOrigin: Seattle, WA 98101\nDestination: Sacramento, CA 95814\nPickup Date: 12/05/2026\nDelivery Date: 12/07/2026\nEquipment: Dry Van\nCommodity: Medical supplies\nWeight: 19,800 lbs\nPallets: 16\nCompany: Evergreen Medical Distribution\nPhone: 206-555-0104",
        "origin": "Seattle", "destination": "Sacramento", "equipment": "Dry Van", "commodity": "Medical supplies", "weight": 19800,
    },
    {
        "key": "rfq-005", "name": "Avery Johnson", "company": "Summit Industrial Parts", "phone": "303-555-0105",
        "subject": "Spot freight RFQ: Salt Lake City to Kansas City",
        "body": "Please quote one spot freight load.\nOrigin: Salt Lake City, UT 84101\nDestination: Kansas City, MO 64106\nPickup Date: 12/06/2026\nDelivery Date: 12/08/2026\nEquipment: Step Deck\nCommodity: Industrial machinery\nWeight: 44,000 lbs\nDimensions: 48 ft x 8 ft x 10 ft\nCompany: Summit Industrial Parts\nPhone: 303-555-0105",
        "origin": "Salt Lake City", "destination": "Kansas City", "equipment": "Step Deck", "commodity": "Industrial machinery", "weight": 44000,
    },
    {
        "key": "rfq-006", "name": "Riley Carter", "company": "Sunvale Produce Co", "phone": "305-555-0106",
        "subject": "Please quote reefer freight Miami FL to Nashville TN",
        "body": "Please quote this temperature controlled freight load.\nOrigin: Miami, FL 33101\nDestination: Nashville, TN 37201\nPickup Date: 12/07/2026\nDelivery Date: 12/09/2026\nEquipment: Refrigerated trailer (Reefer)\nCommodity: Fresh citrus\nWeight: 39,200 lbs\nPallets: 26\nCompany: Sunvale Produce Co\nPhone: 305-555-0106",
        "origin": "Miami", "destination": "Nashville", "equipment": "Reefer", "commodity": "Fresh citrus", "weight": 39200,
    },
    {
        "key": "rfq-007", "name": "Quinn Davis", "company": "Keystone Steel Works", "phone": "412-555-0107",
        "subject": "Rate request / freight load Pittsburgh PA to Charlotte NC",
        "body": "Can you provide your best rate for this freight load?\nOrigin: Pittsburgh, PA 15222\nDestination: Charlotte, NC 28202\nPickup Date: 12/08/2026\nDelivery Date: 12/10/2026\nEquipment: Flatbed\nCommodity: Steel coils\nWeight: 46,000 lbs\nSpecial requirement: Securement and tarping required\nCompany: Keystone Steel Works\nPhone: 412-555-0107",
        "origin": "Pittsburgh", "destination": "Charlotte", "equipment": "Flatbed", "commodity": "Steel coils", "weight": 46000,
    },
    {
        "key": "rfq-008", "name": "Jamie Wilson", "company": "Pacific Home Goods", "phone": "503-555-0108",
        "subject": "RFQ quote needed: Portland OR to Los Angeles CA",
        "body": "Please quote this LTL freight shipment.\nOrigin: Portland, OR 97204\nDestination: Los Angeles, CA 90012\nPickup Date: 12/09/2026\nDelivery Date: 12/11/2026\nEquipment: Dry Van\nCommodity: Furniture and home goods\nWeight: 12,600 lbs\nPallets: 12\nCompany: Pacific Home Goods\nPhone: 503-555-0108",
        "origin": "Portland", "destination": "Los Angeles", "equipment": "Dry Van", "commodity": "Furniture and home goods", "weight": 12600,
    },
    {
        "key": "rfq-009", "name": "Dakota Martinez", "company": "Frontier Chemical Supply", "phone": "713-555-0109",
        "subject": "Freight RFQ: Hazmat load Houston TX to Memphis TN",
        "body": "Please quote this regulated freight load.\nOrigin: Houston, TX 77002\nDestination: Memphis, TN 38103\nPickup Date: 12/10/2026\nDelivery Date: 12/12/2026\nEquipment: Dry Van\nCommodity: Class 3 packaged chemicals\nWeight: 31,000 lbs\nSpecial requirement: Hazardous Materials (Hazmat), placards required\nCompany: Frontier Chemical Supply\nPhone: 713-555-0109",
        "origin": "Houston", "destination": "Memphis", "equipment": "Dry Van", "commodity": "Class 3 packaged chemicals", "weight": 31000,
    },
    {
        "key": "rfq-010", "name": "Parker Thompson", "company": "Lakeside Auto Components", "phone": "216-555-0110",
        "subject": "Spot quote request: Cleveland, OH to Newark, NJ freight load",
        "body": "We are requesting a spot quote for this freight load.\nOrigin: Cleveland, OH 44114\nDestination: Newark, NJ 07102\nPickup Date: 12/11/2026\nDelivery Date: 12/13/2026\nEquipment: 53 ft Dry Van\nCommodity: Automotive components\nWeight: 36,700 lbs\nPallets: 20\nCompany: Lakeside Auto Components\nPhone: 216-555-0110",
        "origin": "Cleveland", "destination": "Newark", "equipment": "Dry Van", "commodity": "Automotive components", "weight": 36700,
    },
]


def build_message(sample: dict, index: int) -> bytes:
    sent_at = datetime(2026, 11, 12 + index, 9, 0, tzinfo=timezone.utc)
    received_at = datetime(2026, 11, 12 + index, 9, 2, tzinfo=timezone.utc)
    msg = EmailMessage()
    msg["From"] = f"{sample['name']} <customer{index:02d}@example.test>"
    msg["To"] = SIMULATOR_ACCOUNT
    msg["Subject"] = f"[SIMULATED] {sample['subject']}"
    msg["Date"] = format_datetime(sent_at)
    msg["Received"] = f"by freightiq-simulator; {format_datetime(received_at)}"
    msg["Message-ID"] = f"<{sample['key']}@freightiq-simulator.local>"
    msg["X-FreightIQ-Simulator"] = "true"
    msg.set_content(sample["body"] + "\n\nThis is synthetic training/demo data. Do not send this message to a customer.")
    return msg.as_bytes()


def generate_samples() -> list[Path]:
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    paths = []
    for index, sample in enumerate(SAMPLES, start=1):
        path = SAMPLE_DIR / f"{sample['key']}.eml"
        path.write_bytes(build_message(sample, index))
        paths.append(path)
    return paths


def import_samples() -> dict:
    from sqlalchemy.exc import OperationalError

    from app.database import SessionLocal
    from app.models.rfq import RFQRecord
    from app.services.local_nlp_rfq_extractor import extract as extract_rfq_with_nlp
    from app.services.quote_service import QuoteService
    from email_extractor.models import EmailRecord, ExtractedEmailData
    from email_extractor.services.extraction import extract_email_fields
    from email_extractor.services.parser import parse_email

    db = SessionLocal()
    created, skipped, ids = 0, 0, []
    try:
        for index, sample in enumerate(SAMPLES, start=1):
            path = SAMPLE_DIR / f"{sample['key']}.eml"
            parsed = parse_email(path.read_bytes())
            full_text = "\n".join((parsed.get("subject") or "", parsed.get("body_text") or ""))
            rfq_data = extract_rfq_with_nlp({
                **parsed,
                "full_text": full_text,
                "body": parsed.get("body_text") or "",
            })
            if not rfq_data["is_rfq"]:
                raise RuntimeError(f"Sample {sample['key']} did not classify as an RFQ; refusing to insert it.")

            uid = sample["key"]
            email = db.query(EmailRecord).filter_by(
                account_email=SIMULATOR_ACCOUNT, folder=SIMULATOR_FOLDER, uid=uid,
            ).first()
            if email:
                existing_rfq = db.query(RFQRecord).filter_by(source_email_id=email.id).first()
                if existing_rfq:
                    # Backfill fields newly recognized by the local NLP extractor,
                    # while preserving any manually reviewed non-empty values.
                    for field in (
                        "customer_name", "customer_email", "customer_phone", "customer_company",
                        "origin_city", "origin_state", "origin_zip", "origin_raw",
                        "destination_city", "destination_state", "destination_zip", "destination_raw",
                        "pickup_date", "pickup_time_window", "delivery_date", "delivery_time_window",
                        "equipment_type", "commodity", "weight_lbs", "pallet_count", "dimensions",
                    ):
                        if not getattr(existing_rfq, field) and rfq_data.get(field) is not None:
                            setattr(existing_rfq, field, rfq_data[field])
                    existing_rfq.evidence_map = {
                        **(rfq_data.get("evidence_map") or {}),
                        **(existing_rfq.evidence_map or {}),
                    }
                    existing_rfq.special_requirements = existing_rfq.special_requirements or rfq_data["special_requirements"]
                    existing_rfq.missing_fields = rfq_data["missing_fields"]
                    db.commit()
                    ids.append(existing_rfq.id)
                    skipped += 1
                    continue
            else:
                email = EmailRecord(
                    account_email=SIMULATOR_ACCOUNT,
                    uid=uid,
                    folder=SIMULATOR_FOLDER,
                    is_read=1,
                    attachment_count=0,
                    **{key: value for key, value in parsed.items() if key != "attachments"},
                )
                email.extraction = ExtractedEmailData(
                    extracted_fields=extract_email_fields(parsed.get("body_text") or "", [])
                )
                db.add(email)
                db.flush()

            quote_breakdown = QuoteService.calculate_detailed_quote(rfq_data) or {}
            rfq = RFQRecord(
                source_email_id=email.id,
                source_type="SIMULATOR",
                is_rfq=True,
                rfq_classification=rfq_data["rfq_classification"],
                confidence_score=rfq_data["confidence_score"],
                customer_name=rfq_data["customer_name"],
                customer_email=rfq_data["customer_email"],
                customer_phone=rfq_data["customer_phone"],
                phone_number=rfq_data["customer_phone"],
                customer_company=rfq_data["customer_company"],
                from_address=rfq_data["origin_raw"],
                origin_city=rfq_data["origin_city"],
                origin_state=rfq_data["origin_state"],
                origin_zip=rfq_data["origin_zip"],
                origin_raw=rfq_data["origin_raw"],
                to_address=rfq_data["destination_raw"],
                destination_city=rfq_data["destination_city"],
                destination_state=rfq_data["destination_state"],
                destination_zip=rfq_data["destination_zip"],
                destination_raw=rfq_data["destination_raw"],
                pickup_date=rfq_data["pickup_date"],
                pickup_time_window=rfq_data["pickup_time_window"],
                delivery_date=rfq_data["delivery_date"],
                delivery_time_window=rfq_data["delivery_time_window"],
                equipment_type=rfq_data["equipment_type"],
                item_transport=rfq_data["commodity"],
                commodity=rfq_data["commodity"],
                weight_lbs=rfq_data["weight_lbs"],
                weight=rfq_data["weight_lbs"],
                pallet_count=rfq_data["pallet_count"],
                dimensions=rfq_data["dimensions"],
                special_requirements=rfq_data["special_requirements"],
                missing_fields=rfq_data["missing_fields"],
                evidence_map=rfq_data["evidence_map"],
                raw_text=full_text,
                status="PENDING_REVIEW",
                draft_quote_amount=QuoteService.calculate_draft_quote(rfq_data),
                quote_breakdown=quote_breakdown,
                quote_currency="USD",
            )
            db.add(rfq)
            db.commit()
            db.refresh(rfq)
            ids.append(rfq.id)
            created += 1
        return {"created_count": created, "skipped_existing_count": skipped, "rfq_ids": ids}
    except OperationalError as exc:
        db.rollback()
        raise RuntimeError(
            "Could not connect to the configured database. Run this script from the host where local PostgreSQL is running, after `alembic upgrade head`."
        ) from exc
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def validate_samples(paths: list[Path]) -> dict:
    from app.services.local_nlp_rfq_extractor import extract as extract_rfq_with_nlp
    from email_extractor.services.parser import parse_email

    results = []
    for path in paths:
        parsed = parse_email(path.read_bytes())
        full_text = "\n".join((parsed.get("subject") or "", parsed.get("body_text") or ""))
        data = extract_rfq_with_nlp({**parsed, "full_text": full_text, "body": parsed.get("body_text") or ""})
        results.append({"file": path.name, "is_rfq": data["is_rfq"], "customer": data["customer_name"], "lane": f"{data['origin_city']}, {data['origin_state']} -> {data['destination_city']}, {data['destination_state']}", "missing_fields": data["missing_fields"]})
    return {"sample_count": len(results), "all_classified_as_rfq": all(row["is_rfq"] for row in results), "samples": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate-only", action="store_true", help="Write the ten .eml files without connecting to a database")
    parser.add_argument("--validate-only", action="store_true", help="Generate files and verify RFQ classification/extraction without database writes")
    args = parser.parse_args()
    paths = generate_samples()
    if args.generate_only:
        print(json.dumps({"sample_folder": str(SAMPLE_DIR), "generated_count": len(paths)}, indent=2))
        return
    if args.validate_only:
        print(json.dumps(validate_samples(paths), indent=2))
        return
    print(json.dumps({"sample_folder": str(SAMPLE_DIR), **import_samples()}, indent=2))


if __name__ == "__main__":
    main()
