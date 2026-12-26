"""Offer lifecycle, GPS tracking, OTP stop completion, waiting queue, and problem handlers (PDF Sections 6-11)."""
from __future__ import annotations

from datetime import datetime, timedelta
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.shared_truck import (
    Booking, Driver, Offer, SharedTruckSettings, Stop, Trip, Truck, TruckCustomerAssignment, TruckLocation
)
from app.services.shared_truck.matching import (
    MatchResult,
    RouteStopNode,
    best_insertion,
    check_route,
    compatible,
    distance_km,
    find_trucks,
    get_settings,
    get_truck_active_stops,
    get_truck_onboard_bookings,
    get_truck_onboard_materials,
    is_truck_dispatch_ready,
    route_km,
    travel_timedelta,
    us_capacity_check,
)
from app.services.shared_truck.us_truck_capacity import (
    cuft_to_m3,
    cuin_to_m3,
    gallons_to_m3,
    kg_to_lb,
    lb_to_kg,
)

MAX_OTP_ATTEMPTS = 5


class OfferExpiredError(Exception):
    pass


class OfferStaleError(Exception):
    pass


class ProofVerificationError(Exception):
    pass


class OtpAttemptsExceededError(Exception):
    pass


def _serialize_stops(route: list[RouteStopNode]) -> list[dict]:
    return [
        {
            "stop_id": s.stop_id,
            "booking_id": s.booking_id,
            "type": s.type,
            "lat": s.lat,
            "lng": s.lng,
            "weight_kg": s.weight_kg,
            "volume_m3": s.volume_m3,
            "service_time_min": s.service_time_min,
        }
        for s in route
    ]


def _send_offer(db: Session, booking: Booking, match: MatchResult, now: datetime, cfg: SharedTruckSettings) -> Offer:
    offer = Offer(
        booking_id=booking.id,
        truck_id=match.truck.id,
        status="PENDING",
        expires_at=now + timedelta(seconds=cfg.offer_expiry_seconds),
        proposed_stops=_serialize_stops(match.route),
        extra_km=match.extra_km,
        extra_time_min=match.extra_time_min,
        profit=match.profit,
        truck_version=match.truck.version,
    )
    booking.status = "OFFERED"
    db.add(offer)
    db.flush()
    return offer


def match_and_offer_booking(db: Session, booking: Booking, now: datetime | None = None) -> dict:
    """PDF Section 6: Match a booking to the best truck, or set WAITING / SPLIT_REQUIRED."""
    now = now or datetime.utcnow()
    cfg = get_settings(db)

    max_truck_weight = max((t.max_weight_kg for t in db.query(Truck).all()), default=0.0)
    max_truck_vol = max((t.max_volume_m3 for t in db.query(Truck).all()), default=0.0)
    if max_truck_weight > 0 and (booking.weight_kg > max_truck_weight or booking.volume_m3 > max_truck_vol):
        booking.status = "WAITING"
        booking.notes = "Load exceeds maximum truck capacity; ask customer to split into multiple bookings."
        db.flush()
        return {"status": "SPLIT_REQUIRED", "booking_id": booking.id, "message": booking.notes}

    matches = find_trucks(db, booking, now)
    for best in matches:
        # Lock candidate truck row before inserting offer; handle duplicate pending offers cleanly.
        locked_truck = db.query(Truck).filter_by(id=best.truck.id).with_for_update().first()
        if not locked_truck or locked_truck.status not in {"IDLE", "ON_TRIP"}:
            continue
        if db.query(Offer).filter(Offer.truck_id == locked_truck.id, Offer.status == "PENDING").first():
            continue
        try:
            with db.begin_nested():
                offer = _send_offer(db, booking, best, now, cfg)
            return {
                "status": "OFFERED",
                "booking_id": booking.id,
                "offer_id": offer.id,
                "truck_id": best.truck.id,
                "extra_km": best.extra_km,
                "extra_time_min": best.extra_time_min,
                "profit": best.profit,
                "expires_at": offer.expires_at,
            }
        except IntegrityError:
            booking.status = "WAITING"
            continue

    booking.status = "WAITING"
    db.flush()
    return {"status": "WAITING", "booking_id": booking.id, "offer": None}


def _recalculate_etas(truck: Truck, stops: list[Stop], now: datetime, avg_speed_kmh: float) -> list[dict]:
    warnings = []
    pos_lat = float(truck.current_lat or 0.0)
    pos_lng = float(truck.current_lng or 0.0)
    t = now
    for s in stops:
        if s.status == "DONE":
            continue
        t += travel_timedelta(pos_lat, pos_lng, s.lat, s.lng, avg_speed_kmh)
        if s.type == "PICKUP" and s.ready_at and t < s.ready_at:
            t = s.ready_at
        s.eta = t
        if s.type == "DROP" and s.deliver_by and t > s.deliver_by:
            warnings.append({"stop_id": s.id, "booking_id": s.booking_id, "late_by_min": round((t - s.deliver_by).total_seconds() / 60.0, 1)})
        t += timedelta(minutes=s.service_time_min)
        pos_lat, pos_lng = s.lat, s.lng
    return warnings


