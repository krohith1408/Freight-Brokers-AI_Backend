import re
from functools import lru_cache

try:
    import spacy
    from spacy.matcher import PhraseMatcher
except ImportError:  # Gives a clear installation error when the feature is used.
    spacy = None
    PhraseMatcher = None

RULE_SET_VERSION = "freight-email-rules-1.0.0"
EQUIPMENT = {
    "reefer": ("reefer", "refrigerated trailer"),
    "dry van": ("dry van",),
    "flatbed": ("flatbed",),
    "step deck": ("step deck",),
}
FIELD_LABELS = (
    "pickup location", "pickup", "origin", "ship from", "collect from",
    "delivery location", "delivery", "destination", "ship to", "deliver to",
    "weight", "equipment", "trailer", "commodity", "quantity", "pallets",
    "special instructions", "handling instructions", "pickup date", "delivery date",
)


@lru_cache(maxsize=1)
def _nlp():
    if spacy is None:
        # The finite-state regex rules remain usable in minimal deployments; installing
        # spaCy enables the blank English tokenizer/sentencizer and PhraseMatcher.
        return None, None
    nlp = spacy.blank("en")
    nlp.add_pipe("sentencizer")
    matcher = PhraseMatcher(nlp.vocab, attr="LOWER")
    matcher.add("EQUIPMENT", [nlp.make_doc(x) for terms in EQUIPMENT.values() for x in terms])
    return nlp, matcher


def classify(subject: str, body: str):
    text = f"{subject}\n{body}"
    lower = text.lower()
    request = bool(re.search(r"\b(please quote|rate request|request for quote|quote for|need a truck|looking for a truck)\b", lower))
    shipment = bool(re.search(r"\b(pickup|pick up|delivery|deliver|ship(?:ment)?|load|freight|origin|destination)\b", lower))
    carrier = bool(re.search(r"\b(our rate is|we can cover|available truck|carrier offer)\b", lower))
    tracking = bool(re.search(r"\b(tracking update|in transit|arrived at|proof of delivery)\b", lower))
    rules = []
    if request and shipment: rules.append("CLASS_RFQ_REQUEST_AND_SHIPMENT")
    if carrier: rules.append("CLASS_CARRIER_OFFER_CUE")
    if tracking: rules.append("CLASS_TRACKING_CUE")
    if carrier and (request and shipment) or tracking and request: category = "uncertain"
    elif tracking: category = "tracking_update"
    elif carrier: category = "carrier_offer"
    elif request and shipment: category = "rfq"
    elif re.search(r"\b(invoice|packing list|bill of lading|proof of delivery)\b", lower): category = "document"
    elif shipment: category = "uncertain"
    else: category = "other"
    return category, rules


