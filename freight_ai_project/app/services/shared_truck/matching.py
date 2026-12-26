"""Core route, capacity, compatibility, and time-window matching engine (PDF Sections 4, 5, 9)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Sequence
from sqlalchemy.orm import Session

from app.models.shared_truck import (
    Booking, Driver, LogisticsCompany, Offer, SharedTruckSettings, Stop, Trip, Truck
)
from app.services.shared_truck.us_truck_capacity import (
    CATALOG,
    Load,
    check_route as check_us_route,
    kg_to_lb,
    resolve_truck_type,
)

INCOMPATIBLE_MATERIAL_PAIRS = {
    ("FOOD", "CHEMICAL"),
    ("FROZEN", "CHEMICAL"),
    ("PHARMA", "CHEMICAL"),
}


@dataclass
class RouteStopNode:
    stop_id: str | None
    booking_id: str | None
    type: str  # PICKUP, DROP, END
    lat: float
    lng: float
    weight_kg: float = 0.0
    volume_m3: float = 0.0
    ready_at: datetime | None = None
    deliver_by: datetime | None = None
    service_time_min: int = 15


@dataclass
class MatchResult:
    truck: Truck
    route: list[RouteStopNode]
    extra_km: float
    extra_time_min: float
    profit: float


def us_capacity_check(
    db: Session,
    truck: Truck,
    route: Sequence[RouteStopNode],
    extra_onboard: Sequence[Booking] = (),
) -> tuple[bool, str]:
    """Check a US equipment route in the catalog module's native inch/lb units."""
    code = (truck.truck_type_code or "").strip()
    if not code:
        return True, "legacy metric truck"
    capacity = resolve_truck_type(
        code,
        payload_lb=truck.measured_payload_lb,
        length=truck.measured_length_in,
        width=truck.measured_width_in,
        height=truck.measured_height_in,
        door_w=truck.measured_door_width_in,
        door_h=truck.measured_door_height_in,
        cuft=truck.measured_bulk_cuft,
        compartments=tuple(truck.tank_compartments_gal or ()),
        last_product=truck.last_product or "",
        cleaning_recorded=truck.cleaning_recorded,
    )
    if truck.capacity_review_required or capacity.review_required:
        return False, "truck measurements require review"
    required_measurements = [truck.measured_payload_lb]
    if capacity.kind in {"BOX", "DECK"}:
        required_measurements += [truck.measured_length_in, truck.measured_width_in, truck.measured_height_in]
        if capacity.kind == "BOX":
            required_measurements += [truck.measured_door_width_in, truck.measured_door_height_in]
    elif capacity.kind == "TANK":
        required_measurements += [truck.tank_compartments_gal]
    elif capacity.kind == "BULK":
        required_measurements += [truck.measured_bulk_cuft]
    if any(value is None or value == [] for value in required_measurements):
        return False, "truck measurements require review"

    ids = {node.booking_id for node in route if node.booking_id}
    bookings = {b.id: b for b in db.query(Booking).filter(Booking.id.in_(ids)).all()} if ids else {}
    onboard_bookings = [
        b for b in get_truck_onboard_bookings(db, truck.id)
        if b.status in {"PICKED_UP", "CANCELLED"}
    ]
    for extra in extra_onboard:
        if extra is not None and all(existing.id != extra.id for existing in onboard_bookings):
            onboard_bookings.append(extra)
    onboard_ids = {b.id for b in onboard_bookings}
    for b in onboard_bookings:
        bookings.setdefault(b.id, b)
    loads: dict[str, Load] = {}
    for booking_id in ids | onboard_ids:
        booking = bookings.get(booking_id)
        if booking is None:
            continue
        if booking.cargo_kind and booking.cargo_kind != capacity.kind:
            return False, "truck kind does not match booking cargo kind"
        if booking.capacity_review_required:
            return False, "cargo measurements require review"
        weight_lb = float(booking.weight_lb) if booking.weight_lb is not None else kg_to_lb(booking.weight_kg)
        if capacity.kind in {"BOX", "DECK"}:
            if not all((booking.pieces, booking.piece_length_in, booking.piece_width_in, booking.piece_height_in)):
                return False, "piece dimensions require review"
            loads[booking.id] = Load(
                booking.id, weight_lb, qty=booking.pieces,
                length=booking.piece_length_in, width=booking.piece_width_in,
                height=booking.piece_height_in, stackable=booking.stackable,
            )
        elif capacity.kind == "TANK":
            if not booking.gallons or not booking.product:
                return False, "tank gallons and product require review"
            loads[booking.id] = Load(booking.id, weight_lb, gallons=booking.gallons, product=booking.product)
        elif capacity.kind == "BULK":
            if not booking.bulk_cuft or not booking.product:
                return False, "bulk cubic feet and product require review"
            loads[booking.id] = Load(booking.id, weight_lb, cuft=booking.bulk_cuft, product=booking.product)
        else:
            return False, "truck type is not valid for shared loads"

    onboard = [loads[booking_id] for booking_id in onboard_ids if booking_id in loads]
    translated = [
        ("PICKUP" if node.type == "COLLECT" else node.type, loads[node.booking_id])
        for node in route if node.type in {"PICKUP", "COLLECT", "DROP"} and node.booking_id in loads
    ]
    return check_us_route(capacity, translated, onboard)


