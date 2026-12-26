"""Comprehensive tests for all newly implemented MVP P0 backend features (FR-011, FR-014, FR-016, FR-018..020, FR-023..036, FR-041, FR-043)."""
import io
from decimal import Decimal
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.quotation import QuotationCalculation
from app.models.rfq import RFQRecord
from app.routers import operations as operations_routes
from app.services.freight_engine.routing import DistanceRoutingService
from app.services.quotation_automation import create_inbox_quotation

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base.metadata.create_all(bind=engine)


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _use_isolated_mvp_db(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "mvp-test-key")
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "mvp-test-key"})


def test_mvp_pricing_guardrails_duplicate_and_customer_rules(monkeypatch):
    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 1443.12, "estimated_driving_hours": 24.91,
            "route_status": "CALCULATED", "route_provider": "OSRM",
            "route_geometry": None, "route_segments": None,
            "truck_restrictions_checked": False, "source": "OSRM",
        }),
    )

    # FR-018, FR-019, FR-020: Customer rule with high min_margin (25% > 12% markup) blocks auto-send
    rule_res = client.post("/api/v1/customer-rules", json={
        "customer_email": "vip@shipper.test",
        "company_name": "VIP Shipper",
        "min_margin_percent": 25.0,
        "quote_expiry_hours": 24,
        "assumptions_text": "VIP Net-30 terms apply.",
    })
    assert rule_res.status_code == 201

    db = TestingSession()
    rfq1 = RFQRecord(
        source_type="SHARED_INBOX", is_rfq=True,
        customer_name="VIP", customer_email="vip@shipper.test", customer_phone="312-555-0100",
        origin_city="Los Angeles", origin_state="CA", origin_zip="90001",
        destination_city="Dallas", destination_state="TX", destination_zip="75201",
        pickup_date="2026-12-28", equipment_type="Dry Van", commodity="Electronics",
        weight_lbs=35000, special_requirements=[], missing_fields=[],
    )
    db.add(rfq1)
    db.commit()
    db.refresh(rfq1)

    quote1, auto_send1 = create_inbox_quotation(db, rfq1, allow_auto_send=True)
    db.commit()
    assert auto_send1 is False
    assert "minimum_margin_not_met" in quote1.result["automatic_workflow"]["mandatory_missing_fields"]
    assert quote1.result["pricing"]["valid_until"]
    assert quote1.result["pricing"]["assumptions_text"] == "VIP Net-30 terms apply."

    # FR-011: Duplicate RFQ detection
    rfq2 = RFQRecord(
        source_type="SHARED_INBOX", is_rfq=True,
        customer_name="VIP", customer_email="vip@shipper.test", customer_phone="312-555-0100",
        origin_city="Los Angeles", origin_state="CA", origin_zip="90001",
        destination_city="Dallas", destination_state="TX", destination_zip="75201",
        pickup_date="2026-12-28", equipment_type="Dry Van", commodity="Electronics",
        weight_lbs=35000, special_requirements=[], missing_fields=[],
    )
    db.add(rfq2)
    db.commit()
    db.refresh(rfq2)
    quote2, auto_send2 = create_inbox_quotation(db, rfq2, allow_auto_send=True)
    db.commit()
    assert auto_send2 is False
    assert quote2.result["automatic_workflow"]["duplicate_of_rfq_id"] == rfq1.id
    assert "duplicate_rfq_detected" in quote2.result["automatic_workflow"]["mandatory_missing_fields"]
    db.close()


