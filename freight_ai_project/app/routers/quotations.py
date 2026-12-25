from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.orm.attributes import flag_modified

from app.database import get_db
from app.config import settings
from app.models.quotation import QuotationAuditLog, QuotationCalculation
from app.models.rfq import RFQRecord
from app.models.operations import CustomerPricingRule
from app.schemas.quotation import (
    QuotationCalculationListResponse,
    QuotationCalculationResponse,
    QuotationReviewRequest,
)
from app.services.freight_engine import FreightQuotationEngine
from app.services.extractor import RFQExtractor
from app.services.quotation_automation import (
    create_inbox_quotation, deliver_approved_quotation, missing_approval_fields,
    quote_approval_hash, quote_expired,
)
from app.utils.identifiers import require_uuid
from email_extractor.api.routes import protect
from email_extractor.services.smtp_service import MailSendError, send_email
from app.auth import require_role

router = APIRouter(prefix="/api/quotations", tags=["Freight Quotations"], dependencies=[Depends(protect)])
_require_broker = require_role("ADMIN", "BROKER")


def _input_snapshot(rfq):
    fields = (
        "customer_name", "customer_email", "customer_company", "customer_phone", "from_address", "to_address",
        "origin_city", "origin_state", "origin_zip", "origin_raw", "destination_city", "destination_state",
        "destination_zip", "destination_raw", "pickup_date", "pickup_time_window", "delivery_date",
        "delivery_time_window", "equipment_type", "item_transport", "commodity", "weight_lbs", "weight",
        "pallet_count", "dimensions", "special_requirements", "missing_fields", "evidence_map",
    )
    return {key: getattr(rfq, key, None) for key in fields}


def _repair_legacy_location_extraction(rfq) -> bool:
    """Repair pre-fix multiline parses only while their original fields are untouched."""
    if not rfq.raw_text or rfq.customer_response_status != "NOT_SENT":
        return False

    evidence_map = dict(rfq.evidence_map or {})
    changed = False
    for label, is_origin in (("origin", True), ("destination", False)):
        evidence = evidence_map.get(label) or {}
        if evidence.get("source_location") != "multiline_location_block":
            continue

        prefix = "origin" if is_origin else "destination"
        raw_attr = f"{prefix}_raw"
        raw_value = getattr(rfq, raw_attr, None) or getattr(rfq, "from_address" if is_origin else "to_address", None)
        # A broker-edited location has diverged from its original evidence; keep it.
        if raw_value != evidence.get("value"):
            continue

        location = RFQExtractor._extract_location(rfq.raw_text, is_origin=is_origin)
        if location.get("source_location") != "labeled_location_fields":
            continue

        setattr(rfq, f"{prefix}_city", location["city"])
        setattr(rfq, f"{prefix}_state", location["state"])
        setattr(rfq, f"{prefix}_zip", location["zip"])
        setattr(rfq, raw_attr, location["raw"])
        setattr(rfq, "from_address" if is_origin else "to_address", location["raw"])
        evidence_map[label] = {
            "value": location["raw"],
            "evidence_snippet": location["snippet"],
            "source_location": location["source_location"],
            "confidence": location["confidence"],
        }
        changed = True

    if changed:
        rfq.evidence_map = evidence_map
    return changed


def _audit(db, quotation, action, details=None):
    db.add(QuotationAuditLog(
        quotation_id=quotation.id,
        action=action,
        details=details or {},
        actor="api-key",
    ))


def _new_calculation(db, rfq, parent_id=None):
    input_snapshot = _input_snapshot(rfq)
    result = FreightQuotationEngine.calculate({"id": rfq.id, **input_snapshot})
    pricing = result.setdefault("pricing", {})
    customer_rule = None
    if rfq.customer_email:
        customer_rule = (
            db.query(CustomerPricingRule)
            .filter(func.lower(func.trim(CustomerPricingRule.customer_email)) == rfq.customer_email.strip().casefold())
            .first()
        )
    expiry_hours = customer_rule.quote_expiry_hours if customer_rule else settings.DEFAULT_QUOTE_EXPIRY_HOURS
    pricing["valid_until"] = (datetime.now(timezone.utc) + timedelta(hours=expiry_hours)).strftime("%Y-%m-%d %H:%M UTC")
    pricing["min_margin_percent"] = customer_rule.min_margin_percent if customer_rule else settings.MIN_MARGIN_PERCENT
    if customer_rule and customer_rule.assumptions_text:
        pricing["assumptions_text"] = customer_rule.assumptions_text
    if customer_rule and customer_rule.email_template:
        pricing["custom_email_template"] = customer_rule.email_template
    recommended = pricing.get("recommended_quote")
    carrier_cost = (result.get("cost_breakdown") or {}).get("carrier_cost_total")
    calculation = QuotationCalculation(
        rfq_id=rfq.id,
        parent_calculation_id=parent_id,
        calculation_version=FreightQuotationEngine.VERSION,
        status="PENDING_REVIEW",
        input_snapshot=input_snapshot,
        result=result,
        recommended_amount=Decimal(str(recommended)) if recommended is not None else None,
        carrier_cost_amount=Decimal(str(carrier_cost)) if carrier_cost is not None else None,
        currency="USD",
        calculated_at=datetime.now(timezone.utc),
    )
    db.add(calculation)
    db.flush()
    _audit(db, calculation, "CALCULATED", {"calculation_status": result.get("status")})
    return calculation


