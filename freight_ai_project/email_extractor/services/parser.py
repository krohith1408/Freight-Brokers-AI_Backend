from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from html import unescape
import re
from html.parser import HTMLParser

class _TextFromHTML(HTMLParser):
    def __init__(self): super().__init__(); self.parts = []
    def handle_data(self, data): self.parts.append(data)


def _date(value):
    if not value: return None
    try:
        result = parsedate_to_datetime(value)
        return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError): return None


def parse_email(raw: bytes) -> dict:
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    text_parts, html_parts, attachments = [], [], []
    for part in msg.walk():
        if part.is_multipart(): continue
        name = part.get_filename()
        disposition = part.get_content_disposition()
        if name or disposition == "attachment":
            attachments.append({"filename": name or "attachment", "mime_type": part.get_content_type(), "data": part.get_payload(decode=True) or b""})
            continue
        try: content = part.get_content()
        except (LookupError, UnicodeDecodeError):
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", errors="replace")
        if part.get_content_type() == "text/html": html_parts.append(str(content))
        elif part.get_content_type() == "text/plain": text_parts.append(str(content))
    sender_name, sender_email = (getaddresses([str(msg.get("From", ""))]) or [("", "")])[0]
    address = lambda key: [addr for _, addr in getaddresses(msg.get_all(key, [])) if addr]
    sent = _date(msg.get("Date"))
    # Receipt time is distinct from sender Date. Keep it null when the provider
    # did not include a Received header; dashboard latency must not be guessed.
    received = _date(msg.get("Received", "").split(";")[-1].strip()) if msg.get("Received") else None
    plain_body = "\n".join(text_parts).strip()
    html_body = "\n".join(html_parts).strip()
    if not plain_body and html_body:
        converter = _TextFromHTML(); converter.feed(html_body)
        plain_body = unescape("\n".join(converter.parts)).strip()
    return {"message_id": str(msg.get("Message-ID", "")).strip() or None,
            "sender_name": sender_name or None, "sender_email": sender_email or None,
            "recipient_email": address("To"), "cc": address("Cc"),
            # Bcc is generally absent on delivered messages; preserve it only if present.
            "bcc": address("Bcc"), "subject": str(msg.get("Subject", "")),
            "body_text": plain_body, "body_html": html_body,
            "sent_at": sent, "received_at": received, "attachments": attachments,
            "raw_headers": {key: str(value) for key, value in msg.items()}}


def extract_business_fields(text: str) -> dict:
    """Conservative rule-based starter; unmatched values remain absent, never guessed."""
    patterns = {
        "invoice_number": r"\b(?:invoice(?:\s*(?:no\.?|number))?|inv\.?\s*(?:no\.?|number)?)\s*[:#-]?\s*([A-Z0-9-]+)",
        "customer_name": r"\b(?:customer|contact|attn|name)\s*[:#-]\s*([^\r\n]+)",
        "company_name": r"\b(?:company|business)\s*[:#-]\s*([^\r\n]+)",
        "order_id": r"\b(?:order\s*(?:id|no|number)|po\s*(?:no|number))\s*[:#-]?\s*([A-Z0-9-]+)",
        "reference_number": r"\b(?:reference|ref)\s*(?:no|number|#)?\s*[:#-]?\s*([A-Z0-9-]+)",
        "amount": r"\b(?:amount|total|rate)\s*[:$]?\s*([$€£]?\s?\d[\d,]*(?:\.\d{2})?)",
        "phone_numbers": r"(?<!\w)(?:\+?\d[\d(). -]{7,}\d)(?!\w)",
        "urls": r"https?://[^\s<>]+",
        "tracking_numbers": r"\b(?:tracking|track)\s*(?:no|number|#)?\s*[:#-]?\s*([A-Z0-9-]{6,})",
        "dates": r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b",
    }
    fields = {}
    for key, pattern in patterns.items():
        matches = re.findall(pattern, text, flags=re.IGNORECASE)
        if matches: fields[key] = list(dict.fromkeys(matches)) if key in {"phone_numbers", "urls", "dates"} else matches[0].strip()
    if fields.get("amount"):
        value = fields["amount"]
        fields["currency"] = "USD" if "$" in value else "EUR" if "€" in value else "GBP" if "£" in value else None
    return fields
