#!/usr/bin/env python3
"""Run an end-to-end simulation over samples/rfq_simulator/*.eml without live network/SMTP."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.services.parsers.email_parser import EmailParser
from app.services.local_nlp_rfq_extractor import extract as extract_local_rfq
from app.services.freight_engine import FreightQuotationEngine
from app.services.freight_engine.routing import DistanceRoutingService
from app.services.quote_service import QuoteService


def _offline_route_from_master(master_lane, origin_coords=None, destination_coords=None):
    route = (master_lane or {}).get("route") or (master_lane or {}).get("cost") or {}
    miles = float(route["road_miles"]) if route.get("road_miles") else None
    hours = float(route["transit_hours"]) if route.get("transit_hours") else (round(miles / 58.0, 2) if miles else None)
    if miles is None:
        return DistanceRoutingService._unavailable("No master lane route available")
    return {
        "road_distance_miles": miles,
        "estimated_driving_hours": hours,
        "route_status": "CALCULATED",
        "route_provider": "MASTER_SIMULATION",
        "route_geometry": None,
        "route_segments": None,
        "truck_restrictions_checked": False,
        "source": "master_data/osrm_lane_routes.csv (simulation)",
    }


def main():
    DistanceRoutingService.calculate = staticmethod(_offline_route_from_master)
    sample_dir = ROOT / "samples" / "rfq_simulator"
    eml_files = sorted(sample_dir.glob("rfq-01[1-5]-*.eml"))
    if not eml_files:
        print("No simulation .eml files found.")
        return

    print(f"Running FreightIQ Simulation on {len(eml_files)} RFQ emails (no vehicle mentioned in email):\n")
    for path in eml_files:
        parsed = EmailParser.parse_eml_file(str(path))
        extracted = extract_local_rfq(parsed)
        quote_result = FreightQuotationEngine.calculate(extracted)
        shipment = quote_result["shipment"]
        pricing = quote_result["pricing"]
        costs = quote_result["cost_breakdown"]
        print(f"- {path.name}")
        print(f"  Customer   : {extracted.get('customer_name')} <{extracted.get('customer_email')}> ({extracted.get('customer_company')})")
        print(f"  Lane       : {shipment.get('origin')} -> {shipment.get('destination')} ({quote_result['route'].get('road_distance_miles')} mi)")
        print(f"  Material   : {shipment.get('commodity')} | {shipment.get('weight_lbs')} lbs | Pickup: {shipment.get('pickup_date')} | Delivery: {shipment.get('delivery_date')}")
        print(f"  AI Vehicle : {shipment.get('equipment_type')} [{shipment.get('normalized_equipment')}] ({shipment.get('vehicle_selection_source')})")
        print(f"  Reason     : {shipment.get('vehicle_selection_reason')}")
        print(f"  Costs      : Carrier=${costs.get('carrier_cost_total')} (Equip Surcharge=${costs.get('equipment_cost')}) -> Customer Quote=${pricing.get('recommended_quote')}\n")


if __name__ == "__main__":
    main()
