import os
import io
import uuid
from datetime import date, datetime, timezone
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
from reportlab.pdfgen import canvas
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.main import app
from app.database import Base, get_db
from app.models.rfq import RFQRecord, RFQDocument
from email_extractor.models import EmailRecord

from sqlalchemy.pool import StaticPool

# Use an in-memory SQLite database with StaticPool for fast, isolated unit tests
test_engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()

client = TestClient(app, headers={"X-API-Key": "rfq-api-test-key"})

@pytest.fixture(autouse=True)
def setup_database(monkeypatch):
    """Ensure tables and auth are isolated for each test."""
    monkeypatch.setattr(settings, "API_SECRET_KEY", "rfq-api-test-key")
    prev = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)
    if prev is not None:
        app.dependency_overrides[get_db] = prev
    else:
        app.dependency_overrides.pop(get_db, None)

def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_dashboard_aggregates_date_filtered_persisted_metrics_and_legacy_fields(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "API_SECRET_KEY", "dashboard-test-key")
    db = TestingSessionLocal()
    source = EmailRecord(
        account_email="inbox@example.com", uid="dashboard-1", folder="INBOX",
        recipient_email=["inbox@example.com"], cc=[], bcc=[], raw_headers={},
        received_at=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
    )
    db.add(source)
    db.flush()
    db.add_all([
        RFQRecord(
            source_email_id=source.id, source_type="SHARED_INBOX", is_rfq=True,
            status="QUOTED", created_at=datetime(2026, 11, 20, 11),
            quote_sent_at=datetime(2026, 11, 20, 12, tzinfo=timezone.utc),
            customer_price_amount=1000, carrier_cost_amount=800, draft_quote_amount=1000,
            quote_currency="USD", equipment_type="53 Reefer", commodity="Produce",
            origin_city="Chicago", origin_state="IL", destination_city="Dallas", destination_state="TX",
        ),
        RFQRecord(
            source_type="SHARED_INBOX", is_rfq=True, status="PENDING_REVIEW",
            created_at=datetime(2026, 11, 21, 9), equipment_type="Dry Van",
            origin_city="Chicago", origin_state="IL", destination_city="Dallas", destination_state="TX",
        ),
        RFQRecord(
            source_type="MANUAL_UPLOAD", is_rfq=True, status="APPROVED",
            created_at=datetime(2026, 11, 20, 12), equipment_type="Flatbed",
        ),
        RFQRecord(
            source_type="SHARED_INBOX", is_rfq=True, status="QUOTED",
            created_at=datetime(2026, 10, 1), equipment_type="Reefer",
        ),
    ])
    db.commit()
    db.close()

    from app.routers.rfq import rfq_dashboard
    from app.schemas.rfq import RFQDashboardResponse
    assert client.get("/api/v1/rfq/dashboard", headers={"X-API-Key": "dashboard-test-key"}).status_code == 200
    assert TestClient(app).get("/api/v1/rfq/dashboard").status_code == 401
    db = TestingSessionLocal()
    data = RFQDashboardResponse.model_validate(rfq_dashboard(
        period="day", date_from=date(2026, 11, 20), date_to=date(2026, 11, 21),
        source_type="SHARED_INBOX", db=db,
    )).model_dump(mode="json")
    db.close()
    assert data["filters"] == {
        "period": "day", "date_from": "2026-11-20", "date_to": "2026-11-21", "source_type": "SHARED_INBOX"
    }
    assert data["summary"]["total_rfqs"] == 2
    assert data["summary"]["quotes_sent"] == 1
    assert data["summary"]["pending_quotes"] == 1
    assert data["summary"]["average_margin_amount"] == 200
    assert data["summary"]["average_margin_percent"] == 25
    assert data["summary"]["average_response_time_minutes"] == 120
    assert [item["period"] for item in data["time_series"]] == ["2026-11-20", "2026-11-21"]
    assert data["time_series"][1]["rfqs_received"] == 1
    assert {item["name"] for item in data["equipment_demand"]} == {"Reefer", "Dry Van"}
    assert data["quote_outcomes"] == []
    assert data["summary"]["win_rate_percent"] is None
    assert data["summary"]["ai_accuracy_percent"] is None
    assert data["summary"]["active_loads"] is None
    assert data["data_availability"] == {
        "margin": True, "outcomes": False, "ai_accuracy": False,
        "response_time": True, "loads": False,
    }
    # Existing consumer fields remain in the payload.
    assert {"total_rfqs", "quotes", "time_series", "top_lanes", "commodities", "transport_types"} <= set(data)