def test_mvp_load_carrier_rate_con_pod_and_timeline():
    # Create an approved quotation in DB
    db = TestingSession()
    rfq = RFQRecord(
        source_type="MANUAL_UPLOAD", is_rfq=True,
        customer_name="Load Buyer", customer_email="load@buyer.test",
        origin_raw="Chicago, IL 60609", destination_raw="Dallas, TX 75201",
        pickup_date="2026-12-29", delivery_date="2026-12-31",
        equipment_type="Dry Van", commodity="Auto Parts", weight_lbs=30000,
        special_requirements=[], missing_fields=[],
    )
    db.add(rfq)
    db.flush()
    quote = QuotationCalculation(
        rfq_id=rfq.id, calculation_version="1.1.0", status="APPROVED",
        input_snapshot={}, result={"shipment": {
            "origin": "Chicago, IL 60609", "destination": "Dallas, TX 75201",
            "pickup_date": "2026-12-29", "delivery_date": "2026-12-31",
            "equipment_type": "Dry Van", "commodity": "Auto Parts", "weight_lbs": 30000,
        }},
        recommended_amount=Decimal("2260.06"), approved_amount=Decimal("2260.06"),
        carrier_cost_amount=Decimal("2017.91"), currency="USD",
    )
    db.add(quote)
    db.commit()
    db.refresh(quote)
    quote_id = quote.id
    db.close()

    # FR-023: Convert won quote to Load
    load_res = client.post(f"/api/v1/loads/from-quote/{quote_id}")
    assert load_res.status_code == 201
    load_id = load_res.json()["id"]

    # FR-026 & FR-027: Create Carrier (UNVERIFIED) -> block tendering until FMCSA verified
    carrier_res = client.post("/api/v1/carriers", json={"name": "FastFreight LLC", "mc_number": "MC-998877"})
    assert carrier_res.status_code == 201
    carrier_id = carrier_res.json()["id"]
    assert carrier_res.json()["verification_status"] == "UNVERIFIED"

    blocked_tender = client.patch(f"/api/v1/loads/{load_id}/status", json={"status": "TENDERED", "carrier_id": carrier_id})
    assert blocked_tender.status_code == 409

    verify_res = client.post(f"/api/v1/carriers/{carrier_id}/verify-fmcsa", json={"verification_status": "VERIFIED", "fmcsa_notes": "Active authority"})
    assert verify_res.status_code == 200
    assert verify_res.json()["verification_status"] == "VERIFIED"

    # FR-024: Tender & verify status board
    tender_res = client.patch(f"/api/v1/loads/{load_id}/status", json={"status": "TENDERED", "carrier_id": carrier_id, "carrier_rate": 1950.0})
    assert tender_res.status_code == 200
    assert tender_res.json()["status"] == "TENDERED"
    assert len(client.get("/api/v1/loads?status=TENDERED").json()) >= 1

    # FR-025: Rate Confirmation PDF
    pdf_res = client.get(f"/api/v1/loads/{load_id}/rate-confirmation.pdf")
    assert pdf_res.status_code == 200
    assert pdf_res.content.startswith(b"%PDF")

    # FR-028: POD Upload with weight mismatch (>5% variance) -> EXCEPTION
    pod_res = client.post(
        f"/api/v1/loads/{load_id}/pod",
        files={"file": ("pod.pdf", io.BytesIO(b"%PDF-1.4 pod"), "application/pdf")},
        data={"delivered_weight_lbs": "25000", "notes": "Short 5000 lbs"},
    )
    assert pod_res.status_code == 200
    assert pod_res.json()["pod_mismatch_flag"] is True
    assert pod_res.json()["status"] == "EXCEPTION"

    # FR-029: Activity Timeline
    timeline = client.get(f"/api/v1/loads/{load_id}/timeline").json()
    actions = [entry["action"] for entry in timeline]
    assert "LOAD_CREATED_FROM_QUOTE" in actions
    assert "RATE_CON_GENERATED" in actions
    assert "POD_UPLOADED" in actions


def test_mvp_rate_csv_import_communications_rbac_retention_and_export(monkeypatch):
    # FR-014: Rate History CSV Import
    csv_bytes = b"origin_zip,destination_zip,equipment_type,carrier_cost,customer_rate,effective_date\n90001,75201,Dry Van,3000,3400,2026-12-01\n"
    imp_res = client.post("/api/v1/rates/import-csv", files={"file": ("rates.csv", io.BytesIO(csv_bytes), "text/csv")})
    assert imp_res.status_code == 200
    assert imp_res.json()["imported_count"] == 1

    # FR-035, FR-036, FR-041: Agency onboarding, RBAC, and retention
    setup_res = client.post("/api/v1/agency/setup", json={
        "company_name": "Apex Freight", "admin_email": "admin@apex.test", "admin_name": "Admin", "retention_days": 180,
    })
    assert setup_res.status_code == 201
    assert client.post("/api/v1/agency/users", headers={"X-User-Role": "VIEWER"}, json={"email": "b@apex.test", "name": "B", "role": "BROKER"}).status_code == 403
    assert client.post("/api/v1/agency/users", headers={"X-User-Role": "ADMIN"}, json={"email": "b@apex.test", "name": "B", "role": "BROKER"}).status_code == 201
    assert client.patch("/api/v1/agency/retention", headers={"X-User-Role": "ADMIN"}, json={"retention_days": 730}).json()["retention_days"] == 730

    # FR-030..034: Exception inbox & approval-first communication draft
    exc_res = client.get("/api/v1/exceptions")
    assert exc_res.status_code == 200
    assert len(exc_res.json()["load_exceptions"]) >= 1

    sent = []
    monkeypatch.setattr(operations_routes, "send_email", lambda to, subject, body: sent.append((to, subject, body)))
    draft_res = client.post("/api/v1/communications/draft", json={
        "draft_type": "FOLLOW_UP", "recipient_email": "vip@shipper.test",
        "subject": "Following up on your quote", "body": "Checking in on your shipment.",
    })
    assert draft_res.status_code == 201
    assert draft_res.json()["status"] == "DRAFT"
    assert len(sent) == 0

    send_res = client.post(f"/api/v1/communications/{draft_res.json()['id']}/approve-send")
    assert send_res.status_code == 200
    assert send_res.json()["status"] == "SENT"
    assert len(sent) == 1

    # FR-043: CSV Exports
    assert client.get("/api/v1/export/quotes.csv").status_code == 200
    assert client.get("/api/v1/export/loads.csv").status_code == 200