def get_settings(db: Session) -> SharedTruckSettings:
    cfg = db.query(SharedTruckSettings).filter_by(id=1).first()
    if cfg is None:
        cfg = SharedTruckSettings(id=1)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    )
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def distance_to_segment_km(
    point_lat: float,
    point_lng: float,
    start_lat: float,
    start_lng: float,
    end_lat: float,
    end_lng: float,
) -> float:
    """Approximate shortest great-circle distance from a point to a route leg."""
    earth_radius_km = 6371.0
    ref_lat = math.radians(point_lat)
    scale_x = earth_radius_km * math.cos(ref_lat)
    scale_y = earth_radius_km

    def project(lat: float, lng: float) -> tuple[float, float]:
        return scale_x * math.radians(lng - point_lng), scale_y * math.radians(lat - point_lat)

    ax, ay = project(start_lat, start_lng)
    bx, by = project(end_lat, end_lng)
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom == 0:
        return math.hypot(ax, ay)
    fraction = max(0.0, min(1.0, -(ax * dx + ay * dy) / denom))
    return math.hypot(ax + fraction * dx, ay + fraction * dy)


def travel_timedelta(lat1: float, lng1: float, lat2: float, lng2: float, avg_speed_kmh: float = 55.0) -> timedelta:
    km = distance_km(lat1, lng1, lat2, lng2)
    hours = km / max(avg_speed_kmh, 1.0)
    return timedelta(hours=hours)


def route_km(start_lat: float, start_lng: float, route: Sequence[RouteStopNode]) -> float:
    total = 0.0
    cur_lat, cur_lng = start_lat, start_lng
    for s in route:
        total += distance_km(cur_lat, cur_lng, s.lat, s.lng)
        cur_lat, cur_lng = s.lat, s.lng
    return total


def route_minutes(start_lat: float, start_lng: float, route: Sequence[RouteStopNode], avg_speed_kmh: float = 55.0) -> float:
    km = route_km(start_lat, start_lng, route)
    drive_min = (km / max(avg_speed_kmh, 1.0)) * 60.0
    service_min = sum(s.service_time_min for s in route)
    return drive_min + service_min


def _materials_compatible(mat_a: str, mat_b: str) -> bool:
    a = (mat_a or "GENERAL").strip().upper()
    b = (mat_b or "GENERAL").strip().upper()
    return (a, b) not in INCOMPATIBLE_MATERIAL_PAIRS and (b, a) not in INCOMPATIBLE_MATERIAL_PAIRS


