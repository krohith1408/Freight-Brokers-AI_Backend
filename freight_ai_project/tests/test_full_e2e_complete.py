"""Complete end-to-end test suite for remaining MVP/P1/Next endpoints and full lifecycle flow."""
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
from app.services.extractor import RFQExtractor
from app.services.freight_engine.routing import DistanceRoutingService
from app.services import quotation_automation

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
def _use_isolated_test_db(monkeypatch):
    monkeypatch.setattr(settings, "API_SECRET_KEY", "e2e-test-key")
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_db
    yield
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)


client = TestClient(app, headers={"X-API-Key": "e2e-test-key"})


def test_fr010_multipage_pdf_source_page_mapping():
    parsed_doc = {
        "source_format": "PDF",
        "total_pages": 2,
        "pages": [
            {"page_num": 1, "text": "Customer: Apex Foods\nEmail: buyer@apexfoods.test\nOrigin: Los Angeles, CA 90001"},
            {"page_num": 2, "text": "Destination: Dallas, TX 75201\nEquipment: Reefer\nWeight: 38,000 lbs\nCommodity: Frozen Salmon"},
        ],
        "full_text": "Customer: Apex Foods\nEmail: buyer@apexfoods.test\nOrigin: Los Angeles, CA 90001\n\nDestination: Dallas, TX 75201\nEquipment: Reefer\nWeight: 38,000 lbs\nCommodity: Frozen Salmon",
    }
    res = RFQExtractor.extract_all(parsed_doc)
    assert res["evidence_map"]["origin"]["source_page"] == 1
    assert res["evidence_map"]["destination"]["source_page"] == 2
    assert res["evidence_map"]["weight_lbs"]["source_page"] == 2


def test_fr042_retry_failed_deliveries_and_fr065_analytics(monkeypatch):
    db = TestingSession()
    rfq = RFQRecord(
        source_type="SHARED_INBOX", is_rfq=True,
        customer_name="Retry Buyer", customer_email="retry@buyer.test",
        origin_city="Los Angeles", origin_state="CA", origin_zip="90001",
        destination_city="Dallas", destination_state="TX", destination_zip="75201",
        equipment_type="Dry Van", commodity="Electronics", weight_lbs=35000,
        status="APPROVED", customer_response_status="NOT_SENT",
        special_requirements=[], missing_fields=[],
    )
    db.add(rfq)
    db.flush()
    quote = QuotationCalculation(
        rfq_id=rfq.id, calculation_version="1.1.0", status="APPROVED",
        input_snapshot={}, result={"shipment": {"origin": "Los Angeles, CA", "destination": "Dallas, TX"}},
        recommended_amount=Decimal("3384.26"), approved_amount=Decimal("3384.26"),
        carrier_cost_amount=Decimal("3021.66"), currency="USD",
        delivery_error="SMTP temporary timeout",
    )
    db.add(quote)
    quote.approval_hash = quotation_automation.quote_approval_hash(
        rfq, quote.approved_amount, quote.carrier_cost_amount,
    )
    db.commit()
    db.close()

    sent = []
    def _fake_send(to, subject, text, **kw):
        sent.append((to, subject))
        return {"sent": True, "message_id": "<retry-ok@freightiq.local>"}

    monkeypatch.setattr(quotation_automation, "send_email", _fake_send)
    monkeypatch.setattr(quotation_automation.deliver_approved_quotation, "__defaults__", (_fake_send,))

    retry_res = client.post("/api/v1/quotations/retry-failed")
    assert retry_res.status_code == 200
    assert retry_res.json()["retried_count"] >= 1
    assert any(r["status"] == "SENT" for r in retry_res.json()["results"])
    assert len(sent) >= 1

    # FR-065: Lane win-loss analytics
    analytics_res = client.get("/api/v1/analytics/lane-win-loss")
    assert analytics_res.status_code == 200
    assert any("Los Angeles, CA -> Dallas, TX" == l["lane"] for l in analytics_res.json()["lanes"])


