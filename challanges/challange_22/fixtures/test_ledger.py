from ledger import summarize_expenses


def test_deduplicates_by_id():
    entries = [
        {"id": "e1", "category": "food", "amount": 10.0},
        {"id": "e1", "category": "food", "amount": 10.0},
        {"id": "e2", "category": "travel", "amount": 25.0},
    ]
    res = summarize_expenses(entries)
    assert res["count"] == 2
    assert res["total"] == 35.0
    assert res["by_category"] == {"food": 10.0, "travel": 25.0}


def test_includes_negative_refunds():
    entries = [
        {"id": "e1", "category": "Food", "amount": 50.0},
        {"id": "e2", "category": "food", "amount": -12.5},
    ]
    res = summarize_expenses(entries)
    assert res["count"] == 2
    assert res["total"] == 37.5
    assert res["by_category"] == {"food": 37.5}


def test_rounds_floating_point_drift():
    entries = [
        {"id": "a", "category": "misc", "amount": 0.1},
        {"id": "b", "category": "misc", "amount": 0.2},
    ]
    res = summarize_expenses(entries)
    assert res["total"] == 0.3
    assert res["by_category"]["misc"] == 0.3

