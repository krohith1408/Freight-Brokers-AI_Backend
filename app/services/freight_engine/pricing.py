from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")

# Configured rates for explicitly requested accessorial services. Unknown
# services remain unpriced and block automatic quoting until a rule is added.
ESTIMATED_ACCESSORIALS = (
    (("hazmat", "hazardous"), Decimal("250.00"), "Hazmat handling estimate"),
    (("tarp", "tarping"), Decimal("100.00"), "Tarping estimate"),
    (("liftgate",), Decimal("75.00"), "Liftgate estimate"),
    (("team driver", "team drivers"), Decimal("300.00"), "Team driver estimate"),
    (("pallet jack",), Decimal("50.00"), "Pallet jack estimate"),
    (("driver assist",), Decimal("100.00"), "Driver assist estimate"),
    (("twic",), Decimal("50.00"), "TWIC compliance estimate"),
    (("appointment",), Decimal("50.00"), "Appointment handling estimate"),
    (("drop trailer",), Decimal("100.00"), "Drop trailer estimate"),
)


def money(value):
    if value in (None, ""):
        return None
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class PricingService:
    """Price from exact or benchmark master costs with labeled accessorial estimates."""

    @staticmethod
    def calculate(master_cost, equipment, special_requirements):
        cost = master_cost or {}
        carrier_cost = money(cost.get("carrier_cost_est"))
        equipment_surcharge = money(equipment.get("equipment_surcharge"))
        if equipment_surcharge is None and equipment.get("normalized_equipment") != "UNKNOWN":
            equipment_surcharge = Decimal("0.00")
        requirements = [str(item) for item in (special_requirements or [])]
        estimated_accessorials = []
        unpriced_accessorials = []
        for requirement in requirements:
            normalized = requirement.casefold()
            # Temperature control is already included by the reefer equipment rate.
            if "temperature control" in normalized and equipment.get("normalized_equipment") == "REEFER":
                continue
            match = next((item for item in ESTIMATED_ACCESSORIALS
                          if any(keyword in normalized for keyword in item[0])), None)
            if match:
                estimated_accessorials.append({"name": match[2], "amount": match[1], "requirement": requirement})
            else:
                unpriced_accessorials.append(requirement)
        accessorials = (
            sum((item["amount"] for item in estimated_accessorials), Decimal("0.00"))
            if not unpriced_accessorials else None
        )
        if not requirements:
            accessorials = Decimal("0.00")
        markup = money(cost.get("margin_pct"))
        total_cost = recommended = profit = None
        if carrier_cost is not None and equipment_surcharge is not None and accessorials is not None:
            total_cost = (carrier_cost + equipment_surcharge + accessorials).quantize(CENT)
            if markup is not None:
                profit = (total_cost * markup).quantize(CENT, rounding=ROUND_HALF_UP)
                recommended = (total_cost + profit).quantize(CENT, rounding=ROUND_HALF_UP)
        source_price = money(cost.get("customer_price_est"))
        if recommended is None and source_price is not None and equipment_surcharge == Decimal("0.00") and not requirements:
            recommended = source_price
            if carrier_cost is not None:
                total_cost = carrier_cost
                profit = (recommended - carrier_cost).quantize(CENT)
        miles = money(cost.get("road_miles"))
        return {
            "pricing_method": "MARKUP_ON_OPERATING_COST",
            "markup_percent": (markup * 100).quantize(CENT) if markup is not None else None,
            "carrier_cost": carrier_cost,
            "equipment_cost": equipment_surcharge,
            "accessorial_charges": accessorials,
            "total_operating_cost": total_cost,
            "profit_amount": profit,
            "recommended_quote": recommended,
            "rate_per_mile": (recommended / miles).quantize(CENT, rounding=ROUND_HALF_UP) if recommended is not None and miles else None,
            "currency": "USD",
            "manual_override": False,
            "unpriced_accessorials": unpriced_accessorials,
            "estimated_accessorials": estimated_accessorials,
        }
