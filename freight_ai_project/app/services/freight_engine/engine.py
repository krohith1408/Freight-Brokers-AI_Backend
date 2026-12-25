from datetime import datetime, timezone
from decimal import Decimal

from app.services.freight_engine.location_resolution import LocationResolutionService
from app.services.freight_engine.pricing import PricingService, money
from app.services.freight_engine.routing import DistanceRoutingService
from app.services.freight_engine.terrain import TerrainAnalysisService
from app.services.freight_engine.vehicle import VehicleCostService
from app.services.quote_service import QuoteService


def _json_numbers(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {key: _json_numbers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_numbers(item) for item in value]
    return value


def _location_text(location):
    parts = [location.get("city"), location.get("state"), location.get("zip")]
    return ", ".join(str(part) for part in parts if part) or location.get("raw")


def _benchmark_lane_cost(origin_coords, destination_coords, lane_miles=None):
    """Build a review-only lane estimate from persisted master lane unit costs."""
    if not origin_coords or not destination_coords or lane_miles is None:
        return None
    rows = list(QuoteService._load_master_rows(
        "master_freight_costs.csv", "_master_cost_rows"
    ).values())
    if not rows:
        return None

    miles = float(lane_miles)

    def median_per_mile(field):
        rates = []
        for row in rows:
            try:
                row_miles = float(row.get("road_miles") or 0)
                value = float(row.get(field) or 0)
                if row_miles > 0 and value >= 0:
                    rates.append(value / row_miles)
            except (TypeError, ValueError):
                continue
        if not rates:
            return None
        rates.sort()
        mid = len(rates) // 2
        return rates[mid] if len(rates) % 2 else (rates[mid - 1] + rates[mid]) / 2

    def median_value(field, default=None):
        values = []
        for row in rows:
            try:
                value = float(row.get(field) or 0)
                if value > 0:
                    values.append(value)
            except (TypeError, ValueError):
                continue
        if not values:
            return default
        values.sort()
        mid = len(values) // 2
        return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2

    diesel = QuoteService.get_latest_diesel_price()
    mpg = median_value("effective_mpg", 6.5)
    fuel_cost = miles / mpg * diesel
    driver_cost = miles * (median_per_mile("driver_cost_total") or 0)
    other_cost = miles * (median_per_mile("other_cost_total") or 0)
    tolls = miles * (median_per_mile("tolls") or 0)
    carrier_cost = fuel_cost + driver_cost + other_cost + tolls
    return {
        "miles": round(miles, 2),
        "transit_hours": round(miles / 52.0, 2),
        "cost": {
            "road_miles": round(miles, 2),
            "transit_hours": round(miles / 52.0, 2),
            "fuel_cost": round(fuel_cost, 2),
            "diesel_price_per_gal": diesel,
            "effective_mpg": mpg,
            "fuel_gallons": round(miles / mpg, 2),
            "driver_cost_total": round(driver_cost, 2),
            "other_cost_total": round(other_cost, 2),
            "tolls": round(tolls, 2),
            "carrier_cost_est": round(carrier_cost, 2),
            "margin_pct": median_value("margin_pct", 0.12),
            "sources": "master_data/master_freight_costs.csv; master_data/eia_diesel_prices.csv; census ZIP coordinates",
        },
        "route": None,
    }


class FreightQuotationEngine:
    """Calculate exact-lane prices or reviewable estimates from persisted master data."""

    VERSION = "1.2.0"

    @classmethod
    def calculate(cls, rfq, imported_rate: dict | None = None) -> dict:
        keys = (
            "id", "customer_name", "customer_email", "customer_company", "customer_phone",
            "from_address", "to_address", "origin_city", "origin_state", "origin_zip", "origin_raw",
            "destination_city", "destination_state", "destination_zip", "destination_raw",
            "pickup_date", "pickup_time_window", "delivery_date", "delivery_time_window",
            "equipment_type", "item_transport", "commodity", "weight_lbs", "weight",
            "pallet_count", "dimensions", "special_requirements", "missing_fields", "evidence_map",
        )
        source = rfq if isinstance(rfq, dict) else {key: getattr(rfq, key, None) for key in keys}
        source["weight_lbs"] = source.get("weight_lbs") or source.get("weight")
        source["commodity"] = source.get("commodity") or source.get("item_transport")

        resolved = LocationResolutionService.resolve(source)
        master_lane = resolved["master_lane"] or {}
        master_cost = master_lane.get("cost") or {}
        route = DistanceRoutingService.calculate(
            master_lane, resolved["origin_coordinates"], resolved["destination_coordinates"],
        )
        benchmark_lane = None
        if not master_cost:
            benchmark_lane = _benchmark_lane_cost(
                resolved["origin_coordinates"], resolved["destination_coordinates"],
                route.get("road_distance_miles"),
            )
            if benchmark_lane:
                master_cost = benchmark_lane["cost"]
                master_lane = {**master_lane, "cost": master_cost}
        terrain = TerrainAnalysisService.analyze(master_cost or None)
        miles = money(route.get("road_distance_miles"))
        weight_val = source.get("weight_lbs") if source.get("weight_lbs") is not None else source.get("weight")
        requested_equipment = source.get("equipment_type")
        vehicle_selection_source = "RFQ_SPECIFIED" if requested_equipment else None
        vehicle_selection_reason = None
        if not requested_equipment:
            recommended_vehicle = VehicleCostService.recommend_vehicle_for_material(
                commodity=source.get("commodity"),
                item_transport=source.get("item_transport"),
                special_requirements=source.get("special_requirements") or [],
                weight_lbs=weight_val,
                pallet_count=source.get("pallet_count"),
                pickup_date=source.get("pickup_date"),
                delivery_date=source.get("delivery_date"),
                pickup_time_window=source.get("pickup_time_window"),
                delivery_time_window=source.get("delivery_time_window"),
            )
            if recommended_vehicle:
                requested_equipment = recommended_vehicle["vehicle_name"]
                vehicle_selection_source = recommended_vehicle["selection_source"]
                vehicle_selection_reason = recommended_vehicle["reason"]

        vehicle = VehicleCostService.calculate(
            requested_equipment,
            miles,
            weight_lbs=weight_val,
        )
        pricing_cost = dict(master_cost) if master_cost else None
        if imported_rate is not None:
            pricing_cost = dict(pricing_cost or {})
            pricing_cost["carrier_cost_est"] = float(imported_rate["carrier_cost"])
            pricing_cost["customer_price_est"] = float(imported_rate["customer_rate"])
            pricing_cost["road_miles"] = float(miles) if miles is not None else pricing_cost.get("road_miles")
            if float(imported_rate["carrier_cost"]) > 0:
                pricing_cost["margin_pct"] = round(
                    (float(imported_rate["customer_rate"]) - float(imported_rate["carrier_cost"]))
                    / float(imported_rate["carrier_cost"]),
                    4,
                )
        elif pricing_cost is not None:
            base_miles = float(pricing_cost.get("road_miles") or 0)
            if miles is not None and base_miles > 0:
                scale = float(miles) / base_miles
                for field in (
                    "fuel_gallons", "fuel_cost", "driver_cost_total", "other_cost_total",
                    "carrier_cost_est", "customer_price_est", "margin_amount",
                ):
                    if pricing_cost.get(field) not in (None, ""):
                        pricing_cost[field] = float(pricing_cost[field]) * scale
            pricing_cost["road_miles"] = float(miles) if miles is not None else None
        pricing = PricingService.calculate(pricing_cost, vehicle, source.get("special_requirements") or [])

        missing = list(resolved["missing_inputs"])
        if benchmark_lane or imported_rate is not None:
            missing = [item for item in missing if item != "exact_master_lane_rate"]
        if vehicle["normalized_equipment"] == "UNKNOWN":
            missing.append("supported_equipment_type")
        if source.get("weight_lbs") is None:
            missing.append("weight_lbs")
        if imported_rate is None:
            if master_cost.get("fuel_cost") in (None, "") or master_cost.get("diesel_price_per_gal") in (None, ""):
                missing.append("master_lane_fuel_cost")
            if not master_cost.get("carrier_cost_est"):
                missing.append("master_lane_carrier_cost")
        if not route.get("road_distance_miles"):
            missing.append("road_route")
        if pricing["unpriced_accessorials"]:
            missing.append("pricing_rule_for_special_requirements")
        missing = list(dict.fromkeys(missing))

        sources = str(master_cost.get("sources") or "")
        fuel_verified = (imported_rate is not None) or bool(master_cost.get("diesel_price_per_gal") and "eia" in sources.casefold())
        route_verified = route.get("route_status") == "CALCULATED"
        data_warnings = [
            "Truck-specific height, bridge, and weight restrictions are not checked by the available route data.",
            "Toll data has no toll-provider provenance in the current master dataset.",
        ]
        if not vehicle.get("capacity_verified"):
            data_warnings.append("Vehicle payload capacity is unavailable because no vehicle capacity master is configured.")
        elif vehicle.get("capacity_status") == "OVER_CAPACITY":
            data_warnings.append(
                f"Shipment weight ({vehicle.get('weight_lbs')} lbs) exceeds the maximum payload "
                f"({vehicle.get('maximum_payload_lbs')} lbs) for {vehicle.get('vehicle_name') or vehicle.get('normalized_equipment')}."
            )
        if not route_verified:
            data_warnings.append("OSRM did not return a road route; master-data distances and straight-line estimates are not used.")
        if benchmark_lane:
            data_warnings.append("No exact lane cost record was found; costs use per-mile benchmarks from available master data and require broker review.")
        if not fuel_verified:
            data_warnings.append("The exact lane does not contain an EIA-sourced diesel price.")
        if pricing["unpriced_accessorials"]:
            data_warnings.append("Special requirements are present but no persisted pricing rule exists for them.")
        if pricing["estimated_accessorials"]:
            data_warnings.append("Requested accessorials use configured estimate rates and are included in the customer quote.")
        calculation_blockers = [item for item in missing if item != "exact_master_lane_rate"]
        if calculation_blockers:
            data_warnings.append("The calculation is incomplete until missing inputs or lane pricing are reviewed.")

        cost_breakdown = {
            "fuel_cost": money(master_cost.get("fuel_cost")),
            "driver_cost": money(master_cost.get("driver_cost_total")),
            # Persisted lane data combines maintenance, tires, insurance, and other operations.
            "maintenance_cost": None,
            "other_operating_costs": money(master_cost.get("other_cost_total")),
            "toll_cost": money(master_cost.get("tolls")),
            "terrain_adjustment": None,
            "equipment_cost": pricing["equipment_cost"],
            "accessorial_charges": pricing["accessorial_charges"],
            "operational_overhead": None,
            "carrier_cost_total": pricing["total_operating_cost"],
        }
        line_items = []
        for label, key, source_label in (
            ("Fuel", "fuel_cost", "master lane fuel calculation"),
            ("Driver", "driver_cost", "master lane driver cost"),
            ("Other operating costs", "other_operating_costs", "combined master lane operating cost"),
            ("Tolls", "toll_cost", "master lane value; toll provider not verified"),
            ("Equipment", "equipment_cost", vehicle.get("rate_source")),
        ):
            if cost_breakdown[key] is not None:
                line_items.append({"name": label, "amount": cost_breakdown[key], "currency": "USD", "source": source_label})
        if pricing["unpriced_accessorials"]:
            line_items.append({"name": "Unpriced special requirements", "amount": None, "currency": "USD", "source": "RFQ; no configured rule"})
        for item in pricing["estimated_accessorials"]:
            line_items.append({
                "name": item["name"], "amount": item["amount"], "currency": "USD",
                "source": f"estimate for RFQ requirement: {item['requirement']}", "estimated": True,
            })

        last_updated = (master_cost.get("last_updated") or "")[:10] or None
        result = {
            "rfq_id": str(source.get("id") or ""),
            "status": "INCOMPLETE" if calculation_blockers or not route_verified or pricing.get("recommended_quote") is None else "CALCULATED_WITH_WARNINGS",
            "customer": {
                "name": source.get("customer_name"), "email": source.get("customer_email"),
                "company": source.get("customer_company"), "phone": source.get("customer_phone"),
            },
            "shipment": {
                "origin": source.get("origin_raw") or source.get("from_address") or _location_text(resolved["origin"]),
                "destination": source.get("destination_raw") or source.get("to_address") or _location_text(resolved["destination"]),
                "pickup_date": source.get("pickup_date"), "pickup_time_window": source.get("pickup_time_window"),
                "delivery_date": source.get("delivery_date"), "delivery_time_window": source.get("delivery_time_window"),
                "weight_lbs": source.get("weight_lbs"), "equipment_type": vehicle.get("equipment_type") or source.get("equipment_type"),
                "normalized_equipment": vehicle["normalized_equipment"],
                "vehicle_selection_source": vehicle_selection_source,
                "vehicle_selection_reason": vehicle_selection_reason,
                "commodity": source.get("commodity"),
                "pallet_count": source.get("pallet_count"), "dimensions": source.get("dimensions"),
                "transport_mode": "ROAD",
            },
            "route": {**route, "terrain": terrain},
            "cost_breakdown": cost_breakdown,
            "line_items": line_items,
            "total_operating_cost": pricing["total_operating_cost"],
            "pricing": {
                "pricing_method": pricing["pricing_method"],
                "pricing_basis": "IMPORTED_RATE_HISTORY" if imported_rate is not None else ("MASTER_DATA_BENCHMARK" if benchmark_lane else "EXACT_MASTER_LANE"),
                "contains_estimates": bool(benchmark_lane or pricing["estimated_accessorials"]),
                "markup_percent": pricing["markup_percent"],
                "profit_amount": pricing["profit_amount"],
                "recommended_quote": pricing["recommended_quote"],
                "quote_amount": pricing["recommended_quote"],
                "rate_per_mile": pricing["rate_per_mile"], "currency": "USD",
                "manual_override": False, "minimum_quote_applied": False,
            },
            "data_quality": {
                "locations_resolved": not any(key in missing for key in ("origin", "destination")),
                "coordinates_available": bool(resolved["origin_coordinates"] and resolved["destination_coordinates"]),
                "route_verified": route_verified, "truck_restrictions_checked": False,
                "lane_cost_verified": not bool(benchmark_lane),
                "fuel_price_verified": fuel_verified, "fuel_price_source": "EIA" if fuel_verified else None,
                "fuel_price_effective_date": last_updated, "toll_data_verified": False,
                "terrain_data_available": terrain.get("status") == "SUMMARY_ONLY",
                "vehicle_capacity_verified": bool(vehicle.get("capacity_verified")), "missing_inputs": missing, "warnings": data_warnings,
            },
            "transport_mode_comparison": [],
            "calculation_metadata": {
                "calculated_at": datetime.now(timezone.utc).isoformat(),
                "calculation_version": cls.VERSION,
                "data_sources": list(dict.fromkeys(filter(None, [
                    route.get("source"), "master_data/master_freight_costs.csv" if master_cost else None,
                    "master_data/census_zip_coordinates.csv" if resolved["origin_coordinates"] and resolved["destination_coordinates"] else None,
                    "lane_rate_history (imported CSV)" if imported_rate is not None else None,
                    vehicle.get("vehicle_master_source"),
                    "application settings equipment surcharge" if vehicle.get("rate_source") == "application_settings" else None,
                ]))),
                "assumptions": [
                    "Lane margin is markup on carrier operating cost.",
                    "Equipment surcharge uses the configured per-mile application setting.",
                    "Unknown tolls, vehicle capacity, restrictions, and terrain segments are not fabricated; accessorials without a specific rate use the configured generic estimate.",
                ],
            },
        }
        return _json_numbers(result)
