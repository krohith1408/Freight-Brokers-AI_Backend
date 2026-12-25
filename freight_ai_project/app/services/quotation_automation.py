"""Automatic RFQ quote creation, delivery, and customer reply tracking."""
import re
import hashlib
import hmac
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.models.operations import CustomerPricingRule, LaneRateHistory
from app.models.quotation import QuotationAuditLog, QuotationCalculation
from app.models.rfq import RFQRecord
from app.services.freight_engine import FreightQuotationEngine
from app.services.freight_engine.quotation_documents import build_customer_email, build_customer_pdf
from email_extractor.models import EmailRecord, ExtractedEmailData
from email_extractor.services.extraction import extract_email_fields
from email_extractor.services.smtp_service import MailSendError, send_email

VALID_EMAIL = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
SUPPORTED_AUTO_EQUIPMENT = {
    "DRY_VAN", "REEFER", "FLATBED", "STEP_DECK", "CONESTOGA",
    "POWER_ONLY", "BOX_TRUCK", "SPRINTER_VAN", "HOTSHOT",
    "TANKER", "INTERMODAL_CONTAINER", "AUTO_CARRIER", "DUMP_TRUCK",
}


def _audit(db: Session, quotation: QuotationCalculation, action: str, details=None) -> None:
    db.add(QuotationAuditLog(
        quotation_id=quotation.id,
        action=action,
        details=details or {},
        actor="automatic-email-pipeline",
    ))