def test_dashboard_empty_range_has_continuous_zero_buckets_and_unavailable_domains(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "API_SECRET_KEY", "dashboard-test-key")
    from app.routers.rfq import rfq_dashboard
    from app.schemas.rfq import RFQDashboardResponse
    db = TestingSessionLocal()
    data = RFQDashboardResponse.model_validate(rfq_dashboard(
        period="day", date_from=date(2026, 1, 1), date_to=date(2026, 1, 3),
        source_type=None, db=db,
    )).model_dump(mode="json")
    db.close()
    assert data["summary"]["total_rfqs"] == 0
    assert data["summary"]["quotes_sent"] == 0
    assert data["summary"]["win_rate_percent"] is None
    assert data["summary"]["average_margin_amount"] is None
    assert data["summary"]["average_response_time_minutes"] is None
    assert [bucket["total"] for bucket in data["time_series"]] == [0, 0, 0]
    assert data["quote_outcomes"] == []
    assert data["load_status_counts"] == {}
    assert data["data_availability"] == {
        "margin": False, "outcomes": False, "ai_accuracy": False,
        "response_time": False, "loads": False,
    }


def test_dashboard_rejects_reversed_date_range(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "API_SECRET_KEY", "dashboard-test-key")
    from app.routers.rfq import rfq_dashboard
    db = TestingSessionLocal()
    with pytest.raises(HTTPException) as exc:
        rfq_dashboard(period="day", date_from=date(2026, 11, 22), date_to=date(2026, 11, 21), source_type=None, db=db)
    assert exc.value.status_code == 422
    db.close()

def test_upload_eml_full_rfq():
    """Test manual upload of a standard .eml freight RFQ email."""
    raw_email = (
        "From: Sarah Jenkins <sjenkins@apexsupply.com>\r\n"
        "To: quotes@freightbroker.com\r\n"
        "Subject: RFQ: 53' Dry Van - Dallas, TX to Chicago, IL - 05/20\r\n"
        "Date: Mon, 15 May 2026 10:15:00 -0500\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Hi Team,\r\n\r\n"
        "Can you please quote this spot load?\r\n\r\n"
        "Origin: Dallas, TX 75201\r\n"
        "Destination: Chicago, IL 60601\r\n"
        "Pickup Date: 05/20/2026\r\n"
        "Delivery Date: 05/22/2026\r\n"
        "Equipment: 53' Dry Van\r\n"
        "Weight: 42,000 lbs\r\n"
        "Commodity: Packaged Consumer Goods\r\n"
        "Pallets: 26 pallets (48x40)\r\n\r\n"
        "Phone: 214-555-0199\r\n"
        "Thanks,\r\n"
        "Sarah Jenkins\r\n"
        "Apex Supply Chain Inc."
    ).encode("utf-8")

    files = {
        "file": ("spot_quote_request.eml", io.BytesIO(raw_email), "message/rfc822")
    }

    res = client.post("/api/v1/rfq/upload", files=files)
    assert res.status_code == 201, res.text
    data = res.json()

    # Validate UUID generation for row
    assert "id" in data
    assert len(data["id"]) == 36  # UUID standard length
    uuid.UUID(data["id"])  # verify it's a valid UUID string

    # Validate classification
    assert data["is_rfq"] is True
    assert data["rfq_classification"] == "SPOT_QUOTE_REQUEST"

    # Validate customer extraction
    assert data["customer_name"] == "Sarah Jenkins"
    assert data["customer_email"] == "sjenkins@apexsupply.com"
    assert data["customer_phone"] == "214-555-0199"
    assert "Apex" in data["customer_company"]

    # Validate load details
    assert data["origin_city"] == "Dallas"
    assert data["origin_state"] == "TX"
    assert data["origin_zip"] == "75201"
    assert data["destination_city"] == "Chicago"
    assert data["destination_state"] == "IL"
    assert data["destination_zip"] == "60601"
    assert data["equipment_type"] == "Dry Van"
    assert data["weight_lbs"] == 42000.0
    assert data["commodity"] == "Packaged Consumer Goods"
    assert data["pallet_count"] == 26

    # Validate evidence map
    assert "evidence_map" in data
    assert "origin" in data["evidence_map"]
    assert "destination" in data["evidence_map"]
    assert "equipment_type" in data["evidence_map"]
    assert data["evidence_map"]["equipment_type"]["value"] == "Dry Van"

    # Validate missing fields (all required fields were provided, so should be empty)
    assert data["missing_fields"] == []

    # Validate draft quote calculation
    assert data["draft_quote_amount"] is not None
    assert data["draft_quote_amount"] > 0
    assert data["status"] == "PENDING_REVIEW"

