import asyncio, logging, re
from datetime import datetime, timezone, timedelta
import httpx
from sqlalchemy.orm import Session
from app.config import settings
from app.models.maps import GeocodeCache, RouteCache

logger = logging.getLogger(__name__)
class MapProviderError(Exception): pass
class MapNotFound(Exception): pass

def normalize_address(address: str) -> str:
    return re.sub(r"\s+", " ", address.strip()).casefold()

def _fresh(created_at, hours):
    created = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
    return created >= datetime.now(timezone.utc) - timedelta(hours=hours)

async def _get_json(url, *, params=None, headers=None):
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
                response = await client.get(url, params=params, headers=headers)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            if attempt == 2:
                logger.warning("Map provider request failed (%s)", type(exc).__name__)
                raise MapProviderError from exc
            await asyncio.sleep(0.15 * (2 ** attempt))

async def geocode(db: Session, address: str):
    normalized = normalize_address(address)
    cached = db.query(GeocodeCache).filter_by(input_address_normalized=normalized).first()
    if cached and _fresh(cached.created_at, settings.GEOCODE_CACHE_TTL_HOURS):
        return {"label": cached.label, "lat": float(cached.lat), "lon": float(cached.lon)}
    try:
        payload = await _get_json(settings.NOMINATIM_BASE_URL.rstrip("/") + "/search", params={"q": address.strip(), "format": "jsonv2", "limit": 1}, headers={"User-Agent": settings.NOMINATIM_USER_AGENT})
    except MapProviderError: raise
    if not isinstance(payload, list) or not payload: raise MapNotFound
    try:
        lat, lon = float(payload[0]["lat"]), float(payload[0]["lon"])
        label = str(payload[0]["display_name"])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError
    except (KeyError, TypeError, ValueError): raise MapProviderError
    if cached:
        cached.label, cached.lat, cached.lon, cached.created_at = label, lat, lon, datetime.now(timezone.utc)
    else:
        db.add(GeocodeCache(input_address_normalized=normalized, label=label, lat=lat, lon=lon, provider="nominatim"))
    db.commit()
    return {"label": label, "lat": lat, "lon": lon}

async def route(db: Session, pickup_lat, pickup_lon, delivery_lat, delivery_lon):
    coords = tuple(round(float(x), 6) for x in (pickup_lat, pickup_lon, delivery_lat, delivery_lon))
    cached = db.query(RouteCache).filter_by(pickup_lat=coords[0], pickup_lon=coords[1], delivery_lat=coords[2], delivery_lon=coords[3]).first()
    if cached and _fresh(cached.created_at, settings.ROUTE_CACHE_TTL_HOURS):
        return _route_values(float(cached.distance_meters), cached.duration_seconds, cached.route_geometry)
    url = f"{settings.OSRM_BASE_URL.rstrip('/')}/route/v1/driving/{coords[1]},{coords[0]};{coords[3]},{coords[2]}"
    try: payload = await _get_json(url, params={"overview": "full", "geometries": "geojson", "steps": "false"})
    except MapProviderError: raise
    if not isinstance(payload, dict) or payload.get("code") != "Ok" or not payload.get("routes"): raise MapNotFound
    try:
        result = payload["routes"][0]; meters = float(result["distance"]); seconds = int(round(float(result["duration"])))
        geometry = result["geometry"]
        if not isinstance(geometry, dict) or geometry.get("type") != "LineString" or not geometry.get("coordinates"): raise ValueError
    except (KeyError, TypeError, ValueError): raise MapProviderError
    existing = cached
    if existing:
        existing.distance_meters, existing.duration_seconds = meters, seconds
        existing.route_geometry, existing.created_at = geometry, datetime.now(timezone.utc)
    else:
        db.add(RouteCache(pickup_lat=coords[0], pickup_lon=coords[1], delivery_lat=coords[2], delivery_lon=coords[3], distance_meters=meters, duration_seconds=seconds, route_geometry=geometry, provider="osrm"))
    db.commit()
    return _route_values(meters, seconds, geometry)

def _route_values(meters, seconds, geometry):
    return {"distance_meters": meters, "distance_miles": round(meters / 1609.344, 1), "distance_km": round(meters / 1000, 1), "duration_seconds": seconds, "duration_minutes": round(seconds / 60), "route_geometry": geometry}
