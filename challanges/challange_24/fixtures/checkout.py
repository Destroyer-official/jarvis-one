from pricing import apply_discount, compute_subtotal


def checkout_total(items: list[dict], tax_rate: float = 0.0) -> float:
    sub = compute_subtotal(items)
    discounted = apply_discount(sub)
    return round(discounted * (1.0 + float(tax_rate)), 2)