def compatible(
    truck: Truck,
    booking: Booking,
    on_board_materials: Iterable[str],
    driver: Driver | None,
    now: datetime,
    cfg: SharedTruckSettings,
    active_bookings: Iterable[Booking] = (),
) -> bool:
    """PDF Section 4: Status, documents, GPS freshness (<5m), body & cargo compatibility, and single-load limits."""
    if truck.status not in {"IDLE", "ON_TRIP"}:
        return False
    if not truck.documents_valid:
        return False
    if driver and driver.licence_expiry:
        try:
            exp = datetime.strptime(driver.licence_expiry[:10], "%Y-%m-%d").date()
            if exp < now.date():
                return False
        except ValueError:
            return False
    if truck.current_lat is None or truck.current_lng is None or truck.last_gps_at is None:
        return False
    if (now - truck.last_gps_at).total_seconds() > cfg.gps_max_age_seconds:
        return False

    active_bookings = list(active_bookings)
    if not booking.allow_sharing and active_bookings:
        return False
    if any(not existing.allow_sharing for existing in active_bookings):
        return False

    body = (truck.body_type or "").strip().upper()
    mat = (booking.material_type or "GENERAL").strip().upper()
    if mat == "FROZEN" and body != "REEFER":
        return False
    if mat == "LIQUID" and body != "TANKER":
        return False
    for existing_mat in on_board_materials:
        if not _materials_compatible(existing_mat, mat):
            return False

    if booking.weight_kg > truck.max_weight_kg or booking.volume_m3 > truck.max_volume_m3:
        return False
    return True


def check_route(
    truck: Truck,
    route: Sequence[RouteStopNode],
    now: datetime,
    avg_speed_kmh: float = 55.0,
    check_deadlines: bool = True,
) -> bool:
    """PDF Section 5: Check weight, volume, and optionally ready_at/deliver_by on EVERY part of the route."""
    weight = float(truck.load_kg or 0.0)
    volume = float(truck.load_m3 or 0.0)
    if weight > truck.max_weight_kg or volume > truck.max_volume_m3:
        return False

    pos_lat, pos_lng = float(truck.current_lat), float(truck.current_lng)
    t = now
    for s in route:
        t += travel_timedelta(pos_lat, pos_lng, s.lat, s.lng, avg_speed_kmh)
        if s.type in {"PICKUP", "COLLECT"}:
            if check_deadlines and s.type == "PICKUP" and s.ready_at and t < s.ready_at:
                t = s.ready_at
            weight += float(s.weight_kg or 0.0)
            volume += float(s.volume_m3 or 0.0)
        elif s.type == "DROP":
            if check_deadlines and s.deliver_by and t > s.deliver_by:
                return False
            weight = max(0.0, weight - float(s.weight_kg or 0.0))
            volume = max(0.0, volume - float(s.volume_m3 or 0.0))

        if weight > truck.max_weight_kg or volume > truck.max_volume_m3:
            return False
        t += timedelta(minutes=s.service_time_min)
        pos_lat, pos_lng = s.lat, s.lng
    return True