def _save_trip_and_stops(db: Session, truck: Truck, route: list[RouteStopNode], now: datetime, avg_speed_kmh: float) -> Trip:
    trip = db.query(Trip).filter(Trip.truck_id == truck.id, Trip.status == "ACTIVE").first()
    if trip is None:
        driver = db.query(Driver).filter(Driver.truck_id == truck.id).first()
        trip = Trip(truck_id=truck.id, driver_id=driver.id if driver else None, status="ACTIVE", started_at=now)
        db.add(trip)
        db.flush()

    done_count = db.query(Stop).filter(Stop.trip_id == trip.id, Stop.status == "DONE").count()
    existing_by_id = {s.id: s for s in db.query(Stop).filter(Stop.trip_id == trip.id, Stop.status != "DONE").all()}

    saved_stops: list[Stop] = []
    for idx, node in enumerate(route, start=done_count + 1):
        if node.stop_id and node.stop_id in existing_by_id:
            stop = existing_by_id[node.stop_id]
            stop.seq = idx
        else:
            stop = Stop(
                trip_id=trip.id,
                booking_id=node.booking_id,
                type=node.type,
                lat=node.lat,
                lng=node.lng,
                seq=idx,
                status="PENDING",
                ready_at=node.ready_at,
                deliver_by=node.deliver_by,
                weight_kg=node.weight_kg,
                volume_m3=node.volume_m3,
                service_time_min=node.service_time_min,
            )
            db.add(stop)
        saved_stops.append(stop)
    db.flush()
    _recalculate_etas(truck, saved_stops, now, avg_speed_kmh)
    return trip


def accept_offer(db: Session, offer_id: str, now: datetime | None = None) -> dict:
    """PDF Section 7: Transaction-safe offer acceptance with version & movement recheck."""
    now = now or datetime.utcnow()
    cfg = get_settings(db)

    offer = db.query(Offer).filter_by(id=offer_id).with_for_update().first()
    if not offer:
        raise ValueError("Offer not found")
    booking = db.query(Booking).filter_by(id=offer.booking_id).with_for_update().first()
    truck = db.query(Truck).filter_by(id=offer.truck_id).with_for_update().first()

    if offer.status != "PENDING" or offer.expires_at < now:
        offer.status = "EXPIRED"
        if booking and booking.status == "OFFERED":
            booking.status = "WAITING"
        db.commit()
        raise OfferExpiredError("Offer is no longer pending or has expired")

    if booking.status != "OFFERED" or truck.version != offer.truck_version:
        offer.status = "EXPIRED"
        if booking.status == "OFFERED":
            booking.status = "WAITING"
        db.commit()
        raise OfferStaleError("Truck state changed before offer was accepted")

    stops = get_truck_active_stops(db, truck.id)
    driver = db.query(Driver).filter_by(truck_id=truck.id).first()
    active_bookings = get_truck_onboard_bookings(db, truck.id)
    materials = [b.material_type for b in active_bookings if b.material_type]
    if not is_truck_dispatch_ready(db, truck) or not compatible(truck, booking, materials, driver, now, cfg, active_bookings):
        match = None
    else:
        match = best_insertion(truck, stops, booking, now, cfg)
    if match is None or not us_capacity_check(db, truck, match.route)[0]:
        offer.status = "EXPIRED"
        booking.status = "WAITING"
        db.commit()
        match_and_offer_booking(db, booking, now)
        db.commit()
        raise OfferStaleError("Truck moved out of feasible route/time window; booking re-queued")

    trip = _save_trip_and_stops(db, truck, match.route, now, cfg.avg_speed_kmh)
    booking.status = "ASSIGNED"
    booking.truck_id = truck.id
    assignment = db.query(TruckCustomerAssignment).filter_by(booking_id=booking.id).first()
    if assignment is None:
        db.add(TruckCustomerAssignment(
            truck_id=truck.id,
            customer_id=booking.customer_id,
            booking_id=booking.id,
            status="ACTIVE",
            assigned_at=now,
        ))
    else:
        assignment.truck_id = truck.id
        assignment.customer_id = booking.customer_id
        assignment.status = "ACTIVE"
        assignment.ended_at = None
    offer.status = "ACCEPTED"
    truck.status = "ON_TRIP"
    truck.version += 1
    db.commit()
    return {"status": "ACCEPTED", "offer_id": offer.id, "booking_id": booking.id, "trip_id": trip.id, "truck_id": truck.id}


def reject_offer(db: Session, offer_id: str, now: datetime | None = None) -> dict:
    """PDF Section 6 & 9: Driver rejects -> mark REJECTED (never re-offer same truck) -> try next truck."""
    now = now or datetime.utcnow()
    offer = db.query(Offer).filter_by(id=offer_id).first()
    if not offer:
        raise ValueError("Offer not found")
    if offer.status != "PENDING":
        raise ValueError("Offer is not pending")
    offer.status = "REJECTED"
    booking = db.query(Booking).filter_by(id=offer.booking_id).first()
    booking.status = "WAITING"
    db.flush()
    next_result = match_and_offer_booking(db, booking, now)
    db.commit()
    return {"rejected_offer_id": offer.id, "rematch": next_result}