def test_fr066_carrier_compare_and_fr063_invoice_reconciliation():
    db = TestingSession()
    rfq = RFQRecord(
        source_type="MANUAL_UPLOAD", is_rfq=True,
        customer_name="Recon Buyer", customer_email="recon@buyer.test",
        origin_raw="Chicago, IL 60609", destination_raw="Dallas, TX 75201",
        equipment_type="Dry Van", commodity="Parts", weight_lbs=30000,
        special_requirements=[], missing_fields=[],
    )
    db.add(rfq)
    db.flush()
    quote = QuotationCalculation(
        rfq_id=rfq.id, calculation_version="1.1.0", status="APPROVED",
        input_snapshot={}, result={"shipment": {"origin": "Chicago, IL 60609", "destination": "Dallas, TX 75201"}},
        recommended_amount=Decimal("2500.00"), approved_amount=Decimal("2500.00"),
        carrier_cost_amount=Decimal("2000.00"), currency="USD",
    )
    db.add(quote)
    db.commit()
    quote_id = quote.id
    db.close()

    load_id = client.post(f"/api/v1/loads/from-quote/{quote_id}").json()["id"]
    c1 = client.post("/api/v1/carriers", json={"name": "Verified Carrier", "mc_number": "MC-111111"}).json()["id"]
    client.post(f"/api/v1/carriers/{c1}/verify-fmcsa", json={"verification_status": "VERIFIED"})
    c2 = client.post("/api/v1/carriers", json={"name": "Unverified Carrier", "mc_number": "MC-222222"}).json()["id"]

    # FR-066: Carrier offer comparison puts verified carrier first
    comp = client.post(f"/api/v1/loads/{load_id}/carrier-offers/compare", json=[
        {"carrier_id": c2, "carrier_name": "Unverified Carrier", "quoted_rate": 1800.0},
        {"carrier_id": c1, "carrier_name": "Verified Carrier", "quoted_rate": 1950.0},
    ])
    assert comp.status_code == 200
    assert comp.json()["offers"][0]["verification_status"] == "VERIFIED"
    assert comp.json()["offers"][0]["estimated_margin_usd"] == 550.0

    # Tender to verified carrier at $1950
    client.patch(f"/api/v1/loads/{load_id}/status", json={"status": "TENDERED", "carrier_id": c1, "carrier_rate": 1950.0})

    # FR-063: Invoice vs Rate Con reconciliation
    match_res = client.post(f"/api/v1/loads/{load_id}/reconcile-invoice", json={"invoice_number": "INV-100", "invoice_amount": 1950.0})
    assert match_res.status_code == 200
    assert match_res.json()["status"] == "MATCHED"
    assert match_res.json()["variance_amount"] == 0.0

    var_res = client.post(f"/api/v1/loads/{load_id}/reconcile-invoice", json={"invoice_number": "INV-101", "invoice_amount": 2150.0})
    assert var_res.status_code == 200
    assert var_res.json()["status"] == "VARIANCE_FLAGGED"
    assert var_res.json()["variance_amount"] == 200.0


def test_commercial_demo_roi_checklist_trial_leads_pilots_metering_feedback(monkeypatch):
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

    demo_res = client.post("/api/v1/demo/run-synthetic")
    assert demo_res.status_code == 200
    assert demo_res.json()["count"] == 3

    roi_res = client.post("/api/v1/tools/roi-calculator", json={"monthly_rfqs": 200})
    assert roi_res.status_code == 200
    assert roi_res.json()["hours_saved_per_month"] > 0
    assert roi_res.json()["net_monthly_value_usd"] > 0

    assert client.get("/api/v1/tools/rfq-checklist").status_code == 200
    assert client.get("/api/v1/trial-terms").json()["trial_days"] == 14

    lead_res = client.post("/api/v1/leads", json={
        "name": "Sam Broker", "email": "sam@brokerage.test",
        "company": "Sam Logistics", "referral_code": "PARTNER-10", "consent_given": True,
    })
    assert lead_res.status_code == 201
    assert lead_res.json()["referral_code"] == "PARTNER-10"

    pilot_res = client.post("/api/v1/pilots", json={
        "company_name": "Sam Logistics", "contact_email": "sam@brokerage.test",
        "baseline_rfqs_per_month": 150, "success_criteria": "Quote in <3 mins",
    })
    assert pilot_res.status_code == 201
    assert pilot_res.json()["status"] == "ACTIVE"

    metering_res = client.get("/api/v1/usage/metering")
    assert metering_res.status_code == 200
    assert "quotes_calculated" in metering_res.json()

    fb_res = client.post("/api/v1/feedback", json={
        "task_name": "Quote Review", "rating": 5, "comments": "Very fast extraction",
    })
    assert fb_res.status_code == 201


