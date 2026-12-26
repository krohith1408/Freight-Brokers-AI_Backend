"""US truck catalog and space check. Units: inches, pounds, US gallons, cubic feet.
Sizes are typical planning defaults. Replace them with each real truck's measurements."""
from dataclasses import dataclass, replace
from math import ceil, isfinite

@dataclass(frozen=True)
class TruckType:
    code: str
    kind: str            # BOX, DECK, TANK, BULK, NONE (not for shared loads)
    payload_lb: float
    length: float = 0
    width: float = 0
    height: float = 0    # DECK: max cargo height
    door_w: float = 0
    door_h: float = 0
    cuft: float = 0      # BULK only
    compartments: tuple = ()  # TANK only, gallons each
    last_product: str = ""
    cleaning_recorded: bool = False
    review_required: bool = False

def _box(code, lb, l, w, h, dw, dh): return TruckType(code, "BOX", lb, l, w, h, dw, dh)
def _deck(code, lb, l, w, h): return TruckType(code, "DECK", lb, l, w, h)
def _tank(code, lb, *gal): return TruckType(code, "TANK", lb, compartments=gal)
def _bulk(code, lb, cuft): return TruckType(code, "BULK", lb, cuft=cuft)

CATALOG = {t.code: t for t in [
    _box("DRY_VAN_53", 45000, 630, 99, 108, 98, 105),
    _box("DRY_VAN_48", 45000, 570, 99, 108, 98, 105),
    _box("REEFER_53", 43000, 626, 97, 103, 97, 103),
    _box("BOX_TRUCK_26", 10000, 312, 96, 96, 90, 90),
    _box("SPRINTER_VAN", 3500, 168, 70, 72, 60, 70),
    _box("INTERMODAL_53", 42500, 630, 98, 106, 98, 105),
    _deck("FLATBED_48", 48000, 576, 102, 102),
    _deck("FLATBED_53", 48000, 636, 102, 102),
    _deck("STEP_DECK", 46000, 636, 102, 120),
    _deck("CONESTOGA", 44000, 576, 102, 98),
    _deck("HOTSHOT", 16500, 480, 102, 102),
    _deck("LOWBOY", 40000, 348, 102, 138),
    _deck("RGN_HEAVY_HAUL", 80000, 576, 102, 138),  # permit loads
    _tank("TANKER_FOOD", 45000, 6000),
    _tank("TANKER_CHEMICAL", 45000, 7000),
    _tank("TANKER_FUEL", 52000, 3000, 2000, 2000, 2000),  # check legal weight
    _bulk("PNEUMATIC", 45000, 1000),
    _bulk("END_DUMP", 48000, 1100),
    TruckType("AUTO_CARRIER", "NONE", 45000),
    TruckType("POWER_ONLY", "NONE", 45000),
]}

@dataclass
class Load:
    id: str
    weight_lb: float
    qty: int = 0           # BOX / DECK: identical pieces
    length: float = 0
    width: float = 0
    height: float = 0
    stackable: bool = False
    gallons: float = 0     # TANK
    cuft: float = 0        # BULK
    product: str = ""      # BULK: one product at a time


KG_TO_LB = 2.2046226218487757
M3_TO_CUFT = 35.31466672148859
KM_TO_MILE = 0.621371192237334
CUIN_PER_M3 = 61023.7440947323
GALLON_TO_M3 = 0.003785411784


def kg_to_lb(value: float) -> float:
    return float(value) * KG_TO_LB


def lb_to_kg(value: float) -> float:
    return float(value) / KG_TO_LB


def m3_to_cuft(value: float) -> float:
    return float(value) * M3_TO_CUFT


def cuft_to_m3(value: float) -> float:
    return float(value) / M3_TO_CUFT


def cuin_to_m3(value: float) -> float:
    return float(value) / CUIN_PER_M3


def gallons_to_m3(value: float) -> float:
    return float(value) * GALLON_TO_M3


def km_to_miles(value: float) -> float:
    return float(value) * KM_TO_MILE


def resolve_truck_type(code: str, **measured) -> TruckType:
    """Resolve a catalog type and overlay actual truck measurements.

    Unknown types are retained as review-required records; no catalog dimensions
    are invented for them. Supplied measurement fields always take precedence.
    """
    base = CATALOG.get((code or "").strip().upper())
    allowed = set(TruckType.__dataclass_fields__) - {"code", "kind", "review_required"}
    overrides = {key: value for key, value in measured.items() if key in allowed and value is not None}
    if base is None:
        return TruckType(
            code=(code or "").strip().upper(), kind=str(measured.get("kind") or "NONE").upper(),
            payload_lb=float(overrides.pop("payload_lb", 0) or 0), review_required=True, **overrides,
        )
    return replace(base, **overrides)

