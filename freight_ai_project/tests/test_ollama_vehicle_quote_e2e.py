"""End-to-end tests: Hybrid NLP + Ollama extraction -> Vehicle prediction -> Cost -> Quote email & confirmation."""
import json
from decimal import Decimal
from pathlib import Path
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base
from app.models.rfq import RFQRecord
from app.services import llm_rfq_extractor
from app.services.freight_engine import FreightQuotationEngine
from app.services.freight_engine.routing import DistanceRoutingService
from app.services.local_nlp_rfq_extractor import extract as extract_local_rfq
from app.services.parsers.email_parser import EmailParser
from app.services.quotation_automation import (
    create_inbox_quotation,
    deliver_approved_quotation,
    record_quote_thread_reply,
)
from email_extractor.models import EmailRecord

SCENARIOS = [
    ("frozen_seafood_no_van", "Frozen Seafood", 38000, 22, [], "REEFER", "53' Refrigerated (Reefer)", True, Decimal("721.56")),
    ("steel_coils_no_van", "Steel Coils", 42000, 10, ["Tarping"], "FLATBED", "48'/53' Flatbed", True, Decimal("577.25")),
    ("packaged_groceries_no_van", "Packaged Groceries", 35000, 24, [], "DRY_VAN", "53' Dry Van", True, Decimal("0.00")),
    ("liquid_chemicals_no_van", "Liquid Chemicals", 40000, None, [], "TANKER", "Liquid / Bulk Tanker", True, Decimal("865.87")),
    ("urgent_medical_no_van", "Urgent Medical Supplies", 1800, 2, [], "SPRINTER_VAN", "Sprinter / Cargo Van", True, Decimal("0.00")),
    ("retail_fixtures_liftgate_no_van", "Retail Fixtures", 7500, 8, ["Liftgate"], "BOX_TRUCK", "26' Box Truck (Straight Truck)", True, Decimal("0.00")),
    ("heavy_excavator_permit_required", "Heavy Excavator", 65000, None, [], "HEAVY_HAUL", "Heavy Haul / RGN", False, Decimal("1226.65")),
]


