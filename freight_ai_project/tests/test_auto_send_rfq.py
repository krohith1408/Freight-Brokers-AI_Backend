"""Tests written first for automatic RFQ quote approval, delivery, safety, and Celery mode."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.database import Base
from app.models.operations import CustomerPricingRule
from app.models.quotation import QuotationAuditLog, QuotationCalculation
from app.models.rfq import RFQRecord
from app.services.freight_engine.routing import DistanceRoutingService
from app.services import quotation_automation as qa
from email_extractor.models import EmailRecord
from email_extractor.services.smtp_service import MailSendError

engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", True)
    monkeypatch.setattr(settings, "AUTO_SEND_MAX_AMOUNT", 10000.0)
    monkeypatch.setattr(settings, "AUTO_SEND_ALLOWED_SENDERS", "")
    monkeypatch.setattr(settings, "AUTO_SEND_MAX_SMTP_RETRIES", 3)
    monkeypatch.setattr(settings, "EMAIL_ADDRESS", "quotes@mybroker.test")
    monkeypatch.setattr(
        DistanceRoutingService,
        "calculate",
        staticmethod(lambda master_lane, origin_coords=None, destination_coords=None: {
            "road_distance_miles": 1443.12,
            "estimated_driving_hours": 24.91,
            "route_status": "CALCULATED",
            "route_provider": "OSRM",
            "route_geometry": None,
            "route_segments": None,
            "truck_restrictions_checked": False,
            "source": "OSRM",
        }),
    )


def _make_rfq(db, **overrides):
    data = dict(
        source_type="SHARED_INBOX",
        is_rfq=True,
        customer_name="Elena Rostova",
        customer_email="buyer@example.com",
        customer_phone="213-555-0144",
        origin_city="Los Angeles",
        origin_state="CA",
        origin_zip="90001",
        destination_city="Dallas",
        destination_state="TX",
        destination_zip="75201",
        pickup_date="2027-01-15",
        delivery_date="2027-01-17",
        equipment_type="53' Refrigerated (Reefer)",
        commodity="Frozen Seafood",
        weight_lbs=38000.0,
        special_requirements=[],
        missing_fields=[],
    )
    data.update(overrides)
    rfq = RFQRecord(**data)
    db.add(rfq)
    db.flush()
    return rfq


def test_setting_off_keeps_human_approval_required(monkeypatch):
    monkeypatch.setattr(settings, "AUTO_SEND_COMPLETE_RFQ_QUOTES", False)
    with TestingSession() as db:
        rfq = _make_rfq(db)
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is False
        assert quote.status == "PENDING_REVIEW"
        assert quote.automatic_send is False
        assert "human_approval_required" in quote.result["automatic_workflow"]["mandatory_missing_fields"]


def test_complete_email_auto_approves_and_sends_when_setting_on():
    with TestingSession() as db:
        rfq = _make_rfq(db)
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is True
        assert quote.status == "APPROVED"
        assert quote.automatic_send is True
        assert quote.approved_amount is not None
        assert quote.approved_at is not None
        assert quote.approval_hash is not None
        audits = db.query(QuotationAuditLog).filter_by(quotation_id=quote.id).all()
        assert any(a.action == "AUTO_APPROVED" for a in audits)

        sent = []
        res = qa.deliver_approved_quotation(
            db, quote, rfq,
            sender=lambda to, subj, body, **kw: sent.append((to, subj, body)) or {"message_id": "<auto-1@mybroker.test>"},
        )
        assert res["sent"] is True
        assert quote.status == "SENT"
        assert rfq.status == "QUOTED"
        assert len(sent) == 1

        # Repeat delivery must never send twice
        res2 = qa.deliver_approved_quotation(
            db, quote, rfq,
            sender=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not send twice")),
        )
        assert res2["already_sent"] is True


def test_spam_duplicate_low_margin_over_max_and_allowlist_stay_pending_review(monkeypatch):
    # 1. Spam folder (allow_auto_send=False)
    with TestingSession() as db:
        rfq = _make_rfq(db)
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=False)
        assert auto_send is False
        assert quote.status == "PENDING_REVIEW"
        assert "mail_folder_requires_broker_review" in quote.result["automatic_workflow"]["mandatory_missing_fields"]

    # 2. Duplicate RFQ
    with TestingSession() as db:
        _make_rfq(db)
        rfq2 = _make_rfq(db)
        quote2, auto_send2 = qa.create_inbox_quotation(db, rfq2, allow_auto_send=True)
        assert auto_send2 is False
        assert "duplicate_rfq_detected" in quote2.result["automatic_workflow"]["mandatory_missing_fields"]

    # 3. Over AUTO_SEND_MAX_AMOUNT
    monkeypatch.setattr(settings, "AUTO_SEND_MAX_AMOUNT", 100.0)
    with TestingSession() as db:
        rfq = _make_rfq(db)
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is False
        assert "amount_exceeds_auto_send_max" in quote.result["automatic_workflow"]["mandatory_missing_fields"]
    monkeypatch.setattr(settings, "AUTO_SEND_MAX_AMOUNT", 10000.0)

    # 4. Allowlist blocks unlisted sender
    monkeypatch.setattr(settings, "AUTO_SEND_ALLOWED_SENDERS", "vip@allowed.test")
    with TestingSession() as db:
        rfq = _make_rfq(db, customer_email="other@example.com")
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is False
        assert "sender_not_in_allowlist" in quote.result["automatic_workflow"]["mandatory_missing_fields"]
    monkeypatch.setattr(settings, "AUTO_SEND_ALLOWED_SENDERS", "")

    # 5. Low margin (customer minimum 95% unreachable -> blocked)
    with TestingSession() as db:
        db.add(CustomerPricingRule(
            customer_email="lowmargin@example.com", min_margin_percent=95.0,
            default_markup_percent=5.0, quote_expiry_hours=24,
        ))
        rfq = _make_rfq(db, customer_email="lowmargin@example.com")
        # Force result margin below threshold directly via helper
        q_res = {
            "status": "COMPLETE",
            "shipment": {"normalized_equipment": "REEFER"},
            "data_quality": {"missing_inputs": []},
            "pricing": {"recommended_quote": 1050.0},
            "cost_breakdown": {"carrier_cost_total": 1000.0},
        }
        missing = qa._auto_send_missing(rfq, q_res, True, min_margin_percent=20.0)
        assert "minimum_margin_not_met" in missing


def test_safety_filters_block_self_noreply_bounce_and_ooo():
    assert qa.is_automated_email("quotes@mybroker.test", "Quote", {}, "Hi") is True
    assert qa.is_automated_email("no-reply@vendor.com", "Quote", {}, "Hi") is True
    assert qa.is_automated_email("mailer-daemon@mail.com", "Undeliverable", {}, "bounce") is True
    assert qa.is_automated_email("user@example.com", "Out of Office: Away", {}, "I am away") is True
    assert qa.is_automated_email("user@example.com", "Re: Quote", {"Auto-Submitted": "auto-replied"}, "Away") is True
    assert qa.is_automated_email("buyer@example.com", "Need a freight quote", {}, "Please quote LA to Dallas") is False


def test_missing_details_sends_one_reply_without_price_and_followup_updates_same_rfq():
    with TestingSession() as db:
        src = EmailRecord(
            account_email="quotes@mybroker.test", uid="101", folder="INBOX",
            message_id="<orig-101@example.com>", sender_email="buyer@example.com",
            recipient_email=["quotes@mybroker.test"], cc=[], bcc=[], raw_headers={},
            subject="Need a quote", body_text="Move cargo LA to Dallas",
        )
        db.add(src)
        db.flush()
        rfq = _make_rfq(
            db, source_email_id=src.id,
            pickup_date=None, weight_lbs=None, commodity=None,
            missing_fields=["pickup_date", "weight_lbs", "commodity"],
        )
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is False

        sent = []
        r1 = qa.send_missing_details_reply(
            db, rfq, quote, ["pickup_date", "weight_lbs", "commodity"],
            sender=lambda to, subj, body, **kw: sent.append((to, subj, body)) or {"message_id": "<miss-1@mybroker.test>"},
        )
        assert r1["sent"] is True
        assert "$" not in sent[0][2]
        assert "pickup date" in sent[0][2].lower()

        # Calling again must NOT send a second reply
        r2 = qa.send_missing_details_reply(
            db, rfq, quote, ["pickup_date", "weight_lbs", "commodity"],
            sender=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not send twice")),
        )
        assert r2["already_sent"] is True

        # Customer replies with missing details -> updates the SAME RFQ & re-checks
        reply_fields = {
            "message_id": "<reply-102@example.com>",
            "sender_email": "buyer@example.com",
            "sender_name": "Elena Rostova",
            "recipient_email": ["quotes@mybroker.test"],
            "cc": [], "bcc": [],
            "subject": "Re: Need a quote",
            "body_text": "Pickup date is 2027-01-15, commodity is Frozen Seafood, weight 38,000 lbs.",
            "raw_headers": {"In-Reply-To": "<miss-1@mybroker.test>"},
        }
        follow = qa.record_quote_thread_reply(db, "quotes@mybroker.test", "INBOX", "102", reply_fields, False)
        assert follow is not None
        assert follow["rfq_id"] == rfq.id
        db.refresh(rfq)
        assert rfq.weight_lbs == pytest.approx(38000.0)
        assert rfq.pickup_date is not None


def test_smtp_failure_records_error_and_stays_approved():
    with TestingSession() as db:
        rfq = _make_rfq(db)
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is True
        with pytest.raises(MailSendError):
            qa.deliver_approved_quotation(
                db, quote, rfq,
                sender=lambda *a, **kw: (_ for _ in ()).throw(MailSendError("SMTP 421 temp failure")),
            )
        db.refresh(quote)
        assert quote.status == "APPROVED"
        assert "SMTP 421" in (quote.delivery_error or "")


def test_celery_deliver_quotation_sends_automatic_approved_quote():
    from email_queue.tasks import deliver_quotation

    with TestingSession() as db:
        rfq = _make_rfq(db)
        quote, auto_send = qa.create_inbox_quotation(db, rfq, allow_auto_send=True)
        assert auto_send is True
        db.commit()
        qid, rid = quote.id, rfq.id

    sent = []
    with patch("email_queue.tasks.SessionLocal", TestingSession), \
         patch("app.services.quotation_automation.send_email", side_effect=lambda to, s, b, **kw: sent.append(to) or {"message_id": "<cel-1@mybroker.test>"}):
        result = deliver_quotation.run(qid, rid)
    assert result["sent"] is True
    assert len(sent) == 1
    with TestingSession() as db:
        assert db.get(QuotationCalculation, qid).status == "SENT"