def quote_approval_hash(rfq: RFQRecord, amount, carrier_cost=None) -> str:
    fields = (
        "customer_email", "customer_name", "origin_city", "origin_state", "origin_zip", "origin_raw",
        "destination_city", "destination_state", "destination_zip", "destination_raw", "pickup_date",
        "delivery_date", "equipment_type", "commodity", "item_transport", "weight_lbs", "weight",
        "pallet_count", "dimensions", "special_requirements",
    )
    snapshot = {name: getattr(rfq, name, None) for name in fields}
    snapshot["amount"] = str(Decimal(str(amount)).quantize(Decimal("0.01")))
    snapshot["carrier_cost"] = str(Decimal(str(carrier_cost)).quantize(Decimal("0.01"))) if carrier_cost is not None else None
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def quote_expired(quotation: QuotationCalculation, *, now: datetime | None = None) -> bool:
    raw = ((quotation.result or {}).get("pricing") or {}).get("valid_until")
    if not raw:
        return False
    try:
        expires = datetime.strptime(raw, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return expires <= now


def missing_approval_fields(rfq: RFQRecord) -> list[str]:
    missing = []
    if not rfq.customer_email or not VALID_EMAIL.fullmatch(rfq.customer_email.strip()):
        missing.append("customer_email")
    if not (rfq.origin_zip or (rfq.origin_city and rfq.origin_state) or rfq.origin_raw or rfq.from_address):
        missing.append("origin")
    if not (rfq.destination_zip or (rfq.destination_city and rfq.destination_state) or rfq.destination_raw or rfq.to_address):
        missing.append("destination")
    if not rfq.pickup_date:
        missing.append("pickup_date")
    if not rfq.equipment_type:
        missing.append("equipment_type")
    if not (rfq.commodity or rfq.item_transport):
        missing.append("commodity")
    if not (rfq.weight_lbs or rfq.weight) or float(rfq.weight_lbs or rfq.weight or 0) <= 0:
        missing.append("weight_lbs")
    return missing


def detect_duplicate_rfq(db: Session, rfq: RFQRecord) -> str | None:
    """FR-011: Flag earlier RFQ with matching customer email, origin, destination, and pickup date."""
    if not (rfq.customer_email and rfq.origin_city and rfq.destination_city and rfq.pickup_date):
        return None
    existing = (
        db.query(RFQRecord.id)
        .filter(
            RFQRecord.id != rfq.id,
            RFQRecord.is_rfq.is_(True),
            func.lower(func.trim(RFQRecord.customer_email)) == rfq.customer_email.strip().casefold(),
            func.lower(func.trim(RFQRecord.origin_city)) == rfq.origin_city.strip().casefold(),
            func.lower(func.trim(RFQRecord.destination_city)) == rfq.destination_city.strip().casefold(),
            RFQRecord.pickup_date == rfq.pickup_date,
        )
        .order_by(RFQRecord.created_at.asc())
        .first()
    )
    return existing[0] if existing else None


def _auto_send_missing(
    rfq: RFQRecord,
    result: dict,
    allow_auto_send: bool,
    *,
    min_margin_percent: float | None = None,
    duplicate_of_rfq_id: str | None = None,
) -> list[str]:
    missing = []
    if not rfq.customer_email or not VALID_EMAIL.fullmatch(rfq.customer_email.strip()):
        missing.append("customer_email")
    phone_digits = re.sub(r"\D", "", rfq.customer_phone or rfq.phone_number or "")
    if len(phone_digits) < 7:
        missing.append("customer_phone")
    if not (rfq.origin_zip or (rfq.origin_city and rfq.origin_state) or rfq.origin_raw or rfq.from_address):
        missing.append("origin")
    if not (rfq.destination_zip or (rfq.destination_city and rfq.destination_state) or rfq.destination_raw or rfq.to_address):
        missing.append("destination")
    if not rfq.pickup_date:
        missing.append("pickup_date")
    if not (rfq.commodity or rfq.item_transport):
        missing.append("commodity")
    if rfq.weight_lbs is None or rfq.weight_lbs <= 0:
        missing.append("weight_lbs")
    normalized_equipment = (result.get("shipment") or {}).get("normalized_equipment")
    if not rfq.equipment_type and (not normalized_equipment or normalized_equipment == "UNKNOWN"):
        missing.append("equipment_type")

    if normalized_equipment not in SUPPORTED_AUTO_EQUIPMENT:
        missing.append("auto_pricing_supported_equipment")
    missing.extend((result.get("data_quality") or {}).get("missing_inputs") or [])
    if result.get("status") == "INCOMPLETE":
        missing.append("complete_verified_lane_pricing")
    if (result.get("pricing") or {}).get("recommended_quote") is None:
        missing.append("recommended_quote")
    else:
        threshold = float(min_margin_percent if min_margin_percent is not None else settings.MIN_MARGIN_PERCENT)
        rec = Decimal(str((result.get("pricing") or {})["recommended_quote"]))
        cost = Decimal(str((result.get("cost_breakdown") or {}).get("carrier_cost_total") or 0))
        if rec > 0 and cost > 0:
            gross_margin_pct = float(((rec - cost) / rec) * Decimal("100"))
            if gross_margin_pct < threshold:
                missing.append("minimum_margin_not_met")
    if duplicate_of_rfq_id:
        missing.append("duplicate_rfq_detected")
    if not allow_auto_send:
        missing.append("mail_folder_requires_broker_review")
    if not settings.AUTO_SEND_COMPLETE_RFQ_QUOTES:
        missing.append("automatic_sending_disabled")
    # Approval is a separate, authenticated broker action. This gate is never
    # removed by an environment flag or by complete extraction/pricing data.
    missing.append("human_approval_required")
    return list(dict.fromkeys(missing))


def _lookup_imported_lane_rate(db: Session, rfq: RFQRecord) -> dict | None:
    """FR-014: Match incoming RFQ against broker-imported historical CSV lane rates."""
    rows = db.query(LaneRateHistory).order_by(LaneRateHistory.created_at.desc()).all()
    if not rows:
        return None
    o_zip = (rfq.origin_zip or "").strip()
    d_zip = (rfq.destination_zip or "").strip()
    o_city = (rfq.origin_city or "").strip().casefold()
    o_state = (rfq.origin_state or "").strip().casefold()
    d_city = (rfq.destination_city or "").strip().casefold()
    d_state = (rfq.destination_state or "").strip().casefold()

    normalized_equipment = (rfq.equipment_type or "").strip().casefold().replace(" ", "_")
    pickup = None
    if rfq.pickup_date:
        try:
            pickup = date.fromisoformat(str(rfq.pickup_date)[:10])
        except ValueError:
            pickup = None
    matches = []
    for row in rows:
        zip_match = o_zip and d_zip and (row.origin_zip or "").strip() == o_zip and (row.destination_zip or "").strip() == d_zip
        city_match = (
            o_city and o_state and d_city and d_state
            and (row.origin_city or "").strip().casefold() == o_city
            and (row.origin_state or "").strip().casefold() == o_state
            and (row.destination_city or "").strip().casefold() == d_city
            and (row.destination_state or "").strip().casefold() == d_state
        )
        row_equipment = (row.equipment_type or "").strip().casefold().replace(" ", "_")
        if normalized_equipment and row_equipment != normalized_equipment:
            continue
        effective = None
        if row.effective_date:
            try:
                effective = date.fromisoformat(str(row.effective_date)[:10])
            except ValueError:
                continue
            if pickup and effective > pickup:
                continue
        if zip_match or city_match:
            matches.append((effective or date.min, row))
    if not matches:
        return None
    _, row = max(matches, key=lambda item: item[0])
    return {
        "carrier_cost": row.carrier_cost,
        "customer_rate": row.customer_rate,
        "equipment_type": row.equipment_type,
        "effective_date": row.effective_date,
    }


def create_inbox_quotation(
    db: Session, rfq: RFQRecord, allow_auto_send: bool = False
) -> tuple[QuotationCalculation, bool]:
    """Persist a calculation; return whether all auto-send gates are satisfied."""
    imported_rate = _lookup_imported_lane_rate(db, rfq)
    if not rfq.equipment_type and imported_rate and imported_rate.get("equipment_type"):
        rfq.equipment_type = imported_rate["equipment_type"]
    result = FreightQuotationEngine.calculate(rfq, imported_rate=imported_rate)
    shipment_info = result.get("shipment") or {}
    if not rfq.equipment_type and shipment_info.get("equipment_type"):
        rfq.equipment_type = shipment_info["equipment_type"]

    customer_rule = None
    if rfq.customer_email:
        customer_rule = (
            db.query(CustomerPricingRule)
            .filter(func.lower(func.trim(CustomerPricingRule.customer_email)) == rfq.customer_email.strip().casefold())
            .first()
        )
    expiry_hours = customer_rule.quote_expiry_hours if customer_rule else settings.DEFAULT_QUOTE_EXPIRY_HOURS
    min_margin = customer_rule.min_margin_percent if customer_rule else settings.MIN_MARGIN_PERCENT
    pricing = result.setdefault("pricing", {})
    carrier_cost = (result.get("cost_breakdown") or {}).get("carrier_cost_total")
    if customer_rule and carrier_cost is not None and float(carrier_cost) > 0:
        cost = Decimal(str(carrier_cost))
        markup_target = cost * (Decimal("1") + Decimal(str(customer_rule.default_markup_percent)) / Decimal("100"))
        margin_floor = cost / (Decimal("1") - Decimal(str(min_margin)) / Decimal("100"))
        final_target = max(markup_target, margin_floor).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        pricing["recommended_quote"] = float(final_target)
        pricing["quote_amount"] = float(final_target)
        pricing["customer_markup_percent"] = customer_rule.default_markup_percent
        pricing["pricing_source"] = "customer_rule_markup_and_margin_floor"
    elif imported_rate:
        pricing["pricing_source"] = "imported_lane_rate"
    else:
        pricing["pricing_source"] = "freight_engine"
    pricing["rate_source"] = "lane_rate_history_csv" if imported_rate else (result.get("pricing") or {}).get("rate_source", "freight_engine")
    if imported_rate:
        pricing["rate_effective_date"] = imported_rate.get("effective_date")
    valid_until = (datetime.now(timezone.utc) + timedelta(hours=expiry_hours)).strftime("%Y-%m-%d %H:%M UTC")
    pricing["valid_until"] = valid_until
    pricing["min_margin_percent"] = min_margin
    if customer_rule and customer_rule.assumptions_text:
        pricing["assumptions_text"] = customer_rule.assumptions_text
    if customer_rule and customer_rule.email_template:
        pricing["custom_email_template"] = customer_rule.email_template

    shipment_text = " ".join(str(value or "") for value in (
        rfq.raw_text, rfq.special_requirements, rfq.commodity, rfq.item_transport,
    )).casefold()
    review_flags = []
    if re.search(r"\b(?:multi[- ]?stop|multiple stops|additional stop|second stop|stop\s*[2-9])\b", shipment_text):
        review_flags.append("MULTI_STOP")
    accessorial_terms = {
        "DETENTION": r"\bdetention\b",
        "LAYOVER": r"\blayover\b",
        "LUMPER": r"\blumper\b",
        "LIFTGATE": r"\blift ?gate\b",
        "INSIDE_DELIVERY": r"\binside (?:delivery|pickup)\b",
        "RESIDENTIAL": r"\bresidential\b",
        "HAZMAT": r"\b(?:hazmat|hazardous materials?)\b",
        "TEMPERATURE_CONTROL": r"\b(?:temperature[- ]controlled|refrigerated|reefer)\b",
    }
    for flag, pattern in accessorial_terms.items():
        if re.search(pattern, shipment_text):
            review_flags.append(flag)
    if review_flags:
        pricing["broker_review_flags"] = review_flags

    duplicate_of = detect_duplicate_rfq(db, rfq)
    mandatory_missing = _auto_send_missing(
        rfq, result, allow_auto_send,
        min_margin_percent=min_margin,
        duplicate_of_rfq_id=duplicate_of,
    )
    result["automatic_workflow"] = {
        "eligible_for_auto_send": not mandatory_missing,
        "mandatory_missing_fields": mandatory_missing,
        "customer_response_status": "NOT_SENT",
        "duplicate_of_rfq_id": duplicate_of,
    }
    pricing = result.get("pricing") or {}
    carrier_cost = (result.get("cost_breakdown") or {}).get("carrier_cost_total")
    snapshot_fields = (
        "customer_name", "customer_email", "customer_company", "customer_phone", "from_address", "to_address",
        "origin_city", "origin_state", "origin_zip", "origin_raw", "destination_city", "destination_state",
        "destination_zip", "destination_raw", "pickup_date", "pickup_time_window", "delivery_date",
        "delivery_time_window", "equipment_type", "item_transport", "commodity", "weight_lbs", "weight",
        "pallet_count", "dimensions", "special_requirements", "missing_fields", "evidence_map",
    )
    quote = QuotationCalculation(
        rfq_id=rfq.id,
        calculation_version=FreightQuotationEngine.VERSION,
        status="PENDING_REVIEW",
        input_snapshot={key: getattr(rfq, key, None) for key in snapshot_fields},
        result=result,
        recommended_amount=Decimal(str(pricing["recommended_quote"])) if pricing.get("recommended_quote") is not None else None,
        carrier_cost_amount=Decimal(str(carrier_cost)) if carrier_cost is not None else None,
        currency="USD",
        automatic_send=False,
        calculated_at=datetime.now(timezone.utc),
    )
    db.add(quote)
    db.flush()
    rfq.quote_breakdown = result
    rfq.status = "PENDING_REVIEW"
    _audit(db, quote, "CALCULATED_REVIEW_REQUIRED", {"mandatory_missing_fields": mandatory_missing})
    return quote, False


def deliver_approved_quotation(
    db: Session,
    quote: QuotationCalculation,
    rfq: RFQRecord,
    sender=send_email,
    *,
    allow_simulator_test: bool = False,
    simulator_test_recipient: str | None = None,
) -> dict:
    """Send approved customer total and PDF; persist status only after SMTP succeeds."""
    if quote.status != "APPROVED" or quote.approved_amount is None:
        raise MailSendError("Quotation is not approved for delivery")
    if quote.automatic_send:
        raise MailSendError("Automatic quote delivery is disabled; approve the quote through broker review first")
    if quote_expired(quote):
        raise MailSendError("Quotation has expired; recalculate it and obtain broker approval again")
    expected_hash = quote_approval_hash(rfq, quote.approved_amount, quote.carrier_cost_amount)
    if not quote.approval_hash or not hmac.compare_digest(quote.approval_hash, expected_hash):
        raise MailSendError("Quotation details changed after approval; review and approve it again")
    if rfq.source_type == "SIMULATOR":
        email = (rfq.customer_email or "").strip().casefold()
        source = rfq.source_email
        if not (
            allow_simulator_test
            and source is not None
            and source.folder == "SIMULATOR_TEST"
            and source.uid == "rfq-quote-delivery-test-001"
            and source.account_email == "rfq-simulator@freightiq.local"
            and email
            and email == (simulator_test_recipient or "").strip().casefold()
        ):
            raise MailSendError("Simulator RFQs cannot send external customer email")
    if not rfq.customer_email or not VALID_EMAIL.fullmatch(rfq.customer_email.strip()):
        raise MailSendError("RFQ has no valid customer email address")

    draft = build_customer_email(rfq, quote, rfq.source_email)
    pdf = build_customer_pdf(rfq, quote)
    try:
        receipt = sender(
            [draft["to"]], draft["subject"], draft["text"],
            in_reply_to=draft["in_reply_to"],
            message_id=quote.outbound_message_id,
            attachments=[{
                "filename": f"freight-quotation-{quote.id}.pdf",
                "mime_type": "application/pdf",
                "content": pdf,
            }],
        ) or {}
    except MailSendError as exc:
        quote.delivery_error = str(exc)
        _audit(db, quote, "SEND_FAILED", {"error": str(exc)})
        db.commit()
        raise

    now = datetime.now(timezone.utc)
    quote.outbound_message_id = receipt.get("message_id") or quote.outbound_message_id
    quote.delivery_error = None
    quote.status = "SENT"
    quote.sent_at = now
    rfq.status = "QUOTED"
    rfq.customer_response_status = "AWAITING_REPLY"
    rfq.draft_quote_amount = float(quote.approved_amount)
    rfq.customer_price_amount = float(quote.approved_amount)
    rfq.carrier_cost_amount = float(quote.carrier_cost_amount) if quote.carrier_cost_amount is not None else None
    rfq.quote_sent_at = now
    rfq.quote_currency = quote.currency
    quote_result = dict(quote.result or {})
    quote_result["automatic_workflow"] = {
        **(quote_result.get("automatic_workflow") or {}),
        "customer_response_status": "AWAITING_REPLY",
    }
    quote.result = quote_result
    rfq.quote_breakdown = quote.result
    _audit(db, quote, "SENT", {
        "recipient": rfq.customer_email,
        "pdf_attached": True,
        "automatic_send": bool(quote.automatic_send),
    })
    db.commit()
    db.refresh(quote)
    return {"sent": True, "quotation_id": quote.id, "rfq_id": rfq.id, "recipient": rfq.customer_email}


def _message_ids(value: str | None) -> set[str]:
    if not value:
        return set()
    values = re.findall(r"<[^>]+>", value)
    if not values and value.strip():
        values = [value.strip()]
    return {item.strip().casefold() for item in values}


def _reply_text(body: str | None) -> str:
    lines = []
    for line in (body or "").splitlines():
        stripped = line.strip()
        if stripped.startswith(">") or re.match(r"^(on .+wrote:|from:|sent:|to:|subject:|[-_ ]*original message[-_ ]*)$", stripped, re.I):
            break
        lines.append(line)
    return "\n".join(lines).strip()


def classify_customer_response(subject: str | None, body: str | None) -> tuple[str, str]:
    """Classify explicit acceptance/rejection only; ambiguous replies go to review."""
    text = f"{subject or ''}\n{_reply_text(body)}".casefold()
    declined = re.search(
        r"\b(?:we\s+)?(?:decline|reject|pass on|will not accept|won't accept|cannot accept|can't accept|not interested)\b"
        r"|\b(?:we\s+)?(?:do not|don't|did not|didn't|cannot|can't|can not)\s+(?:accept|approve|confirm|book|proceed)\b"
        r"|\bnot\s+(?:accepted|approved|confirmed|booked|proceeding)\b"
        r"|\b(?:too expensive|too high|price is high|cancel the quote|no thanks|no thank you)\b",
        text,
    )
    if declined:
        return "DECLINED", ""
    if "?" in text and re.search(r"\b(?:accept|approve|confirm|book|proceed)\b", text):
        return "REPLY_RECEIVED", ""
    accepted = re.search(
        r"\b(?:we\s+)?(?:accept|accepted|approve|approved|confirm|confirmed)\b"
        r"|\b(?:ok|okay|sounds good|looks good|that works|please proceed|go ahead|book it|we'll take it|we will take it|works for us|move forward)\b",
        text,
    )
    if accepted:
        return "ACCEPTED", ""
    return "REPLY_RECEIVED", ""


def record_quote_thread_reply(db: Session, account: str, folder: str, uid: str, parsed_fields: dict, is_read: bool) -> dict | None:
    """Store and associate a reply only when sender and email thread match a sent quote."""
    headers = parsed_fields.get("raw_headers") or {}
    headers = {str(key).casefold(): str(value) for key, value in headers.items()}
    thread_ids = _message_ids(headers.get("in-reply-to")) | _message_ids(headers.get("references"))
    if not thread_ids:
        return None
    sender = (parsed_fields.get("sender_email") or "").strip().casefold()
    if not sender:
        return None

    outbound_quotes = (
        db.query(QuotationCalculation)
        .join(RFQRecord, RFQRecord.id == QuotationCalculation.rfq_id)
        .filter(
            QuotationCalculation.status == "SENT",
            func.lower(func.trim(RFQRecord.customer_email)) == sender,
            func.lower(QuotationCalculation.outbound_message_id).in_(thread_ids),
        )
        .order_by(QuotationCalculation.sent_at.desc(), QuotationCalculation.created_at.desc())
        .first()
    )
    source_quotes = (
        db.query(QuotationCalculation)
        .join(RFQRecord, RFQRecord.id == QuotationCalculation.rfq_id)
        .join(EmailRecord, EmailRecord.id == RFQRecord.source_email_id)
        .filter(
            QuotationCalculation.status == "SENT",
            func.lower(func.trim(RFQRecord.customer_email)) == sender,
            func.lower(EmailRecord.message_id).in_(thread_ids),
        )
        .order_by(QuotationCalculation.sent_at.desc(), QuotationCalculation.created_at.desc())
        .first()
    )
    matched = outbound_quotes or source_quotes
    if matched is None:
        return None

    rfq = matched.rfq
    status_value, _ = classify_customer_response(parsed_fields.get("subject"), parsed_fields.get("body_text"))
    received_at = parsed_fields.get("received_at") or parsed_fields.get("sent_at") or datetime.now(timezone.utc)
    record = EmailRecord(
        account_email=account,
        uid=str(uid),
        folder=folder,
        is_read=1 if is_read else 0,
        attachment_count=0,
        **{key: value for key, value in parsed_fields.items() if key != "attachments"},
    )
    record.extraction = ExtractedEmailData(
        extracted_fields=extract_email_fields(
            "\n".join((parsed_fields.get("subject") or "", _reply_text(parsed_fields.get("body_text")))), []
        ),
        extraction_status="complete",
    )
    db.add(record)
    db.flush()
    rfq.customer_response_status = status_value
    rfq.closed_at = received_at if status_value in {"ACCEPTED", "DECLINED"} else None
    rfq.customer_reply_email_id = record.id
    rfq.customer_replied_at = received_at
    matched_result = dict(matched.result or {})
    matched_workflow = dict(matched_result.get("automatic_workflow") or {})
    matched_workflow.update({
        "customer_response_status": status_value,
        "customer_reply_email_id": record.id,
        "customer_replied_at": received_at.isoformat(),
    })
    matched_result["automatic_workflow"] = matched_workflow
    matched.result = matched_result
    rfq.quote_breakdown = matched_result
    _audit(db, matched, "CUSTOMER_REPLY_RECEIVED", {
        "email_id": record.id,
        "customer_response_status": status_value,
        "sender_email": sender,
    })
    return {"quotation_id": matched.id, "rfq_id": rfq.id, "email_id": record.id, "customer_response_status": status_value}