def _get_calculation(db, quotation_id):
    quotation_id = require_uuid(quotation_id, "quotation_id")
    quotation = db.query(QuotationCalculation).filter(QuotationCalculation.id == quotation_id).first()
    if quotation is None:
        raise HTTPException(status_code=404, detail="Quotation calculation not found")
    return quotation


@router.post("/calculate/{rfq_id}", response_model=QuotationCalculationResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(_require_broker)])
def calculate_quotation(rfq_id: str, db: Session = Depends(get_db)):
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id, RFQRecord.is_rfq.is_(True)).first()
    if rfq is None:
        raise HTTPException(status_code=404, detail="RFQ not found")
    _repair_legacy_location_extraction(rfq)

    # A shared-inbox quote that has already been sent (or received a customer
    # response) is terminal for automatic sending. Repeated calculate requests
    # return its saved calculation rather than creating another quote version.
    if rfq.source_type == "SHARED_INBOX" and rfq.customer_response_status != "NOT_SENT":
        sent_quote = (db.query(QuotationCalculation)
                      .filter(QuotationCalculation.rfq_id == rfq.id)
                      .order_by(QuotationCalculation.created_at.desc(), QuotationCalculation.id.desc())
                      .first())
        if sent_quote is not None:
            return sent_quote

    # Inbox RFQs use the backend's automatic approval/send gates. Repeated UI
    # requests return the latest saved calculation and never send twice.
    if rfq.source_type == "SHARED_INBOX" and rfq.customer_response_status == "NOT_SENT":
        latest = (db.query(QuotationCalculation)
                  .filter(QuotationCalculation.rfq_id == rfq.id)
                  .order_by(QuotationCalculation.created_at.desc(), QuotationCalculation.id.desc())
                  .first())
        if latest is not None:
            if latest.status in {"PENDING_REVIEW", "APPROVED"} and latest.sent_at is None:
                prior_snapshot = latest.input_snapshot or {}
                current_snapshot = _input_snapshot(rfq)
                snapshot_changed = any(
                    prior_snapshot.get(key) != value
                    for key, value in current_snapshot.items()
                )
                old_manual_calculation = not (latest.result or {}).get("automatic_workflow")
                outdated_calculation = latest.calculation_version != FreightQuotationEngine.VERSION
                should_recalculate = (
                    snapshot_changed or outdated_calculation
                    or (latest.status == "PENDING_REVIEW" and old_manual_calculation)
                )
                if should_recalculate:
                    latest.status = "SUPERSEDED"
                    _audit(db, latest, "SUPERSEDED", {
                        "replacement_pending": True,
                        "reason": (
                            "inbox_auto_send_enabled" if old_manual_calculation
                            else "calculation_version_changed" if outdated_calculation
                            else "rfq_snapshot_changed"
                        ),
                    })
            if latest.status != "SUPERSEDED":
                return latest

        folder = rfq.source_email.folder if rfq.source_email else ""
        allow_auto_send = not any(word in folder.casefold() for word in ("spam", "junk", "trash"))
        quotation, auto_send = create_inbox_quotation(db, rfq, allow_auto_send=allow_auto_send)
        db.commit()
        if auto_send:
            try:
                deliver_approved_quotation(db, quotation, rfq)
            except MailSendError:
                # Return the saved delivery_error for the UI; do not report it SENT.
                pass
        db.refresh(quotation)
        return quotation

    quotation = _new_calculation(db, rfq)
    db.commit()
    db.refresh(quotation)
    return quotation


@router.get("/{quotation_id}", response_model=QuotationCalculationResponse)
def get_quotation(quotation_id: str, db: Session = Depends(get_db)):
    return _get_calculation(db, quotation_id)


@router.get("/{quotation_id}/breakdown")
def get_quotation_breakdown(quotation_id: str, db: Session = Depends(get_db)):
    quotation = _get_calculation(db, quotation_id)
    result = quotation.result or {}
    return {
        "quotation_id": quotation.id,
        "rfq_id": quotation.rfq_id,
        "status": quotation.status,
        "calculation_status": result.get("status"),
        "route": result.get("route"),
        "cost_breakdown": result.get("cost_breakdown"),
        "line_items": result.get("line_items"),
        "pricing": result.get("pricing"),
        "data_quality": result.get("data_quality"),
        "calculation_metadata": result.get("calculation_metadata"),
    }


