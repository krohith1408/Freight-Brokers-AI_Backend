import logging
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session
from app.config import settings
from app.database import get_db
from app.models.rfq import RFQRecord
from app.models.maps import RFQRoute, RFQRouteAudit, MapActivityAudit
from app.schemas.maps import GeocodeRequest, RouteRequest, RouteResult, RFQRouteSave, RFQRouteResponse
from app.services.maps.providers import geocode, route, MapNotFound, MapProviderError
from app.utils.identifiers import require_uuid
from email_extractor.api.routes import protect

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Maps and Routing"], dependencies=[Depends(protect)])

def _tenant():
    if not settings.MAPS_TENANT_ID:
        raise HTTPException(503, "MAPS_TENANT_ID must be configured for tenant-scoped map routes")
    return settings.MAPS_TENANT_ID

def _owned_rfq(db, rfq_id, tenant_id):
    rfq = db.query(RFQRecord).filter(RFQRecord.id == rfq_id, RFQRecord.tenant_id == tenant_id).first()
    if not rfq: raise HTTPException(404, "RFQ not found")
    return rfq

@router.post("/api/maps/geocode")
async def geocode_address(body: GeocodeRequest, db: Session = Depends(get_db)):
    tenant = _tenant()
    try:
        result = await geocode(db, body.address)
        db.add(MapActivityAudit(tenant_id=tenant, action="geocoded")); db.commit()
        return result
    except MapNotFound: raise HTTPException(404, "Address not found")
    except MapProviderError: raise HTTPException(502, "Geocoding provider unavailable")

@router.post("/api/maps/route", response_model=RouteResult)
async def calculate_route(body: RouteRequest, db: Session = Depends(get_db)):
    tenant = _tenant()
    if body.pickup_lat == body.delivery_lat and body.pickup_lon == body.delivery_lon:
        raise HTTPException(422, "Pickup and delivery coordinates must differ")
    try:
        result = await route(db, body.pickup_lat, body.pickup_lon, body.delivery_lat, body.delivery_lon)
        db.add(MapActivityAudit(tenant_id=tenant, action="route_calculated")); db.commit()
        return result
    except MapNotFound: raise HTTPException(404, "No driving route found")
    except MapProviderError: raise HTTPException(502, "Routing provider unavailable")

@router.post("/api/rfqs/{rfq_id}/route", response_model=RFQRouteResponse)
def save_rfq_route(rfq_id: str, body: RFQRouteSave, db: Session = Depends(get_db)):
    rfq_id = require_uuid(rfq_id, "rfq_id")
    tenant = _tenant()
    rfq = _owned_rfq(db, rfq_id, tenant)
    if body.pickup.lat == body.delivery.lat and body.pickup.lon == body.delivery.lon:
        raise HTTPException(422, "Pickup and delivery coordinates must differ")
    if body.route.distance_meters <= 0 or body.route.duration_seconds <= 0:
        raise HTTPException(422, "Route distance and duration must be positive")
    existing = db.query(RFQRoute).filter_by(rfq_id=rfq.id).first()
    now = datetime.now(timezone.utc)
    if existing:
        db.add(RFQRouteAudit(rfq_id=rfq.id, action="replaced", actor=tenant, route_snapshot=_snapshot(existing)))
        row = existing
    else:
        row = RFQRoute(rfq_id=rfq.id); db.add(row)
    row.pickup_label, row.pickup_lat, row.pickup_lon = body.pickup.label, body.pickup.lat, body.pickup.lon
    row.delivery_label, row.delivery_lat, row.delivery_lon = body.delivery.label, body.delivery.lat, body.delivery.lon
    row.distance_meters, row.distance_miles, row.distance_km = body.route.distance_meters, body.route.distance_miles, body.route.distance_km
    row.duration_seconds, row.duration_minutes, row.route_geometry = body.route.duration_seconds, body.route.duration_minutes, body.route.route_geometry
    row.route_provider, row.geocode_provider, row.calculated_at, row.updated_at = "osrm", "nominatim", now, now
    db.add(RFQRouteAudit(rfq_id=rfq.id, action="saved" if existing is None else "updated", actor=tenant, route_snapshot=body.model_dump(mode="json")))
    db.commit(); db.refresh(row)
    return _response(row)

def _snapshot(row):
    return {"pickup": {"label": row.pickup_label, "lat": float(row.pickup_lat), "lon": float(row.pickup_lon)}, "delivery": {"label": row.delivery_label, "lat": float(row.delivery_lat), "lon": float(row.delivery_lon)}, "route": {"distance_meters": float(row.distance_meters), "distance_miles": float(row.distance_miles), "distance_km": float(row.distance_km), "duration_seconds": row.duration_seconds, "duration_minutes": row.duration_minutes, "route_geometry": row.route_geometry}}
def _response(row):
    return {"rfq_id": str(row.rfq_id), "pickup": {"label": row.pickup_label, "lat": float(row.pickup_lat), "lon": float(row.pickup_lon)}, "delivery": {"label": row.delivery_label, "lat": float(row.delivery_lat), "lon": float(row.delivery_lon)}, "route": {"distance_meters": float(row.distance_meters), "distance_miles": float(row.distance_miles), "distance_km": float(row.distance_km), "duration_seconds": row.duration_seconds, "duration_minutes": row.duration_minutes, "route_geometry": row.route_geometry}, "calculated_at": row.calculated_at.isoformat()}

@router.get("/api/rfqs/{rfq_id}/route", response_model=RFQRouteResponse)
def get_rfq_route(rfq_id: str, db: Session = Depends(get_db)):
    rfq_id = require_uuid(rfq_id, "rfq_id")
    rfq = _owned_rfq(db, rfq_id, _tenant())
    row = db.query(RFQRoute).filter_by(rfq_id=rfq.id).first()
    if not row: raise HTTPException(404, "Route not found")
    return _response(row)
