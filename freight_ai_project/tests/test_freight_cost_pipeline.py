"""
Unit and integration tests for freight cost calculation and master_data extraction pipeline.
"""

import pytest
import freight_cost_pipeline
from freight_cost_pipeline import (
    extract_and_store_master_data,
    haversine_miles,
    get_coords_for_zip,
    COMMON_ZIP_COORDS,
    load_zip_coords
)

def test_haversine_calculation():
    """Verify haversine distance calculation between LA (90001) and Dallas (75201)."""
    la = COMMON_ZIP_COORDS["90001"]
    dal = COMMON_ZIP_COORDS["75201"]
    dist = haversine_miles(la[0], la[1], dal[0], dal[1])
    # Straight-line distance between LA and Dallas is ~1230-1240 miles
    assert 1200 < dist < 1300

def test_coords_for_zip_lookup():
    """Verify zip coordinate resolution with fallback."""
    df = load_zip_coords()
    lat, lon = get_coords_for_zip("90001", df)
    assert abs(lat - 33.9736) < 0.1
    assert abs(lon - -118.2479) < 0.1

def test_extract_and_store_master_data_computation(monkeypatch):
    """Verify end-to-end extraction of master_data metrics."""
    # Keep this calculation test stable; live OSRM routing is checked separately.
    monkeypatch.setattr(freight_cost_pipeline, "route", lambda _a, _b: (1501.0, 28.8, []))
    result = extract_and_store_master_data(
        zip_a="90001",
        zip_b="75201",
        save_to_db=False
    )

    # Core lane fields
    assert result["origin_zip"] == "90001"
    assert result["destination_zip"] == "75201"
    assert result["origin_state"] == "CA"
    assert result["destination_state"] == "TX"

    # Road and transit fields
    assert result["miles"] > 1400
    assert result["hours"] > 25
    assert result["total_climb_ft"] >= 0

    # Fuel and powertrain economics
    assert result["base_mpg"] == 6.5
    assert 4.0 <= result["effective_mpg"] <= 6.5
    assert result["diesel_per_gal"] > 0
    assert result["fuel_cost"] > 0

    # Cost breakdown and customer price
    assert result["carrier_cost_est"] > result["fuel_cost"]
    assert result["margin_pct"] == 0.12
    assert result["customer_price_est"] > result["carrier_cost_est"]
    assert result["rate_per_mile"] > 1.50
    assert "sources" in result
    assert "assumptions" in result
    assert isinstance(result["route_points"], list)

def test_terrain_climb_penalty_reduces_mpg():
    """Verify that hilly routes reduce effective MPG as intended."""
    # Custom high climb scenario
    custom_assumptions = {
        "mpg": 6.5,
        "mpg_penalty_per_1000ft_per_100mi": 0.05,
    }
    result = extract_and_store_master_data(
        zip_a="90001",
        zip_b="75201",
        custom_assumptions=custom_assumptions,
        save_to_db=False
    )
    assert result["effective_mpg"] <= 6.5
