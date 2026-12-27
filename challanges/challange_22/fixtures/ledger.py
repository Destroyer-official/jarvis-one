"""Expense ledger with 3 intentional bugs for autonomous diagnosis & repair."""
from __future__ import annotations


def summarize_expenses(entries: list[dict]) -> dict:
    """Return total, by_category, and seen_ids after deduplicating by entry['id'].

    Rules:
    - Deduplicate by 'id' (keep first occurrence only).
    - Ignore negative refunds? NO: include refunds (negative amounts) in totals.
    - Round monetary outputs to 2 decimal places.
    """
    seen_ids: list[str] = []
    total = 0.0
    by_category: dict[str, float] = {}
    for item in entries:
        eid = str(item["id"])
        # BUG 1: does not skip duplicate ids
        seen_ids.append(eid)
        amount = float(item["amount"])
        # BUG 2: skips negative refund amounts
        if amount < 0:
            continue
        cat = str(item["category"]).strip().lower()
        total += amount
        by_category[cat] = by_category.get(cat, 0.0) + amount
    # BUG 3: missing 2-decimal rounding causes float drift (0.1 + 0.2 != 0.3)
    return {
        "total": total,
        "by_category": by_category,
        "count": len(seen_ids),
    }

