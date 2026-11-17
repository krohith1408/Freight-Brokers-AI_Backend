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
        if not (origin["city"] or origin["state"] or origin["raw"]):
            missing_fields.append("origin")
        if not (destination["city"] or destination["state"] or destination["raw"]):
            missing_fields.append("destination")
        if not pickup_date["date"]:
            missing_fields.append("pickup_date")
        if not equipment["type"]:
            missing_fields.append("equipment_type")
        if not weight["lbs"]:
            missing_fields.append("weight_lbs")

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
        
        # Check non-rfq
        for term in NON_RFQ_KEYWORDS:
            if term in text_lower:
                return False, "NON_RFQ_GENERAL", 0.95, f"Matched non-RFQ term: '{term}'"

        matches = [kw for kw in RFQ_KEYWORDS if kw in text_lower]
        if len(matches) >= 2 or ("quote" in subject.lower() or "rfq" in subject.lower() or "rate" in subject.lower()):
            confidence = min(0.99, 0.70 + (len(matches) * 0.05))
            return True, "SPOT_QUOTE_REQUEST", confidence, f"Matched RFQ indicators: {', '.join(matches[:4])}"
        
        return True, "GENERAL_INQUIRY", 0.60, "Potential freight inquiry with partial markers"

    @classmethod
    def _extract_customer_info(cls, doc: dict, evidence_map: dict) -> dict:
        email = doc.get("sender_email")
        name = doc.get("sender_name")
        full_text = doc.get("full_text", "")
        
        # Search for email in body if missing from header
        if not email:
            email_match = re.search(r'[\w\.-]+@[\w\.-]+\.\w+', full_text)
            if email_match:
                email = email_match.group(0)
                evidence_map["customer_email"] = {
                    "value": email,
                    "evidence_snippet": email_match.group(0),
                    "source_location": "body_text",
                    "confidence": 0.90
                }
        else:
            evidence_map["customer_email"] = {
                "value": email,
                "evidence_snippet": f"From header: {email}",
                "source_location": "email_header",
                "confidence": 0.99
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

        # Extract Company from signature or email domain
        company = None
        comp_match = re.search(
            r'\n([A-Z][A-Za-z0-9\s,&]+(?:\s+(?:Inc\.?|LLC|Corp\.?|Corporation|Company|Logistics|Supply Chain|Freight|Services)))\b',
            full_text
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

        if name:
            evidence_map["customer_name"] = {
                "value": name,
                "evidence_snippet": f"From header: {name}",
                "source_location": "email_header",
                "confidence": 0.95
            }
        else:
            # Try to extract name from signature pattern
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
        Extracts origin or destination: City, State, Zip, snippet.
        Prioritizes explicit labels (e.g. Origin:, Destination:) and zip-bearing candidates.
        """
        primary_kws = ["origin", "pickup", "pick up", "pick", "loading", "from"] if is_origin else ["destination", "delivery", "deliver", "dest", "drop"]
        pattern_primary = "|".join(primary_kws)

        regex_explicit = rf"(?:{pattern_primary})[:\s\-]+([A-Za-z\s\.]+),\s*([A-Za-z]{{2}})\b(?:\s*(\d{{5}}))?"
        matches = list(re.finditer(regex_explicit, text, re.IGNORECASE))
        
        # If no explicit matches, check secondary connector keywords like "to"
        if not matches and not is_origin:
            regex_secondary = r"\bto[:\s\-]+([A-Za-z\s\.]+),\s*([A-Za-z]{2})\b(?:\s*(\d{5}))?"
            matches = list(re.finditer(regex_secondary, text, re.IGNORECASE))

        # Check matches - prefer ones with valid US state and zip code
        best_candidate = None
        for m in matches:
            city = cls._clean_city_name(m.group(1))
            state = m.group(2).upper().strip()
            zip_code = m.group(3) if m.group(3) else None
            if state in US_STATES and city:
                raw = f"{city}, {state}" + (f" {zip_code}" if zip_code else "")
                candidate = {
                    "city": city,
                    "state": state,
                    "zip": zip_code,
                    "raw": raw,
                    "snippet": m.group(0).strip(),
                    "source_location": "location_explicit_marker",
                    "confidence": 0.98 if zip_code else 0.90
                }
                if zip_code:
                    return candidate
                if not best_candidate:
                    best_candidate = candidate

        if best_candidate:
            return best_candidate

        # Fallback to Lane shorthand "Dallas, TX -> Chicago, IL" or "Dallas, TX to Chicago, IL"
        lane_regex = r"([A-Za-z\s\.]+?),\s*([A-Za-z]{2})\s*(?:->|-->|to|-)\s*([A-Za-z\s\.]+?),\s*([A-Za-z]{2})"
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
                    "city": city,
                    "state": state,
                    "zip": None,
                    "raw": f"{city}, {state}",
                    "snippet": lane_match.group(0).strip(),
                    "source_location": "lane_shorthand",
                    "confidence": 0.85
                }

        return {"city": None, "state": None, "zip": None, "raw": None, "snippet": "", "source_location": "", "confidence": 0.0}

    @classmethod
    def _extract_pickup_date(cls, text: str) -> dict:
        patterns = [
            r"(?:pickup|pick up|pick|pu|shipping|date|ready|ship)[:\s]+(?:on\s*)?([0-9]{1,2}[/-][0-9]{1,2}(?:[/-][0-9]{2,4})?)",
            r"(?:pickup|pick up|pick|pu)[:\s]+(?:on\s*)?([A-Za-z]{3,9}\s+[0-9]{1,2}(?:st|nd|rd|th)?(?:,?\s*[0-9]{4})?)",
            r"(?:ready|ships)\s+(today|tomorrow|asap|now)"
        ]
        for p in patterns:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                return {"date": val, "snippet": m.group(0).strip(), "confidence": 0.90}

        # Generic date pattern after "pickup"
        gen_m = re.search(r"(?:pickup|pu)[\s\w]*?(\d{4}-\d{2}-\d{2})", text, re.IGNORECASE)
        if gen_m:
            return {"date": gen_m.group(1), "snippet": gen_m.group(0), "confidence": 0.92}

        return {"date": None, "snippet": "", "confidence": 0.0}

    @classmethod
    def _extract_delivery_date(cls, text: str) -> dict:
        patterns = [
            r"(?:delivery|deliver|del|drop|due)[:\s]+(?:on\s*)?([0-9]{1,2}[/-][0-9]{1,2}(?:[/-][0-9]{2,4})?)",
            r"(?:delivery|deliver|del|drop)[:\s]+(?:on\s*)?([A-Za-z]{3,9}\s+[0-9]{1,2}(?:st|nd|rd|th)?(?:,?\s*[0-9]{4})?)",
        ]
        for p in patterns:
            m = re.search(p, text, re.IGNORECASE)
            if m:
                val = m.group(1).strip()
                return {"date": val, "snippet": m.group(0).strip(), "confidence": 0.90}

        return {"date": None, "snippet": "", "confidence": 0.0}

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
        m = re.search(r"(\d{1,3})\s*(?:pallets|pallet|plts|plt|skids|skid)", text, re.IGNORECASE)
        count = None
        snippet = ""
        if m:
            count = int(m.group(1))
            snippet = m.group(0)

        dim_m = re.search(r"(\d{2}\s*[xX]\s*\d{2}(?:\s*[xX]\s*\d{2})?)", text)
        dimensions = dim_m.group(1) if dim_m else None

        return {"count": count, "dimensions": dimensions, "snippet": snippet}

    @classmethod
    def _extract_special_requirements(cls, text: str) -> List[str]:
        special_keywords = {
            "liftgate": "Liftgate Required",
            "pallet jack": "Pallet Jack Required",
            "hazmat": "Hazardous Materials (Hazmat)",
            "tarp": "Tarp Required",
            "temp": "Temperature Control",
            "driver assist": "Driver Assist",
            "team": "Team Drivers",
            "twic": "TWIC Card Required",
            "appointment": "Strict Appointment Required",
            "drop trailer": "Drop Trailer"
        }
        found = []
        text_lower = text.lower()
        for kw, desc in special_keywords.items():
            if kw in text_lower:
                found.append(desc)
        return found
