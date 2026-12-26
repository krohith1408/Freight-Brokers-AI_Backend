from app.services.shared_truck.us_truck_capacity import (
    CATALOG as C, Load, check_route, floor_inches, kg_to_lb, m3_to_cuft,
    resolve_truck_type,
)
import pytest

def pallets(i, n, **k):
    return Load(i, n * 1000, qty=n, length=48, width=40, height=60, **k)
def route(*s): return [(a, x) for a, x in s]

def test_space_is_reused_after_drop():
    a, b = pallets("a", 20), pallets("b", 20)
    assert check_route(C["DRY_VAN_53"], route(("PICKUP", a), ("DROP", a), ("PICKUP", b), ("DROP", b)))[0]
    assert not check_route(C["DRY_VAN_53"], route(("PICKUP", a), ("PICKUP", b)))[0]

def test_pallet_floor_length():
    assert floor_inches(C["DRY_VAN_53"], pallets("a", 26)) == 520

def test_too_tall_for_door():
    x = Load("x", 500, qty=1, length=48, width=40, height=106)
    assert not check_route(C["DRY_VAN_53"], route(("PICKUP", x)))[0]
    assert check_route(C["STEP_DECK"], route(("PICKUP", x)))[0]

def test_heavy_and_order():
    x = Load("x", 50000, qty=1, length=100, width=80, height=50)
    assert check_route(C["DRY_VAN_53"], route(("PICKUP", x)))[1] == "too heavy"
    assert check_route(C["DRY_VAN_53"], route(("DROP", pallets("a", 1))))[1] == "drop before pickup"

def test_tanker_compartments():
    a, b, c = (Load(i, 12000, gallons=g) for i, g in (("a", 2800), ("b", 3500), ("c", 2500)))
    assert check_route(C["TANKER_FUEL"], route(("PICKUP", a), ("PICKUP", b)))[0]
    assert not check_route(C["TANKER_FUEL"], route(("PICKUP", a), ("PICKUP", b), ("PICKUP", c)))[0]
    assert check_route(C["TANKER_FUEL"], route(("PICKUP", a), ("PICKUP", b), ("DROP", a), ("PICKUP", c)))[0]

def test_bulk_one_product():
    a = Load("a", 10000, cuft=300, product="cement")
    b = Load("b", 10000, cuft=300, product="flour")
    assert not check_route(C["PNEUMATIC"], route(("PICKUP", a), ("PICKUP", b)))[0]

def test_units_convert_in_one_place():
    assert kg_to_lb(1) == pytest.approx(2.2046226218)
    assert m3_to_cuft(1) == pytest.approx(35.3146667215)

def test_measured_truck_dimensions_override_catalog():
    actual = resolve_truck_type("DRY_VAN_53", length=500, door_w=80, payload_lb=30000)
    assert actual.length == 500
    assert actual.door_w == 80
    assert actual.payload_lb == 30000
    assert actual.width == C["DRY_VAN_53"].width

def test_unknown_or_incomplete_truck_type_is_flagged_for_review():
    actual = resolve_truck_type("NEW_UNLISTED_TYPE")
    assert actual.review_required is True

def test_food_tanker_rejects_chemical_and_requires_recorded_cleaning_for_change():
    chemical = Load("chem", 1000, gallons=100, product="chemical")
    food = Load("food", 1000, gallons=100, product="food_grade_oil")
    tanker = resolve_truck_type("TANKER_FOOD", last_product="food_grade_oil")
    assert check_route(tanker, route(("PICKUP", chemical)))[0] is False
    needs_wash = resolve_truck_type("TANKER_FUEL", last_product="diesel", cleaning_recorded=False)
    assert check_route(needs_wash, route(("PICKUP", food)))[0] is False
    washed = resolve_truck_type("TANKER_FUEL", last_product="diesel", cleaning_recorded=True)
    assert check_route(washed, route(("PICKUP", food)))[0] is True
