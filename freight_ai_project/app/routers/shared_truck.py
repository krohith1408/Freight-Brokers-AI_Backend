"""Shared Truck Freight APIs (PDF Section 10 + Settings, Simulator Seed, & Recommendations)."""
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.shared_truck import (
    Booking, Driver, LogisticsCompany, Offer, SharedCustomer, SharedTruckSettings,
    Stop, Trip, Truck, TruckCustomerAssignment, TruckDriverAssignment, TruckType
)
from app.auth import authenticate_dependency
from app.services.shared_truck.matching import get_settings
from app.services.shared_truck.notifications import send_customer_delivery_otp, send_customer_pickup_otp
from app.services.shared_truck.operations import (
    OfferExpiredError,
    OfferStaleError,
    ProofVerificationError,
    accept_offer,
    cancel_booking,
    complete_stop,
    expire_stale_offers_and_bookings,
    match_and_offer_booking,
    recommend_for_truck,
    reject_offer,
    report_breakdown,
    update_truck_location,
)
from email_extractor.api.routes import protect
from app.auth import require_role

router = APIRouter(prefix="/api/v1/shared", tags=["Shared Truck Freight"], dependencies=[Depends(protect)])
_require_broker = require_role("ADMIN", "BROKER")


def _is_admin(identity: dict) -> bool:
    return (identity.get("role") or "").upper() == "ADMIN"


def _visible_truck_ids(db: Session, identity: dict) -> set[str] | None:
    if _is_admin(identity):
        return None
    company_ids = [row[0] for row in db.query(LogisticsCompany.id).filter_by(owner_user_id=identity.get("user_id")).all()]
    return {row[0] for row in db.query(Truck.id).filter(Truck.logistics_company_id.in_(company_ids)).all()} if company_ids else set()


def _check_company_owner(db: Session, company_id: str, identity: dict) -> LogisticsCompany:
    company = db.query(LogisticsCompany).filter_by(id=company_id).first()
    if company is None:
        raise HTTPException(404, "Logistics company not found")
    if not _is_admin(identity) and company.owner_user_id != identity.get("user_id"):
        raise HTTPException(404, "Logistics company not found")
    return company


def _check_truck_owner(db: Session, truck_id: str, identity: dict) -> Truck:
    truck = db.query(Truck).filter_by(id=truck_id).first()
    if truck is None:
        raise HTTPException(404, "Truck not found")
    if not _is_admin(identity):
        if truck.logistics_company_id is None:
            raise HTTPException(404, "Truck not found")
        _check_company_owner(db, truck.logistics_company_id, identity)
    return truck


def _check_customer_owner(db: Session, customer_id: str, identity: dict) -> SharedCustomer:
    customer = db.query(SharedCustomer).filter_by(id=customer_id).first()
    if customer is None or (not _is_admin(identity) and customer.owner_user_id != identity.get("user_id")):
        raise HTTPException(404, "Customer not found")
    return customer


def _check_booking_owner(db: Session, booking: Booking, identity: dict) -> None:
    _check_customer_owner(db, booking.customer_id, identity)


def _driver_for_identity(db: Session, identity: dict) -> Driver:
    email = (identity.get("email") or "").strip().casefold()
    driver = db.query(Driver).filter(func.lower(func.trim(Driver.email)) == email).first() if email else None
    if driver is None:
        raise HTTPException(403, "No driver profile is linked to this login")
    return driver


def _check_driver_assigned_to_truck(db: Session, truck_id: str, identity: dict) -> Driver:
    driver = _driver_for_identity(db, identity)
    active_assignment = db.query(TruckDriverAssignment).filter_by(
        driver_id=driver.id, truck_id=truck_id, status="ACTIVE"
    ).first()
    if driver.truck_id != truck_id and active_assignment is None:
        raise HTTPException(403, "This truck is not assigned to the authenticated driver")
    return driver