def best_insertion(
    truck: Truck,
    existing_stops: Sequence[RouteStopNode],
    booking: Booking,
    now: datetime,
    cfg: SharedTruckSettings,
) -> MatchResult | None:
    """PDF Section 5: Try every (i, j) insertion keeping existing stops in order; maximize profit."""
    stops = list(existing_stops)
    old_km = route_km(truck.current_lat, truck.current_lng, stops)
    old_min = route_minutes(truck.current_lat, truck.current_lng, stops, cfg.avg_speed_kmh)
    best: MatchResult | None = None
    last = len(stops)

    pickup_node = RouteStopNode(
        stop_id=None, booking_id=booking.id, type="PICKUP",
        lat=booking.pickup_lat, lng=booking.pickup_lng,
        weight_kg=booking.weight_kg, volume_m3=booking.volume_m3,
        ready_at=booking.ready_at, deliver_by=booking.deliver_by,
    )
    drop_node = RouteStopNode(
        stop_id=None, booking_id=booking.id, type="DROP",
        lat=booking.drop_lat, lng=booking.drop_lng,
        weight_kg=booking.weight_kg, volume_m3=booking.volume_m3,
        ready_at=booking.ready_at, deliver_by=booking.deliver_by,
    )

    for i in range(last + 1):
        for j in range(i, last + 1):
            candidate = stops[:i] + [pickup_node] + stops[i:j] + [drop_node] + stops[j:]
            if not check_route(truck, candidate, now, cfg.avg_speed_kmh):
                continue
            new_km = route_km(truck.current_lat, truck.current_lng, candidate)
            extra_km = max(0.0, new_km - old_km)
            if stops:
                if extra_km > cfg.max_detour_km:
                    continue
            else:
                if distance_km(truck.current_lat, truck.current_lng, booking.pickup_lat, booking.pickup_lng) > cfg.max_empty_pickup_km:
                    continue
            profit = round(booking.price - extra_km * truck.cost_per_km, 2)
            extra_min = max(0.0, route_minutes(truck.current_lat, truck.current_lng, candidate, cfg.avg_speed_kmh) - old_min)
            if profit > 0 and (best is None or profit > best.profit):
                best = MatchResult(truck=truck, route=candidate, extra_km=round(extra_km, 2), extra_time_min=round(extra_min, 1), profit=profit)
    return best