@pytest.mark.parametrize(
    "case_name,commodity,weight_lbs,pallet_count,special_reqs,expected_code,expected_vehicle,expected_auto_send,expected_surcharge",
    SCENARIOS,
    ids=[s[0] for s in SCENARIOS],
)
def test_ollama_email_no_vehicle_predicts_van_calculates_cost_and_sends_quote(
    monkeypatch, case_name, commodity, weight_lbs, pallet_count, special_reqs,
    expected_code, expected_vehicle, expected_auto_send, expected_surcharge,
):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen2.5:1.5b-instruct")
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", True)

    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 1443.12,
            "estimated_driving_hours": 24.91,
            "route_status": "CALCULATED",
            "route_provider": "OSRM_ROUTED",
            "route_geometry": None,
            "route_segments": None,
            "truck_restrictions_checked": False,
            "source": "OSRM / OpenStreetMap / DOT Highway Circuity",
        }),
    )

    email_body = (
        f"Hello Team,\nPlease quote shipping {commodity} from Los Angeles, CA 90001 to Dallas, TX 75201.\n"
        f"Pickup Date: 2026-12-18\nDelivery Date: 2026-12-20\nWeight: {weight_lbs} lbs\nPhone: 312-555-0199\n"
        + (f"Pallets: {pallet_count}\n" if pallet_count else "")
        + (f"Special Requirements: {', '.join(special_reqs)}\n" if special_reqs else "")
        + "Thanks,\nJordan Lee\nNorthstar Shippers"
    )

    class _FakeOllamaResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "message": {
                    "content": json.dumps({
                        "is_rfq": True, "rfq_classification": "SPOT_QUOTE", "confidence_score": 0.96,
                        "customer_name": "Jordan Lee", "customer_email": None,
                        "customer_phone": "312-555-0199", "customer_company": "Northstar Shippers",
                        "origin_raw": "Los Angeles, CA 90001", "origin_city": "Los Angeles",
                        "origin_state": "CA", "origin_zip": "90001",
                        "destination_raw": "Dallas, TX 75201", "destination_city": "Dallas",
                        "destination_state": "TX", "destination_zip": "75201",
                        "pickup_date": "2026-12-18", "pickup_time_window": None,
                        "delivery_date": "2026-12-20", "delivery_time_window": None,
                        "equipment_type": None, "commodity": commodity,
                        "weight_lbs": weight_lbs, "pallet_count": pallet_count,
                        "dimensions": None, "special_requirements": special_reqs,
                        "evidence": {
                            "customer_name": "Jordan Lee", "customer_email": None,
                            "customer_phone": "312-555-0199", "customer_company": "Northstar Shippers",
                            "origin_raw": "Los Angeles, CA 90001", "origin_city": "Los Angeles",
                            "origin_state": "CA", "origin_zip": "90001",
                            "destination_raw": "Dallas, TX 75201", "destination_city": "Dallas",
                            "destination_state": "TX", "destination_zip": "75201",
                            "pickup_date": "2026-12-18", "pickup_time_window": None,
                            "delivery_date": "2026-12-20", "delivery_time_window": None,
                            "equipment_type": None, "commodity": commodity,
                            "weight_lbs": f"{weight_lbs} lbs",
                            "pallet_count": str(pallet_count) if pallet_count else None,
                            "dimensions": None,
                        },
                    })
                }
            }

    monkeypatch.setattr(llm_rfq_extractor.httpx, "post", lambda *a, **kw: _FakeOllamaResponse())

    extracted = llm_rfq_extractor.extract({
        "full_text": email_body, "subject": f"Quote needed for {commodity}",
        "sender_email": "jordan.lee@northstar.com", "sender_name": "Jordan Lee",
    })
    assert extracted["equipment_type"] == expected_vehicle
    assert extracted["evidence_map"]["equipment_type"]["source_location"] == "material_vehicle_prediction"

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    source_email = EmailRecord(
        account_email="broker@example.com", uid=f"uid-{case_name}", folder="INBOX",
        message_id=f"<{case_name}@northstar.com>", sender_email="jordan.lee@northstar.com",
        subject=f"Quote needed for {commodity}", recipient_email=["broker@example.com"],
        cc=[], bcc=[], raw_headers={},
    )
    session.add(source_email)
    session.flush()

    rfq = RFQRecord(
        source_email_id=source_email.id, source_type="SHARED_INBOX", is_rfq=True,
        customer_name=extracted["customer_name"], customer_email=extracted["customer_email"],
        customer_phone=extracted["customer_phone"], customer_company=extracted["customer_company"],
        origin_city=extracted["origin_city"], origin_state=extracted["origin_state"], origin_zip=extracted["origin_zip"],
        destination_city=extracted["destination_city"], destination_state=extracted["destination_state"], destination_zip=extracted["destination_zip"],
        pickup_date=extracted["pickup_date"], delivery_date=extracted["delivery_date"],
        commodity=extracted["commodity"], equipment_type=extracted["equipment_type"],
        weight_lbs=extracted["weight_lbs"], pallet_count=extracted["pallet_count"],
        special_requirements=extracted["special_requirements"],
        missing_fields=extracted["missing_fields"], evidence_map=extracted["evidence_map"],
    )
    session.add(rfq)
    session.commit()

    quote, auto_send = create_inbox_quotation(session, rfq, allow_auto_send=True)
    assert quote.result["shipment"]["normalized_equipment"] == expected_code
    assert Decimal(str(quote.result["cost_breakdown"]["equipment_cost"])) == expected_surcharge
    assert auto_send is expected_auto_send
    assert quote.recommended_amount is not None

    if auto_send:
        sent_emails = []
        delivery = deliver_approved_quotation(
            session, quote, rfq,
            sender=lambda to, subject, text, **kw: sent_emails.append({"to": to, "subject": subject, "text": text, **kw}) or {"message_id": f"<quote-{case_name}@freightiq.local>"},
        )
        assert delivery["sent"] is True
        assert expected_vehicle in sent_emails[0]["text"]
        assert "CONFIRM" in sent_emails[0]["text"]
        assert sent_emails[0]["attachments"][0]["content"].startswith(b"%PDF")

        reply = record_quote_thread_reply(
            session, "broker@example.com", "INBOX", f"reply-{case_name}",
            {
                "raw_headers": {"In-Reply-To": f"<quote-{case_name}@freightiq.local>"},
                "sender_email": "jordan.lee@northstar.com",
                "subject": f"Re: Quote needed for {commodity}",
                "body_text": "Confirmed, please book this load.",
                "recipient_email": ["broker@example.com"], "cc": [], "bcc": [],
            },
            is_read=False,
        )
        session.commit()
        assert reply["customer_response_status"] == "ACCEPTED"

    session.close()
    engine.dispose()


