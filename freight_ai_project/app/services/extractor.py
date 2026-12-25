import re
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple

# Set of standard US state postal codes
US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC"
}

EQUIPMENT_KEYWORDS = {
    "reefer": "Reefer",
    "refrigerated": "Reefer",
    "frozen": "Reefer",
    "temp controlled": "Reefer",
    "temperature controlled": "Reefer",
    "53r": "Reefer",
    "dry van": "Dry Van",
    "van": "Dry Van",
    "53v": "Dry Van",
    "53' van": "Dry Van",
    "53 dv": "Dry Van",
    "flatbed": "Flatbed",
    "flat bed": "Flatbed",
    "step deck": "Step Deck",
    "stepdeck": "Step Deck",
    "drop deck": "Step Deck",
    "power only": "Power Only",
    "box truck": "Box Truck",
    "conestoga": "Conestoga"
}

RFQ_KEYWORDS = [
    "quote", "rfq", "rate", "spot", "load", "shipment", "truckload", "ftl", "ltl",
    "lane", "pickup", "delivery", "shipper", "freight", "pallets", "origin", "destination"
]

NON_RFQ_KEYWORDS = [
    "invoice attached", "remittance advice", "payment confirmation", "unsubscribe",
    "out of office", "automatic reply", "password reset"
]