def update_truck_location(
    db: Session, truck_id: str, lat: float, lng: float, speed: float = 0.0, now: datetime | None = None
) -> dict:
    """PDF Section 8 & 11: Store GPS, mark stop ARRIVED within 200m, recalculate ETAs & warn if running late."""
    now = now or datetime.utcnow()
    cfg = get_settings(db)
    truck = db.query(Truck).filter_by(id=truck_id).first()
    if not truck:
        raise ValueError("Truck not found")

    db.add(TruckLocation(truck_id=truck.id, lat=lat, lng=lng, speed=speed, recorded_at=now))
    truck.current_lat = lat
    truck.current_lng = lng
    truck.last_gps_at = now

    arrived_stops = []
    late_warnings = []
    trip = db.query(Trip).filter(Trip.truck_id == truck.id, Trip.status == "ACTIVE").first()
    if trip:
        pending_stops = (
            db.query(Stop)
            .filter(Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"]))
            .order_by(Stop.seq.asc())
            .all()
        )
        # Only announce arrival at the next stop. Marking several nearby stops
        # at once could expose a delivery OTP before the route reaches it.
        next_stop = pending_stops[0] if pending_stops else None
        if (
            next_stop is not None
            and next_stop.status == "PENDING"
            and (distance_km(lat, lng, next_stop.lat, next_stop.lng) * 1000.0) <= cfg.arrival_radius_meters
        ):
            next_stop.status = "ARRIVED"
            arrived_stops.append(next_stop.id)
        late_warnings = _recalculate_etas(truck, pending_stops, now, cfg.avg_speed_kmh)

    db.commit()
    return {"truck_id": truck.id, "arrived_stops": arrived_stops, "late_warnings": late_warnings}


def recommend_for_truck(db: Session, truck: Truck, now: datetime | None = None) -> Offer | None:
    """PDF Section 9: Recommend best waiting booking using profit + waited_hours * WAIT_BONUS."""
    now = now or datetime.utcnow()
    cfg = get_settings(db)
    if not is_truck_dispatch_ready(db, truck):
        return None
    if db.query(Offer).filter(Offer.truck_id == truck.id, Offer.status == "PENDING").first():
        return None

    rejected_booking_ids = {
        row[0]
        for row in db.query(Offer.booking_id)
        .filter(Offer.truck_id == truck.id, Offer.status == "REJECTED")
        .all()
    }
    waiting = db.query(Booking).filter(Booking.status == "WAITING").all()
    driver = db.query(Driver).filter(Driver.truck_id == truck.id).first()
    materials = get_truck_onboard_materials(db, truck.id)
    stops = get_truck_active_stops(db, truck.id)

    options: list[tuple[float, Booking, MatchResult]] = []
    for b in waiting:
        if b.id in rejected_booking_ids:
            continue
        if db.query(Offer).filter(Offer.booking_id == b.id, Offer.status == "PENDING").first():
            continue
        active_bookings = get_truck_onboard_bookings(db, truck.id)
        if not compatible(truck, b, materials, driver, now, cfg, active_bookings):
            continue
        near_truck = distance_km(truck.current_lat, truck.current_lng, b.pickup_lat, b.pickup_lng) <= cfg.search_radius_km
        near_stop = any(distance_km(s.lat, s.lng, b.pickup_lat, b.pickup_lng) <= cfg.search_radius_km for s in stops)
        if not (near_truck or near_stop):
            continue
        m = best_insertion(truck, stops, b, now, cfg)
        if m and us_capacity_check(db, truck, m.route)[0]:
            waited_hours = max(0.0, (now - b.created_at).total_seconds() / 3600.0)
            score = m.profit + waited_hours * cfg.wait_bonus_per_hour
            options.append((score, b, m))

    if not options:
        return None
    _, best_booking, best_match = max(options, key=lambda item: item[0])
    offer = _send_offer(db, best_booking, best_match, now, cfg)
    db.flush()
    return offer


def complete_stop(
    db: Session,
    stop_id: str,
    otp: str,
    photo_url: str,
    actual_weight_kg: float | None = None,
    actual_measurements: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """PDF Section 8: Idempotent stop completion requiring OTP + photo proof; rechecks weight & waiting queue."""
    now = now or datetime.utcnow()
    cfg = get_settings(db)
    stop = db.query(Stop).filter_by(id=stop_id).with_for_update().first()
    if not stop:
        raise ValueError("Stop not found")
    if stop.status == "DONE":
        return {"stop_id": stop.id, "status": "DONE", "idempotent": True}

    trip = db.query(Trip).filter_by(id=stop.trip_id).first()
    truck = db.query(Truck).filter_by(id=trip.truck_id).with_for_update().first()
    booking = db.query(Booking).filter_by(id=stop.booking_id).first() if stop.booking_id else None

    earlier_stops = db.query(Stop).filter(
        Stop.trip_id == trip.id, Stop.seq < stop.seq, Stop.status != "DONE"
    ).count()
    if earlier_stops:
        raise ProofVerificationError("Stops must be completed in trip order")

    if stop.type in {"PICKUP", "COLLECT", "DROP"}:
        if not photo_url or not photo_url.strip():
            raise ProofVerificationError("Photo proof is required (GPS alone cannot complete pickup/collect/delivery)")
        if stop.type == "DROP":
            pickup = db.query(Stop).filter(
                Stop.trip_id == trip.id,
                Stop.booking_id == stop.booking_id,
                Stop.type.in_(["PICKUP", "COLLECT"]),
            ).first()
            pickup_completed = pickup is not None and pickup.status == "DONE"
            already_onboard = booking is not None and booking.status in {"PICKED_UP", "CANCELLED", "DELIVERED"}
            if not pickup_completed and not already_onboard:
                raise ProofVerificationError("Booking must be picked up before delivery")
        if stop.type == "COLLECT":
            attempts = int(booking.transfer_handover_attempts or 0)
            if attempts >= MAX_OTP_ATTEMPTS:
                raise OtpAttemptsExceededError("Too many invalid handover code attempts")
            if (
                not booking.transfer_handover_code
                or not otp
                or otp.strip() != booking.transfer_handover_code
                or (booking.transfer_to_truck_id and booking.transfer_to_truck_id != truck.id)
                or (booking.transfer_from_truck_id and booking.transfer_from_truck_id != booking.truck_id)
                or (booking.transfer_code_expires_at and now > booking.transfer_code_expires_at)
            ):
                booking.transfer_handover_attempts = attempts + 1
                db.commit()
                raise ProofVerificationError("Invalid or expired handover code for COLLECT stop")
        else:
            attempts_field = "pickup_otp_attempts" if stop.type == "PICKUP" else "drop_otp_attempts"
            current_attempts = int(getattr(booking, attempts_field, 0) or 0)
            if current_attempts >= MAX_OTP_ATTEMPTS:
                raise OtpAttemptsExceededError("Too many invalid OTP attempts for this stop")
            expected_otp = booking.pickup_otp if stop.type == "PICKUP" else booking.drop_otp
            if not otp or otp.strip() != expected_otp:
                setattr(booking, attempts_field, current_attempts + 1)
                db.commit()
                raise ProofVerificationError("Invalid OTP for stop completion")

    if stop.type == "COLLECT" and booking is not None:
        from_truck = db.query(Truck).filter_by(id=booking.truck_id).with_for_update().first()
        old_trip = (
            db.query(Trip).filter(Trip.truck_id == from_truck.id, Trip.status == "ACTIVE").first()
            if from_truck else None
        )
        if from_truck:
            from_truck.load_kg = max(0.0, float(from_truck.load_kg or 0.0) - float(booking.weight_kg))
            from_truck.load_m3 = max(0.0, float(from_truck.load_m3 or 0.0) - float(booking.volume_m3))
            from_truck.version += 1
        truck.load_kg = float(truck.load_kg or 0.0) + float(booking.weight_kg)
        truck.load_m3 = float(truck.load_m3 or 0.0) + float(booking.volume_m3)
        truck.status = "ON_TRIP"
        booking.truck_id = truck.id
        booking.transfer_handover_photo = photo_url.strip()
        booking.transfer_handover_code = None
        booking.transfer_from_truck_id = None
        booking.transfer_to_truck_id = None
        booking.transfer_code_expires_at = None
        booking.notes = (
            f"Transferred from truck {from_truck.reg_no} to {truck.reg_no}"
            if from_truck else f"Collected by truck {truck.reg_no}"
        )
        assignment = db.query(TruckCustomerAssignment).filter_by(booking_id=booking.id).first()
        if assignment:
            assignment.truck_id = truck.id
        if old_trip:
            remaining_old = db.query(Stop).filter(
                Stop.trip_id == old_trip.id, Stop.status.in_(["PENDING", "ARRIVED"])
            ).count()
            if remaining_old == 0:
                old_trip.status = "COMPLETED"
                old_trip.ended_at = now

    if stop.type == "PICKUP" and booking is not None:
        actual_measurements = actual_measurements or {}
        # Compute candidate values in local variables BEFORE mutating booking/truck.
        cand_pieces = booking.pieces
        cand_len = booking.piece_length_in
        cand_wid = booking.piece_width_in
        cand_hgt = booking.piece_height_in
        cand_gallons = booking.gallons
        cand_bulk_cuft = booking.bulk_cuft
        cand_product = booking.product
        cand_weight_lb = booking.weight_lb
        cand_weight_kg = float(booking.weight_kg)
        cand_volume_m3 = float(booking.volume_m3)

        for key in (
            "weight_lb", "pieces", "piece_length_in", "piece_width_in", "piece_height_in",
            "gallons", "bulk_cuft", "product",
        ):
            value = actual_measurements.get(key)
            if value is not None:
                if isinstance(value, (int, float)) and value <= 0:
                    raise ProofVerificationError(f"{key} must be above zero")
                if key == "weight_lb":
                    cand_weight_lb = float(value)
                elif key == "pieces":
                    cand_pieces = int(value)
                elif key == "piece_length_in":
                    cand_len = float(value)
                elif key == "piece_width_in":
                    cand_wid = float(value)
                elif key == "piece_height_in":
                    cand_hgt = float(value)
                elif key == "gallons":
                    cand_gallons = float(value)
                elif key == "bulk_cuft":
                    cand_bulk_cuft = float(value)
                elif key == "product":
                    cand_product = value

        if "weight_lb" in actual_measurements and actual_measurements["weight_lb"] is not None:
            effective_weight = lb_to_kg(cand_weight_lb)
            cand_weight_kg = effective_weight
        elif actual_weight_kg is not None:
            effective_weight = float(actual_weight_kg)
            cand_weight_kg = effective_weight
            cand_weight_lb = kg_to_lb(effective_weight)
        elif cand_weight_lb is not None:
            effective_weight = lb_to_kg(cand_weight_lb)
            cand_weight_kg = effective_weight
        else:
            effective_weight = cand_weight_kg
            cand_weight_lb = kg_to_lb(effective_weight)

        if booking.cargo_kind in {"BOX", "DECK"} and all((cand_pieces, cand_len, cand_wid, cand_hgt)):
            cand_volume_m3 = cuin_to_m3(cand_pieces * cand_len * cand_wid * cand_hgt)
        elif cand_gallons:
            cand_volume_m3 = gallons_to_m3(cand_gallons)
        elif cand_bulk_cuft:
            cand_volume_m3 = cuft_to_m3(cand_bulk_cuft)

        # Always check capacity across every later stop using candidate values BEFORE saving.
        later_stops = [
            RouteStopNode(
                stop_id=s.id, booking_id=s.booking_id, type=s.type,
                lat=s.lat, lng=s.lng,
                weight_kg=effective_weight if s.booking_id == booking.id else s.weight_kg,
                volume_m3=cand_volume_m3 if s.booking_id == booking.id else s.volume_m3,
                ready_at=s.ready_at, deliver_by=s.deliver_by, service_time_min=s.service_time_min,
            )
            for s in db.query(Stop).filter(Stop.trip_id == trip.id, Stop.seq > stop.seq, Stop.status != "DONE").order_by(Stop.seq.asc()).all()
        ]
        orig_load_kg, orig_load_m3 = truck.load_kg, truck.load_m3
        truck.load_kg = float(orig_load_kg or 0.0) + effective_weight
        truck.load_m3 = float(orig_load_m3 or 0.0) + cand_volume_m3
        try:
            # At pickup, block ONLY for capacity/cargo fit; late deadlines produce warnings instead.
            ok_route = check_route(truck, later_stops, now, cfg.avg_speed_kmh, check_deadlines=False)
        finally:
            truck.load_kg, truck.load_m3 = orig_load_kg, orig_load_m3
        if not ok_route:
            raise ProofVerificationError("Actual weight or volume exceeds capacity on later stops; cannot load")

        if truck.truck_type_code:
            # Temporarily test candidate attributes via US capacity check, restoring on failure.
            saved_attrs = {
                "weight_kg": booking.weight_kg,
                "weight_lb": booking.weight_lb,
                "volume_m3": booking.volume_m3,
                "pieces": booking.pieces,
                "piece_length_in": booking.piece_length_in,
                "piece_width_in": booking.piece_width_in,
                "piece_height_in": booking.piece_height_in,
                "gallons": booking.gallons,
                "bulk_cuft": booking.bulk_cuft,
                "product": booking.product,
            }
            booking.weight_kg = cand_weight_kg
            booking.weight_lb = cand_weight_lb
            booking.volume_m3 = cand_volume_m3
            booking.pieces = cand_pieces
            booking.piece_length_in = cand_len
            booking.piece_width_in = cand_wid
            booking.piece_height_in = cand_hgt
            booking.gallons = cand_gallons
            booking.bulk_cuft = cand_bulk_cuft
            booking.product = cand_product
            pickup_node = RouteStopNode(
                stop_id=stop.id, booking_id=booking.id, type="PICKUP", lat=stop.lat, lng=stop.lng,
                weight_kg=effective_weight, volume_m3=cand_volume_m3,
            )
            ok_us = us_capacity_check(db, truck, [pickup_node, *later_stops])[0]
            if not ok_us:
                for attr, val in saved_attrs.items():
                    setattr(booking, attr, val)
                raise ProofVerificationError("Actual cargo measurements exceed truck space or require review")
        else:
            booking.weight_kg = cand_weight_kg
            booking.weight_lb = cand_weight_lb
            booking.volume_m3 = cand_volume_m3
            booking.pieces = cand_pieces
            booking.piece_length_in = cand_len
            booking.piece_width_in = cand_wid
            booking.piece_height_in = cand_hgt
            booking.gallons = cand_gallons
            booking.bulk_cuft = cand_bulk_cuft
            booking.product = cand_product

        if actual_weight_kg is not None or ("weight_lb" in actual_measurements and actual_measurements["weight_lb"] is not None):
            booking.actual_weight_kg = effective_weight
            for s in db.query(Stop).filter(Stop.booking_id == booking.id).all():
                s.weight_kg = effective_weight
                s.volume_m3 = cand_volume_m3

        if booking.cargo_kind in {"TANK", "BULK"} and booking.product:
            truck.last_product = booking.product
            truck.cleaning_recorded = False

        truck.load_kg += effective_weight
        truck.load_m3 += cand_volume_m3
        booking.status = "PICKED_UP"

    elif stop.type == "DROP" and booking is not None:
        truck.load_kg = max(0.0, float(truck.load_kg) - float(booking.weight_kg))
        truck.load_m3 = max(0.0, float(truck.load_m3) - float(booking.volume_m3))
        if booking.status != "CANCELLED":
            booking.status = "DELIVERED"
        assignment = db.query(TruckCustomerAssignment).filter_by(booking_id=booking.id).first()
        if assignment:
            assignment.status = "COMPLETED" if booking.status == "DELIVERED" else "CANCELLED"
            assignment.ended_at = now

    stop.status = "DONE"
    stop.proof_photo = photo_url

    # This session uses autoflush=False; persist the status change before asking
    # the database whether any active stops remain on the trip.
    db.flush()
    remaining = db.query(Stop).filter(Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"])).count()
    if remaining == 0:
        trip.status = "COMPLETED"
        trip.ended_at = now
        truck.status = "IDLE"
    truck.version += 1
    db.flush()

    recommended_offer = None
    if stop.type == "DROP" or remaining == 0:
        recommended_offer = recommend_for_truck(db, truck, now)
    late_warnings = []
    if stop.type == "PICKUP" and remaining > 0:
        pending_after = (
            db.query(Stop)
            .filter(Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"]))
            .order_by(Stop.seq.asc())
            .all()
        )
        late_warnings = _recalculate_etas(truck, pending_after, now, cfg.avg_speed_kmh)
    db.commit()

    return {
        "stop_id": stop.id,
        "status": "DONE",
        "truck_status": truck.status,
        "truck_load_kg": truck.load_kg,
        "recommended_offer_id": recommended_offer.id if recommended_offer else None,
        "late_warnings": late_warnings,
    }


def cancel_booking(db: Session, booking_id: str, now: datetime | None = None) -> dict:
    """PDF Section 11: Cancellation before pickup frees stops & rechecks; after pickup keeps space until unloaded."""
    now = now or datetime.utcnow()
    booking = db.query(Booking).filter_by(id=booking_id).first()
    if not booking:
        raise ValueError("Booking not found")

    if booking.status == "DELIVERED":
        raise ValueError("Delivered booking cannot be cancelled")
    if booking.status == "CANCELLED":
        raise ValueError("Booking is already cancelled")

    if booking.status == "PICKED_UP":
        booking.status = "CANCELLED"
        assignment = db.query(TruckCustomerAssignment).filter_by(booking_id=booking.id).first()
        if assignment:
            assignment.status = "CANCELLED"
            assignment.ended_at = now
        booking.notes = "Cancelled after pickup; space remains used until unloaded at return/new drop."
        db.commit()
        return {"booking_id": booking.id, "status": "CANCELLED", "after_pickup": True}

    # Before pickup: expire any pending offers, remove stops, increment truck version, recheck waiting
    for off in db.query(Offer).filter(Offer.booking_id == booking.id, Offer.status == "PENDING").all():
        off.status = "EXPIRED"

    truck = db.query(Truck).filter_by(id=booking.truck_id).first() if booking.truck_id else None
    db.query(Stop).filter(Stop.booking_id == booking.id, Stop.status != "DONE").delete(synchronize_session=False)
    booking.status = "CANCELLED"
    assignment = db.query(TruckCustomerAssignment).filter_by(booking_id=booking.id).first()
    if assignment:
        assignment.status = "CANCELLED"
        assignment.ended_at = now
    booking.truck_id = None
    recommended_offer = None
    if truck:
        truck.version += 1
        db.flush()
        trip = db.query(Trip).filter(Trip.truck_id == truck.id, Trip.status == "ACTIVE").first()
        if trip and db.query(Stop).filter(
            Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"])
        ).count() == 0:
            trip.status = "COMPLETED"
            trip.ended_at = now
            if truck.status != "BREAKDOWN":
                truck.status = "IDLE"
        recommended_offer = recommend_for_truck(db, truck, now)
    db.commit()
    return {
        "booking_id": booking.id,
        "status": "CANCELLED",
        "after_pickup": False,
        "recommended_offer_id": recommended_offer.id if recommended_offer else None,
    }


def report_breakdown(db: Session, truck_id: str, now: datetime | None = None) -> dict:
    """PDF Section 11: Breakdown stops new offers, expires pending offers, flags active bookings for transfer."""
    now = now or datetime.utcnow()
    truck = db.query(Truck).filter_by(id=truck_id).first()
    if not truck:
        raise ValueError("Truck not found")

    truck.status = "BREAKDOWN"
    truck.lifecycle_status = "UNDER_REPAIR"
    truck.breakdown_lat = truck.current_lat
    truck.breakdown_lng = truck.current_lng
    truck.breakdown_at = now
    truck.version += 1
    for off in db.query(Offer).filter(Offer.truck_id == truck.id, Offer.status == "PENDING").all():
        off.status = "EXPIRED"

    affected = db.query(Booking).filter(Booking.truck_id == truck.id, Booking.status.in_(["ASSIGNED", "PICKED_UP"])).all()
    transfer_ids = []
    for b in affected:
        if b.status == "PICKED_UP":
            b.notes = f"Transfer pickup needed at breakdown ({truck.current_lat}, {truck.current_lng})"
        else:
            b.status = "WAITING"
            b.truck_id = None
            db.query(Stop).filter(Stop.booking_id == b.id, Stop.status != "DONE").delete(synchronize_session=False)
        transfer_ids.append(b.id)
    trip = db.query(Trip).filter(Trip.truck_id == truck.id, Trip.status == "ACTIVE").first()
    if trip:
        # Clean up any uncompleted COLLECT stops assigned to the newly broken truck.
        db.query(Stop).filter(
            Stop.trip_id == trip.id, Stop.type == "COLLECT", Stop.status != "DONE"
        ).delete(synchronize_session=False)
        db.flush()
    if trip and db.query(Stop).filter(
        Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"])
    ).count() == 0:
        trip.status = "COMPLETED"
        trip.ended_at = now
    db.commit()
    return {"truck_id": truck.id, "status": "BREAKDOWN", "affected_bookings": transfer_ids}


def transfer_booking_load(
    db: Session,
    from_truck_id: str,
    booking_id: str,
    to_truck_id: str,
    handover_photo_url: str | None = None,
    handover_code: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Schedule a breakdown transfer by inserting a COLLECT stop (at breakdown location) before DROP.

    The load physically stays on from_truck until the COLLECT stop is completed
    with the bound, unexpired handover code and photo proof.
    """
    now = now or datetime.utcnow()
    if from_truck_id == to_truck_id:
        raise ValueError("Source and destination trucks must be different")

    cfg = get_settings(db)
    # Lock trucks in deterministic id order to avoid deadlocks under concurrency.
    ids_sorted = sorted((from_truck_id, to_truck_id))
    locked = {
        t.id: t
        for t in db.query(Truck).filter(Truck.id.in_(ids_sorted)).order_by(Truck.id.asc()).with_for_update().all()
    }
    from_truck = locked.get(from_truck_id)
    to_truck = locked.get(to_truck_id)
    if not from_truck or not to_truck:
        raise ValueError("Truck not found")
    if from_truck.status != "BREAKDOWN":
        raise ProofVerificationError("Load transfer is allowed only from a BREAKDOWN truck")

    breakdown_lat = from_truck.breakdown_lat if from_truck.breakdown_lat is not None else from_truck.current_lat
    breakdown_lng = from_truck.breakdown_lng if from_truck.breakdown_lng is not None else from_truck.current_lng
    if breakdown_lat is None or breakdown_lng is None:
        raise ProofVerificationError("Breakdown truck location is unavailable for COLLECT stop")

    booking = db.query(Booking).filter_by(id=booking_id).with_for_update().first()
    if not booking or booking.truck_id != from_truck.id:
        raise ValueError("Booking is not assigned to the source truck")

    existing_collect = (
        db.query(Stop.id)
        .filter(
            Stop.booking_id == booking.id,
            Stop.type == "COLLECT",
            Stop.status.in_(["PENDING", "ARRIVED"]),
        )
        .first()
    )
    if existing_collect is not None:
        raise ProofVerificationError("Booking already has a pending transfer COLLECT stop")

    drop_stop = (
        db.query(Stop)
        .filter(Stop.booking_id == booking.id, Stop.type == "DROP", Stop.status != "DONE")
        .first()
    )
    if booking.status not in {"PICKED_UP", "CANCELLED"} or drop_stop is None:
        raise ProofVerificationError("Only loaded cargo with a pending drop stop can be transferred")

    if not is_truck_dispatch_ready(db, to_truck) or to_truck.status not in {"IDLE", "ON_TRIP"}:
        raise ProofVerificationError("Destination truck is not available for transfer")

    driver = db.query(Driver).filter_by(truck_id=to_truck.id).first()
    active_on_target = get_truck_onboard_bookings(db, to_truck.id)
    target_materials = [b.material_type for b in active_on_target if b.material_type]
    if not compatible(to_truck, booking, target_materials, driver, now, cfg, active_on_target):
        raise ProofVerificationError("Destination truck is not compatible with this cargo")

    # Insert BOTH COLLECT (at breakdown location) and DROP (COLLECT before DROP).
    existing_stops = get_truck_active_stops(db, to_truck.id)
    collect_node = RouteStopNode(
        stop_id=None,
        booking_id=booking.id,
        type="COLLECT",
        lat=float(breakdown_lat),
        lng=float(breakdown_lng),
        weight_kg=booking.weight_kg,
        volume_m3=booking.volume_m3,
        service_time_min=15,
    )
    transfer_drop_node = RouteStopNode(
        stop_id=drop_stop.id,
        booking_id=booking.id,
        type="DROP",
        lat=drop_stop.lat,
        lng=drop_stop.lng,
        weight_kg=booking.weight_kg,
        volume_m3=booking.volume_m3,
        deliver_by=drop_stop.deliver_by or booking.deliver_by,
        service_time_min=drop_stop.service_time_min,
    )
    old_km = route_km(float(to_truck.current_lat), float(to_truck.current_lng), existing_stops) if existing_stops else 0.0
    feasible_route = None
    last = len(existing_stops)
    for i in range(last + 1):
        for j in range(i, last + 1):
            candidate = (
                existing_stops[:i]
                + [collect_node]
                + existing_stops[i:j]
                + [transfer_drop_node]
                + existing_stops[j:]
            )
            if not check_route(to_truck, candidate, now, cfg.avg_speed_kmh):
                continue
            if not us_capacity_check(db, to_truck, candidate)[0]:
                continue
            if existing_stops:
                extra_km = max(0.0, route_km(float(to_truck.current_lat), float(to_truck.current_lng), candidate) - old_km)
                if extra_km > cfg.max_detour_km:
                    continue
            else:
                if distance_km(float(to_truck.current_lat), float(to_truck.current_lng), float(breakdown_lat), float(breakdown_lng)) > cfg.max_empty_pickup_km:
                    continue
            feasible_route = candidate
            break
        if feasible_route is not None:
            break
    if feasible_route is None:
        raise ProofVerificationError("Destination truck cannot reach breakdown, fit cargo, or meet its delivery deadline")

    new_trip = db.query(Trip).filter(Trip.truck_id == to_truck.id, Trip.status == "ACTIVE").first()
    if new_trip is None:
        new_trip = Trip(truck_id=to_truck.id, driver_id=driver.id if driver else None, status="ACTIVE", started_at=now)
        db.add(new_trip)
        db.flush()

    done_count = db.query(Stop).filter(Stop.trip_id == new_trip.id, Stop.status == "DONE").count()
    existing_by_id = {
        s.id: s for s in db.query(Stop).filter(Stop.trip_id == new_trip.id, Stop.status != "DONE").all()
    }
    collect_stop = Stop(
        trip_id=new_trip.id,
        booking_id=booking.id,
        type="COLLECT",
        lat=float(breakdown_lat),
        lng=float(breakdown_lng),
        seq=done_count + 1,
        status="PENDING",
        weight_kg=booking.weight_kg,
        volume_m3=booking.volume_m3,
        service_time_min=15,
    )
    db.add(collect_stop)
    db.flush()
    drop_stop.trip_id = new_trip.id
    drop_stop.status = "PENDING"
    existing_by_id[drop_stop.id] = drop_stop

    saved_stops: list[Stop] = []
    for seq_num, node in enumerate(feasible_route, start=done_count + 1):
        stop_obj = collect_stop if node.type == "COLLECT" and node.stop_id is None else existing_by_id.get(node.stop_id)
        if stop_obj is None:
            continue
        stop_obj.trip_id = new_trip.id
        stop_obj.seq = seq_num
        saved_stops.append(stop_obj)

    to_truck.version += 1
    db.flush()
    _recalculate_etas(to_truck, saved_stops, now, cfg.avg_speed_kmh)
    db.commit()

    return {
        "status": "COLLECT_SCHEDULED",
        "booking_id": booking.id,
        "from_truck_id": from_truck.id,
        "to_truck_id": to_truck.id,
        "to_trip_id": new_trip.id,
        "collect_stop_id": collect_stop.id,
        "drop_stop_id": drop_stop.id,
        "from_truck_status": from_truck.status,
        "to_truck_status": to_truck.status,
    }


def expire_stale_offers_and_bookings(db: Session, now: datetime | None = None) -> dict:
    """PDF Section 6: Expire timed-out offers (try next truck) and waiting bookings past deliver_by."""
    now = now or datetime.utcnow()
    expired_offers = db.query(Offer).filter(Offer.status == "PENDING", Offer.expires_at < now).all()
    rematched = 0
    for off in expired_offers:
        off.status = "EXPIRED"
        b = db.query(Booking).filter_by(id=off.booking_id).first()
        if b and b.status == "OFFERED":
            b.status = "WAITING"
            db.flush()
            match_and_offer_booking(db, b, now)
            rematched += 1

    expired_bookings = db.query(Booking).filter(Booking.status.in_(["NEW", "WAITING"]), Booking.deliver_by < now).all()
    for b in expired_bookings:
        b.status = "EXPIRED"

    db.commit()
    return {"expired_offers": len(expired_offers), "rematched": rematched, "expired_bookings": len(expired_bookings)}
