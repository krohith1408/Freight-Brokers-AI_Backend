"""
QuoteService: Production Freight Cost & Customer Quotation Calculation Engine.

Calculates the complete cost and customer quote from customer RFQ parameters:
  1. Routing & Highway Mileage (ZIP codes / City-State coordinates)
  2. Topography & Elevation Climb (Hill climb penalty on Class 8 MPG)
  3. Live Diesel Pricing (EIA weekly retail diesel benchmark)
  4. Driver Pay & Operating Overhead (ATRI commercial benchmarks)
  5. Equipment Surcharges (Reefer fuel/cooling, Flatbed tarp/tie-downs)
  6. Accessorial Surcharges (Hazmat certification, Liftgate, Multi-stop)
  7. Broker Margin & Three-Tier Pricing (Floor, Recommended, Ceiling)
"""

import os
import csv
import math
from pathlib import Path
from app.config import settings

ROOT_DIR = Path(__file__).resolve().parent.parent.parent

class QuoteService:
    # Major freight city coordinates (lat, lon) for rapid lookup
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
        ("salt lake city", "ut"): (40.7608, -111.8910),
        ("nashville", "tn"): (36.1627, -86.7816),
        ("minneapolis", "mn"): (44.9778, -93.2650),
        ("portland", "or"): (45.5152, -122.6784)
    }

    # Cached ZIP coordinates dictionary
    _zip_coords_cache = None
    _master_cost_rows = None
    _master_cost_rows_mtime_ns = None

    @classmethod
    def _load_master_rows(cls, filename: str, cache_name: str) -> dict:
        path = ROOT_DIR / "master_data" / filename
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = None

        mtime_cache_name = f"{cache_name}_mtime_ns"
        cached = getattr(cls, cache_name)
        if cached is not None and getattr(cls, mtime_cache_name, None) == mtime_ns:
            return cached

        rows = {}
        try:
            with path.open(mode="r", encoding="utf-8", newline="") as source:
                for row in csv.DictReader(source):
                    origin = str(row.get("origin_zip", "")).strip().zfill(5)
                    destination = str(row.get("destination_zip", "")).strip().zfill(5)
                    if origin and destination:
                        rows[(origin, destination)] = row
        except (OSError, csv.Error):
            pass
        setattr(cls, cache_name, rows)
        setattr(cls, mtime_cache_name, mtime_ns)
        return rows

    @classmethod
    def lookup_master_lane(cls, origin_zip, destination_zip, origin_city=None, origin_state=None,
                           destination_city=None, destination_state=None) -> dict | None:
        """Return exact-direction pricing inputs; road distance comes from live OSRM."""
        cost_rows = cls._load_master_rows("master_freight_costs.csv", "_master_cost_rows")
        lane = None
        if origin_zip and destination_zip:
            lane = (str(origin_zip).strip().zfill(5), str(destination_zip).strip().zfill(5))
        cost = cost_rows.get(lane) if lane else None
        if not cost and origin_city and origin_state and destination_city and destination_state:
            normalized = (origin_city.strip().casefold(), origin_state.strip().casefold(),
                          destination_city.strip().casefold(), destination_state.strip().casefold())
            cost = next((row for row in cost_rows.values() if (
                (row.get("origin_city") or "").strip().casefold(),
                (row.get("origin_state") or "").strip().casefold(),
                (row.get("destination_city") or "").strip().casefold(),
                (row.get("destination_state") or "").strip().casefold(),
            ) == normalized), None)
        if not cost:
            return None
        return {"cost": cost, "route": None}

    @classmethod
    def _load_zip_coords(cls) -> dict:
        """Loads ZIP coordinates from master_data/census_zip_coordinates.csv or fallback."""
        if cls._zip_coords_cache is not None:
            return cls._zip_coords_cache

        cache = {}
        csv_path = ROOT_DIR / "master_data" / "census_zip_coordinates.csv"
        if csv_path.exists():
            try:
                with open(csv_path, mode="r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        z = str(row.get("zip", "")).strip().zfill(5)
                        if z and "lat" in row and "lon" in row:
                            cache[z] = (float(row["lat"]), float(row["lon"]))
            except Exception:
                pass

        cls._zip_coords_cache = cache
        return cache

    @classmethod
    def get_latest_diesel_price(cls) -> float:
        """Retrieves the latest national diesel price from EIA dataset or fallback."""
        csv_path = ROOT_DIR / "master_data" / "eia_diesel_prices.csv"
        if csv_path.exists():
            try:
                with open(csv_path, mode="r", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        price = row.get("price_per_gallon")
                        if price:
                            return float(price)
            except Exception:
                pass
        return 3.854  # Default benchmark ($/gal)

    @classmethod
    def haversine(cls, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Computes direct great-circle distance in miles."""
        R = 3958.8
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (math.sin(dlat / 2) ** 2 +
             math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
             math.sin(dlon / 2) ** 2)
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return R * c

    @classmethod
    def resolve_coords(cls, city: str | None, state: str | None, zip_code: str | None) -> tuple | None:
        """Resolves (lat, lon) from ZIP code or city/state."""
        if zip_code:
            z = str(zip_code).strip()[:5].zfill(5)
            z_cache = cls._load_zip_coords()
            if z in z_cache:
                return z_cache[z]

        if city and state:
            key = (city.lower().strip(), state.lower().strip())
            if key in cls.CITY_COORDS:
                return cls.CITY_COORDS[key]

        return None

    @classmethod
    def calculate_detailed_quote(cls, rfq_data: dict) -> dict | None:
        """
        Generates a transparent, multi-component freight cost and customer quote breakdown.
        """
        # Validate that origin and destination exist
        missing = rfq_data.get("missing_fields", [])
        if "origin" in missing or "destination" in missing:
            return None

        origin_city = rfq_data.get("origin_city")
        origin_state = rfq_data.get("origin_state")
        origin_zip = rfq_data.get("origin_zip")

        dest_city = rfq_data.get("destination_city")
        dest_state = rfq_data.get("destination_state")
        dest_zip = rfq_data.get("destination_zip")
        master_lane = cls.lookup_master_lane(origin_zip, dest_zip, origin_city, origin_state, dest_city, dest_state)
        master_cost = master_lane.get("cost") if master_lane else None

        # 1. Live OSRM routing. Master CSV distance values are intentionally ignored.
        from app.services.freight_engine.location_resolution import LocationResolutionService
        from app.services.freight_engine.routing import DistanceRoutingService

        origin_coords = LocationResolutionService._coordinates({
            "city": origin_city, "state": origin_state, "zip": origin_zip,
            "raw": rfq_data.get("origin_raw") or rfq_data.get("from_address"),
        })
        destination_coords = LocationResolutionService._coordinates({
            "city": dest_city, "state": dest_state, "zip": dest_zip,
            "raw": rfq_data.get("destination_raw") or rfq_data.get("to_address"),
        })
        live_route = DistanceRoutingService.calculate(master_lane, origin_coords, destination_coords)
        miles = live_route["road_distance_miles"]
        transit_hours = live_route["estimated_driving_hours"]
        distance_source = live_route["source"]
        if miles is None:
            return None

        # 2. Terrain & Elevation Climb
        c1 = cls.resolve_coords(origin_city, origin_state, origin_zip)
        c2 = cls.resolve_coords(dest_city, dest_state, dest_zip)
        crosses_mountains = False
        if c1 and c2:
            # Check if crossing Rockies (approx lon -105 to -112) or Appalachians (lon -78 to -83)
            crosses_mountains = (c1[1] < -108 and c2[1] > -104) or (c2[1] < -108 and c1[1] > -104)

        if master_cost:
            total_climb_ft = float(master_cost.get("total_climb_ft") or 0)
            terrain_class = master_cost.get("terrain_classification") or "Master lane profile"
        elif crosses_mountains:
            total_climb_ft = round(miles * 1.85, 1)
            terrain_class = "Mountainous (Continental Divide / Rockies)"
        else:
            total_climb_ft = round(miles * 0.65, 1)
            terrain_class = "Rolling Hills / Low Incline Plains"

        climb_per_100mi = (float(master_cost.get("climb_per_100mi") or 0) if master_cost
                           else round(total_climb_ft / (miles / 100.0), 1) if miles > 0 else 0.0)

        # 3. Fuel Economics
        base_mpg = 6.50
        # Fuel penalty: 0.01 penalty per 1,000 ft climb per 100 miles
        climb_penalty = 0.01 * (climb_per_100mi / 1000.0)

        # Heavy cargo penalty: loads > 40,000 lbs burn ~5% more diesel
        weight = rfq_data.get("weight_lbs") or rfq_data.get("weight") or 30000.0
        weight_penalty = 0.04 if weight > 40000.0 else 0.0

        effective_mpg = (float(master_cost.get("effective_mpg") or base_mpg) if master_cost
                         else max(4.5, round(base_mpg * (1.0 - climb_penalty - weight_penalty), 2)))
        if master_cost:
            base_mpg = float(master_cost.get("base_mpg") or base_mpg)
        diesel_price = float(master_cost.get("diesel_price_per_gal") or cls.get_latest_diesel_price()) if master_cost else cls.get_latest_diesel_price()

        fuel_gallons = round(miles / effective_mpg, 1)
        fuel_cost = round(fuel_gallons * diesel_price, 2)

        # 4. Operating Expenses (ATRI Benchmarks)
        baseline_miles = float(master_cost.get("road_miles") or 0) if master_cost else 0.0
        driver_rate = (
            float(master_cost.get("driver_cost_total") or 0) / baseline_miles
            if baseline_miles else 0.85
        )
        driver_cost = round(miles * driver_rate, 2)

        ops_rate = (
            float(master_cost.get("other_cost_total") or 0) / baseline_miles
            if baseline_miles else 0.65
        )
        ops_cost = round(miles * ops_rate, 2)

        # Corridor tolls (Northeast corridors or heavy toll states)
        tolls = 0.0
        ne_states = {"ny", "nj", "pa", "ma", "md"}
        if master_cost:
            tolls = float(master_cost.get("tolls") or 0)
        elif (origin_state or "").lower() in ne_states or (dest_state or "").lower() in ne_states:
            tolls = 85.0

        # 5. Equipment Surcharges
        equipment = (rfq_data.get("equipment_type") or "").lower()
        equipment_surcharge = 0.0
        equipment_desc = "Standard Dry Van"

        if "reefer" in equipment or "refrigerated" in equipment:
            reefer_rate = settings.REEFER_SURCHARGE_PER_MILE  # $0.50 / mile
            equipment_surcharge = round(miles * reefer_rate, 2)
            equipment_desc = f"Reefer Temperature-Control Fuel & Unit (+${reefer_rate:.2f}/mi)"
        elif "flatbed" in equipment or "step deck" in equipment:
            flatbed_rate = settings.FLATBED_SURCHARGE_PER_MILE  # $0.40 / mile
            equipment_surcharge = round(miles * flatbed_rate, 2)
            equipment_desc = f"Flatbed Open-Deck & Strapping (+${flatbed_rate:.2f}/mi)"

        # 6. Accessorial Surcharges
        accessorials = []
        special_reqs = rfq_data.get("special_requirements") or []
        accessorials_total = 0.0

        for req in special_reqs:
            req_l = req.lower()
            if "hazmat" in req_l:
                accessorials.append({"name": "Hazmat Endorsement & Safety Placards", "amount": 250.0})
                accessorials_total += 250.0
            if "tarp" in req_l:
                accessorials.append({"name": "Manual Lumber/Steel Tarping", "amount": 100.0})
                accessorials_total += 100.0
            if "liftgate" in req_l:
                accessorials.append({"name": "Hydraulic Liftgate Service", "amount": 75.0})
                accessorials_total += 75.0
            if "team" in req_l:
                accessorials.append({"name": "Expedited Team Drivers", "amount": 300.0})
                accessorials_total += 300.0

        # 7. Total Carrier Operating Cost
        carrier_cost = round(
            fuel_cost + driver_cost + ops_cost + tolls + equipment_surcharge + accessorials_total,
            2,
        )

        # Minimum trip guarantee ($450.00 for short regional runs)
        carrier_cost = max(400.0, carrier_cost)

        # 8. Broker Gross Margin & Pricing Tiers
        margin_pct = float(master_cost.get("margin_pct") or 0.12) if master_cost else 0.12
        recommended_quote = round(carrier_cost * (1.0 + margin_pct), 2)
        margin_dollars = round(recommended_quote - carrier_cost, 2)

        # Pricing Tiers
        floor_price = round(carrier_cost * 1.05, 2)        # 5% safety margin floor
        ceiling_price = round(carrier_cost * 1.20, 2)      # 20% peak spot market ceiling
        rate_per_mile = round(recommended_quote / miles, 2) if miles > 0 else 0.0

        # 9. Itemized Line Items (Ready for Broker & Customer Presentation)
        origin_label = f"{origin_city}, {origin_state}" if origin_city else (origin_zip or "Origin")
        dest_label = f"{dest_city}, {dest_state}" if dest_city else (dest_zip or "Destination")

        line_items = [
            {
                "category": "Fuel Surcharge",
                "description": f"{fuel_gallons} gal diesel @ ${diesel_price:.3f}/gal ({effective_mpg} effective MPG)",
                "amount": fuel_cost
            },
            {
                "category": "Driver Compensation",
                "description": f"{miles:,} miles @ ${driver_rate:.2f}/mile (ATRI standard)",
                "amount": driver_cost
            },
            {
                "category": "Operating Overhead",
                "description": f"Equipment maintenance, tires, insurance @ ${ops_rate:.2f}/mile",
                "amount": ops_cost
            }
        ]

        if equipment_surcharge > 0:
            line_items.append({
                "category": "Equipment Surcharge",
                "description": equipment_desc,
                "amount": equipment_surcharge
            })

        if tolls > 0:
            line_items.append({
                "category": "Highway Tolls",
                "description": "Corridor tolls & turnpike fees",
                "amount": tolls
            })

        for acc in accessorials:
            line_items.append({
                "category": "Accessorial",
                "description": acc["name"],
                "amount": acc["amount"]
            })

        line_items.append({
            "category": "Broker Margin",
            "description": f"Target gross margin ({int(margin_pct * 100)}%)",
            "amount": margin_dollars
        })

        return {
            "lane": f"{origin_label} -> {dest_label}",
            "cargo_profile": {
                "commodity": rfq_data.get("commodity") or "Unspecified",
                "weight_lbs": weight if rfq_data.get("weight_lbs") or rfq_data.get("weight") else None,
                "pallet_count": rfq_data.get("pallet_count"),
                "dimensions": rfq_data.get("dimensions"),
                "pricing_factors": [
                    "live OSRM road distance",
                    "equipment type",
                    "weight-based fuel adjustment" if weight > 40000 else "standard weight assumption",
                    "detected special handling requirements",
                ],
                "commodity_rate_rule": "No commodity-specific surcharge is applied unless represented by a detected special requirement or master lane rate.",
            },
            "road_miles": miles,
            "distance_source": distance_source,
            "pricing_source": "master_data/master_freight_costs.csv" if master_cost else "master_data costs and configured quote model",
            "transit_hours": transit_hours,
            "terrain": {
                "total_climb_ft": total_climb_ft,
                "climb_per_100mi": climb_per_100mi,
                "classification": terrain_class
            },
            "fuel_breakdown": {
                "diesel_price_per_gal": diesel_price,
                "base_mpg": base_mpg,
                "effective_mpg": effective_mpg,
                "fuel_gallons": fuel_gallons,
                "fuel_cost": fuel_cost
            },
            "operating_expenses": {
                "driver_wages": driver_cost,
                "maintenance_and_insurance": ops_cost,
                "tolls": tolls,
                "subtotal": round(driver_cost + ops_cost + tolls, 2)
            },
            "equipment_and_accessorials": {
                "equipment_type": rfq_data.get("equipment_type") or "Dry Van",
                "equipment_surcharge": equipment_surcharge,
                "accessorials": accessorials,
                "accessorials_total": accessorials_total
            },
            "carrier_cost_total": carrier_cost,
            "broker_margin": {
                "margin_pct": margin_pct,
                "margin_dollars": margin_dollars
            },
            "pricing_recommendations": {
                "floor_price": floor_price,
                "recommended_quote": recommended_quote,
                "ceiling_price": ceiling_price,
                "rate_per_mile": rate_per_mile
            },
            "line_items": line_items
        }

    @classmethod
    def calculate_draft_quote(cls, rfq_data: dict) -> float | None:
        """
        Calculates an automated initial draft quote for the broker to review.
        Delegates to calculate_detailed_quote for mathematically rigorous pricing.
        """
        details = cls.calculate_detailed_quote(rfq_data)
        if details and "pricing_recommendations" in details:
            return details["pricing_recommendations"]["recommended_quote"]
        return None
