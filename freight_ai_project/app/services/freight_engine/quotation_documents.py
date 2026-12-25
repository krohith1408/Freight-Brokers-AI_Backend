from decimal import Decimal
from io import BytesIO

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.config import settings


def _amount(value, currency):
    return f"{currency} {Decimal(str(value)):,.2f}"


def build_customer_email(rfq, quotation, source_email=None):
    result = quotation.result or {}
    shipment = result.get("shipment") or {}
    route = result.get("route") or {}
    amount = quotation.approved_amount
    currency = quotation.currency or "USD"
    is_estimate = bool((result.get("pricing") or {}).get("contains_estimates"))
    subject_text = ((source_email.subject or "").strip() if source_email else "")
    subject = subject_text if subject_text.lower().startswith("re:") else f"Re: {subject_text}" if subject_text else f"Freight quotation {quotation.id}"
    recipient_name = (rfq.customer_name or "there").strip()
    lines = [
        f"Hello {recipient_name},", "",
        "Thank you for your freight request. Our estimated quotation is attached; final charges may change after carrier confirmation."
        if is_estimate else "Thank you for your freight request. Our quotation is attached.",
        f"Quotation reference: {quotation.id}",
        f"Customer quote: {_amount(amount, currency)}",
        f"Origin: {shipment.get('origin') or 'As provided in your request'}",
        f"Destination: {shipment.get('destination') or 'As provided in your request'}",
    ]
    if route.get("road_distance_miles") is not None:
        lines.append(f"Estimated road distance: {route['road_distance_miles']:,.1f} miles")
    for key, label in (("pickup_date", "Pickup"), ("delivery_date", "Delivery"), ("equipment_type", "Recommended / Selected Vehicle"), ("commodity", "Commodity / Material"), ("weight_lbs", "Weight (lbs)")):
        if shipment.get(key) is not None:
            lines.append(f"{label}: {shipment[key]}")
    if shipment.get("vehicle_selection_source") == "MATERIAL_MATCH" and shipment.get("vehicle_selection_reason"):
        lines.append(f"Vehicle selection note: {shipment['vehicle_selection_reason']}")
    pricing_info = result.get("pricing") or {}
    if pricing_info.get("valid_until"):
        lines.append(f"Quote valid until: {pricing_info['valid_until']}")
    assumptions = pricing_info.get("assumptions_text") or "Standard terms: Subject to equipment availability; detention, layover, and unreported accessorials billed separately."
    lines.append(f"Assumptions & exclusions: {assumptions}")
    lines.extend([
        "",
        "Confirmation required: Please reply to this email with 'CONFIRM' or 'APPROVED' to confirm this quote and proceed with booking, or reply if you need to update any shipment details.",
        "", "Regards,", settings.BROKER_EMAIL_SIGNATURE,
    ])
    custom_template = pricing_info.get("custom_email_template")
    if custom_template:
        replacements = {
            "customer_name": recipient_name,
            "quote_amount": _amount(amount, currency),
            "origin": shipment.get("origin") or "As provided in your request",
            "destination": shipment.get("destination") or "As provided in your request",
            "pickup_date": shipment.get("pickup_date") or "Not specified",
            "delivery_date": shipment.get("delivery_date") or "Not specified",
            "assumptions": assumptions,
            "quote_reference": quotation.id,
        }
        text = custom_template
        for key, value in replacements.items():
            text = text.replace("{{" + key + "}}", str(value)).replace("{" + key + "}", str(value))
        lines = text.splitlines()
    return {
        "to": rfq.customer_email,
        "subject": subject,
        "text": "\n".join(lines),
        "in_reply_to": source_email.message_id if source_email else None,
    }


def build_customer_pdf(rfq, quotation) -> bytes:
    result = quotation.result or {}
    shipment = result.get("shipment") or {}
    route = result.get("route") or {}
    currency = quotation.currency or "USD"
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=letter)
    width, height = letter
    y = height - 60
    page.setTitle(f"Freight quotation {quotation.id}")
    page.setFont("Helvetica-Bold", 18)
    page.drawString(50, y, "Freight Quotation")
    y -= 32
    page.setFont("Helvetica", 10)
    is_estimate = bool((result.get("pricing") or {}).get("contains_estimates"))
    rows = [
        ("Quotation reference", quotation.id),
        ("Customer", rfq.customer_name or rfq.customer_email),
        ("Origin", shipment.get("origin") or "As provided in RFQ"),
        ("Destination", shipment.get("destination") or "As provided in RFQ"),
        ("Pickup date", shipment.get("pickup_date") or "Not specified"),
        ("Delivery date", shipment.get("delivery_date") or "Not specified"),
        ("Equipment", shipment.get("equipment_type") or "Not specified"),
        ("Commodity", shipment.get("commodity") or "Not specified"),
        ("Weight (lbs)", str(shipment.get("weight_lbs") or "Not specified")),
    ]
    if route.get("road_distance_miles") is not None:
        rows.append(("Estimated road distance", f"{route['road_distance_miles']:,.1f} miles"))
    for label, value in rows:
        page.drawString(50, y, f"{label}:")
        page.drawString(190, y, str(value)[:80])
        y -= 20
    y -= 8
    page.setFont("Helvetica-Bold", 14)
    page.drawString(50, y, f"Total customer quote: {_amount(quotation.approved_amount, currency)}")
    y -= 35
    page.setFont("Helvetica", 9)
    note = ("This quote includes pricing estimates; final charges may change after carrier confirmation."
            if is_estimate else "This quotation is based on the shipment details listed above. Contact us to correct any details.")
    page.drawString(50, y, note[:110])
    page.save()
    return output.getvalue()