def test_upload_pdf_and_send_to_email_inside_document(monkeypatch):
    """Upload a PDF containing customer email, extract with PDFParser, predict vehicle, quote, and auto-send."""
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas
    from app.config import settings

    monkeypatch.setattr(settings, "LLM_PROVIDER", "local")
    monkeypatch.setattr(settings, "OLLAMA_BASE_URL", "")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", True)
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

    # Generate a real PDF in memory with customer email & shipment details (no vehicle mentioned)
    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf, pagesize=letter)
    c.drawString(50, 720, "Customer: Elena Rostova")
    c.drawString(50, 700, "Email: pdf.buyer@example.com")
    c.drawString(50, 680, "Phone: 213-555-0144")
    c.drawString(50, 660, "Origin: Los Angeles, CA 90001")
    c.drawString(50, 640, "Destination: Dallas, TX 75201")
    c.drawString(50, 620, "Pickup Date: 2026-12-26")
    c.drawString(50, 600, "Delivery Date: 2026-12-28")
    c.drawString(50, 580, "Commodity: Frozen Seafood")
    c.drawString(50, 560, "Weight: 38,000 lbs")
    c.save()

    sent = []
    def _fake_send(to, subject, text, **kw):
        sent.append({"to": to, "subject": subject, "has_pdf": bool(kw.get("attachments"))})
        return {"sent": True, "message_id": "<pdf-send@freightiq.local>"}

    monkeypatch.setattr(quotation_automation.deliver_approved_quotation, "__defaults__", (_fake_send,))

    res = client.post(
        "/api/v1/rfq/upload-and-send",
        files={"file": ("rfq_request.pdf", io.BytesIO(pdf_buf.getvalue()), "application/pdf")},
        data={"auto_send": "true"},
    )
    assert res.status_code == 201
    body = res.json()
    assert body["sent"] is True
    assert body["recipient_email"] == "pdf.buyer@example.com"
    assert body["quotation_status"] == "SENT"
    assert body["quote_amount"] == 4192.41
    assert sent[0]["to"] == ["pdf.buyer@example.com"]
    assert sent[0]["has_pdf"] is True


def test_upload_csv_and_send_to_customers_using_imported_rates(monkeypatch):
    """Import lane rate CSV -> upload customer RFQ CSV -> auto-quote and email each customer."""
    from app.config import settings
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", True)
    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 663.0, "estimated_driving_hours": 10.5,
            "route_status": "CALCULATED", "route_provider": "OSRM",
            "route_geometry": None, "route_segments": None,
            "truck_restrictions_checked": False, "source": "OSRM",
        }),
    )

    rate_csv = (
        b"origin_zip,destination_zip,origin_city,origin_state,destination_city,destination_state,equipment_type,carrier_cost,customer_rate,effective_date\n"
        b"30301,33101,Atlanta,GA,Miami,FL,Dry Van,1800,2160,2026-12-20\n"
    )
    assert client.post("/api/v1/rates/import-csv", files={"file": ("rates.csv", io.BytesIO(rate_csv), "text/csv")}).status_code == 200

    sent = []
    def _fake_send(to, subject, text, **kw):
        sent.append({"to": to, "subject": subject, "has_pdf": bool(kw.get("attachments"))})
        return {"sent": True, "message_id": f"<csv-send-{len(sent)}@freightiq.local>"}

    monkeypatch.setattr(quotation_automation.deliver_approved_quotation, "__defaults__", (_fake_send,))

    rfq_csv = (
        b"customer_name,customer_email,customer_phone,origin_city,origin_state,origin_zip,destination_city,destination_state,destination_zip,pickup_date,delivery_date,commodity,weight_lbs,equipment_type\n"
        b"Miami Buyer,buyer@miami.test,305-555-0199,Atlanta,GA,30301,Miami,FL,33101,2026-12-27,2026-12-29,Beverages,34000,\n"
    )
    res = client.post(
        "/api/v1/rfq/upload-csv-and-send",
        files={"file": ("customer_rfqs.csv", io.BytesIO(rfq_csv), "text/csv")},
        data={"auto_send": "true"},
    )
    assert res.status_code == 201
    body = res.json()
    assert body["processed_rows"] == 1
    assert body["sent_count"] == 1
    assert body["results"][0]["recommended_vehicle"] == "Dry Van"
    assert body["results"][0]["quote_amount"] == 2160.0
    assert sent[0]["to"] == ["buyer@miami.test"]
    assert sent[0]["has_pdf"] is True


def test_import_customers_csv_and_list_vehicles():
    customer_csv = (
        b"customer_email,company_name,min_margin_percent,default_markup_percent,quote_expiry_hours\n"
        b"vip.import@shipper.test,VIP Imported LLC,15,20,72\n"
    )
    res = client.post("/api/v1/customers/import-csv", files={"file": ("customers.csv", io.BytesIO(customer_csv), "text/csv")})
    assert res.status_code == 200
    assert res.json()["imported_count"] == 1

    rules = client.get("/api/v1/customer-rules").json()
    assert any(r["customer_email"] == "vip.import@shipper.test" and r["min_margin_percent"] == 15.0 for r in rules)

    vehicles_res = client.get("/api/v1/vehicles")
    assert vehicles_res.status_code == 200
    assert len(vehicles_res.json()["vehicles"]) >= 15
