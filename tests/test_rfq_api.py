import os
import io
import uuid
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from reportlab.pdfgen import canvas

from app.main import app
from app.database import Base, engine, SessionLocal
from app.models.rfq import RFQRecord, RFQDocument

client = TestClient(app)

@pytest.fixture(autouse=True)
def setup_database():
    """Ensure tables are fresh before test runs."""
    Base.metadata.create_all(bind=engine)
    yield

def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"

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
    assert res.status_code == 400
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