class TruckCreate(BaseModel):
    reg_no: str
    logistics_company_id: Optional[str] = None
    truck_type_id: Optional[str] = None
    body_type: str = "DRY_VAN"
    max_weight_kg: float
    max_volume_m3: float
    cost_per_km: float = 25.0
    load_kg: float = 0.0
    load_m3: float = 0.0
    current_lat: Optional[float] = None
    current_lng: Optional[float] = None
    documents_valid: bool = True
    status: str = "IDLE"
    lifecycle_status: str = Field(default="ONBOARDING", pattern="^(ONBOARDING|READY_TO_LOAD|UNDER_REPAIR|REPAIRED)$")


class LogisticsCompanyCreate(BaseModel):
    name: str
    registration_no: Optional[str] = None
    contact_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None


class LogisticsCompanyStatusUpdate(BaseModel):
    status: str = Field(pattern="^(ONBOARDING|ACTIVE|SUSPENDED)$")


class TruckTypeCreate(BaseModel):
    code: str
    name: str
    body_type: str
    wheel_count: Optional[int] = None
    axle_count: Optional[int] = None
    default_max_weight_kg: Optional[float] = None
    default_max_volume_m3: Optional[float] = None
    description: Optional[str] = None


class TruckLifecycleUpdate(BaseModel):
    lifecycle_status: str = Field(pattern="^(ONBOARDING|READY_TO_LOAD|UNDER_REPAIR|REPAIRED)$")


class TruckDriverAssignRequest(BaseModel):
    driver_id: str


class DriverCreate(BaseModel):
    name: str
    phone: str
    licence_no: str
    licence_expiry: str
    email: Optional[str] = None
    truck_id: Optional[str] = None


class CustomerCreate(BaseModel):
    name: str
    phone: str
    address: Optional[str] = None
    gst_no: Optional[str] = None


class SettingsUpdate(BaseModel):
    max_detour_km: Optional[float] = None
    max_empty_pickup_km: Optional[float] = None
    offer_expiry_seconds: Optional[int] = None
    gps_max_age_seconds: Optional[int] = None
    arrival_radius_meters: Optional[float] = None
    search_radius_km: Optional[float] = None
    wait_bonus_per_hour: Optional[float] = None
    avg_speed_kmh: Optional[float] = None


class BookingCreate(BaseModel):
    customer_id: str
    pickup_lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    pickup_lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    drop_lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    drop_lng: float = Field(ge=-180, le=180, allow_inf_nan=False)
    weight_kg: float = Field(gt=0, allow_inf_nan=False)
    volume_m3: float = Field(gt=0, allow_inf_nan=False)
    material_type: str = "GENERAL"
    price: float = Field(gt=0, allow_inf_nan=False)
    ready_at: datetime
    deliver_by: datetime

    @model_validator(mode="after")
    def delivery_after_ready(self):
        if self.deliver_by <= self.ready_at:
            raise ValueError("deliver_by must be after ready_at")
        return self


class TripCreate(BaseModel):
    truck_id: str
    driver_id: Optional[str] = None
    end_lat: float
    end_lng: float


class LocationUpdate(BaseModel):
    lat: float
    lng: float
    speed: float = 0.0


class StopCompleteRequest(BaseModel):
    otp: str
    photo_url: str
    actual_weight_kg: Optional[float] = None