def test_simulation_eml_files_predict_vehicle_and_calculate_quote(monkeypatch):
    def _sim_route(master_lane, origin_coords=None, destination_coords=None):
        route = (master_lane or {}).get("route") or (master_lane or {}).get("cost") or {}
        miles = float(route["road_miles"])
        return {
            "road_distance_miles": miles, "estimated_driving_hours": round(miles / 58.0, 2),
            "route_status": "CALCULATED", "route_provider": "MASTER_SIMULATION",
            "route_geometry": None, "route_segments": None,
            "truck_restrictions_checked": False, "source": "master_data/osrm_lane_routes.csv (simulation)",
        }

    monkeypatch.setattr(DistanceRoutingService, "calculate", staticmethod(_sim_route))
    expected = {
        "rfq-011-frozen-no-van.eml": "REEFER",
        "rfq-012-steel-no-van.eml": "FLATBED",
        "rfq-013-chemical-no-van.eml": "TANKER",
        "rfq-014-urgent-medical-no-van.eml": "SPRINTER_VAN",
        "rfq-015-retail-liftgate-no-van.eml": "BOX_TRUCK",
    }
    sim_dir = Path("samples/rfq_simulator")
    for filename, exp_code in expected.items():
        parsed = EmailParser.parse_eml_file(str(sim_dir / filename))
        extracted = extract_local_rfq(parsed)
        assert extracted["equipment_type"] is not None
        result = FreightQuotationEngine.calculate(extracted)
        assert result["shipment"]["normalized_equipment"] == exp_code
        assert result["pricing"]["recommended_quote"] > result["cost_breakdown"]["carrier_cost_total"]


def test_hybrid_nlp_plus_ollama_fills_missing_data_and_computes_full_quote(monkeypatch):
    """Verify NLP + Ollama hybrid extraction merges fields, predicts vehicle from material, and calculates full costs."""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen2.5:1.5b-instruct")

    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 964.17, "estimated_driving_hours": 16.62,
            "route_status": "CALCULATED", "route_provider": "OSRM_ROUTED",
            "route_geometry": None, "route_segments": None,
            "truck_restrictions_checked": False, "source": "OSRM / OpenStreetMap / DOT Highway Circuity",
        }),
    )

    email_text = (
        "Hi team, we need to ship Retail Fixtures (7500 lbs, 8 pallets) from Chicago, IL 60609 "
        "to Dallas, TX 75201. Pickup on 2026-12-18 and deliver 2026-12-20. "
        "Liftgate required at delivery. Call me at 312-555-0155. - Carla Gomez"
    )

    class _FakeOllama:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "message": {
                    "content": json.dumps({
                        "is_rfq": True, "rfq_classification": "SPOT_QUOTE", "confidence_score": 0.94,
                        "customer_name": "Carla Gomez", "customer_email": None,
                        "customer_phone": None, "customer_company": None,
                        "origin_raw": "Chicago, IL 60609", "origin_city": "Chicago",
                        "origin_state": "IL", "origin_zip": "60609",
                        "destination_raw": "Dallas, TX 75201", "destination_city": "Dallas",
                        "destination_state": "TX", "destination_zip": "75201",
                        "pickup_date": "2026-12-18", "pickup_time_window": None,
                        "delivery_date": "2026-12-20", "delivery_time_window": None,
                        "equipment_type": None, "commodity": "Retail Fixtures",
                        "weight_lbs": 7500, "pallet_count": 8, "dimensions": None,
                        "special_requirements": [],
                        "evidence": {
                            "customer_name": "Carla Gomez", "customer_email": None,
                            "customer_phone": None, "customer_company": None,
                            "origin_raw": "Chicago, IL 60609", "origin_city": "Chicago",
                            "origin_state": "IL", "origin_zip": "60609",
                            "destination_raw": "Dallas, TX 75201", "destination_city": "Dallas",
                            "destination_state": "TX", "destination_zip": "75201",
                            "pickup_date": "2026-12-18", "pickup_time_window": None,
                            "delivery_date": "2026-12-20", "delivery_time_window": None,
                            "equipment_type": None, "commodity": "Retail Fixtures",
                            "weight_lbs": "7500 lbs", "pallet_count": "8 pallets", "dimensions": None,
                        },
                    })
                }
            }

    monkeypatch.setattr(llm_rfq_extractor.httpx, "post", lambda *a, **kw: _FakeOllama())

    merged, provider = llm_rfq_extractor.extract_hybrid({
        "full_text": email_text, "body": email_text,
        "subject": "Quote request", "sender_email": "carla@urbanretail.test", "sender_name": "Carla Gomez",
    })
    assert provider == "nlp+ollama_llm"
    assert merged["customer_phone"] == "312-555-0155"
    assert any("liftgate" in req.lower() for req in merged["special_requirements"])
    assert merged["equipment_type"] == "26' Box Truck (Straight Truck)"
    assert merged["missing_fields"] == []

    quote_result = FreightQuotationEngine.calculate(merged)
    assert quote_result["shipment"]["normalized_equipment"] == "BOX_TRUCK"
    assert quote_result["cost_breakdown"]["accessorial_charges"] == 75.0
    assert quote_result["cost_breakdown"]["carrier_cost_total"] == 2092.91
    assert quote_result["pricing"]["recommended_quote"] == 2344.06


