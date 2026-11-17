import math
from app.config import settings

class QuoteService:
    # Approximate major freight city coordinates (lat, lon) for rapid mileage calculation
    CITY_COORDS = {
        ("atlanta", "ga"): (33.7490, -84.3880),
        ("chicago", "il"): (41.8781, -87.6298),
        ("dallas", "tx"): (32.7767, -96.7970),
        ("houston", "tx"): (29.7604, -95.3698),
        ("los angeles", "ca"): (34.0522, -118.2437),
        ("new york", "ny"): (40.7128, -74.0060),
        ("newark", "nj"): (40.7357, -74.1724),
        ("philadelphia", "pa"): (39.9526, -75.1652),
        ("phoenix", "az"): (33.4484, -112.0740),
        ("denver", "co"): (39.7392, -104.9903),
        ("seattle", "wa"): (47.6062, -122.3321),
        ("miami", "fl"): (25.7617, -80.1918),
        ("kansas city", "mo"): (39.0997, -94.5786),
        ("columbus", "oh"): (39.9612, -82.9988),
        ("indianapolis", "in"): (39.7684, -86.1581),
        ("memphis", "tn"): (35.1495, -90.0490),
        ("detroit", "mi"): (42.3314, -83.0458),
        ("charlotte", "nc"): (35.2271, -80.8431),
        ("salt lake city", "ut"): (40.7608, -111.8910)
    }

    @classmethod
    def estimate_mileage(cls, origin_city: str | None, origin_state: str | None,
                         dest_city: str | None, dest_state: str | None) -> int:
        """
        Calculates approximate driving road miles using Haversine distance with road circuit factor.
        """
        if not (origin_city and origin_state and dest_city and dest_state):
            return 600  # Default regional load baseline if city coordinates not mapped

        k1 = (origin_city.lower().strip(), origin_state.lower().strip())
        k2 = (dest_city.lower().strip(), dest_state.lower().strip())

        if k1 in cls.CITY_COORDS and k2 in cls.CITY_COORDS:
            lat1, lon1 = cls.CITY_COORDS[k1]
            lat2, lon2 = cls.CITY_COORDS[k2]
            
            # Great-circle distance
            dlat = math.radians(lat2 - lat1)
            dlon = math.radians(lon2 - lon1)
            a = (math.sin(dlat / 2) ** 2 +
                 math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
                 math.sin(dlon / 2) ** 2)
            c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            direct_miles = 3958.8 * c
            # Highway circuity factor ~1.18
            return max(50, int(direct_miles * 1.18))
        
        return 750  # Typical cross-state truckload baseline

    @classmethod
    def calculate_draft_quote(cls, rfq_data: dict) -> float | None:
        """
        Calculates an automated initial draft quote for the broker to review.
        """
        # If origin or destination is missing, cannot reliably calculate mileage quote
        if "origin" in rfq_data.get("missing_fields", []) or "destination" in rfq_data.get("missing_fields", []):
            return None

        origin_city = rfq_data.get("origin_city")
        origin_state = rfq_data.get("origin_state")
        dest_city = rfq_data.get("destination_city")
        dest_state = rfq_data.get("destination_state")

        miles = cls.estimate_mileage(origin_city, origin_state, dest_city, dest_state)

        # Base rate
        rate_per_mile = settings.DEFAULT_BASE_RATE_PER_MILE
        equipment = (rfq_data.get("equipment_type") or "").lower()

        if "reefer" in equipment:
            rate_per_mile += settings.REEFER_SURCHARGE_PER_MILE
        elif "flatbed" in equipment or "step deck" in equipment:
            rate_per_mile += settings.FLATBED_SURCHARGE_PER_MILE

        # Special requirements surcharges
        surcharges = 0.0
        special_reqs = rfq_data.get("special_requirements") or []
        for req in special_reqs:
            req_lower = req.lower()
            if "hazmat" in req_lower:
                surcharges += 250.0
            if "tarp" in req_lower:
                surcharges += 100.0
            if "liftgate" in req_lower:
                surcharges += 75.0

        estimated_total = round((miles * rate_per_mile) + surcharges, 2)
        # Minimum trip charge $450
        return max(450.00, estimated_total)
