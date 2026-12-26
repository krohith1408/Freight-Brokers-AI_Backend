from app.services.freight_engine import FreightQuotationEngine
from app.routers.quotations import _repair_legacy_location_extraction
from types import SimpleNamespace


def _rfq(**overrides):
    data = {
        "id": "rfq-test",
        "origin_city": "Los Angeles",
        "origin_state": "CA",
        "origin_zip": "90001",
        "destination_city": "Dallas",
        "destination_state": "TX",
        "destination_zip": "75201",
        "equipment_type": "Dry Van",
        "weight_lbs": 35_000,
        "special_requirements": [],
    }
    data.update(overrides)
    return data


def test_exact_master_lane_returns_reproducible_costed_quote():
    result = FreightQuotationEngine.calculate(_rfq())

    assert result["status"] == "CALCULATED_WITH_WARNINGS"
    assert result["route"]["road_distance_miles"] == 1443.12
    assert result["cost_breakdown"]["carrier_cost_total"] == 3021.66
    assert result["pricing"]["recommended_quote"] == 3384.26
    assert result["data_quality"]["truck_restrictions_checked"] is False
    assert result["data_quality"]["warnings"]


def test_chicago_to_dallas_email_lane_calculates_from_master_data():
    result = FreightQuotationEngine.calculate(_rfq(
        origin_city="Chicago", origin_state="IL", origin_zip=None,
        destination_city="Dallas", destination_state="TX", destination_zip=None,
        equipment_type="Dry Van", weight_lbs=35_000,
        pickup_date="December 2, 2026", commodity="Automotive Parts",
    ))

    assert result["status"] == "CALCULATED_WITH_WARNINGS"
    assert result["route"]["road_distance_miles"] == 964.17
    assert result["cost_breakdown"]["carrier_cost_total"] == 2017.91
    assert result["pricing"]["recommended_quote"] == 2260.06
    assert result["data_quality"]["missing_inputs"] == []


def test_recalculation_repairs_legacy_signature_location_from_saved_rfq_email():
    source = (
        "Origin City: Chicago\nOrigin State: IL\nOrigin ZIP: 60609\n"
        "Destination City: Dallas\nDestination State: TX\nDestination ZIP: 75201\n"
        "Equipment Type: Dry Van\nWeight: 35,000 lbs\n"
        "Thank you,\nMichael Johnson"
    )
    bad_value = "Thank You, MI"
    rfq = SimpleNamespace(
        raw_text=source,
        customer_response_status="NOT_SENT",
        origin_city="Thank You", origin_state="MI", origin_zip=None,
        origin_raw=bad_value, from_address=bad_value,
        destination_city="Thank You", destination_state="MI", destination_zip=None,
        destination_raw=bad_value, to_address=bad_value,
        evidence_map={
            "origin": {"value": bad_value, "source_location": "multiline_location_block"},
            "destination": {"value": bad_value, "source_location": "multiline_location_block"},
        },
        weight_lbs=35_000, weight=35_000, equipment_type="Dry Van",
        special_requirements=[], commodity="Automotive Parts",
    )

    assert _repair_legacy_location_extraction(rfq) is True
    result = FreightQuotationEngine.calculate(rfq)

    assert (rfq.origin_city, rfq.origin_state, rfq.origin_zip) == ("Chicago", "IL", "60609")
    assert (rfq.destination_city, rfq.destination_state, rfq.destination_zip) == ("Dallas", "TX", "75201")
    assert result["pricing"]["recommended_quote"] == 2260.06
    assert result["data_quality"]["missing_inputs"] == []


def test_customer_okay_reply_is_linked_to_existing_quote_and_marks_acceptance():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    from app.models.quotation import QuotationCalculation
    from app.models.rfq import RFQRecord
    from app.services.quotation_automation import record_quote_thread_reply
    from email_extractor.models import EmailRecord

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    source = EmailRecord(
        account_email="broker@example.com", uid="source-1", folder="INBOX",
        message_id="<source@example.com>", sender_email="customer@example.com",
        subject="Freight RFQ", recipient_email=["broker@example.com"], cc=[], bcc=[], raw_headers={},
    )
    session.add(source)
    session.flush()
    rfq = RFQRecord(
        source_email_id=source.id, source_type="SHARED_INBOX", is_rfq=True,
        customer_email="customer@example.com", status="QUOTED",
        customer_response_status="AWAITING_REPLY", special_requirements=[], missing_fields=[],
    )
    session.add(rfq)
    session.flush()
    quote = QuotationCalculation(
        rfq_id=rfq.id, calculation_version="1.1.0", status="SENT",
        input_snapshot={}, result={"automatic_workflow": {"customer_response_status": "AWAITING_REPLY"}},
        currency="USD", outbound_message_id="<quote@example.com>",
    )
    session.add(quote)
    session.commit()

    reply = record_quote_thread_reply(
        session, "broker@example.com", "INBOX", "reply-1",
        {
            "raw_headers": {"In-Reply-To": "<quote@example.com>", "References": "<source@example.com> <quote@example.com>"},
            "sender_email": "customer@example.com", "sender_name": "Customer",
            "message_id": "<reply@example.com>", "subject": "Re: Freight RFQ",
            "body_text": "Okay, that quote works. Please proceed.", "body_html": "",
            "recipient_email": ["broker@example.com"], "cc": [], "bcc": [],
            "received_at": None, "sent_at": None,
        },
        is_read=False,
    )
    session.commit()

    session.refresh(rfq)
    session.refresh(quote)
    assert reply["rfq_id"] == rfq.id
    assert rfq.customer_response_status == "ACCEPTED"
    assert rfq.customer_reply_email_id == reply["email_id"]
    assert rfq.status == "QUOTED"  # sent-quote workflow status remains distinct
    assert quote.result["automatic_workflow"]["customer_response_status"] == "ACCEPTED"
    assert session.query(EmailRecord).filter_by(account_email="broker@example.com").count() == 2

    session.close()
    engine.dispose()


