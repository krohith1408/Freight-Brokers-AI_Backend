import os
import io
import tempfile
import pytest
import olefile

from app.services.parsers.email_parser import EmailParser
from app.services.extractor import RFQExtractor


def test_labeled_contact_email_overrides_forwarder_sender():
    evidence = {}
    customer = RFQExtractor._extract_customer_info(
        {
            "sender_email": "forwarder@example.com",
            "sender_name": "Freight Forwarder",
            "full_text": "Email Address: michael.johnson@globalautoparts.com",
        },
        evidence,
    )

    assert customer["email"] == "michael.johnson@globalautoparts.com"
    assert evidence["customer_email"]["source_location"] == "document_contact_email"


def test_separate_origin_and_destination_city_state_zip_labels_are_extracted():
    text = (
        "Origin City: Chicago\nOrigin State: IL\nOrigin ZIP: 60609\n"
        "Destination City: Dallas\nDestination State: TX\nDestination ZIP: 75201\n"
        "Thank you,\nMichael Johnson"
    )

    origin = RFQExtractor._extract_location(text, is_origin=True)
    destination = RFQExtractor._extract_location(text, is_origin=False)

    assert (origin["city"], origin["state"], origin["zip"], origin["raw"]) == (
        "Chicago", "IL", "60609", "Chicago, IL 60609",
    )
    assert (destination["city"], destination["state"], destination["zip"], destination["raw"]) == (
        "Dallas", "TX", "75201", "Dallas, TX 75201",
    )

def test_email_parser_multipart_attachment():
    raw_multipart = (
        "From: Alice Shipper <alice@shippersrus.com>\r\n"
        "To: broker@logistics.com\r\n"
        "Subject: FTL Quote Needed - Atlanta to Dallas\r\n"
        "Date: Tue, 16 May 2026 09:00:00 -0400\r\n"
        "MIME-Version: 1.0\r\n"
        "Content-Type: multipart/mixed; boundary=\"BOUNDARY\"\r\n"
        "\r\n"
        "--BOUNDARY\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Hi,\r\n"
        "Please quote Atlanta, GA to Dallas, TX. 53 Reefer. Pickup 05/25.\r\n"
        "Weight is 41,500 lbs. Commodity: Poultry.\r\n"
        "--BOUNDARY\r\n"
        "Content-Type: application/pdf; name=\"bol_spec.pdf\"\r\n"
        "Content-Disposition: attachment; filename=\"bol_spec.pdf\"\r\n"
        "\r\n"
        "Fake PDF Attachment Payload\r\n"
        "--BOUNDARY--\r\n"
    ).encode("utf-8")

    with tempfile.NamedTemporaryFile(suffix=".eml", delete=False) as tmp:
        tmp.write(raw_multipart)
        tmp_path = tmp.name

    try:
        parsed = EmailParser.parse_eml_file(tmp_path)
        assert parsed["sender_email"] == "alice@shippersrus.com"
        assert parsed["sender_name"] == "Alice Shipper"
        assert parsed["attachments_count"] == 1
        assert parsed["attachments"][0]["filename"] == "bol_spec.pdf"

        extracted = RFQExtractor.extract_all(parsed)
        assert extracted["is_rfq"] is True
        assert extracted["origin_city"] == "Atlanta"
        assert extracted["destination_city"] == "Dallas"
        assert extracted["equipment_type"] == "Reefer"
        assert extracted["weight_lbs"] == 41500.0
        assert extracted["commodity"] == "Poultry"
        assert extracted["missing_fields"] == ["customer_phone"]
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

def test_extractor_special_requirements():
    text = (
        "Subject: Urgent Hazmat Load\r\n\r\n"
        "Pick: Houston, TX to Chicago, IL. Equipment: Flatbed. Pickup: tomorrow.\r\n"
        "Weight: 44,000 lbs. Commodity: Industrial Chemicals.\r\n"
        "Special instructions: Must have Hazmat endorsement, Tarp required, and Liftgate."
    )
    extracted = RFQExtractor.extract_all({"full_text": text, "body": text, "subject": "Urgent Hazmat Load"})
    assert "Hazardous Materials (Hazmat)" in extracted["special_requirements"]
    assert "Tarp Required" in extracted["special_requirements"]
    assert "Liftgate Required" in extracted["special_requirements"]
