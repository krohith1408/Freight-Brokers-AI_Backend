"""Local, offline RFQ extraction using the installed spaCy/rule pipeline."""
from datetime import datetime
import re
from app.services.extractor import RFQExtractor
from app.services.freight_engine.vehicle import VehicleCostService
from email_extractor.services.nlp.pipeline import extract as extract_local_fields

_FROM_TO_LOC_RE = re.compile(
    r"\bfrom\s+([A-Za-z][A-Za-z .'-]{1,40}),\s*([A-Z]{2})(?:\s+(\d{5}))?\s+to\s+([A-Za-z][A-Za-z .'-]{1,40}),\s*([A-Z]{2})(?:\s+(\d{5}))?",
    re.I,
)
_MONTH_DATE_RE = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},\s+\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}"
_PICKUP_DATE_RE = re.compile(rf"\b(?:pick(?:ed)?\s*up(?:\s+on)?|pickup(?:\s+date)?[:\s]+)\s*({_MONTH_DATE_RE})", re.I)
_DELIVERY_DATE_RE = re.compile(rf"\b(?:deliver(?:ed|y)?(?:\s+on)?(?:\s+date)?[:\s]+)\s*({_MONTH_DATE_RE})", re.I)
_COMMODITY_OF_RE = re.compile(r"\b(?:pallets?|lbs?|pounds?|tons?|units?|crates?|boxes?)\s+of\s+([A-Za-z][A-Za-z0-9 &/-]{2,50}?)(?=\s*\(|\s+from\b|\s+to\b|[.,;\n]|$)", re.I)


def _parse_iso_date(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw.strip())
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return cleaned