def test_upload_eml_missing_fields_flagged():
    """
    Test that when an RFQ is missing information (e.g. weight and pickup date),
    the system explicitly flags missing fields instead of hallucinating/guessing!
    """
    raw_email = (
        "From: Mark Trader <mark@tradelogistics.com>\r\n"
        "To: rates@broker.com\r\n"
        "Subject: Rate request for Reefer shipment\r\n"
        "Date: Mon, 15 May 2026 11:00:00 -0500\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Need a rate from Atlanta, GA to Miami, FL.\r\n"
        "Equipment: Reefer required.\r\n"
        "Commodity: Frozen Seafood\r\n"
    ).encode("utf-8")

    files = {
        "file": ("missing_info_quote.eml", io.BytesIO(raw_email), "message/rfc822")
    }

    res = client.post("/api/v1/rfq/upload", files=files)
    assert res.status_code == 201
    data = res.json()

    # Missing fields should include pickup_date and weight_lbs
    assert "pickup_date" in data["missing_fields"]
    assert "weight_lbs" in data["missing_fields"]
    assert data["equipment_type"] == "Reefer"
    assert data["origin_city"] == "Atlanta"
    assert data["destination_city"] == "Miami"

def test_broker_review_and_quote_approval():
    """
    Test broker reviewing, filling in missing weight, pricing, and approving.
    """
    raw_email = (
        "From: Alex River <alex@shippingco.com>\r\n"
        "Subject: Quick quote needed\r\n"
        "\r\n"
        "Dallas, TX to Chicago, IL. Equipment: Flatbed. Pickup: 06/01/2026."
    ).encode("utf-8")

    upload_res = client.post(
        "/api/v1/rfq/upload",
        files={"file": ("alex_quote.eml", io.BytesIO(raw_email), "message/rfc822")}
    )
    rfq_id = upload_res.json()["id"]

    # Initial state should show missing weight_lbs
    assert "weight_lbs" in upload_res.json()["missing_fields"]

    # Broker fills in weight, sets approved quote price, adds notes
    update_payload = {
        "weight_lbs": 35000.0,
        "draft_quote_amount": 2650.00,
        "status": "APPROVED",
        "broker_notes": "Confirmed 35,000 lbs with shipper. Carrier lane capacity secured at $2,100."
    }

    put_res = client.put(f"/api/v1/rfq/{rfq_id}/quote", json=update_payload)
    assert put_res.status_code == 200
    updated = put_res.json()

    assert updated["status"] == "APPROVED"
    assert updated["draft_quote_amount"] == 2650.00
    assert updated["weight_lbs"] == 35000.0
    assert "weight_lbs" not in updated["missing_fields"]
    assert updated["broker_notes"] == "Confirmed 35,000 lbs with shipper. Carrier lane capacity secured at $2,100."

def test_upload_pdf_rfq():
    """Test manual upload of a PDF RFQ sheet."""
    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf)
    c.drawString(50, 750, "FREIGHT RATE REQUEST / RFQ")
    c.drawString(50, 720, "Customer: Metro Logistics Inc")
    c.drawString(50, 700, "Contact: dispatch@metrologistics.com")
    c.drawString(50, 680, "Origin: Newark, NJ 07101")
    c.drawString(50, 660, "Destination: Charlotte, NC 28202")
    c.drawString(50, 640, "Pickup Date: 06/10/2026")
    c.drawString(50, 620, "Equipment: Dry Van")
    c.drawString(50, 600, "Weight: 38,500 lbs")
    c.drawString(50, 580, "Commodity: Auto Parts")
    c.save()
    pdf_buf.seek(0)

    files = {
        "file": ("metro_rfq.pdf", pdf_buf, "application/pdf")
    }

    res = client.post("/api/v1/rfq/upload", files=files)
    assert res.status_code == 201, res.text
    data = res.json()

    assert data["is_rfq"] is True
    assert data["customer_email"] == "dispatch@metrologistics.com"
    assert data["origin_city"] == "Newark"
    assert data["origin_state"] == "NJ"
    assert data["destination_city"] == "Charlotte"
    assert data["destination_state"] == "NC"
    assert data["equipment_type"] == "Dry Van"
    assert data["weight_lbs"] == 38500.0
    assert data["commodity"] == "Auto Parts"