def extract(subject: str, body: str):
    nlp, matcher = _nlp()
    # Run the local blank pipeline and phrase rules once over the preserved text.
    if nlp is not None:
        doc = nlp(body)
        matcher(doc)
    fields = {name: {"value": None, "source_value": None, "status": "missing", "evidence": []}
              for name in ("pickup_location", "delivery_location", "weight_value", "weight_unit", "equipment")}
    issues = []

    def set_match(name, value, start, end, rule, source=body):
        item = fields[name]
        quote = source[start:end]
        evidence = {"source_id": "email_body", "start_char": start, "end_char": end, "quote": quote, "rule_id": rule}
        if item["status"] == "missing":
            item.update(value=value, source_value=quote, status="matched", evidence=[evidence])
        elif item["value"] != value:
            item["status"] = "conflicting"
            item["evidence"].append(evidence)
            issues.append("conflicting_" + name)
        elif evidence not in item["evidence"]:
            item["evidence"].append(evidence)

    label_to_field = {
        "pickup location": "pickup_location", "pickup": "pickup_location", "origin": "pickup_location",
        "ship from": "pickup_location", "collect from": "pickup_location",
        "delivery location": "delivery_location", "delivery": "delivery_location", "destination": "delivery_location",
        "ship to": "delivery_location", "deliver to": "delivery_location",
    }
    labels = r"pickup\s+location|pickup|origin|ship\s+from|collect\s+from|delivery\s+location|delivery|destination|ship\s+to|deliver\s+to"
    label_pattern = re.compile(rf"(?i)\b({labels})\s*:\s*(.*?)(?=\s+(?:{labels})\s*:|\r?$)", re.M)
    spans = []
    for match in label_pattern.finditer(body):
        field = label_to_field[re.sub(r"\s+", " ", match.group(1).lower())]
        value = match.group(2).strip().rstrip(";,")
        start = match.start(2) + len(match.group(2)) - len(match.group(2).lstrip())
        end = start + len(value)
        # Stop a same-line value at another recognized label.
        nested = re.search(r"\s+(?:pickup|delivery|origin|destination|weight|equipment)\s*:", value, re.I)
        if nested:
            end = start + nested.start()
            value = body[start:end].rstrip()
        if value:
            set_match(field, value, start, end, "LOCATION_EXPLICIT_LABEL")
            spans.append((match.start(), end))

    # Lane wording only when shipment context exists; avoids office cities and numeric ranges.
    if re.search(r"\b(quote|load|shipment|freight|truck|pickup|delivery)\b", f"{subject} {body}", re.I):
        lane = re.search(r"\bfrom\s+([A-Z][A-Za-z .'-]{1,45}?)\s+to\s+([A-Z][A-Za-z .'-]{1,45}?)(?=[.,;!?\n]|\s+(?:for|with|on)\b|$)", body)
        if lane:
            for field, group in (("pickup_location", 1), ("delivery_location", 2)):
                s, e = lane.span(group)
                if not fields[field]["evidence"]: set_match(field, lane.group(group).strip(), s, e, "LOCATION_FROM_TO_LANE")

    weight_pattern = re.compile(r"(?i)\b(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(lb|lbs|pound|pounds|kg|kgs|kilogram|kilograms)\b")
    for match in weight_pattern.finditer(body):
        value = float(match.group(1).replace(",", ""))
        unit = match.group(2).lower()
        normalized_unit = "kg" if unit.startswith("k") else "lb"
        set_match("weight_value", value, *match.span(1), "WEIGHT_NUMBER_WITH_UNIT")
        set_match("weight_unit", normalized_unit, *match.span(2), "WEIGHT_NUMBER_WITH_UNIT")
    if re.search(r"\b\d[\d,.]*\s*(?:short\s+tons?|metric\s+tons?|tons?)\b", body, re.I):
        issues.append("ambiguous_weight_unit_tons")

    lower_body = body.lower()
    for equipment, synonyms in EQUIPMENT.items():
        for synonym in synonyms:
            for match in re.finditer(re.escape(synonym), lower_body, re.I):
                prefix = lower_body[max(0, match.start()-16):match.start()]
                if re.search(r"\b(no|not|without|rather than)\s+$", prefix):
                    issues.append("negated_equipment_mention")
                    continue
                set_match("equipment", equipment, *match.span(), "EQUIPMENT_DICTIONARY_V1")
    if re.search(r"\b(?:dry van|reefer)\b", lower_body) and re.search(r"\b(?:dry van|reefer)\b.{0,20}\bor\b.{0,20}\b(?:dry van|reefer)\b", lower_body):
        fields["equipment"]["status"] = "ambiguous"
        issues.append("alternative_equipment")
    if fields["equipment"]["status"] == "conflicting": issues.append("conflicting_equipment")

    classification, rules = classify(subject, body)
    if classification == "uncertain": issues.append("uncertain_message_classification")
    # Keep detection explicit and conservative: multiple role labels or lane markers need review.
    if len(re.findall(r"(?im)^\s*(?:pickup|origin|ship from)\s*:", body)) > 1 or len(re.findall(r"(?im)^\s*(?:delivery|destination|ship to)\s*:", body)) > 1:
        issues.append("unsupported_shipment_complexity")
    missing = [name for name, field in fields.items() if field["status"] == "missing"]
    if missing: issues.extend("missing_" + name for name in missing)
    for field in fields.values():
        for evidence in field["evidence"]:
            assert body[evidence["start_char"]:evidence["end_char"]] == evidence["quote"]
    return {"classification": classification, "matched_rule_ids": list(dict.fromkeys(rules + [e["rule_id"] for f in fields.values() for e in f["evidence"]])),
            "fields": fields, "issues": list(dict.fromkeys(issues)), "rule_set_version": RULE_SET_VERSION}
