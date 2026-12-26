"""Offer lifecycle, GPS tracking, OTP stop completion, waiting queue, and problem handlers (PDF Sections 6-11)."""
from __future__ import annotations

from datetime import datetime, timedelta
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
    get_truck_onboard_materials,
    is_truck_dispatch_ready,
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
    if not matches:
        booking.status = "WAITING"
        db.flush()
        return {"status": "WAITING", "booking_id": booking.id, "offer": None}

    best = matches[0]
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
    active_bookings = db.query(Booking).filter(
        Booking.truck_id == truck.id, Booking.status.in_(["ASSIGNED", "PICKED_UP", "CANCELLED"])
    ).all()
    materials = get_truck_onboard_materials(db, truck.id)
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
        active_bookings = (
            db.query(Booking)
            .filter(Booking.truck_id == truck.id, Booking.status.in_(["ASSIGNED", "PICKED_UP", "CANCELLED"]))
            .all()
        )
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

    if stop.type in {"PICKUP", "DROP"}:
        if not photo_url or not photo_url.strip():
            raise ProofVerificationError("Photo proof is required (GPS alone cannot complete pickup/delivery)")
        if stop.type == "DROP":
            pickup = db.query(Stop).filter(
                Stop.trip_id == trip.id,
                Stop.booking_id == stop.booking_id,
                Stop.type == "PICKUP",
            ).first()
            pickup_completed = pickup is not None and pickup.status == "DONE"
            already_onboard = booking is not None and booking.status in {"PICKED_UP", "CANCELLED", "DELIVERED"}
            if not pickup_completed and not already_onboard:
                raise ProofVerificationError("Booking must be picked up before delivery")
        attempts_field = "pickup_otp_attempts" if stop.type == "PICKUP" else "drop_otp_attempts"
        current_attempts = int(getattr(booking, attempts_field, 0) or 0)
        if current_attempts >= MAX_OTP_ATTEMPTS:
            raise OtpAttemptsExceededError("Too many invalid OTP attempts for this stop")
        expected_otp = booking.pickup_otp if stop.type == "PICKUP" else booking.drop_otp
        if not otp or otp.strip() != expected_otp:
            setattr(booking, attempts_field, current_attempts + 1)
            db.commit()
            raise ProofVerificationError("Invalid OTP for stop completion")

    if stop.type == "PICKUP" and booking is not None:
        actual_measurements = actual_measurements or {}
        for key in (
            "weight_lb", "pieces", "piece_length_in", "piece_width_in", "piece_height_in",
            "gallons", "bulk_cuft", "product",
        ):
            value = actual_measurements.get(key)
            if value is not None:
                if isinstance(value, (int, float)) and value <= 0:
                    raise ProofVerificationError(f"{key} must be above zero")
                setattr(booking, key, value)
        if booking.weight_lb is not None:
            booking.weight_kg = lb_to_kg(booking.weight_lb)
            effective_weight = booking.weight_kg
        else:
            effective_weight = float(actual_weight_kg) if actual_weight_kg is not None else float(booking.weight_kg)
            booking.weight_lb = kg_to_lb(effective_weight)
        if booking.cargo_kind in {"BOX", "DECK"} and all((booking.pieces, booking.piece_length_in, booking.piece_width_in, booking.piece_height_in)):
            booking.volume_m3 = cuin_to_m3(booking.pieces * booking.piece_length_in * booking.piece_width_in * booking.piece_height_in)
        elif booking.gallons:
            booking.volume_m3 = gallons_to_m3(booking.gallons)
        elif booking.bulk_cuft:
            booking.volume_m3 = cuft_to_m3(booking.bulk_cuft)
        need_later_stops = bool(actual_measurements) or (actual_weight_kg is not None and actual_weight_kg != booking.weight_kg)
        later_stops = []
        if need_later_stops:
            later_stops = [
                RouteStopNode(
                    stop_id=s.id, booking_id=s.booking_id, type=s.type,
                    lat=s.lat, lng=s.lng, weight_kg=s.weight_kg, volume_m3=s.volume_m3,
                    ready_at=s.ready_at, deliver_by=s.deliver_by, service_time_min=s.service_time_min,
                )
                for s in db.query(Stop).filter(Stop.trip_id == trip.id, Stop.seq > stop.seq, Stop.status != "DONE").order_by(Stop.seq.asc()).all()
            ]
        if actual_weight_kg is not None and actual_weight_kg != booking.weight_kg:
            # PDF Section 8: If actual weight differs, recheck later stops before loading
            orig_load = truck.load_kg
            truck.load_kg = orig_load + effective_weight
            ok = check_route(truck, later_stops, now, cfg.avg_speed_kmh)
            truck.load_kg = orig_load
            if not ok:
                raise ProofVerificationError("Actual weight exceeds capacity on later stops; cannot load")
            booking.actual_weight_kg = effective_weight
            booking.weight_kg = effective_weight
            for s in db.query(Stop).filter(Stop.booking_id == booking.id).all():
                s.weight_kg = effective_weight

        if truck.truck_type_code:
            pickup_node = RouteStopNode(
                stop_id=stop.id, booking_id=booking.id, type="PICKUP", lat=stop.lat, lng=stop.lng,
                weight_kg=effective_weight, volume_m3=booking.volume_m3,
            )
            if not us_capacity_check(db, truck, [pickup_node, *later_stops])[0]:
                raise ProofVerificationError("Actual cargo measurements exceed truck space or require review")

        if booking.cargo_kind in {"TANK", "BULK"} and booking.product:
            truck.last_product = booking.product
            truck.cleaning_recorded = False

        truck.load_kg += effective_weight
        truck.load_m3 += float(booking.volume_m3)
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
    db.commit()

    return {
        "stop_id": stop.id,
        "status": "DONE",
        "truck_status": truck.status,
        "truck_load_kg": truck.load_kg,
        "recommended_offer_id": recommended_offer.id if recommended_offer else None,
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
    if trip and db.query(Stop).filter(
        Stop.trip_id == trip.id, Stop.status.in_(["PENDING", "ARRIVED"])
    ).count() == 0:
        trip.status = "COMPLETED"
        trip.ended_at = now
    db.commit()
    return {"truck_id": truck.id, "status": "BREAKDOWN", "affected_bookings": transfer_ids}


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