class RFQExtractor:
    @classmethod
    def extract_all(cls, parsed_doc: dict) -> dict:
        """
        Orchestrates extraction of classification, customer info, load details,
        evidence mapping, and missing field detection.
        """
        full_text = parsed_doc.get("full_text", "")
        body = parsed_doc.get("body", full_text)
        subject = parsed_doc.get("subject", "")
        sender_email = parsed_doc.get("sender_email")
        sender_name = parsed_doc.get("sender_name")

        evidence_map: Dict[str, Any] = {}

        # 1. Classification
        is_rfq, rfq_classification, class_confidence, class_evidence = cls._classify_rfq(subject, body, full_text)
        evidence_map["is_rfq"] = {
            "value": is_rfq,
            "evidence_snippet": class_evidence,
            "source_location": "subject_and_body",
            "confidence": class_confidence
        }

        # 2. Customer Information
        customer = cls._extract_customer_info(parsed_doc, evidence_map)

        # 3. Load Details
        origin = cls._extract_location(full_text, is_origin=True)
        if origin["city"] or origin["state"] or origin["raw"]:
            evidence_map["origin"] = {
                "value": origin["raw"] or f"{origin.get('city')}, {origin.get('state')}",
                "evidence_snippet": origin["snippet"],
                "source_location": origin["source_location"],
                "confidence": origin["confidence"]
            }

        destination = cls._extract_location(full_text, is_origin=False)
        if destination["city"] or destination["state"] or destination["raw"]:
            evidence_map["destination"] = {
                "value": destination["raw"] or f"{destination.get('city')}, {destination.get('state')}",
                "evidence_snippet": destination["snippet"],
                "source_location": destination["source_location"],
                "confidence": destination["confidence"]
            }

        # Dates
        pickup_date = cls._extract_pickup_date(full_text)
        if pickup_date["date"]:
            evidence_map["pickup_date"] = {
                "value": pickup_date["date"],
                "evidence_snippet": pickup_date["snippet"],
                "source_location": "text_body",
                "confidence": pickup_date["confidence"]
            }

        delivery_date = cls._extract_delivery_date(full_text)
        if delivery_date["date"]:
            evidence_map["delivery_date"] = {
                "value": delivery_date["date"],
                "evidence_snippet": delivery_date["snippet"],
                "source_location": "text_body",
                "confidence": delivery_date["confidence"]
            }

        # Equipment
        equipment = cls._extract_equipment(full_text)
        if equipment["type"]:
            evidence_map["equipment_type"] = {
                "value": equipment["type"],
                "evidence_snippet": equipment["snippet"],
                "source_location": "text_body",
                "confidence": equipment["confidence"]
            }

        # Weight
        weight = cls._extract_weight(full_text)
        if weight["lbs"]:
            evidence_map["weight_lbs"] = {
                "value": weight["lbs"],
                "evidence_snippet": weight["snippet"],
                "source_location": "text_body",
                "confidence": weight["confidence"]
            }

        # Commodity
        commodity = cls._extract_commodity(full_text)
        if commodity["commodity"]:
            evidence_map["commodity"] = {
                "value": commodity["commodity"],
                "evidence_snippet": commodity["snippet"],
                "source_location": "text_body",
                "confidence": commodity["confidence"]
            }

        # Pallets & Dimensions
        pallets = cls._extract_pallets(full_text)
        if pallets["count"]:
            evidence_map["pallet_count"] = {
                "value": pallets["count"],
                "evidence_snippet": pallets["snippet"],
                "source_location": "text_body",
                "confidence": 0.95
            }

        # Special Requirements
        special_reqs = cls._extract_special_requirements(full_text)
        if special_reqs:
            evidence_map["special_requirements"] = {
                "value": special_reqs,
                "evidence_snippet": ", ".join(special_reqs),
                "source_location": "text_body",
                "confidence": 0.9
            }

        # 4. Missing fields detection (Never guess missing fields!)
        missing_fields = []
        if not customer["email"]:
            missing_fields.append("customer_email")
        phone_digits = re.sub(r"\D", "", customer["phone"] or "")
        if len(phone_digits) < 7:
            missing_fields.append("customer_phone")
        if not (origin["city"] or origin["state"] or origin["raw"]):
            missing_fields.append("origin")
        if not (destination["city"] or destination["state"] or destination["raw"]):
            missing_fields.append("destination")
        if not pickup_date["date"]:
            missing_fields.append("pickup_date")
        if not commodity["commodity"]:
            missing_fields.append("commodity")
        if not equipment["type"]:
            missing_fields.append("equipment_type")
        if not weight["lbs"]:
            missing_fields.append("weight_lbs")

        pages = parsed_doc.get("pages") or []
        if pages:
            for item in evidence_map.values():
                if not isinstance(item, dict):
                    continue
                snippet = str(item.get("evidence_snippet") or "").strip()
                if not snippet:
                    continue
                for p in pages:
                    if snippet.casefold() in str(p.get("text") or "").casefold():
                        item["source_page"] = p.get("page_num")
                        break

        return {
            "is_rfq": is_rfq,
            "rfq_classification": rfq_classification,
            "confidence_score": class_confidence,
            "customer_name": customer["name"],
            "customer_email": customer["email"],
            "customer_phone": customer["phone"],
            "customer_company": customer["company"],
            "origin_city": origin["city"],
            "origin_state": origin["state"],
            "origin_zip": origin["zip"],
            "origin_raw": origin["raw"],
            "destination_city": destination["city"],
            "destination_state": destination["state"],
            "destination_zip": destination["zip"],
            "destination_raw": destination["raw"],
            "pickup_date": pickup_date["date"],
            "pickup_time_window": pickup_date.get("window"),
            "delivery_date": delivery_date["date"],
            "delivery_time_window": delivery_date.get("window"),
            "equipment_type": equipment["type"],
            "weight_lbs": weight["lbs"],
            "commodity": commodity["commodity"],
            "pallet_count": pallets["count"],
            "dimensions": pallets.get("dimensions"),
            "special_requirements": special_reqs,
            "missing_fields": missing_fields,
            "evidence_map": evidence_map,
            "raw_text": full_text
        }

    @classmethod
    def _classify_rfq(cls, subject: str, body: str, full_text: str) -> Tuple[bool, str, float, str]:
        text_lower = full_text.lower()
        subject_lower = subject.lower()
        
        # Check non-rfq
        for term in NON_RFQ_KEYWORDS:
            if term in text_lower:
                return False, "NON_RFQ_GENERAL", 0.95, f"Matched non-RFQ term: '{term}'"

        matches = [kw for kw in RFQ_KEYWORDS if kw in text_lower]
        freight_markers = ("freight", "shipment", "truckload", "ftl", "ltl", "load", "shipper", "pallet")
        request_markers = (
            "quote", "rfq", "rate request", "please quote", "please provide a rate",
            "quotation", "best rate", "pricing", "bid", "tender", "need a carrier",
        )
        has_freight_context = any(marker in text_lower for marker in freight_markers)
        has_request_intent = any(marker in subject_lower or marker in text_lower for marker in request_markers)
        if has_freight_context and has_request_intent:
            confidence = min(0.99, 0.70 + (len(matches) * 0.05))
            return True, "SPOT_QUOTE_REQUEST", confidence, f"Matched RFQ indicators: {', '.join(matches[:4])}"

        return False, "NON_RFQ_GENERAL", 0.95, "No freight quote request indicators found"

    @classmethod
    def _extract_customer_info(cls, doc: dict, evidence_map: dict) -> dict:
        email = doc.get("sender_email")
        name = doc.get("sender_name")
        full_text = doc.get("full_text", "")
        signature_name = re.search(
            r"(?:best\s+regards|regards|sincerely|thank\s+you|thanks)[,]?\s*\n+"
            r"([A-Z][A-Za-z.'-]+(?:[ -][A-Z][A-Za-z.'-]+){1,3})\s*(?:\n|$)",
            full_text, re.IGNORECASE,
        )
        if signature_name:
            name = signature_name.group(1).strip()

        # An explicitly labeled contact email in the RFQ is the quote recipient;
        # the sender can be a dispatcher or broker forwarding the request.
        email_pattern = r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}"
        labeled_email = re.search(
            rf"(?:customer\s+)?email(?:\s+address)?\s*[:=]\s*<?({email_pattern})>?",
            full_text,
            re.IGNORECASE,
        )
        if labeled_email:
            email = labeled_email.group(1)
            evidence_map["customer_email"] = {
                "value": email,
                "evidence_snippet": labeled_email.group(0).strip(),
                "source_location": "document_contact_email",
                "confidence": 0.98,
            }
        elif email:
            evidence_map["customer_email"] = {
                "value": email,
                "evidence_snippet": f"From header: {email}",
                "source_location": "email_header",
                "confidence": 0.99,
            }
        else:
            email_match = re.search(email_pattern, full_text, re.IGNORECASE)
            if email_match:
                email = email_match.group(0)
                evidence_map["customer_email"] = {
                    "value": email,
                    "evidence_snippet": email_match.group(0),
                    "source_location": "body_text",
                    "confidence": 0.90,
                }

        # Extract Phone
        phone = None
        phone_match = re.search(
            r'(?:phone|tel|cell|call|mobile|m|c)?[:\s]*((?:\+?1[-.\s]?)?\(?[0-9]{3}\)?[-.\s]+[0-9]{3}[-.\s]+[0-9]{4})\b',
            full_text,
            re.IGNORECASE
        )
        if phone_match:
            phone = phone_match.group(1).strip()
            evidence_map["customer_phone"] = {
                "value": phone,
                "evidence_snippet": phone_match.group(0).strip(),
                "source_location": "text_body",
                "confidence": 0.92
            }

        # Extract Company from document fields, signature, or email domain
        company = None
        # Explicit company label in document
        comp_explicit = re.search(
            r'(?:company\s*name|company|shipper\s*name|shipper)[:\s]+([A-Za-z0-9\s,\.\-&]{2,60})(?:\r|\n|;|\bcontact\b|\bemail\b|\bphone\b|$)',
            full_text,
            re.IGNORECASE
        )
        if comp_explicit:
            company = comp_explicit.group(1).strip()
            evidence_map["customer_company"] = {
                "value": company,
                "evidence_snippet": comp_explicit.group(0).strip(),
                "source_location": "document_company_field",
                "confidence": 0.95
            }
        else:
            comp_match = re.search(
                r"(?im)^\s*([A-Z][A-Za-z0-9&,. '-]{2,60}\s+(?:Inc\.?|LLC|Corp\.?|Corporation|Company|Logistics|Supply Chain|Freight|Services))\s*$",
                full_text,
            )
            if comp_match:
                company = comp_match.group(1).strip()
                evidence_map["customer_company"] = {
                    "value": company,
                    "evidence_snippet": comp_match.group(0).strip(),
                    "source_location": "signature_company",
                    "confidence": 0.95
                }
            elif email and "@" in email:
                domain = email.split("@")[1].lower()
                excluded_domains = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "aol.com", "icloud.com"}
                if domain not in excluded_domains:
                    company_slug = domain.split(".")[0]
                    company = company_slug.replace("-", " ").replace("_", " ").title()
                    evidence_map["customer_company"] = {
                        "value": company,
                        "evidence_snippet": f"Derived from domain @{domain}",
                        "source_location": "email_domain",
                        "confidence": 0.85
                    }

        # Extract Customer / Contact Name
        if name:
            evidence_map["customer_name"] = ({
                "value": name, "evidence_snippet": signature_name.group(0).strip(),
                "source_location": "email_signature", "confidence": 0.93,
            } if signature_name else {
                "value": name, "evidence_snippet": f"From header: {name}",
                "source_location": "email_header", "confidence": 0.95,
            })
        else:
            # 1. Check for explicit Contact Person label in document
            contact_m = re.search(
                r'(?:contact\s*person|contact_person|contact|attn|attention)[:\s]+([A-Z][a-zA-Z\s\.\-]{2,40})(?:\r|\n|;|\bemail\b|\bphone\b|$)',
                full_text,
                re.IGNORECASE
            )
            if contact_m:
                name = contact_m.group(1).strip()
                evidence_map["customer_name"] = {
                    "value": name,
                    "evidence_snippet": contact_m.group(0).strip(),
                    "source_location": "document_contact_field",
                    "confidence": 0.95
                }
            else:
                # 2. Check for explicit Customer Name label
                cust_m = re.search(
                    r'(?:customer\s*name|customer_name|client\s*name)[:\s]+([A-Za-z0-9\s,\.\-&]{2,50})(?:\r|\n|;|\bcontact\b|\bemail\b|\bphone\b|$)',
                    full_text,
                    re.IGNORECASE
                )
                if cust_m:
                    val = cust_m.group(1).strip()
                    if any(s in val.lower() for s in ["llc", "inc", "corp", "co", "ltd"]):
                        if not company:
                            company = val
                    name = val
                    evidence_map["customer_name"] = {
                        "value": name,
                        "evidence_snippet": cust_m.group(0).strip(),
                        "source_location": "document_customer_field",
                        "confidence": 0.92
                    }
                else:
                    # 3. Try to extract name from signature pattern
                    sig_match = re.search(r'(?:thanks|regards|sincerely|best),?\s*\n+([A-Z][a-z]+ [A-Z][a-z]+)', full_text, re.IGNORECASE)
                    if sig_match:
                        name = sig_match.group(1).strip()
                        evidence_map["customer_name"] = {
                            "value": name,
                            "evidence_snippet": sig_match.group(0),
                            "source_location": "email_signature",
                            "confidence": 0.80
                        }

        return {
            "name": name,
            "email": email,
            "phone": phone,
            "company": company
        }

    @staticmethod
    def _clean_city_name(city: str) -> str:
        if not city:
            return ""
        city = city.strip()
        cleaned = re.sub(
            r'^(?:please\s+)?(?:quote|rate|need|looking\s+for|ship|shipping|from|at|in|pu|pick|pickup|loading|origin|dest|destination|to|deliver|delivery|drop)\s+',
            '',
            city,
            flags=re.IGNORECASE
        ).strip()
        cleaned = re.sub(r'^[,\s\-]+|[,\s\-]+$', '', cleaned)
        return cleaned.title()

    @classmethod
    def _extract_location(cls, text: str, is_origin: bool) -> dict:
        """
        Extracts origin or destination: Street Address, City, State, Zip, snippet.
        Supports:
        1. Multi-line labeled sections (e.g. Pickup Location: 4500 Industrial Park Dr \n City, State, ZIP: Chicago, IL 60632)
        2. Single-line full addresses (e.g. Origin: 1400 W 43rd St, Chicago, IL 60609)
        3. Lane shorthand (e.g. Chicago, IL to Dallas, TX)
        """
        # Natural sentence lane with optional ZIP labels, e.g. "from Houston,
        # TX (ZIP: 77002) to Atlanta, GA (ZIP: 30303)".
        lane_with_zips = re.search(
            r"\bfrom\s+([A-Za-z][A-Za-z .'-]{0,60}?),\s*([A-Z]{2})\s*"
            r"(?:\(\s*(?:ZIP|postal(?:\s+code)?)\s*:\s*(\d{5})(?:-\d{4})?\s*\))?\s+"
            r"to\s+([A-Za-z][A-Za-z .'-]{0,60}?),\s*([A-Z]{2})\s*"
            r"(?:\(\s*(?:ZIP|postal(?:\s+code)?)\s*:\s*(\d{5})(?:-\d{4})?\s*\))?",
            text,
            re.IGNORECASE,
        )
        if lane_with_zips:
            city_index, state_index, zip_index = (1, 2, 3) if is_origin else (4, 5, 6)
            city = cls._clean_city_name(lane_with_zips.group(city_index))
            state = lane_with_zips.group(state_index).upper()
            zip_code = lane_with_zips.group(zip_index)
            if state in US_STATES and city:
                return {
                    "street": None, "city": city, "state": state, "zip": zip_code,
                    "raw": f"{city}, {state}" + (f" {zip_code}" if zip_code else ""),
                    "snippet": lane_with_zips.group(0), "source_location": "from_to_lane",
                    "confidence": 0.99 if zip_code else 0.95,
                }

        primary_kws = [
            "origin", "pickup", "pick up", "pick", "loading", "from",
            "from_address", "origin_address", "ship from"
        ] if is_origin else [
            "destination", "delivery", "deliver", "dest", "drop",
            "to_address", "destination_address", "ship to"
        ]
        pattern_primary = "|".join(primary_kws)

        # Prefer separately labeled fields. Without this path, the broad legacy
        # multiline matcher can run past "Origin City: ..." and mistake a
        # signature such as "Thank you, MI" for the lane.
        field_prefix = (
            r"(?:origin|pickup(?:\s+location)?|pick\s*up(?:\s+location)?|loading)"
            if is_origin else
            r"(?:destination|delivery|deliver(?:y)?|drop(?:\s*off)?)"
        )
        line_prefix = r"(?im)^\s*[-*•]?\s*"
        city_match = re.search(
            line_prefix + rf"(?:{field_prefix})\s+city\s*[:=]\s*([^\r\n]+?)\s*$",
            text,
        )
        state_match = re.search(
            line_prefix + rf"(?:{field_prefix})\s+state\s*[:=]\s*([A-Za-z]{{2}})\s*$",
            text,
        )
        zip_match = re.search(
            line_prefix + rf"(?:{field_prefix})\s+(?:zip(?:\s*code)?|postal(?:\s*code)?)\s*[:=]\s*(\d{{5}})(?:-\d{{4}})?\s*$",
            text,
        )
        if city_match and state_match:
            city = cls._clean_city_name(city_match.group(1))
            state = state_match.group(1).upper()
            zip_code = zip_match.group(1) if zip_match else None
            if city and state in US_STATES:
                raw = f"{city}, {state}" + (f" {zip_code}" if zip_code else "")
                snippet = "\n".join(match.group(0).strip() for match in (city_match, state_match, zip_match) if match)
                return {
                    "street": None,
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "raw": raw,
                    "snippet": snippet,
                    "source_location": "labeled_location_fields",
                    "confidence": 0.99 if zip_code else 0.95,
                }

        # Multi-line Section Detection (common in PDF quote forms)
        # Matches: Pickup Location: ... \n City, State, ZIP: ...
        multiline_kw = r'(?:pickup|origin|loading)' if is_origin else r'(?:delivery|destination|deliver|drop)'
        multiline_p = (
            rf'(?:{multiline_kw})[\s\S]*?'
            r'(?:(?:location|address)[:\s]+([^\r\n]+))?[\r\n]+'
            r'(?:(?:city,?\s*state,?\s*zip|city)[:\s]+)?'
            # Keep city names on one line and bounded. ``\s`` here used to
            # consume the rest of an email body until it found any state code,
            # producing invalid, overlong city values (and DB insert failures).
            r"([A-Za-z][A-Za-z .'-]{0,79}?),\s*([A-Za-z]{2})\s*(\d{5})?"
        )
        multi_m = re.search(multiline_p, text, re.IGNORECASE)
        if multi_m:
            street = multi_m.group(1).strip() if multi_m.group(1) else None
            # Clean street prefix if any
            if street:
                street = re.sub(r'^(?:location|address)[:\s]+', '', street, flags=re.IGNORECASE).strip()
            city = cls._clean_city_name(multi_m.group(2))
            state = multi_m.group(3).upper().strip()
            zip_code = multi_m.group(4) if multi_m.group(4) else None
            if state in US_STATES and city:
                raw_parts = []
                if street:
                    raw_parts.append(street)
                raw_parts.append(f"{city}, {state}")
                if zip_code:
                    raw_parts.append(zip_code)
                raw = ", ".join(raw_parts)

                return {
                    "street": street,
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "raw": raw,
                    "snippet": multi_m.group(0).strip(),
                    "source_location": "multiline_location_block",
                    "confidence": 0.98
                }

        # Single-line search
        search_text = text
        if is_origin and re.search(r'\bfrom\b.*?\bto\b', text, re.IGNORECASE):
            parts = re.split(r'\s+(?:to|->|-->)\s+', text, maxsplit=1, flags=re.IGNORECASE)
            search_text = parts[0]

        regex_explicit = rf"(?:{pattern_primary})[:\s\-]+(?:([^\n\r,]{{1,200}}),\s*)?([A-Za-z][A-Za-z .'-]{{0,79}}?),\s*([A-Za-z]{{2}})\b(?:\s*(\d{{5}}))?"
        matches = list(re.finditer(regex_explicit, search_text, re.IGNORECASE))
        
        if not matches and not is_origin:
            regex_secondary = r"\bto[:\s\-]+(?:([^\n\r,]{1,200}),\s*)?([A-Za-z][A-Za-z .'-]{0,79}?),\s*([A-Za-z]{2})\b(?:\s*(\d{5}))?"
            matches = list(re.finditer(regex_secondary, text, re.IGNORECASE))

        best_candidate = None
        for m in matches:
            street = m.group(1).strip() if m.group(1) else None
            city = cls._clean_city_name(m.group(2))
            state = m.group(3).upper().strip()
            zip_code = m.group(4) if m.group(4) else None
            if state in US_STATES and city:
                raw_parts = []
                if street:
                    raw_parts.append(street)
                raw_parts.append(f"{city}, {state}")
                if zip_code:
                    raw_parts.append(zip_code)
                raw = ", ".join(raw_parts) if street else (f"{city}, {state}" + (f" {zip_code}" if zip_code else ""))

                candidate = {
                    "street": street,
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "raw": raw,
                    "snippet": m.group(0).strip(),
                    "source_location": "location_explicit_marker",
                    "confidence": 0.98 if (zip_code or street) else 0.90
                }
                if zip_code or street:
                    return candidate
                if not best_candidate:
                    best_candidate = candidate

        if best_candidate:
            return best_candidate

        # Fallback to Lane shorthand "Dallas, TX -> Chicago, IL" or "Dallas, TX to Chicago, IL"
        lane_regex = r"([A-Za-z][A-Za-z .'-]{0,79}?),\s*([A-Za-z]{2})\s*(?:->|-->|to|-)\s*([A-Za-z][A-Za-z .'-]{0,79}?),\s*([A-Za-z]{2})"
        lane_match = re.search(lane_regex, text, re.IGNORECASE)
        if lane_match:
            if is_origin:
                city = cls._clean_city_name(lane_match.group(1))
                state = lane_match.group(2).upper().strip()
            else:
                city = cls._clean_city_name(lane_match.group(3))
                state = lane_match.group(4).upper().strip()

            if state in US_STATES and city:
                return {
                    "street": None,
                    "city": city,
                    "state": state,
                    "zip": None,
                    "raw": f"{city}, {state}",
                    "snippet": lane_match.group(0).strip(),
                    "source_location": "lane_shorthand",
                    "confidence": 0.85
                }

        return {"street": None, "city": None, "state": None, "zip": None, "raw": None, "snippet": "", "source_location": "", "confidence": 0.0}

    @classmethod
    def _extract_pickup_date(cls, text: str) -> dict:
        patterns = [
            # ISO date YYYY-MM-DD or YYYY/MM/DD
            r"(?:pickup|pick up|pick|pu|shipping|ready|ship)(?:\s*date)?[:\s\w\-]*?(\d{4}[/-]\d{1,2}[/-]\d{1,2})",
            # Spelled out Month DD, YYYY (e.g. November 24, 2026)
            r"(?:pickup|pick up|pick|pu|shipping|ready|ship)(?:\s*date)?[:\s]+(?:on\s*)?([A-Za-z]{3,9}\s+[0-9]{1,2}(?:st|nd|rd|th)?(?:,?\s*[0-9]{4})?)",
            # Standard US date MM/DD/YYYY or MM-DD-YYYY
            r"(?:pickup|pick up|pick|pu|shipping|ready|ship)(?:\s*date)?[:\s]+(?:on\s*)?([0-9]{1,2}[/-][0-9]{1,2}(?:[/-][0-9]{2,4})?)",
            r"(?:ready|ships)\s+(today|tomorrow|asap|now)"
        ]
        for p in patterns:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                return {"date": cls._normalize_date(val), "window": cls._extract_time_window(text, "pickup"), "snippet": m.group(0).strip(), "confidence": 0.92}

        return {"date": None, "window": cls._extract_time_window(text, "pickup"), "snippet": "", "confidence": 0.0}

    @classmethod
    def _extract_delivery_date(cls, text: str) -> dict:
        patterns = [
            r"delivery\s+(?:is\s+)?(?:scheduled|requested|planned)\s+for\s+([A-Za-z]{3,9}\s+[0-9]{1,2}(?:st|nd|rd|th)?(?:,?\s*[0-9]{4})?)",
            # ISO date YYYY-MM-DD or YYYY/MM/DD
            r"(?:delivery|deliver|del|drop|due)(?:\s*date)?[:\s\w\-]*?(\d{4}[/-]\d{1,2}[/-]\d{1,2})",
            # Spelled out Month DD, YYYY (e.g. November 26, 2026)
            r"(?:delivery|deliver|del|drop|due)(?:\s*date)?[:\s]+(?:on\s*)?([A-Za-z]{3,9}\s+[0-9]{1,2}(?:st|nd|rd|th)?(?:,?\s*[0-9]{4})?)",
            # Standard US date MM/DD/YYYY
            r"(?:delivery|deliver|del|drop|due)(?:\s*date)?[:\s]+(?:on\s*)?([0-9]{1,2}[/-][0-9]{1,2}(?:[/-][0-9]{2,4})?)",
        ]
        for p in patterns:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                return {"date": cls._normalize_date(val), "window": cls._extract_time_window(text, "delivery"), "snippet": m.group(0).strip(), "confidence": 0.92}

        return {"date": None, "window": cls._extract_time_window(text, "delivery"), "snippet": "", "confidence": 0.0}

    @staticmethod
    def _normalize_date(value: str) -> str:
        value = re.sub(r"(?i)(\d)(st|nd|rd|th)", r"\1", value.strip())
        for fmt in ("%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y", "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                pass
        return value

    @staticmethod
    def _extract_time_window(text: str, event: str) -> Optional[str]:
        event_pattern = r"pickup|pick\s+up" if event == "pickup" else r"delivery|deliver(?:y)?"
        time = r"\d{1,2}(?::\d{2})?\s*(?:AM|PM)"
        match = re.search(
            rf"\b(?:{event_pattern})\b[^.!?\n]{{0,240}}?\b(?:between|from)\s+({time})\s+(?:and|to|-)\s+({time})",
            text, re.IGNORECASE,
        )
        if not match:
            return None
        return f"{match.group(1).upper()}–{match.group(2).upper()}"

    @classmethod
    def _extract_equipment(cls, text: str) -> dict:
        text_lower = text.lower()
        for kw, eq_type in EQUIPMENT_KEYWORDS.items():
            pattern = rf"\b{re.escape(kw)}\b"
            m = re.search(pattern, text_lower)
            if m:
                start = max(0, m.start() - 10)
                end = min(len(text), m.end() + 10)
                return {
                    "type": eq_type,
                    "snippet": text[start:end].strip(),
                    "confidence": 0.95
                }
        return {"type": None, "snippet": "", "confidence": 0.0}

    @classmethod
    def _extract_weight(cls, text: str) -> dict:
        patterns = [
            r"(?:weight|wt)[:\s]*([0-9]{1,3}(?:,[0-9]{3})*|[0-9]{2,5})\s*(?:lbs|lb|#|k\s*lbs|k\b)",
            r"\b([0-9]{1,2}(?:\.[0-9]+)?)\s*k\s*(?:lbs|lb|#)",
            r"\b([0-9]{2,3},[0-9]{3})\s*(?:lbs|lb|#)",
            r"\b([0-9]{4,5})\s*(?:lbs|lb|#)"
        ]
        for p in patterns:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                raw_num = m.group(1).replace(",", "").strip()
                try:
                    num = float(raw_num)
                    # Handle '42k' -> 42000
                    if "k" in m.group(0).lower() and num < 100:
                        num = num * 1000
                    return {
                        "lbs": num,
                        "snippet": m.group(0).strip(),
                        "confidence": 0.95
                    }
                except ValueError:
                    continue
        return {"lbs": None, "snippet": "", "confidence": 0.0}

    @classmethod
    def _extract_commodity(cls, text: str) -> dict:
        patterns = [
            r"\bshipment\s+of\s+(?:\d[\d,]*(?:\.\d+)?\s*(?:lbs?|pounds?)\s+of\s+)?([A-Za-z0-9][A-Za-z0-9 ,/&-]{2,58}?)\s+from\b",
            r"(?:commodity|cargo|product|goods|contents|freight\s*(?:description|desc|type)?)[:=]\s*([A-Za-z0-9\s,\/\-]+?)(?:\n|\.|\;|\bweight\b|\bpick\b|$)",
            r"\b(?:hauling|shipping)\s+([A-Za-z\s]+?)(?:\n|\.|\;|\bfrom\b|\bto\b|$)"
        ]
        excluded_terms = {"quote", "rfq", "rate", "request", "brokerage", "logistics"}
        for p in patterns:
            for m in re.finditer(p, text, re.IGNORECASE):
                val = m.group(1).strip()
                # Ensure the extracted value is not a header keyword
                if any(ex in val.lower() for ex in excluded_terms):
                    continue
                if 2 < len(val) < 60:
                    return {
                        "commodity": val,
                        "snippet": m.group(0).strip(),
                        "confidence": 0.90
                    }
        return {"commodity": None, "snippet": "", "confidence": 0.0}

    @classmethod
    def _extract_pallets(cls, text: str) -> dict:
        m = re.search(r"(?:number\s*of\s*pallets|pallets?|plts?|skids?)[:\s]*(\d{1,3})", text, re.IGNORECASE)
        if not m:
            m = re.search(r"(\d{1,3})\s*(?:pallets|pallet|plts|plt|skids|skid)", text, re.IGNORECASE)
        count = None
        snippet = ""
        if m:
            count = int(m.group(1))
            snippet = m.group(0)

        dim_m = re.search(
            r"(\d{1,3}(?:\.\d+)?\s*(?:ft|feet|in|inch|inches)?\s*[xX×]\s*"
            r"\d{1,3}(?:\.\d+)?\s*(?:ft|feet|in|inch|inches)?"
            r"(?:\s*[xX×]\s*\d{1,3}(?:\.\d+)?\s*(?:ft|feet|in|inch|inches)?)?"
            r"(?:\s*(?:ft|feet|in|inch|inches))?)",
            text, re.IGNORECASE,
        )
        dimensions = dim_m.group(1) if dim_m else None

        return {"count": count, "dimensions": dimensions, "snippet": snippet}

    @classmethod
    def _extract_special_requirements(cls, text: str) -> List[str]:
        # Match explicit service phrases. Broad substring searches (especially
        # "team" and "temp") misread greetings such as "Hello Freight Team"
        # and unrelated words as billable shipment requirements.
        patterns = (
            (r"\b(?:lift[ -]?gate)(?:\s+(?:service|required|needed))?\b", "Liftgate Required"),
            (r"\bpallet[ -]?jack(?:\s+(?:required|needed))?\b", "Pallet Jack Required"),
            (r"\b(?:hazmat|hazardous materials?)(?:\s+(?:handling|required|load))?\b", "Hazardous Materials (Hazmat)"),
            (r"\btarp(?:ing)?(?:\s+(?:required|needed))?\b", "Tarp Required"),
            (r"\b(?:temperature[ -]controlled|temperature control|temp[ -]controlled|temp control)\b", "Temperature Control"),
            (r"\bdriver[ -]?assist(?:ance)?\b", "Driver Assist"),
            (r"\bteam[ -]?drivers?\b", "Team Drivers"),
            (r"\bTWIC(?:\s+card)?(?:\s+(?:required|needed))?\b", "TWIC Card Required"),
            (r"\b(?:strict\s+)?appointment(?:\s+(?:required|needed|delivery|pickup|only))\b", "Strict Appointment Required"),
            (r"\bdrop[ -]?trailer\b", "Drop Trailer"),
            (r"\bsecurely loaded and protected from moisture\b", "Secure Loading; Protect From Moisture"),
        )
        found = []
        text_lower = text or ""
        for pattern, description in patterns:
            if re.search(pattern, text_lower, flags=re.IGNORECASE):
                found.append(description)
        return found