def test_download_uploaded_document():
    """Test downloading the original uploaded document for verification."""
    raw_email = (
        "From: test@brokerage.com\r\n"
        "Subject: Rate quote\r\n"
        "\r\n"
        "Dallas, TX to Chicago, IL. Van."
    ).encode("utf-8")

    files = {"file": ("test_doc.eml", io.BytesIO(raw_email), "message/rfc822")}
    res = client.post("/api/v1/rfq/upload", files=files)
    rfq_id = res.json()["id"]

    download_res = client.get(f"/api/v1/rfq/{rfq_id}/download")
    assert download_res.status_code == 200
    assert download_res.content == raw_email

def test_unsupported_file_extension():
    """Test rejection of unsupported file types."""
    files = {"file": ("malicious.exe", io.BytesIO(b"executable data"), "application/octet-stream")}
    res = client.post("/api/v1/rfq/upload", files=files)
    assert res.status_code == 415
    assert "not supported" in res.json()["detail"]

def test_non_rfq_classification():
    """Test that non-RFQ documents (e.g. invoice or payment receipt) are classified accurately."""
    raw_email = (
        "From: billing@vendor.com\r\n"
        "Subject: Payment Remittance Advice and Invoice attached\r\n"
        "\r\n"
        "Please find invoice attached for the previous month billing. Payment confirmation enclosed."
    ).encode("utf-8")

    files = {"file": ("invoice.eml", io.BytesIO(raw_email), "message/rfc822")}
    res = client.post("/api/v1/rfq/upload", files=files)
    assert res.status_code == 201
    data = res.json()
    assert data["is_rfq"] is False
    assert data["rfq_classification"] == "NON_RFQ_GENERAL"

def test_list_rfqs_and_get_by_id():
    """Test listing RFQs with pagination and fetching by ID."""
    # Seed an RFQ first to ensure isolated test independence
    sample_email = b"From: shipper@logistics.com\r\nSubject: Quote\r\n\r\nAtlanta, GA to Miami, FL. Van."
    upload_res = client.post(
        "/api/v1/rfq/upload",
        files={"file": ("list_test.eml", io.BytesIO(sample_email), "message/rfc822")}
    )
    assert upload_res.status_code == 201

    list_res = client.get("/api/v1/rfq")
    assert list_res.status_code == 200
    list_data = list_res.json()
    assert list_data["total"] >= 1
    assert len(list_data["items"]) >= 1

    first_id = list_data["items"][0]["id"]
    get_res = client.get(f"/api/v1/rfq/{first_id}")
    assert get_res.status_code == 200
    assert get_res.json()["id"] == first_id

def test_image_upload_handling():
    """Test uploading an image screenshot / scan."""
    img = Image.new("RGB", (400, 200), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)

    res = client.post(
        "/api/v1/rfq/upload",
        files={"file": ("quote_screenshot.png", buf, "image/png")}
    )
    assert res.status_code == 201
    data = res.json()
    assert data["id"] is not None
    assert data["document"]["original_filename"] == "quote_screenshot.png"

def test_upload_complex_pdf_rfq_with_addresses_and_iso_dates():
    """Test PDF upload matching the user's Sunrise Foods LLC template."""
    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf)
    c.drawString(50, 780, "CUSTOMER FREIGHT RFQ")
    c.drawString(50, 760, "Request for Quotation - Freight Transportation")
    c.drawString(50, 730, "Customer Name: Sunrise Foods LLC")
    c.drawString(50, 710, "Contact Person: Michael Johnson")
    c.drawString(50, 690, "Email: michael.johnson@sunrisefoods.com")
    c.drawString(50, 670, "Phone: +1 (312) 555-0188")
    c.drawString(50, 640, "Origin: 1400 W 43rd St, Chicago, IL 60609")
    c.drawString(50, 620, "Destination: 850 Logistics Way, Dallas, TX 75201")
    c.drawString(50, 600, "Pickup Date: 2026-06-15")
    c.drawString(50, 580, "Delivery Date: 2026-06-17")
    c.drawString(50, 560, "Equipment: Reefer")
    c.drawString(50, 540, "Weight: 18,500 lbs")
    c.drawString(50, 520, "Commodity: Frozen Food Pallets")
    c.save()
    pdf_buf.seek(0)

    files = {"file": ("sunrise_foods_rfq.pdf", pdf_buf, "application/pdf")}
    res = client.post("/api/v1/rfq/upload", files=files)
    assert res.status_code == 201, res.text
    data = res.json()

    assert data["customer_name"] == "Michael Johnson"
    assert "Sunrise" in (data["customer_company"] or "")
    assert data["customer_email"] == "michael.johnson@sunrisefoods.com"
    assert "312" in data["phone_number"]
    assert data["origin_city"] == "Chicago"
    assert data["origin_state"] == "IL"
    assert data["origin_zip"] == "60609"
    assert data["destination_city"] == "Dallas"
    assert data["destination_state"] == "TX"
    assert data["destination_zip"] == "75201"
    assert data["pickup_date"] == "2026-06-15"
    assert data["delivery_date"] == "2026-06-17"
    assert data["equipment_type"] == "Reefer"
    assert data["weight_lbs"] == 18500.0
    assert data["item_transport"] == "Frozen Food Pallets"
    assert data["missing_fields"] == []