def test_unknown_lane_does_not_invent_distance_or_price():
    result = FreightQuotationEngine.calculate(_rfq(
        origin_city="Unknown City", origin_state="ZZ", origin_zip="00000",
        destination_city="Other City", destination_state="YY", destination_zip="99999",
    ))

    assert result["status"] == "INCOMPLETE"
    assert result["route"]["road_distance_miles"] is None
    assert result["pricing"]["recommended_quote"] is None
    assert "exact_master_lane_rate" in result["data_quality"]["missing_inputs"]


def test_unpriced_special_requirements_block_automated_quote():
    result = FreightQuotationEngine.calculate(_rfq(special_requirements=["inside delivery"]))

    assert result["pricing"]["recommended_quote"] is None
    assert result["cost_breakdown"]["accessorial_charges"] is None
    assert "pricing_rule_for_special_requirements" in result["data_quality"]["missing_inputs"]


def test_quotation_review_approval_and_send_workflow(monkeypatch):
    from fastapi import HTTPException
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    from app.models.rfq import RFQRecord
    from app.routers import quotations as quotation_routes
    from app.schemas.quotation import QuotationReviewRequest
    from email_extractor.models import EmailRecord

    sent = []
    monkeypatch.setattr(
        quotation_routes,
        "send_email",
        lambda to, subject, text, **kwargs: sent.append((to, subject, text, kwargs)),
    )
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    source = EmailRecord(
        account_email="inbox@example.com", uid="1", folder="INBOX",
        message_id="<rfq@example.com>", subject="RFQ: Los Angeles to Dallas",
        recipient_email=["inbox@example.com"], cc=[], bcc=[], raw_headers={},
    )
    session.add(source)
    session.flush()
    rfq = RFQRecord(
        source_email_id=source.id, source_type="SHARED_INBOX", is_rfq=True,
        customer_email="buyer@example.com", customer_name="Avery Buyer",
        origin_city="Los Angeles", origin_state="CA", origin_zip="90001",
        destination_city="Dallas", destination_state="TX", destination_zip="75201",
        pickup_date="2026-12-28", equipment_type="Dry Van", commodity="industrial parts",
        weight_lbs=35_000, missing_fields=[], special_requirements=[],
        status="PENDING_REVIEW",
    )
    session.add(rfq)
    session.commit()

    calculation = quotation_routes.calculate_quotation(rfq.id, session)
    assert calculation.status == "PENDING_REVIEW"
    assert float(calculation.recommended_amount) == 3384.26
    reviewed = quotation_routes.review_quotation(
        calculation.id, QuotationReviewRequest(broker_notes="Reviewed"), session,
    )
    assert reviewed.broker_notes == "Reviewed"
    approved = quotation_routes.approve_quotation(calculation.id, session)
    assert approved.status == "APPROVED"

    sent_quotation = quotation_routes.send_quotation(calculation.id, session)
    assert sent_quotation.status == "SENT"
    assert rfq.status == "QUOTED"
    assert sent[0][0] == ["buyer@example.com"]
    assert sent[0][1] == "Re: RFQ: Los Angeles to Dallas"
    assert sent[0][3]["in_reply_to"] == "<rfq@example.com>"
    attachment = sent[0][3]["attachments"][0]
    assert attachment["content"].startswith(b"%PDF")
    customer_content = sent[0][2] + attachment["content"].decode("latin1")
    assert "carrier_cost_total" not in customer_content
    assert "profit_amount" not in customer_content

    with __import__("pytest").raises(HTTPException) as exc:
        quotation_routes.send_quotation(calculation.id, session)
    assert exc.value.status_code == 409
    assert len(sent) == 1
    session.close()
    engine.dispose()
