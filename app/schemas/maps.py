from typing import Any
from pydantic import BaseModel, Field, ConfigDict

class GeocodeRequest(BaseModel): address: str = Field(min_length=3, max_length=1000)
class GeocodeResponse(BaseModel): label: str; lat: float; lon: float
class Coordinate(BaseModel):
    lat: float = Field(ge=-90, le=90); lon: float = Field(ge=-180, le=180)
class RouteRequest(BaseModel):
    pickup_lat: float = Field(ge=-90, le=90); pickup_lon: float = Field(ge=-180, le=180)
    delivery_lat: float = Field(ge=-90, le=90); delivery_lon: float = Field(ge=-180, le=180)
class RouteResult(BaseModel):
    distance_meters: float; distance_miles: float; distance_km: float
    duration_seconds: int; duration_minutes: int; route_geometry: dict[str, Any]
class CoordinateLabel(Coordinate): label: str = Field(min_length=1, max_length=1000)
class RFQRouteSave(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pickup: CoordinateLabel
    delivery: CoordinateLabel
    route: RouteResult
class RFQRouteResponse(BaseModel):
    rfq_id: str; pickup: CoordinateLabel; delivery: CoordinateLabel
    route: RouteResult; calculated_at: str