@router.get("/rfq/{rfq_id}", response_model=QuotationCalculationListResponse)
def list_rfq_quotations(rfq_id: str, db: Session = Depends(get_db)):
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id).first()
    if rfq is None:
        raise HTTPException(status_code=404, detail="RFQ not found")
    items = (db.query(QuotationCalculation)
             .filter(QuotationCalculation.rfq_id == rfq_id)
             .order_by(QuotationCalculation.created_at.desc(), QuotationCalculation.id.desc())
             .all())
    return {"rfq_id": rfq_id, "total": len(items), "items": items}


@router.post("/{quotation_id}/recalculate", response_model=QuotationCalculationResponse, status_code=status.HTTP_201_CREATED, dependencies=[Depends(_require_broker)])
def recalculate_quotation(quotation_id: str, db: Session = Depends(get_db)):
    previous = _get_calculation(db, quotation_id)
    rfq = db.query(RFQRecord).filter(RFQRecord.id == previous.rfq_id).first()
    if rfq is None:
        raise HTTPException(status_code=404, detail="Linked RFQ not found")
    _repair_legacy_location_extraction(rfq)
    was_pending = previous.status == "PENDING_REVIEW"
    retrying_automatic_delivery = (
        previous.status == "APPROVED" and previous.automatic_send and previous.sent_at is None
    )
    may_resume_automatic_pipeline = (
        rfq.source_type == "SHARED_INBOX"
        and rfq.customer_response_status == "NOT_SENT"
        and (was_pending or retrying_automatic_delivery)
    )
    if previous.status == "PENDING_REVIEW":
        previous.status = "SUPERSEDED"
        _audit(db, previous, "SUPERSEDED", {"replacement_pending": True})
    elif previous.status in {"APPROVED", "SENT"}:
        _audit(db, previous, "RECALCULATION_CREATED", {"prior_status_preserved": previous.status})
    if may_resume_automatic_pipeline:
        from app.services.quotation_automation import create_inbox_quotation
        folder = rfq.source_email.folder if rfq.source_email else ""
        allow_auto_send = not any(word in folder.casefold() for word in ("spam", "junk", "trash"))
        replacement, auto_send = create_inbox_quotation(db, rfq, allow_auto_send=allow_auto_send)
        replacement.parent_calculation_id = previous.id
    else:
        replacement = _new_calculation(db, rfq, parent_id=previous.id)
        auto_send = False
        rfq.status = "PENDING_REVIEW"
    db.commit()
    if auto_send:
        try:
            deliver_approved_quotation(db, replacement, rfq)
        except MailSendError:
            # The calculated/approved response includes delivery_error; retain it
            # for broker retry instead of losing the newly created version.
            pass
    db.refresh(replacement)
    return replacement


@router.patch("/{quotation_id}/review", response_model=QuotationCalculationResponse, dependencies=[Depends(_require_broker)])
def review_quotation(quotation_id: str, payload: QuotationReviewRequest, db: Session = Depends(get_db)):
    quotation = _get_calculation(db, quotation_id)
    if quotation.status != "PENDING_REVIEW":
        raise HTTPException(status_code=409, detail="Only a pending quotation can be edited during review")
    result = dict(quotation.result or {})
    pricing = dict(result.get("pricing") or {})
    supplied = payload.model_dump(exclude_unset=True)
    if "quote_amount" in supplied and supplied["quote_amount"] is not None:
        quote_amount = Decimal(supplied["quote_amount"]).quantize(Decimal("0.01"))
        original = pricing.get("recommended_quote")
        pricing["quote_amount"] = float(quote_amount)
        pricing["manual_override"] = original is None or Decimal(str(original)).quantize(Decimal("0.01")) != quote_amount
    if "carrier_cost_amount" in supplied and supplied["carrier_cost_amount"] is not None:
        quotation.carrier_cost_amount = Decimal(supplied["carrier_cost_amount"]).quantize(Decimal("0.01"))
    if "broker_notes" in supplied:
        quotation.broker_notes = supplied["broker_notes"]
    result["pricing"] = pricing
    quotation.result = result
    flag_modified(quotation, "result")
    _audit(db, quotation, "REVIEWED", {"fields": list(supplied), "pricing": pricing})
    db.commit()
    db.refresh(quotation)
    return quotation


