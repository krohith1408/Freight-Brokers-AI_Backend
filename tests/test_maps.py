from datetime import datetime, timezone
import asyncio
from unittest.mock import AsyncMock
import pytest
from app.services.maps import providers
from app.services.maps.providers import MapNotFound, MapProviderError, _route_values, normalize_address

class FakeQuery:
    def __init__(self, row=None): self.row = row
    def filter_by(self, **kwargs): return self
    def first(self): return self.row

class FakeDB:
    def __init__(self, row=None): self.row = row; self.added=[]; self.commits=0
    def query(self, model): return FakeQuery(self.row if model.__name__ == "GeocodeCache" else None)
    def add(self, obj): self.added.append(obj)
    def commit(self): self.commits += 1

@pytest.mark.parametrize("address,expected", [("  4500  Industrial Park Drive, CHICAGO ", "4500 industrial park drive, chicago")])
def test_address_normalization(address, expected):
    assert normalize_address(address) == expected

def test_successful_geocoding_saves_cache(monkeypatch):
    db=FakeDB()
    monkeypatch.setattr(providers, "_get_json", AsyncMock(return_value=[{"lat":"41.8","lon":"-87.7","display_name":"Chicago"}]))
    result=asyncio.run(providers.geocode(db, "Chicago address"))
    assert result == {"label":"Chicago", "lat":41.8, "lon":-87.7}
    assert db.added[0].input_address_normalized == "chicago address"
    assert db.commits == 1

def test_geocode_address_not_found(monkeypatch):
    monkeypatch.setattr(providers, "_get_json", AsyncMock(return_value=[]))
    with pytest.raises(MapNotFound): asyncio.run(providers.geocode(FakeDB(), "missing address"))

def test_nominatim_failure(monkeypatch):
    monkeypatch.setattr(providers, "_get_json", AsyncMock(side_effect=MapProviderError()))
    with pytest.raises(MapProviderError): asyncio.run(providers.geocode(FakeDB(), "address"))

def test_geocode_cache_hit(monkeypatch):
    cached=type("Cached", (), {"label":"Found", "lat":41.8, "lon":-87.7, "created_at":datetime.now(timezone.utc)})()
    db=FakeDB(cached)
    upstream=AsyncMock()
    monkeypatch.setattr(providers, "_get_json", upstream)
    assert asyncio.run(providers.geocode(db, "  ADDRESS "))["label"] == "Found"
    upstream.assert_not_called()

def test_successful_route_calculation(monkeypatch):
    db=FakeDB()
    geo={"type":"LineString", "coordinates":[[-87.7,41.8],[-96.8,32.7]]}
    monkeypatch.setattr(providers, "_get_json", AsyncMock(return_value={"code":"Ok", "routes":[{"distance":1609.344,"duration":120,"geometry":geo}]}))
    out=asyncio.run(providers.route(db,41.8,-87.7,32.7,-96.8))
    assert out["distance_miles"] == 1.0 and out["duration_minutes"] == 2
    assert db.added[0].route_geometry == geo

def test_route_cache_hit(monkeypatch):
    from app.models.maps import RouteCache
    cached=RouteCache(pickup_lat=41.8,pickup_lon=-87.7,delivery_lat=32.7,delivery_lon=-96.8,distance_meters=1000,duration_seconds=60,route_geometry={"type":"LineString","coordinates":[[0,0],[1,1]]},provider="osrm",created_at=datetime.now(timezone.utc))
    db=FakeDB(); db.query=lambda model: FakeQuery(cached if model is RouteCache else None)
    upstream=AsyncMock(); monkeypatch.setattr(providers,"_get_json",upstream)
    assert asyncio.run(providers.route(db,41.8,-87.7,32.7,-96.8))["distance_miles"] == 0.6
    upstream.assert_not_called()

def test_coordinate_conversion_correctness():
    result=_route_values(1609.344, 90, {"type":"LineString","coordinates":[[0,0],[1,1]]})
    assert result["distance_miles"] == 1.0
    assert result["distance_km"] == 1.6
    assert result["duration_minutes"] == 2

def test_osrm_failure(monkeypatch):
    monkeypatch.setattr(providers, "_get_json", AsyncMock(side_effect=MapProviderError()))
    with pytest.raises(MapProviderError): asyncio.run(providers.route(FakeDB(), 1, 1, 2, 2))

@pytest.mark.parametrize("lat,lon", [(91, 0), (0, 181), (-91, -181)])
def test_invalid_coordinates_rejected(lat, lon):
    from pydantic import ValidationError
    from app.schemas.maps import RouteRequest
    with pytest.raises(ValidationError):
        RouteRequest(pickup_lat=lat, pickup_lon=lon, delivery_lat=2, delivery_lon=2)

@pytest.mark.parametrize("payload", [{"code":"NoRoute","routes":[]}, {"code":"Ok","routes":[]}])
def test_osrm_no_route_found(monkeypatch, payload):
    monkeypatch.setattr(providers, "_get_json", AsyncMock(return_value=payload))
    with pytest.raises(MapNotFound):
        asyncio.run(providers.route(FakeDB(), 1, 1, 2, 2))