def test_full_simulator_inbox_sync_and_auto_reply_check(monkeypatch):
    """Simulate receiving all simulator .eml emails + natural email through inbox sync and verify auto-reply delivery."""
    from email_extractor.services import imap_service
    from app.services import quotation_automation

    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "http://localhost:11434")
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen2.5:3b")
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", True)

    def _sim_route(master_lane, origin_coords=None, destination_coords=None):
        route = (master_lane or {}).get("route") or (master_lane or {}).get("cost") or {}
        miles = float(route["road_miles"])
        return {
            "road_distance_miles": miles, "estimated_driving_hours": round(miles / 58.0, 2),
            "route_status": "CALCULATED", "route_provider": "MASTER_SIMULATION",
            "route_geometry": None, "route_segments": None,
            "truck_restrictions_checked": False, "source": "master_data/osrm_lane_routes.csv (simulation)",
        }

    monkeypatch.setattr(DistanceRoutingService, "calculate", staticmethod(_sim_route))

    sent_replies = []
    def _fake_send_email(to, subject, text, **kwargs):
        sent_replies.append({"to": to, "subject": subject, "text": text, "has_pdf": bool(kwargs.get("attachments"))})
        return {"sent": True, "message_id": f"<reply-{len(sent_replies)}@freightiq.local>"}

    monkeypatch.setattr(quotation_automation, "send_email", _fake_send_email)
    monkeypatch.setattr(quotation_automation.deliver_approved_quotation, "__defaults__", (_fake_send_email,))

    natural_eml = (
        b"From: Elena Rostova <elena@pacificseafood.test>\r\n"
        b"To: broker@freightiq.local\r\n"
        b"Subject: Need a quick quote for a shipment from LA to Dallas\r\n"
        b"Message-ID: <natural-001@pacificseafood.test>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Hi, Can you give me a price to move 22 pallets of frozen seafood (around 38,000 lbs) "
        b"from Los Angeles, CA 90001 to Dallas, TX 75201? Pick up December 22, 2026 and deliver December 24, 2026. "
        b"Call 213-555-0144. Thanks, Elena Rostova"
    )

    sim_dir = Path("samples/rfq_simulator")
    raw_messages = [
        ("901", natural_eml),
        ("902", (sim_dir / "rfq-011-frozen-no-van.eml").read_bytes()),
        ("903", (sim_dir / "rfq-012-steel-no-van.eml").read_bytes()),
        ("904", (sim_dir / "rfq-013-chemical-no-van.eml").read_bytes()),
        ("905", (sim_dir / "rfq-014-urgent-medical-no-van.eml").read_bytes()),
        ("906", (sim_dir / "rfq-015-retail-liftgate-no-van.eml").read_bytes()),
    ]

    # Mock Ollama /api/chat for the natural conversational email; local NLP handles structured ones too
    def _fake_ollama_post(url, headers=None, json=None, timeout=None):
        import json as _json
        msg = _json.loads(json["messages"][1]["content"])
        txt = msg["email_text"]
        if "frozen seafood" in txt.lower() and "December 22, 2026" in txt:
            content = _json.dumps({
                "is_rfq": True, "rfq_classification": "SPOT_QUOTE", "confidence_score": 0.95,
                "customer_name": "Elena Rostova", "customer_email": None, "customer_phone": "213-555-0144",
                "customer_company": None, "origin_raw": "Los Angeles, CA 90001", "origin_city": "Los Angeles",
                "origin_state": "CA", "origin_zip": "90001", "destination_raw": "Dallas, TX 75201",
                "destination_city": "Dallas", "destination_state": "TX", "destination_zip": "75201",
                "pickup_date": "2026-12-22", "pickup_time_window": None,
                "delivery_date": "2026-12-24", "delivery_time_window": None,
                "equipment_type": None, "commodity": "frozen seafood", "weight_lbs": 38000, "pallet_count": 22,
                "dimensions": None, "special_requirements": [],
                "evidence": {
                    "customer_name": "Elena Rostova", "customer_email": None, "customer_phone": "213-555-0144",
                    "customer_company": None, "origin_raw": "Los Angeles, CA 90001", "origin_city": "Los Angeles",
                    "origin_state": "CA", "origin_zip": "90001", "destination_raw": "Dallas, TX 75201",
                    "destination_city": "Dallas", "destination_state": "TX", "destination_zip": "75201",
                    "pickup_date": "December 22, 2026", "pickup_time_window": None,
                    "delivery_date": "December 24, 2026", "delivery_time_window": None,
                    "equipment_type": None, "commodity": "frozen seafood", "weight_lbs": "38,000 lbs",
                    "pallet_count": "22 pallets", "dimensions": None,
                },
            })
            class _R:
                status_code = 200
                def raise_for_status(self): pass
                def json(self): return {"message": {"content": content}}
            return _R()
        # For labeled simulator emails, simulate Ollama returning minimal JSON so hybrid NLP fills everything
        raise ValueError("Use local NLP fallback for structured simulator check")

    monkeypatch.setattr(llm_rfq_extractor.httpx, "post", _fake_ollama_post)

    from contextlib import contextmanager

    class _FakeIMAP:
        def select(self, folder, readonly=True): return ("OK", [b"6"])
        def uid(self, cmd, *args):
            if cmd == "search":
                return ("OK", [b" ".join(u.encode() for u, _ in raw_messages)])
            uid_str = args[1].decode() if len(args) > 1 and isinstance(args[1], bytes) else str(args[0])
            raw = dict(raw_messages)[uid_str]
            return ("OK", [(b"1 (FLAGS () RFC822 {100})", raw)])
        def logout(self): pass

    @contextmanager
    def _fake_connected_mailbox():
        yield _FakeIMAP()

    monkeypatch.setattr(settings, "EMAIL_ADDRESS", "broker@freightiq.local")
    monkeypatch.setattr(settings, "EMAIL_APP_PASSWORD", "test-password")
    monkeypatch.setattr(imap_service, "connected_mailbox", _fake_connected_mailbox)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    summary = imap_service.sync_mailbox(session, limit=10, folder="INBOX")
    assert summary["processed_count"] >= 4
    assert summary["rfq_count"] == summary["processed_count"]
    assert len(sent_replies) == summary["processed_count"]
    for msg in summary["messages"]:
        assert msg["automatic_send"] is True
        assert msg["sent"] is True
        assert msg["quotation_status"] == "SENT"
        assert msg["customer_response_status"] == "AWAITING_REPLY"

    print(
        f"\n[SIMULATOR PASS] Processed {summary['processed_count']} RFQs "
        f"(skipped {summary['skipped_non_rfq_count']} non-RFQ) -> {len(sent_replies)} auto-replies with PDF sent!"
    )
    session.close()
    engine.dispose()