@router.post("/{quotation_id}/approve", response_model=QuotationCalculationResponse, dependencies=[Depends(_require_broker)])
def approve_quotation(quotation_id: str, db: Session = Depends(get_db)):
    quotation = _get_calculation(db, quotation_id)
    if quotation.status != "PENDING_REVIEW":
        raise HTTPException(status_code=409, detail="Only a pending quotation can be approved")
    result = quotation.result or {}
    pricing = result.get("pricing") or {}
    approved_amount = pricing.get("quote_amount") or pricing.get("recommended_quote")
    if approved_amount is None:
        raise HTTPException(status_code=422, detail="No calculated price is available. Review the RFQ and enter a broker-approved quote amount first.")
    approved_amount = Decimal(str(approved_amount)).quantize(Decimal("0.01"))
    carrier_cost = quotation.carrier_cost_amount
    if carrier_cost is None or carrier_cost <= 0:
        raise HTTPException(status_code=422, detail="A positive carrier cost is required before approving a quote")
    threshold = Decimal(str(pricing.get("min_margin_percent") or settings.MIN_MARGIN_PERCENT))
    actual_margin = (approved_amount - carrier_cost) / approved_amount * Decimal("100") if approved_amount > 0 else Decimal("-100")
    if actual_margin < threshold:
        raise HTTPException(
            status_code=422,
            detail=f"Quote margin {actual_margin:.2f}% is below the required {threshold:.2f}% floor",
        )
    rfq = db.query(RFQRecord).filter(RFQRecord.id == quotation.rfq_id).first()
    if rfq is None:
        raise HTTPException(status_code=404, detail="Linked RFQ not found")
    missing = missing_approval_fields(rfq)
    if missing:
        raise HTTPException(status_code=422, detail={"message": "Required shipment fields are missing", "missing_fields": missing})
    quotation.approval_hash = quote_approval_hash(rfq, approved_amount, carrier_cost)
    quotation.approved_amount = approved_amount
    quotation.status = "APPROVED"
    quotation.approved_at = datetime.now(timezone.utc)
    result.setdefault("pricing", {})["quote_amount"] = float(approved_amount)
    quotation.result = result
    flag_modified(quotation, "result")
    rfq.status = "APPROVED"
    rfq.draft_quote_amount = float(approved_amount)
    rfq.quote_currency = quotation.currency
    rfq.quote_breakdown = result
    _audit(db, quotation, "APPROVED", {"approved_amount": float(approved_amount), "currency": quotation.currency})
    db.commit()
    db.refresh(quotation)
    return quotation


@router.post("/{quotation_id}/send", response_model=QuotationCalculationResponse, dependencies=[Depends(_require_broker)])
def send_quotation(quotation_id: str, db: Session = Depends(get_db)):
    quotation_id = require_uuid(quotation_id, "quotation_id")
    quotation = (db.query(QuotationCalculation)
                 .filter(QuotationCalculation.id == quotation_id)
                 .with_for_update()
                 .first())
    if quotation is None:
        raise HTTPException(status_code=404, detail="Quotation calculation not found")
    if quotation.status != "APPROVED" or quotation.approved_amount is None:
        raise HTTPException(status_code=409, detail="Approve the reviewed quotation before sending it")
    latest = (db.query(QuotationCalculation)
              .filter(QuotationCalculation.rfq_id == quotation.rfq_id)
              .order_by(QuotationCalculation.created_at.desc(), QuotationCalculation.id.desc())
              .first())
    if latest is not None and latest.id != quotation.id:
        raise HTTPException(status_code=409, detail="A newer calculation exists. Review and approve the latest quotation before sending.")
    rfq = db.query(RFQRecord).filter(RFQRecord.id == quotation.rfq_id).first()
    if rfq is None:
        raise HTTPException(status_code=404, detail="Linked RFQ not found")
    if rfq.source_type == "SIMULATOR":
        raise HTTPException(status_code=409, detail="Simulator RFQs cannot send external customer email")
    if not rfq.customer_email or "@" not in rfq.customer_email:
        raise HTTPException(status_code=422, detail="This RFQ has no valid customer email address")
    if quote_expired(quotation):
        raise HTTPException(status_code=409, detail="Quotation has expired; recalculate and approve it again")
    expected_hash = quote_approval_hash(rfq, quotation.approved_amount, quotation.carrier_cost_amount)
    if not quotation.approval_hash or quotation.approval_hash != expected_hash:
        raise HTTPException(status_code=409, detail="Quotation details changed after approval; review and approve it again")

    if settings.EMAIL_CELERY_ENABLED:
        from email_queue.tasks import deliver_quotation
        quotation.status = "QUEUED"
        quotation.delivery_error = None
        db.commit()
        try:
            deliver_quotation.delay(quotation.id, rfq.id)
        except Exception as exc:
            quotation.status = "APPROVED"
            quotation.delivery_error = f"Email queue unavailable: {exc}"[:2000]
            db.commit()
            raise HTTPException(status_code=503, detail="Email queue is unavailable; quotation remains approved") from exc
        db.refresh(quotation)
        return quotation
    try:
        deliver_approved_quotation(db, quotation, rfq, sender=send_email)
    except MailSendError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.refresh(quotation)
    return quotation