TANK_FILL = 0.95  # leave room for liquid expansion; confirm per product

APPROVED_FOOD_TANKER_PRODUCTS = {
    "milk", "cream", "dairy", "whey", "liquid_egg",
    "water", "drinking_water", "potable_water",
    "juice", "orange_juice", "apple_juice",
    "edible_oil", "food_grade_oil", "vegetable_oil", "olive_oil",
    "soybean_oil", "corn_oil", "canola_oil", "sunflower_oil", "palm_oil",
    "liquid_sugar", "corn_syrup", "honey", "molasses",
    "wine", "beer", "vinegar",
}


def _normalize_product(name: str) -> str:
    return (name or "").strip().casefold().replace("-", "_").replace(" ", "_")

def floor_inches(t: TruckType, x: Load):
    """Trailer length this load uses, or None if a piece cannot fit."""
    if x.qty <= 0 or any(not isfinite(v) or v <= 0 for v in (x.length, x.width, x.height)):
        return None
    max_w, max_h = (min(t.width, t.door_w), min(t.height, t.door_h)) if t.kind == "BOX" else (t.width, t.height)
    if x.height > max_h:
        return None
    layers = min(2, int(t.height // x.height)) if x.stackable and t.kind == "BOX" else 1
    positions = ceil(x.qty / layers)
    options = []
    for l, w in ((x.length, x.width), (x.width, x.length)):  # turn on the floor only
        if w <= max_w and l <= t.length:
            options.append(ceil(positions / int(t.width // w)) * l)
    return min(options) if options else None

def check_onboard(t: TruckType, loads: list) -> tuple:
    """Can all these loads be on the truck at the same time?"""
    if t.kind == "NONE":
        return False, "truck type is not for shared loads"
    if any(not isfinite(x.weight_lb) or x.weight_lb <= 0 for x in loads):
        return False, "weight must be above zero"
    if sum(x.weight_lb for x in loads) > t.payload_lb:
        return False, "too heavy"
    if t.kind in ("BOX", "DECK"):
        used = [floor_inches(t, x) for x in loads]
        if None in used:
            return False, "a piece does not fit"
        if sum(used) > t.length:
            return False, "not enough floor length"
    elif t.kind == "BULK":
        if any(x.cuft <= 0 for x in loads) or len({x.product for x in loads}) > 1:
            return False, "needs volume, and one product only"
        if sum(x.cuft for x in loads) > t.cuft:
            return False, "not enough volume"
    return True, "ok"

def check_route(t: TruckType, stops: list, onboard: list = ()) -> tuple:
    """stops = [("PICKUP"|"DROP", Load), ...] in driving order."""
    on = {x.id: x for x in onboard}
    tanks = {}  # compartment number -> load id
    current_product = (t.last_product or "").strip().casefold()
    cleaning_available = bool(t.cleaning_recorded)

    def check_product(x):
        nonlocal current_product, cleaning_available
        product = _normalize_product(x.product)
        if not product:
            return not (t.kind == "TANK" and "food" in t.code.casefold())
        if t.kind == "TANK" and "food" in t.code.casefold() and product not in APPROVED_FOOD_TANKER_PRODUCTS:
            return False
        if current_product and current_product != product:
            if not cleaning_available:
                return False
            cleaning_available = False
        current_product = product
        return True

    def load_tank(x):
        if x.gallons <= 0:
            return False
        free = [i for i in range(len(t.compartments)) if i not in tanks]
        free.sort(key=lambda i: -t.compartments[i])
        left = x.gallons
        for i in free:
            if left <= 0:
                break
            tanks[i] = x.id  # one booking per compartment
            left -= t.compartments[i] * TANK_FILL
        return left <= 0

    if t.kind == "TANK" and not all(load_tank(x) for x in on.values()):
        return False, "not enough compartment space"
    if t.kind == "TANK":
        for x in on.values():
            if not check_product(x):
                return False, "food tanker cannot carry chemicals or product change requires recorded cleaning"
    ok, why = check_onboard(t, list(on.values()))
    if not ok:
        return ok, why
    for action, x in stops:
        if action == "PICKUP":
            if x.id in on:
                return False, "picked up twice"
            on[x.id] = x
            if t.kind == "TANK" and not check_product(x):
                return False, "food tanker cannot carry chemicals or product change requires recorded cleaning"
            if t.kind == "TANK" and not load_tank(x):
                return False, "not enough compartment space"
            ok, why = check_onboard(t, list(on.values()))
            if not ok:
                return ok, why
        elif action == "DROP":
            if on.pop(x.id, None) is None:
                return False, "drop before pickup"
            tanks = {i: b for i, b in tanks.items() if b != x.id}
        else:
            return False, "unknown action"
    return True, "ok"
