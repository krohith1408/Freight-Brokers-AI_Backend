from email_extractor.services.parser import parse_email, extract_business_fields
from email_extractor.services.attachments import store_attachment


def test_parse_multipart_and_decodes_headers():
    raw = (b"From: Ren\xc3\xa9 Buyer <buyer@example.com>\r\n"
           b"To: rfq@example.com\r\nCc: copy@example.com\r\n"
           b"Subject: =?utf-8?q?Freight_quote_request?=\r\n"
           b"Message-ID: <unique-1@example.com>\r\n"
           b"Date: Tue, 10 Jun 2025 10:00:00 +0000\r\n"
           b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=x\r\n\r\n"
           b"--x\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
           b"Invoice number: INV-42. Rate: $1,200.00\r\n"
           b"--x\r\nContent-Type: text/plain\r\nContent-Disposition: attachment; filename=details.txt\r\n\r\nhello\r\n--x--\r\n")
    parsed = parse_email(raw)
    assert parsed["sender_email"] == "buyer@example.com"
    assert parsed["recipient_email"] == ["rfq@example.com"]
    assert parsed["cc"] == ["copy@example.com"]
    assert parsed["subject"] == "Freight quote request"
    assert parsed["attachments"][0]["filename"] == "details.txt"
    assert parsed["body_text"].startswith("Invoice number")
    assert parsed["sent_at"] is not None
    assert parsed["received_at"] is None  # sender Date must not be treated as mailbox receipt time


def test_extracts_only_explicit_business_fields():
    result = extract_business_fields("Invoice number: INV-42\nAmount: $1,250.00\nTracking number: ZXCV123456")
    assert result["invoice_number"] == "INV-42"
    assert result["amount"] == "$1,250.00"
    assert result["currency"] == "USD"
    assert result["tracking_numbers"] == "ZXCV123456"
    assert "customer_name" not in result


def test_html_only_message_has_plain_text_fallback():
    parsed = parse_email(b"Content-Type: text/html; charset=utf-8\r\n\r\n<p>Quote request</p>")
    assert parsed["body_html"] == "<p>Quote request</p>"
    assert parsed["body_text"] == "Quote request"


def test_attachment_name_is_sanitized_and_file_stays_in_configured_directory(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "ATTACHMENT_DIRECTORY", str(tmp_path))
    saved = store_attachment("../../quote.txt", b"safe text", "text/plain")
    assert saved["filename"] == "quote.txt"
    assert saved["file_path"].startswith(str(tmp_path))
    assert open(saved["file_path"], "rb").read() == b"safe text"
    assert store_attachment("payload.exe", b"not allowed", "application/octet-stream") is None


def test_email_records_can_be_persisted_in_sqlite():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.database import Base
    from app.models.rfq import RFQRecord  # register RFQ relationship before mapper configuration
    from email_extractor.models import EmailRecord, ExtractedEmailData
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    row = EmailRecord(account_email="rfq@example.com", folder="INBOX", uid="1", subject="RFQ",
                      recipient_email=["rfq@example.com"], cc=[], bcc=[], raw_headers={})
    row.extraction = ExtractedEmailData(extracted_fields={"amount": "$12.00"})
    session.add(row); session.commit()
    loaded = session.query(EmailRecord).one()
    assert loaded.extraction.extracted_fields["amount"] == "$12.00"
    session.close(); engine.dispose()


def test_inbox_sync_saves_detected_freight_rfq_and_links_source_email(monkeypatch):
    from contextlib import contextmanager
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.config import settings
    from app.database import Base
    from app.models.rfq import RFQRecord
    from email_extractor.models import EmailRecord
    from email_extractor.services import imap_service

    raw = (b"From: Alice Customer <alice@shipper.example>\r\n"
           b"To: rfq@broker.example\r\n"
           b"Subject: RFQ freight quote request\r\n"
           b"Message-ID: <rfq-1@shipper.example>\r\n"
           b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
           b"Please quote this load.\nOrigin: Dallas, TX 75201\n"
           b"Destination: Chicago, IL 60601\nPickup Date: 11/25/2026\n"
           b"Equipment: Dry Van\nWeight: 42000 lbs\n")

    class FakeMailbox:
        def select(self, folder, readonly=False): return "OK", [b"1"]
        def uid(self, command, *args):
            if command == "search": return "OK", [b"1"]
            if command == "fetch": return "OK", [(b"1 (UID 1 FLAGS ())", raw), b")"]

    @contextmanager
    def fake_connection():
        yield FakeMailbox()

    monkeypatch.setattr(imap_service, "connected_mailbox", fake_connection)
    monkeypatch.setattr(settings, "EMAIL_ADDRESS", "rfq-inbox@example.com")
    monkeypatch.setattr(settings, "EMAIL_FOLDER", "INBOX")
    monkeypatch.setattr(settings, "FETCH_UNREAD_ONLY", False)
    monkeypatch.setattr(settings, "DOWNLOAD_ATTACHMENTS", False)
    monkeypatch.setattr(settings, "EMAIL_LIMIT", 10)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    result = imap_service.sync_mailbox(session)

    assert result["processed_count"] == 1
    assert result["rfq_count"] == 1
    email_row = session.query(EmailRecord).one()
    rfq_row = session.query(RFQRecord).one()
    assert rfq_row.source_type == "SHARED_INBOX"
    assert rfq_row.source_email_id == email_row.id
    assert rfq_row.customer_email == "alice@shipper.example"
    assert rfq_row.origin_city == "Dallas"
    assert rfq_row.destination_city == "Chicago"
    assert rfq_row.evidence_map["origin"]["value"]
    assert result["messages"][0]["rfq_id"] == rfq_row.id
    session.close(); engine.dispose()


def test_api_sync_visits_both_inbox_and_spam_folders(monkeypatch):
    from app.config import settings
    from email_extractor.api import routes
    calls = []
    monkeypatch.setattr(settings, "EMAIL_SYNC_FOLDERS", "INBOX,[Gmail]/Spam")
    def fake_sync(db, limit, folder):
        calls.append(folder)
        return {"folder": folder, "processed_count": 1, "rfq_count": 1, "messages": []}
    monkeypatch.setattr(routes, "sync_mailbox", fake_sync)
    result = routes.sync(limit=10, db=object())
    assert calls == ["INBOX", "[Gmail]/Spam"]
    assert result["processed_count"] == 2
    assert result["rfq_count"] == 2
