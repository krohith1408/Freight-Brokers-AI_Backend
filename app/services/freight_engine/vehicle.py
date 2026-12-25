import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.config import settings

ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
VEHICLE_MASTER_CSV = ROOT_DIR / "master_data" / "transport_vehicles.csv"

_SETTING_RATE_OVERRIDES = {
    "REEFER": lambda: Decimal(str(settings.REEFER_SURCHARGE_PER_MILE)),
    "FLATBED": lambda: Decimal(str(settings.FLATBED_SURCHARGE_PER_MILE)),
    "STEP_DECK": lambda: Decimal(str(settings.FLATBED_SURCHARGE_PER_MILE)),
}


class VehicleCostService:
    """Resolve requested transport equipment from master_data/transport_vehicles.csv."""

    _vehicles_cache: list[dict] | None = None

    @classmethod
    def load_vehicles(cls, force_reload: bool = False) -> list[dict]:
        """Load and cache transport vehicle master records from CSV."""
        if cls._vehicles_cache is not None and not force_reload:
            return cls._vehicles_cache

        vehicles: list[dict] = []
        if VEHICLE_MASTER_CSV.exists():
            try:
                with VEHICLE_MASTER_CSV.open(mode="r", encoding="utf-8", newline="") as handle:
                    for row in csv.DictReader(handle):
                        code = (row.get("vehicle_code") or "").strip().upper()
                        if not code:
                            continue
                        aliases = [
                            a.strip().lower()
                            for a in (row.get("aliases") or "").split("|")
                            if a.strip()
                        ]
                        vehicles.append({
                            **row,
                            "vehicle_code": code,
                            "parsed_aliases": aliases,
                        })
            except (OSError, csv.Error):
                vehicles = []
        cls._vehicles_cache = vehicles
        return vehicles

    @classmethod
    def lookup_vehicle(cls, equipment_type: str | None) -> dict | None:
        """Find a matching vehicle master record by code, name, or alias."""
        value = (equipment_type or "").strip().lower()
        if not value:
            return None

        vehicles = cls.load_vehicles()
        # 1. Exact match on vehicle_code or vehicle_name
        for vehicle in vehicles:
            if value == vehicle["vehicle_code"].lower() or value == (vehicle.get("vehicle_name") or "").strip().lower():
                return vehicle

        # 2. Exact match on any alias, then substring match (preferring longer aliases first)
        alias_pairs: list[tuple[str, dict]] = []
        for vehicle in vehicles:
            for alias in vehicle["parsed_aliases"]:
                if value == alias:
                    return vehicle
                alias_pairs.append((alias, vehicle))

        alias_pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
        for alias, vehicle in alias_pairs:
            if len(alias) >= 3 and alias in value:
                return vehicle
        return None

    @classmethod
    def recommend_vehicle_for_material(
        cls,
        commodity: str | None = None,
        item_transport: str | None = None,
        special_requirements: list[str] | None = None,
        weight_lbs: float | int | Decimal | None = None,
        pallet_count: int | None = None,
        pickup_date: str | None = None,
        delivery_date: str | None = None,
        pickup_time_window: str | None = None,
        delivery_time_window: str | None = None,
    ) -> dict | None:
        """Recommend the best-suited transport vehicle from master data based on material, weight, and time requirements."""
        vehicles = cls.load_vehicles()
        if not vehicles:
            return None

        by_code = {v["vehicle_code"]: v for v in vehicles}
        material_text = " ".join(
            str(part).strip()
            for part in (commodity, item_transport, *(special_requirements or []))
            if part
        ).lower()
        time_text = " ".join(
            str(part).strip()
            for part in (pickup_time_window, delivery_time_window)
            if part
        ).lower()
        is_urgent_time = any(k in time_text or k in material_text for k in (
            "asap", "immediate", "urgent", "expedited", "same day", "same-day", "next-day", "next day", "priority",
        ))
        if not is_urgent_time and pickup_date and delivery_date:
            try:
                d1 = date.fromisoformat(str(pickup_date)[:10])
                d2 = date.fromisoformat(str(delivery_date)[:10])
                if (d2 - d1).days <= 1:
                    is_urgent_time = True
            except ValueError:
                pass

        weight_val = float(weight_lbs) if weight_lbs is not None else None
        pallets_val = int(pallet_count) if pallet_count is not None else None

        def _pick(code: str, reason: str) -> dict | None:
            v = by_code.get(code)
            if not v:
                return None
            return {
                "vehicle": v,
                "vehicle_code": v["vehicle_code"],
                "vehicle_name": v["vehicle_name"],
                "reason": reason,
                "selection_source": "MATERIAL_MATCH",
            }

        # 1. Temperature-controlled / perishable / frozen
        if any(k in material_text for k in (
            "frozen", "refrigerat", "reefer", "perishable", "produce", "dairy",
            "meat", "seafood", "ice cream", "pharma", "vaccine", "fresh",
            "chilled", "cold", "temperature control", "temp control", "floral",
        )):
            return _pick("REEFER", "Temperature-controlled or perishable material requires refrigerated transport")

        # 2. Heavy haul / over-weight / over-dimensional machinery
        if (weight_val is not None and weight_val > 48000) or any(k in material_text for k in (
            "excavator", "bulldozer", "crane", "turbine", "transformer",
            "heavy machinery", "oversize", "rgn", "lowboy",
        )):
            if "lowboy" in material_text or "double drop" in material_text:
                return _pick("LOWBOY", "Tall heavy machinery suited for Lowboy double-drop trailer")
            return _pick("HEAVY_HAUL", "Heavy/over-dimensional cargo suited for Heavy Haul / RGN trailer")

        # 3. Liquid / bulk tanker
        if any(k in material_text for k in (
            "liquid", "chemical", "fuel", "bulk oil", "milk", "bulk liquid",
            "dry bulk", "powder", "cement", "resin", "tanker",
        )):
            return _pick("TANKER", "Liquid or bulk commodity requires Tanker transport")

        # 4. Loose aggregate / dump trailer
        if any(k in material_text for k in (
            "gravel", "sand", "aggregate", "crushed stone", "dirt", "soil",
            "scrap metal", "coal", "mulch",
        )):
            return _pick("DUMP_TRUCK", "Loose bulk/aggregate material suited for Dump Trailer")

        # 5. Vehicles / auto carrier
        if any(k in material_text for k in (
            "automobile", "passenger vehicle", "suv", "dealership", "car hauler", "car carrier",
        )):
            return _pick("AUTO_CARRIER", "Vehicle cargo suited for Auto Carrier")

        # 6. Open-deck / steel / lumber / construction / tarped freight
        if any(k in material_text for k in (
            "steel", "coil", "lumber", "timber", "pipe", "rebar", "beam",
            "roofing", "solar", "building material", "tarp", "strapping", "chain",
            "machinery", "tractor", "forklift",
        )):
            if any(k in material_text for k in ("weather-sensitive", "finished metal", "aerospace", "conestoga")):
                return _pick("CONESTOGA", "Weather-sensitive open-deck material suited for Conestoga rolling tarp")
            if any(k in material_text for k in ("tall", "tractor", "forklift", "step deck")):
                return _pick("STEP_DECK", "Tall machinery/equipment suited for Step Deck trailer")
            return _pick("FLATBED", "Open-deck construction/industrial material suited for Flatbed")

        # 7. Expedited / urgent time-sensitive small loads
        if weight_val is not None and weight_val <= 3500 and (pallets_val is None or pallets_val <= 3):
            if is_urgent_time or any(k in material_text for k in ("parcel", "medical", "courier", "sprinter")):
                return _pick("SPRINTER_VAN", "Small time-sensitive load under 3,500 lbs suited for Sprinter / Cargo Van")

        # 7b. Urgent mid-weight open-deck / hotshot loads
        if is_urgent_time and weight_val is not None and weight_val <= 16500 and any(k in material_text for k in ("hotshot", "machinery", "equipment", "part", "steel")):
            return _pick("HOTSHOT", "Time-sensitive mid-weight load under 16,500 lbs suited for Hotshot")

        # 8. Box truck / liftgate / urban local delivery
        if weight_val is not None and weight_val <= 10000 and (pallets_val is None or pallets_val <= 12):
            if any(k in material_text for k in ("liftgate", "local", "furniture", "retail fixture", "box truck")):
                return _pick("BOX_TRUCK", "Light palletized/liftgate load under 10,000 lbs suited for 26' Box Truck")

        # 9. Default enclosed general freight
        if material_text or weight_val is not None:
            return _pick("DRY_VAN", "Standard enclosed freight suited for 53' Dry Van")
        return None

    @classmethod
    def calculate(
        cls,
        equipment_type: str | None,
        distance_miles: Decimal | None,
        weight_lbs: float | int | Decimal | None = None,
    ) -> dict:
        original = (equipment_type or "").strip()
        vehicle = cls.lookup_vehicle(original)

        if vehicle:
            kind = vehicle["vehicle_code"]
            if kind in _SETTING_RATE_OVERRIDES:
                rate = _SETTING_RATE_OVERRIDES[kind]()
                rate_source = "application_settings"
            else:
                rate = Decimal(str(vehicle.get("surcharge_per_mile_usd") or "0"))
                rate_source = "master_data/transport_vehicles.csv"

            max_payload_raw = vehicle.get("max_payload_lbs")
            max_payload_lbs = int(float(max_payload_raw)) if max_payload_raw else None
            capacity_verified = max_payload_lbs is not None
            if weight_lbs is None:
                capacity_status = "WEIGHT_NOT_PROVIDED"
            elif max_payload_lbs is not None and Decimal(str(weight_lbs)) > Decimal(str(max_payload_lbs)):
                capacity_status = "OVER_CAPACITY"
            else:
                capacity_status = "WITHIN_CAPACITY"
        else:
            kind = "UNKNOWN"
            rate = None
            rate_source = None
            max_payload_lbs = None
            capacity_verified = False
            capacity_status = "UNAVAILABLE_NO_VEHICLE_MASTER" if not cls.load_vehicles() else "UNKNOWN_VEHICLE"

        surcharge = (distance_miles * rate) if distance_miles is not None and rate is not None else None
        return {
            "equipment_type": original or None,
            "normalized_equipment": kind,
            "vehicle_name": vehicle.get("vehicle_name") if vehicle else None,
            "transport_mode": vehicle.get("transport_mode") if vehicle else None,
            "equipment_surcharge": surcharge,
            "configured_rate_per_mile": rate,
            "rate_source": rate_source,
            "capacity_verified": capacity_verified,
            "maximum_payload_lbs": max_payload_lbs,
            "weight_lbs": float(weight_lbs) if weight_lbs is not None else None,
            "capacity_status": capacity_status,
            "vehicle_master_source": "master_data/transport_vehicles.csv" if vehicle else None,
        }