def test_get_matched_carriers_endpoint():
    """Test retrieving matched carriers for an RFQ lane and equipment."""
    raw_email = (
        "From: dispatch@midwestfoods.com\r\n"
        "Subject: Load RFQ Chicago to Dallas\r\n\r\n"
        "Customer: Midwest Foods\r\n"
        "Origin: Chicago, IL 60609\r\n"
        "Destination: Dallas, TX 75201\r\n"
        "Equipment: Reefer\r\n"
        "Weight: 20000 lbs\r\n"
    ).encode("utf-8")

    files = {"file": ("carrier_match_test.eml", io.BytesIO(raw_email), "message/rfc822")}
    upload_res = client.post("/api/v1/rfq/upload", files=files)
    assert upload_res.status_code == 201
    rfq_id = upload_res.json()["id"]

    res = client.get(f"/api/v1/rfq/{rfq_id}/matched-carriers")
    assert res.status_code == 200
    data = res.json()
    assert data["rfq_id"] == rfq_id
    assert data["origin_state"] == "IL"
    assert data["destination_state"] == "TX"
    assert data["equipment_type"] == "Reefer"
    assert "carriers" in data
    assert isinstance(data["carriers"], list)

def test_get_quote_breakdown_endpoint(monkeypatch):
    """Test retrieving complete transparent quotation breakdown for an RFQ."""
    raw_email = (
        "From: freight@translogistics.com\r\n"
        "Subject: Full Quote Calculation Test Chicago to Dallas\r\n\r\n"
        "Customer: Trans Logistics Corp\r\n"
        "Origin: Chicago, IL 60609\r\n"
        "Destination: Dallas, TX 75201\r\n"
        "Equipment: Reefer\r\n"
        "Weight: 43000 lbs\r\n"
        "Special Requirements: Hazmat, Tarp\r\n"
    ).encode("utf-8")

    files = {"file": ("quote_breakdown_test.eml", io.BytesIO(raw_email), "message/rfc822")}
    upload_res = client.post("/api/v1/rfq/upload", files=files)
    assert upload_res.status_code == 201
    rfq_id = upload_res.json()["id"]

    from app.config import settings
    monkeypatch.setattr(settings, "API_SECRET_KEY", "quote-breakdown-test-key")
    res = client.get(
        f"/api/v1/rfq/{rfq_id}/quote-breakdown",
        headers={"X-API-Key": "quote-breakdown-test-key"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["rfq_id"] == rfq_id
    assert "breakdown" in data
    b = data["breakdown"]

    # Verify breakdown components
    assert b["road_miles"] > 800
    assert "terrain" in b
    assert "fuel_breakdown" in b
    assert b["fuel_breakdown"]["diesel_price_per_gal"] > 2.0
    assert b["fuel_breakdown"]["effective_mpg"] > 4.0
    assert "operating_expenses" in b
    assert b["operating_expenses"]["driver_wages"] > 0
    assert "equipment_and_accessorials" in b
    assert b["equipment_and_accessorials"]["equipment_surcharge"] > 0
    assert b["equipment_and_accessorials"]["accessorials_total"] > 0  # Hazmat + Tarp
    assert "pricing_recommendations" in b
    pr = b["pricing_recommendations"]
    assert pr["floor_price"] < pr["recommended_quote"] < pr["ceiling_price"]
    assert pr["rate_per_mile"] > 1.50
    assert "line_items" in b
    assert len(b["line_items"]) >= 4
