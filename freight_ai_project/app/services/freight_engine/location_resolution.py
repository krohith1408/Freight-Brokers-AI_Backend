import logging

import httpx

from app.config import settings
from app.services.quote_service import QuoteService

logger = logging.getLogger(__name__)


class LocationResolutionService:
    """Resolve ZIP coordinates locally, then geocode unresolved places via Nominatim."""

    @staticmethod
    def _coordinates(location: dict):
        coords = QuoteService.resolve_coords(location["city"], location["state"], location["zip"])
        if coords:
            return coords
        query = location.get("raw") or ", ".join(
            str(value) for value in (location.get("city"), location.get("state"), location.get("zip")) if value
        )
        if not query:
            return None
        try:
            response = httpx.get(
                settings.NOMINATIM_BASE_URL.rstrip("/") + "/search",
                params={"q": query, "format": "jsonv2", "limit": 1},
                headers={"User-Agent": settings.NOMINATIM_USER_AGENT},
                timeout=10.0,
            )
            response.raise_for_status()
            results = response.json()
            if not isinstance(results, list) or not results:
                return None
            latitude, longitude = float(results[0]["lat"]), float(results[0]["lon"])
            if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                return None
            return latitude, longitude
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            logger.warning("Nominatim location lookup failed (%s)", type(exc).__name__)
            return None

    @staticmethod
    def resolve(rfq: dict) -> dict:
        origin = {
            "city": rfq.get("origin_city"),
            "state": rfq.get("origin_state"),
            "zip": rfq.get("origin_zip"),
            "raw": rfq.get("origin_raw") or rfq.get("from_address"),
        }
        destination = {
            "city": rfq.get("destination_city"),
            "state": rfq.get("destination_state"),
            "zip": rfq.get("destination_zip"),
            "raw": rfq.get("destination_raw") or rfq.get("to_address"),
        }
        origin_coords = LocationResolutionService._coordinates(origin)
        destination_coords = LocationResolutionService._coordinates(destination)
        lane = None
        if (origin["zip"] or (origin["city"] and origin["state"])) and (
            destination["zip"] or (destination["city"] and destination["state"])
        ):
            lane = QuoteService.lookup_master_lane(
                origin["zip"], destination["zip"], origin["city"], origin["state"],
                destination["city"], destination["state"],
            )
        missing = []
        for label, location in (("origin", origin), ("destination", destination)):
            if not (location["zip"] or (location["city"] and location["state"]) or location["raw"]):
                missing.append(label)
        if not lane or not lane.get("cost"):
            missing.append("exact_master_lane_rate")
        return {
            "origin": origin,
            "destination": destination,
            "origin_coordinates": {"latitude": origin_coords[0], "longitude": origin_coords[1]} if origin_coords else None,
            "destination_coordinates": {"latitude": destination_coords[0], "longitude": destination_coords[1]} if destination_coords else None,
            "master_lane": lane,
            "missing_inputs": list(dict.fromkeys(missing)),
        }