def get_truck_active_stops(db: Session, truck_id: str) -> list[RouteStopNode]:
    trip = db.query(Trip).filter(Trip.truck_id == truck_id, Trip.status == "ACTIVE").first()
    if not trip:
        return []
    pending = (
        db.query(Stop)
        .filter(Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"]))
        .order_by(Stop.seq.asc())
        .all()
    )
    return [
        RouteStopNode(
            stop_id=s.id, booking_id=s.booking_id, type=s.type,
            lat=s.lat, lng=s.lng, weight_kg=s.weight_kg, volume_m3=s.volume_m3,
            ready_at=s.ready_at, deliver_by=s.deliver_by, service_time_min=s.service_time_min,
        )
        for s in pending
    ]


def get_truck_onboard_bookings(db: Session, truck_id: str) -> list[Booking]:
    """Return active bookings on a truck, including goods awaiting COLLECT; CANCELLED counts only until DROP is DONE."""
    candidates = (
        db.query(Booking)
        .filter(Booking.truck_id == truck_id, Booking.status.in_(["ASSIGNED", "PICKED_UP", "CANCELLED"]))
        .all()
    )
    result: list[Booking] = []
    seen_ids: set[str] = set()
    for b in candidates:
        if b.status == "CANCELLED":
            pending_drop = (
                db.query(Stop.id)
                .filter(
                    Stop.booking_id == b.id,
                    Stop.type == "DROP",
                    Stop.status != "DONE",
                )
                .first()
            )
            if pending_drop is None:
                continue
        result.append(b)
        seen_ids.add(b.id)

    # Include bookings with a pending/arrived COLLECT stop on this truck's active trip
    # so material and sharing rules apply before physical handover completes.
    active_trip = db.query(Trip.id).filter(Trip.truck_id == truck_id, Trip.status == "ACTIVE").first()
    if active_trip:
        collect_booking_ids = [
            row[0]
            for row in db.query(Stop.booking_id)
            .filter(
                Stop.trip_id == active_trip[0],
                Stop.type == "COLLECT",
                Stop.status.in_(["PENDING", "ARRIVED"]),
                Stop.booking_id.isnot(None),
            )
            .all()
        ]
        missing_ids = [bid for bid in collect_booking_ids if bid not in seen_ids]
        if missing_ids:
            for b in db.query(Booking).filter(Booking.id.in_(missing_ids)).all():
                result.append(b)
                seen_ids.add(b.id)
    return result


def get_truck_onboard_materials(db: Session, truck_id: str) -> list[str]:
    return [b.material_type for b in get_truck_onboard_bookings(db, truck_id) if b.material_type]


def is_truck_dispatch_ready(db: Session, truck: Truck) -> bool:
    """Shared company & truck lifecycle readiness check used by matching, queue, and accept."""
    if truck.logistics_company_id:
        if truck.lifecycle_status not in {"READY_TO_LOAD", "REPAIRED"}:
            return False
        company = db.query(LogisticsCompany).filter_by(id=truck.logistics_company_id).first()
        if not company or company.status != "ACTIVE":
            return False
    return True


def calculate_booking_price(
    pickup_lat: float,
    pickup_lng: float,
    drop_lat: float,
    drop_lng: float,
    weight_kg: float,
    material_type: str = "GENERAL",
) -> float:
    """Deterministic server-side shared-freight quote price based on distance, weight, and material."""
    km = max(1.0, distance_km(pickup_lat, pickup_lng, drop_lat, drop_lng))
    base_rate = 150.0
    distance_charge = km * 28.0
    weight_charge = max(0.0, float(weight_kg)) * 0.25
    material = (material_type or "GENERAL").strip().upper()
    multiplier = {"FROZEN": 1.35, "PHARMA": 1.4, "CHEMICAL": 1.25, "LIQUID": 1.2}.get(material, 1.0)
    return round((base_rate + distance_charge + weight_charge) * multiplier, 2)


def find_trucks(db: Session, booking: Booking, now: datetime) -> list[MatchResult]:
    """PDF Section 5: Cheap radius/route filter + compatibility + best_insertion sorted by profit desc."""
    cfg = get_settings(db)
    rejected_truck_ids = {
        row[0]
        for row in db.query(Offer.truck_id)
        .filter(Offer.booking_id == booking.id, Offer.status == "REJECTED")
        .all()
    }
    pending_truck_ids = {
        row[0]
        for row in db.query(Offer.truck_id)
        .filter(Offer.status == "PENDING")
        .all()
    }
    trucks = db.query(Truck).filter(Truck.status.in_(["IDLE", "ON_TRIP"])).all()
    matches: list[MatchResult] = []
    for t in trucks:
        if not is_truck_dispatch_ready(db, t):
            continue
        if booking.cargo_kind and t.truck_type_code:
            spec = CATALOG.get(t.truck_type_code.strip().upper())
            if spec is not None and spec.kind != booking.cargo_kind:
                continue
        if t.id in rejected_truck_ids or t.id in pending_truck_ids:
            continue
        driver = db.query(Driver).filter(Driver.truck_id == t.id).first()
        active_bookings = get_truck_onboard_bookings(db, t.id)
        materials = [b.material_type for b in active_bookings if b.material_type]
        if not compatible(t, booking, materials, driver, now, cfg, active_bookings):
            continue
        stops = get_truck_active_stops(db, t.id)
        route_points = [(float(t.current_lat), float(t.current_lng))]
        route_points.extend((float(stop.lat), float(stop.lng)) for stop in stops)
        near_route = len(route_points) == 1 and distance_km(
            booking.pickup_lat, booking.pickup_lng, *route_points[0]
        ) <= cfg.search_radius_km
        near_route = near_route or any(
            distance_to_segment_km(
                booking.pickup_lat,
                booking.pickup_lng,
                *route_points[index],
                *route_points[index + 1],
            ) <= cfg.search_radius_km
            for index in range(len(route_points) - 1)
        )
        if not near_route:
            continue
        m = best_insertion(t, stops, booking, now, cfg)
        if m and us_capacity_check(db, t, m.route)[0]:
            matches.append(m)
    matches.sort(key=lambda m: -m.profit)
    return matches
