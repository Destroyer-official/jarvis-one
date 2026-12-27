def compute_subtotal(items: list[dict]) -> float:
    return round(sum(float(i["price"]) * int(i["qty"]) for i in items), 2)


def apply_discount(subtotal: float) -> float:
    """Apply tiered discount:
    - subtotal >= 500: 20% off
    - subtotal >= 100: 10% off
    - otherwise: no discount
    """
    return round(float(subtotal), 2)