@router.get("/settings", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def get_shared_settings(db: Session = Depends(get_db)):
    return get_settings(db)


@router.post("/logistics-companies", status_code=201, dependencies=[Depends(_require_broker)])
def create_logistics_company(payload: LogisticsCompanyCreate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    company = LogisticsCompany(**payload.model_dump(), owner_user_id=None if _is_admin(identity) else identity.get("user_id"))
    db.add(company)
    db.commit()
    db.refresh(company)
    return company


@router.get("/logistics-companies", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_logistics_companies(db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    query = db.query(LogisticsCompany)
    if not _is_admin(identity):
        query = query.filter_by(owner_user_id=identity.get("user_id"))
    return query.order_by(LogisticsCompany.created_at.desc()).all()


@router.patch("/logistics-companies/{company_id}/status", dependencies=[Depends(_require_broker)])
def update_logistics_company_status(company_id: str, payload: LogisticsCompanyStatusUpdate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    company = _check_company_owner(db, company_id, identity)
    company.status = payload.status
    db.commit()
    db.refresh(company)
    return company


@router.post("/truck-types", status_code=201, dependencies=[Depends(require_role("ADMIN"))])
def create_truck_type(payload: TruckTypeCreate, db: Session = Depends(get_db)):
    if db.query(TruckType).filter_by(code=payload.code.strip().upper()).first():
        raise HTTPException(409, "Truck type code already exists")
    data = payload.model_dump()
    data["code"] = data["code"].strip().upper()
    truck_type = TruckType(**data)
    db.add(truck_type)
    db.commit()
    db.refresh(truck_type)
    return truck_type


@router.get("/truck-types", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_truck_types(db: Session = Depends(get_db)):
    return db.query(TruckType).filter_by(is_active=True).order_by(TruckType.name).all()


@router.patch("/settings", dependencies=[Depends(require_role("ADMIN"))])
def update_shared_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    cfg = get_settings(db)
    for k, v in payload.model_dump(exclude_none=True).items():
        setattr(cfg, k, v)
    db.commit()
    db.refresh(cfg)
    return cfg


@router.post("/trucks", status_code=201, dependencies=[Depends(_require_broker)])
def create_truck(payload: TruckCreate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    if db.query(Truck).filter_by(reg_no=payload.reg_no).first():
        raise HTTPException(409, "Truck reg_no already exists")
    if payload.logistics_company_id:
        _check_company_owner(db, payload.logistics_company_id, identity)
    elif not _is_admin(identity):
        raise HTTPException(403, "A broker-owned logistics company is required")
    if payload.truck_type_id and not db.query(TruckType).filter_by(id=payload.truck_type_id, is_active=True).first():
        raise HTTPException(404, "Active truck type not found")
    truck = Truck(
        **payload.model_dump(),
        last_gps_at=datetime.utcnow() if payload.current_lat is not None else None,
    )
    db.add(truck)
    db.commit()
    db.refresh(truck)
    return truck


@router.get("/trucks", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_trucks(db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    query = db.query(Truck)
    visible = _visible_truck_ids(db, identity)
    if visible is not None:
        query = query.filter(Truck.id.in_(visible))
    return query.order_by(Truck.created_at.desc()).all()


@router.get("/trucks/{truck_id}", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def get_truck_detail(truck_id: str, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    truck = _check_truck_owner(db, truck_id, identity)
    company = db.query(LogisticsCompany).filter_by(id=truck.logistics_company_id).first() if truck.logistics_company_id else None
    truck_type = db.query(TruckType).filter_by(id=truck.truck_type_id).first() if truck.truck_type_id else None
    driver_assignments = db.query(TruckDriverAssignment).filter_by(truck_id=truck.id).order_by(TruckDriverAssignment.assigned_at.desc()).all()
    customer_assignments = db.query(TruckCustomerAssignment).filter_by(truck_id=truck.id).order_by(TruckCustomerAssignment.assigned_at.desc()).all()
    return {
        "truck": truck,
        "logistics_company": company,
        "truck_type": truck_type,
        "driver_assignments": [
            {"assignment": item, "driver": db.query(Driver).filter_by(id=item.driver_id).first()}
            for item in driver_assignments
        ],
        "customer_assignments": [
            {
                "assignment": item,
                "customer": db.query(SharedCustomer).filter_by(id=item.customer_id).first(),
                "booking": _booking_view(db.get(Booking, item.booking_id)),
            }
            for item in customer_assignments
        ],
    }


@router.patch("/trucks/{truck_id}/lifecycle", dependencies=[Depends(_require_broker)])
def update_truck_lifecycle(truck_id: str, payload: TruckLifecycleUpdate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    truck = _check_truck_owner(db, truck_id, identity)
    truck.lifecycle_status = payload.lifecycle_status
    if payload.lifecycle_status == "UNDER_REPAIR":
        truck.status = "BREAKDOWN"
        truck.version += 1
    elif payload.lifecycle_status in {"READY_TO_LOAD", "REPAIRED"} and truck.status == "BREAKDOWN":
        truck.status = "IDLE"
        truck.version += 1
    db.commit()
    db.refresh(truck)
    return truck


@router.post("/drivers", status_code=201, dependencies=[Depends(_require_broker)])
def create_driver(payload: DriverCreate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    if payload.truck_id:
        _check_truck_owner(db, payload.truck_id, identity)
    elif not _is_admin(identity):
        raise HTTPException(403, "A broker-owned truck is required")
    driver = Driver(**payload.model_dump(), owner_user_id=None if _is_admin(identity) else identity.get("user_id"))
    db.add(driver)
    db.flush()
    if driver.truck_id:
        db.add(TruckDriverAssignment(truck_id=driver.truck_id, driver_id=driver.id))
    db.commit()
    db.refresh(driver)
    return driver


@router.get("/trips/{trip_id}/stops")
def list_trip_stops(
    trip_id: str,
    db: Session = Depends(get_db),
    identity: dict = Depends(authenticate_dependency),
):
    trip = db.query(Trip).filter_by(id=trip_id).first()
    if trip is None:
        raise HTTPException(404, "Trip not found")
    role = (identity.get("role") or "").upper()
    if role == "DRIVER":
        driver = _driver_for_identity(db, identity)
        if trip.driver_id != driver.id:
            raise HTTPException(403, "This trip is not assigned to the authenticated driver")
    elif role not in {"ADMIN", "BROKER"}:
        raise HTTPException(403, "This user role cannot view trip stops")
    else:
        _check_truck_owner(db, trip.truck_id, identity)
    rows = db.query(Stop).filter_by(trip_id=trip.id).order_by(Stop.seq.asc()).all()
    return [
        {
            "id": stop.id,
            "trip_id": stop.trip_id,
            "booking_id": stop.booking_id,
            "type": stop.type,
            "lat": stop.lat,
            "lng": stop.lng,
            "seq": stop.seq,
            "status": stop.status,
            "eta": stop.eta,
        }
        for stop in rows
    ]


@router.get("/drivers", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_drivers(db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    query = db.query(Driver)
    if not _is_admin(identity):
        query = query.filter(Driver.owner_user_id == identity.get("user_id"))
    return query.all()


@router.get("/truck-driver-assignments", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_truck_driver_assignments(truck_id: Optional[str] = None, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    query = db.query(TruckDriverAssignment)
    if truck_id:
        _check_truck_owner(db, truck_id, identity)
        query = query.filter_by(truck_id=truck_id)
    else:
        visible = _visible_truck_ids(db, identity)
        if visible is not None:
            query = query.filter(TruckDriverAssignment.truck_id.in_(visible))
    return query.order_by(TruckDriverAssignment.assigned_at.desc()).all()


@router.post("/trucks/{truck_id}/drivers", status_code=201, dependencies=[Depends(_require_broker)])
def assign_driver_to_truck(truck_id: str, payload: TruckDriverAssignRequest, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    truck = _check_truck_owner(db, truck_id, identity)
    driver = db.query(Driver).filter_by(id=payload.driver_id).first()
    if not driver or (not _is_admin(identity) and driver.owner_user_id != identity.get("user_id")):
        raise HTTPException(404, "Truck or driver not found")
    now = datetime.utcnow()
    active = db.query(TruckDriverAssignment).filter_by(driver_id=driver.id, status="ACTIVE").all()
    for previous in active:
        previous.status = "ENDED"
        previous.ended_at = now
    driver.truck_id = truck.id
    assignment = TruckDriverAssignment(truck_id=truck.id, driver_id=driver.id, assigned_at=now)
    db.add(assignment)
    db.commit()
    db.refresh(assignment)
    return assignment


@router.get("/truck-customer-assignments", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_truck_customer_assignments(truck_id: Optional[str] = None, customer_id: Optional[str] = None, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    query = db.query(TruckCustomerAssignment)
    if truck_id:
        _check_truck_owner(db, truck_id, identity)
        query = query.filter_by(truck_id=truck_id)
    else:
        visible = _visible_truck_ids(db, identity)
        if visible is not None:
            query = query.filter(TruckCustomerAssignment.truck_id.in_(visible))
    if customer_id:
        _check_customer_owner(db, customer_id, identity)
        query = query.filter_by(customer_id=customer_id)
    return query.order_by(TruckCustomerAssignment.assigned_at.desc()).all()


@router.post("/customers", status_code=201, dependencies=[Depends(_require_broker)])
def create_shared_customer(payload: CustomerCreate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    cust = SharedCustomer(**payload.model_dump(), owner_user_id=None if _is_admin(identity) else identity.get("user_id"))
    db.add(cust)
    db.commit()
    db.refresh(cust)
    return cust


@router.get("/customers", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def list_shared_customers(db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    query = db.query(SharedCustomer)
    if not _is_admin(identity):
        query = query.filter_by(owner_user_id=identity.get("user_id"))
    return query.all()


@router.post("/bookings", status_code=201, dependencies=[Depends(_require_broker)])
def create_booking(payload: BookingCreate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    customer = _check_customer_owner(db, payload.customer_id, identity)
    booking = Booking(**payload.model_dump(), status="NEW")
    db.add(booking)
    db.flush()
    match_res = match_and_offer_booking(db, booking)
    db.commit()
    db.refresh(booking)
    return {"booking": _booking_view(booking), "matching": match_res}


def _booking_view(booking: Booking | None) -> dict | None:
    """Serialize a booking without exposing its private stop verification codes."""
    if booking is None:
        return None
    return {
        column.name: getattr(booking, column.name)
        for column in Booking.__table__.columns
        if column.name not in {"pickup_otp", "drop_otp"}
    }


@router.get("/bookings/{booking_id}", dependencies=[Depends(require_role("ADMIN", "BROKER", "VIEWER"))])
def get_booking_status(booking_id: str, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    booking = db.query(Booking).filter_by(id=booking_id).first()
    if not booking:
        raise HTTPException(404, "Booking not found")
    _check_booking_owner(db, booking, identity)
    truck = db.query(Truck).filter_by(id=booking.truck_id).first() if booking.truck_id else None
    drop_stop = db.query(Stop).filter(Stop.booking_id == booking.id, Stop.type == "DROP").first()
    return {
        "booking": _booking_view(booking),
        "truck_location": {"lat": truck.current_lat, "lng": truck.current_lng, "last_gps_at": truck.last_gps_at} if truck else None,
        "eta": drop_stop.eta if drop_stop else None,
    }


@router.post("/bookings/{booking_id}/cancel", dependencies=[Depends(_require_broker)])
def cancel_booking_route(booking_id: str, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    booking = db.query(Booking).filter_by(id=booking_id).first()
    if booking is None:
        raise HTTPException(404, "Booking not found")
    _check_booking_owner(db, booking, identity)
    try:
        return cancel_booking(db, booking_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/trips", status_code=201, dependencies=[Depends(_require_broker)])
def start_trip(payload: TripCreate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    truck = _check_truck_owner(db, payload.truck_id, identity)
    if payload.driver_id:
        driver = db.query(Driver).filter_by(id=payload.driver_id).first()
        if driver is None or (not _is_admin(identity) and driver.owner_user_id != identity.get("user_id")):
            raise HTTPException(404, "Driver not found")
        if driver.truck_id != truck.id:
            raise HTTPException(409, "Driver is not assigned to this truck")
    trip = Trip(truck_id=truck.id, driver_id=payload.driver_id, status="ACTIVE", started_at=datetime.utcnow())
    db.add(trip)
    db.flush()
    db.add(Stop(trip_id=trip.id, booking_id=None, type="END", lat=payload.end_lat, lng=payload.end_lng, seq=1, status="PENDING"))
    truck.status = "ON_TRIP"
    truck.version += 1
    db.commit()
    db.refresh(trip)
    return trip


@router.post("/trucks/{truck_id}/location", dependencies=[Depends(require_role("ADMIN", "BROKER", "DRIVER"))])
def post_truck_location(truck_id: str, payload: LocationUpdate, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    try:
        role = (identity.get("role") or "").upper()
        if role == "DRIVER":
            _check_driver_assigned_to_truck(db, truck_id, identity)
        else:
            _check_truck_owner(db, truck_id, identity)
        result = update_truck_location(db, truck_id, payload.lat, payload.lng, payload.speed)
        notifications = []
        for stop_id in result.get("arrived_stops", []):
            stop = db.query(Stop).filter_by(id=stop_id).first()
            booking = db.query(Booking).filter_by(id=stop.booking_id).first() if stop and stop.booking_id else None
            customer = db.query(SharedCustomer).filter_by(id=booking.customer_id).first() if booking else None
            if not stop or not booking or not customer:
                continue
            if stop.type == "PICKUP":
                sent = send_customer_pickup_otp(customer.phone, booking.pickup_otp)
                notifications.append({"stop_id": stop.id, "event": "pickup", "sent": sent})
            elif stop.type == "DROP":
                sent = send_customer_delivery_otp(customer.phone, booking.drop_otp)
                notifications.append({"stop_id": stop.id, "event": "delivery", "sent": sent})
        result["customer_otp_notifications"] = notifications
        return result
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/trucks/{truck_id}/breakdown", dependencies=[Depends(_require_broker)])
def post_truck_breakdown(truck_id: str, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    try:
        _check_truck_owner(db, truck_id, identity)
        return report_breakdown(db, truck_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/offers/{offer_id}/accept", dependencies=[Depends(_require_broker)])
def accept_offer_route(offer_id: str, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    try:
        offer = db.query(Offer).filter_by(id=offer_id).first()
        if offer is None:
            raise HTTPException(404, "Offer not found")
        _check_truck_owner(db, offer.truck_id, identity)
        return accept_offer(db, offer_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OfferExpiredError, OfferStaleError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/offers/{offer_id}/reject", dependencies=[Depends(_require_broker)])
def reject_offer_route(offer_id: str, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    try:
        offer = db.query(Offer).filter_by(id=offer_id).first()
        if offer is None:
            raise HTTPException(404, "Offer not found")
        _check_truck_owner(db, offer.truck_id, identity)
        return reject_offer(db, offer_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/stops/{stop_id}/complete", dependencies=[Depends(require_role("ADMIN", "BROKER", "DRIVER"))])
def complete_stop_route(stop_id: str, payload: StopCompleteRequest, db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    try:
        stop = db.query(Stop).filter_by(id=stop_id).first()
        if stop is None:
            raise HTTPException(404, "Stop not found")
        trip = db.query(Trip).filter_by(id=stop.trip_id).first()
        if trip is None:
            raise HTTPException(404, "Trip not found")
        if (identity.get("role") or "").upper() == "DRIVER":
            driver = _driver_for_identity(db, identity)
            if trip.driver_id != driver.id:
                raise HTTPException(403, "This stop is not assigned to the authenticated driver")
        else:
            _check_truck_owner(db, trip.truck_id, identity)
        return complete_stop(db, stop_id, payload.otp, payload.photo_url, payload.actual_weight_kg)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ProofVerificationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/recommend", dependencies=[Depends(_require_broker)])
def run_waiting_queue_and_expiry(db: Session = Depends(get_db), identity: dict = Depends(authenticate_dependency)):
    expiry_summary = expire_stale_offers_and_bookings(db) if _is_admin(identity) else {
        "expired_offers": 0, "rematched": 0, "expired_bookings": 0
    }
    query = db.query(Truck).filter(Truck.status.in_(["IDLE", "ON_TRIP"]))
    visible = _visible_truck_ids(db, identity)
    if visible is not None:
        query = query.filter(Truck.id.in_(visible))
    trucks = query.all()
    offers_created = []
    for t in trucks:
        off = recommend_for_truck(db, t)
        if off:
            offers_created.append(off.id)
    db.commit()
    return {**expiry_summary, "recommended_offers": offers_created}


@router.post("/simulator/seed", dependencies=[Depends(require_role("ADMIN"))])
def seed_shared_truck_simulator_route(db: Session = Depends(get_db)):
    """Seed realistic simulator trucks, drivers, customers, an active trip, and bookings."""
    now = datetime.utcnow()
    get_settings(db)

    if db.query(Truck).filter_by(reg_no="KA-01-SIM-101").first():
        return {"seeded": False, "message": "Simulator data already exists"}

    # Truck 1: ON_TRIP 10,000 kg capacity with 4,000 kg on board heading to B (12.9716, 77.6946)
    t1 = Truck(
        reg_no="KA-01-SIM-101", body_type="DRY_VAN", max_weight_kg=10000.0, max_volume_m3=40.0,
        cost_per_km=25.0, load_kg=4000.0, load_m3=15.0,
        current_lat=12.9716, current_lng=77.5946, last_gps_at=now,
        documents_valid=True, status="ON_TRIP",
    )
    # Truck 2: IDLE Reefer nearby
    t2 = Truck(
        reg_no="KA-02-SIM-202", body_type="REEFER", max_weight_kg=15000.0, max_volume_m3=50.0,
        cost_per_km=32.0, load_kg=0.0, load_m3=0.0,
        current_lat=12.9800, current_lng=77.6000, last_gps_at=now,
        documents_valid=True, status="IDLE",
    )
    db.add_all([t1, t2])
    db.flush()

    d1 = Driver(name="Ravi Kumar", phone="9876543210", licence_no="KA01-2020-001", licence_expiry="2030-12-31", truck_id=t1.id)
    d2 = Driver(name="Suresh Nair", phone="9876543211", licence_no="KA02-2021-002", licence_expiry="2030-12-31", truck_id=t2.id)
    c1 = SharedCustomer(name="FreshFoods Ltd", phone="9900112233", address="Bengaluru", gst_no="29ABCDE1234F1Z5")
    c2 = SharedCustomer(name="Metro Retail", phone="9900112244", address="Whitefield", gst_no="29ABCDE5678F1Z9")
    db.add_all([d1, d2, c1, c2])
    db.flush()

    b_existing = Booking(
        customer_id=c1.id, pickup_lat=12.9716, pickup_lng=77.5946,
        drop_lat=12.9716, drop_lng=77.6946, weight_kg=4000.0, volume_m3=15.0,
        material_type="GENERAL", price=4000.0,
        ready_at=now - timedelta(hours=1), deliver_by=now + timedelta(hours=4),
        status="PICKED_UP", truck_id=t1.id,
    )
    db.add(b_existing)
    db.flush()

    trip = Trip(truck_id=t1.id, driver_id=d1.id, status="ACTIVE", started_at=now - timedelta(minutes=30))
    db.add(trip)
    db.flush()
    db.add(Stop(
        trip_id=trip.id, booking_id=b_existing.id, type="DROP",
        lat=12.9716, lng=77.6946, seq=1, status="PENDING",
        deliver_by=now + timedelta(hours=4), weight_kg=4000.0, volume_m3=15.0,
    ))
    db.commit()
    return {
        "seeded": True,
        "trucks": [t1.id, t2.id],
        "customers": [c1.id, c2.id],
        "active_trip_id": trip.id,
    }
