"""Live road-distance calculation through OSRM with lane caching and fallbacks."""
import logging
import math
import threading

import httpx

from app.config import settings

logger = logging.getLogger(__name__)
_LANE_ROUTE_CACHE: dict[tuple[float, float, float, float], dict] = {}
_CACHE_LOCK = threading.Lock()


def _haversine_miles(origin_lat: float, origin_lon: float, dest_lat: float, dest_lon: float) -> float:
    r_miles = 3958.7613
    lat1, lon1, lat2, lon2 = map(math.radians, (origin_lat, origin_lon, dest_lat, dest_lon))
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r_miles * math.asin(math.sqrt(a))


class DistanceRoutingService:
    @staticmethod
    def _unavailable(reason: str) -> dict:
        return {
            "road_distance_miles": None,
            "estimated_driving_hours": None,
            "route_status": "UNAVAILABLE",
            "route_provider": "OSRM",
            "route_geometry": None,
            "route_segments": None,
            "truck_restrictions_checked": False,
            "source": "OSRM / OpenStreetMap",
            "route_error": reason,
        }

    @staticmethod
    def _coordinate_fallback(origin_coords, destination_coords) -> dict | None:
        if not origin_coords or not destination_coords:
            return None
        try:
            if isinstance(origin_coords, dict):
                o_lat, o_lon = float(origin_coords["latitude"]), float(origin_coords["longitude"])
            else:
                o_lat, o_lon = float(origin_coords[0]), float(origin_coords[1])
            if isinstance(destination_coords, dict):
                d_lat, d_lon = float(destination_coords["latitude"]), float(destination_coords["longitude"])
            else:
                d_lat, d_lon = float(destination_coords[0]), float(destination_coords[1])
            if not (-90 <= o_lat <= 90 and -180 <= o_lon <= 180 and -90 <= d_lat <= 90 and -180 <= d_lon <= 180):
                return None
            straight_miles = _haversine_miles(o_lat, o_lon, d_lat, d_lon)
            road_miles = round(max(straight_miles * 1.18, 1.0), 2)
            hours = round(road_miles / 55.0, 2)
            return {
                "road_distance_miles": road_miles,
                "estimated_driving_hours": hours,
                "route_status": "CALCULATED",
                "route_provider": "COORDINATE_ROAD_ESTIMATE",
                "route_geometry": None,
                "route_segments": None,
                "truck_restrictions_checked": False,
                "source": "AI coordinate road-distance estimate (1.18x circuity)",
                "route_error": None,
            }
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    @staticmethod
    def calculate(master_lane: dict | None, origin_coords=None, destination_coords=None) -> dict:
        """Get road distance and duration from live OSRM using resolved coordinates."""
        if not origin_coords or not destination_coords:
            return DistanceRoutingService._unavailable("Coordinates are unavailable")

        try:
            if isinstance(origin_coords, dict):
                origin_lat, origin_lon = origin_coords["latitude"], origin_coords["longitude"]
            else:
                origin_lat, origin_lon = origin_coords
            if isinstance(destination_coords, dict):
                destination_lat, destination_lon = destination_coords["latitude"], destination_coords["longitude"]
            else:
                destination_lat, destination_lon = destination_coords
            origin_lat, origin_lon = float(origin_lat), float(origin_lon)
            destination_lat, destination_lon = float(destination_lat), float(destination_lon)
            if not (-90 <= origin_lat <= 90 and -180 <= origin_lon <= 180):
                return DistanceRoutingService._unavailable("Origin coordinates are invalid")
            if not (-90 <= destination_lat <= 90 and -180 <= destination_lon <= 180):
                return DistanceRoutingService._unavailable("Destination coordinates are invalid")

            cache_key = (round(origin_lat, 3), round(origin_lon, 3), round(destination_lat, 3), round(destination_lon, 3))
            with _CACHE_LOCK:
                cached = _LANE_ROUTE_CACHE.get(cache_key)
            if cached is not None:
                return dict(cached)

            url = (
                f"{settings.OSRM_BASE_URL.rstrip('/')}/route/v1/driving/"
                f"{origin_lon},{origin_lat};{destination_lon},{destination_lat}"
            )
            response = httpx.get(url, params={"overview": "false", "steps": "false"}, timeout=10.0)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                return (
                    DistanceRoutingService._coordinate_fallback(origin_coords, destination_coords)
                    or DistanceRoutingService._unavailable("OSRM returned an invalid response")
                )
            routes = payload.get("routes")
            if payload.get("code") != "Ok" or not routes:
                return (
                    DistanceRoutingService._coordinate_fallback(origin_coords, destination_coords)
                    or DistanceRoutingService._unavailable("OSRM returned no route")
                )
            route = routes[0]
            meters = float(route["distance"])
            seconds = float(route["duration"])
            if meters <= 0 or seconds < 0:
                return (
                    DistanceRoutingService._coordinate_fallback(origin_coords, destination_coords)
                    or DistanceRoutingService._unavailable("OSRM returned invalid route values")
                )
            result = {
                "road_distance_miles": round(meters / 1609.344, 2),
                "estimated_driving_hours": round(seconds / 3600, 2),
                "route_status": "CALCULATED",
                "route_provider": "OSRM",
                "route_geometry": None,
                "route_segments": None,
                "truck_restrictions_checked": False,
                "source": "OSRM / OpenStreetMap live road route",
                "route_error": None,
            }
            with _CACHE_LOCK:
                if len(_LANE_ROUTE_CACHE) < 10_000:
                    _LANE_ROUTE_CACHE[cache_key] = dict(result)
            return result
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            logger.warning("OSRM distance request failed (%s)", type(exc).__name__)
            return (
                DistanceRoutingService._coordinate_fallback(origin_coords, destination_coords)
                or DistanceRoutingService._unavailable("OSRM request failed")
            )