def extract(parsed_doc: dict) -> dict:
    """Build the full RFQ table payload without a hosted model or API key."""
    data = RFQExtractor.extract_all(parsed_doc)
    subject = parsed_doc.get("subject", "")
    body = parsed_doc.get("body", parsed_doc.get("full_text", ""))
    local = extract_local_fields(subject, body)
    fields = local["fields"]

    # The existing full extractor handles customer, schedule, commodity,
    # dimensions, and evidence. Fill/strengthen these fields with the local NLP
    # pipeline when it found direct, unambiguous evidence.
    location_map = {
        "pickup_location": ("origin_raw", "origin"),
        "delivery_location": ("destination_raw", "destination"),
    }
    for source_name, (target_name, evidence_name) in location_map.items():
        field = fields[source_name]
        if field["status"] == "matched" and not data.get(target_name):
            data[target_name] = field["value"]
            data["evidence_map"][evidence_name] = {
                "value": field["value"],
                "evidence_snippet": field["source_value"],
                "source_location": "text_body",
                "confidence": 0.9,
            }

    equipment = fields["equipment"]
    if equipment["status"] == "matched" and not data.get("equipment_type"):
        data["equipment_type"] = equipment["value"]
        data["evidence_map"]["equipment_type"] = {
            "value": equipment["value"], "evidence_snippet": equipment["source_value"],
            "source_location": "text_body", "confidence": 0.9,
        }

    weight = fields["weight_value"]
    unit = fields["weight_unit"].get("value")
    if weight["status"] == "matched" and not data.get("weight_lbs"):
        pounds = float(weight["value"])
        if unit == "kg":
            pounds *= 2.2046226218
        data["weight_lbs"] = round(pounds, 2)
        data["evidence_map"]["weight_lbs"] = {
            "value": data["weight_lbs"], "evidence_snippet": weight["source_value"],
            "source_location": "text_body", "confidence": 0.9,
        }

    # Natural-language lane / date / commodity fallback when labels are absent
    clean_text = re.sub(r"<[^>]+>", " ", body or "")
    clean_text = re.sub(r"\s+", " ", clean_text).strip()
    lane_match = _FROM_TO_LOC_RE.search(clean_text)
    if lane_match:
        o_city, o_state, o_zip, d_city, d_state, d_zip = lane_match.groups()
        if not data.get("origin_city"):
            data["origin_city"] = o_city.strip()
            data["origin_state"] = o_state.upper()
            if o_zip:
                data["origin_zip"] = o_zip
            data["origin_raw"] = ", ".join(filter(None, [data["origin_city"], data["origin_state"], data.get("origin_zip")]))
            data["evidence_map"]["origin"] = {
                "value": data["origin_raw"], "evidence_snippet": lane_match.group(0),
                "source_location": "text_body", "confidence": 0.9,
            }
        if not data.get("destination_city"):
            data["destination_city"] = d_city.strip()
            data["destination_state"] = d_state.upper()
            if d_zip:
                data["destination_zip"] = d_zip
            data["destination_raw"] = ", ".join(filter(None, [data["destination_city"], data["destination_state"], data.get("destination_zip")]))
            data["evidence_map"]["destination"] = {
                "value": data["destination_raw"], "evidence_snippet": lane_match.group(0),
                "source_location": "text_body", "confidence": 0.9,
            }

    if not data.get("pickup_date"):
        pm = _PICKUP_DATE_RE.search(clean_text)
        if pm:
            data["pickup_date"] = _parse_iso_date(pm.group(1))
            data["evidence_map"]["pickup_date"] = {
                "value": data["pickup_date"], "evidence_snippet": pm.group(0),
                "source_location": "text_body", "confidence": 0.9,
            }

    if not data.get("delivery_date"):
        dm = _DELIVERY_DATE_RE.search(clean_text)
        if dm:
            data["delivery_date"] = _parse_iso_date(dm.group(1))
            data["evidence_map"]["delivery_date"] = {
                "value": data["delivery_date"], "evidence_snippet": dm.group(0),
                "source_location": "text_body", "confidence": 0.9,
            }

    if not data.get("commodity"):
        cm = _COMMODITY_OF_RE.search(clean_text)
        if cm:
            data["commodity"] = cm.group(1).strip()
            data["evidence_map"]["commodity"] = {
                "value": data["commodity"], "evidence_snippet": cm.group(0),
                "source_location": "text_body", "confidence": 0.88,
            }

    if not data.get("equipment_type"):
        predicted = VehicleCostService.recommend_vehicle_for_material(
            commodity=data.get("commodity"),
            item_transport=data.get("item_transport"),
            special_requirements=data.get("special_requirements") or [],
            weight_lbs=data.get("weight_lbs"),
            pallet_count=data.get("pallet_count"),
            pickup_date=data.get("pickup_date"),
            delivery_date=data.get("delivery_date"),
            pickup_time_window=data.get("pickup_time_window"),
            delivery_time_window=data.get("delivery_time_window"),
        )
        if predicted:
            data["equipment_type"] = predicted["vehicle_name"]
            data["evidence_map"]["equipment_type"] = {
                "value": predicted["vehicle_name"],
                "evidence_snippet": predicted["reason"],
                "source_location": "material_vehicle_prediction",
                "confidence": 0.85,
            }

    data["missing_fields"] = [
        field for field in data["missing_fields"]
        if not ((field in {"origin", "origin_city", "origin_state"} and (data.get("origin_raw") or data.get("origin_city"))) or
                (field in {"destination", "destination_city", "destination_state"} and (data.get("destination_raw") or data.get("destination_city"))) or
                (field == "pickup_date" and data.get("pickup_date")) or
                (field == "delivery_date" and data.get("delivery_date")) or
                (field == "commodity" and data.get("commodity")) or
                (field == "equipment_type" and data.get("equipment_type")) or
                (field == "weight_lbs" and data.get("weight_lbs")))
    ]
    data["evidence_map"]["_local_nlp"] = {
        "provider": "spacy_blank_plus_freight_rules",
        "rule_set_version": local["rule_set_version"],
        "issues": local["issues"],
    }
    return data
