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


def check_route(truck: Truck, route: Sequence[RouteStopNode], now: datetime, avg_speed_kmh: float = 55.0) -> bool:
    """PDF Section 5: Check weight, volume, ready_at, and deliver_by on EVERY part of the route."""
    weight = float(truck.load_kg or 0.0)
    volume = float(truck.load_m3 or 0.0)
    if weight > truck.max_weight_kg or volume > truck.max_volume_m3:
        return False

    pos_lat, pos_lng = float(truck.current_lat), float(truck.current_lng)
    t = now
    for s in route:
        t += travel_timedelta(pos_lat, pos_lng, s.lat, s.lng, avg_speed_kmh)
        if s.type == "PICKUP":
            if s.ready_at and t < s.ready_at:
                t = s.ready_at
            weight += float(s.weight_kg or 0.0)
            volume += float(s.volume_m3 or 0.0)
        elif s.type == "DROP":
            if s.deliver_by and t > s.deliver_by:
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


def get_truck_onboard_materials(db: Session, truck_id: str) -> list[str]:
    active_bookings = (
        db.query(Booking.material_type)
        # A cancellation after pickup does not physically unload the cargo.
        # cancel_booking keeps truck_id set in that case, so it remains part of
        # compatibility checks until its route drop is completed.
        .filter(Booking.truck_id == truck_id, Booking.status.in_(["ASSIGNED", "PICKED_UP", "CANCELLED"]))
        .all()
    )
    return [row[0] for row in active_bookings if row[0]]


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
        # Legacy/shared demo trucks without an owner keep the existing behavior.
        # Fleet-owned trucks must complete onboarding and be load-ready to dispatch.
        if t.logistics_company_id and t.lifecycle_status not in {"READY_TO_LOAD", "REPAIRED"}:
            continue
        if t.logistics_company_id:
            company = db.query(LogisticsCompany).filter_by(id=t.logistics_company_id).first()
            if not company or company.status != "ACTIVE":
                continue
        if t.id in rejected_truck_ids or t.id in pending_truck_ids:
            continue
        driver = db.query(Driver).filter(Driver.truck_id == t.id).first()
        materials = get_truck_onboard_materials(db, t.id)
        if not compatible(t, booking, materials, driver, now, cfg):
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
        if m:
            matches.append(m)
    matches.sort(key=lambda m: -m.profit)
    return matches
