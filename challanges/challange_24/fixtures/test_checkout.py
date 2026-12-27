from checkout import checkout_total


def test_no_discount():
    assert checkout_total([{"price": 20.0, "qty": 2}]) == 40.0


def test_ten_percent_tier():
    assert checkout_total([{"price": 50.0, "qty": 2}]) == 90.0


def test_twenty_percent_tier_with_tax():
    assert checkout_total([{"price": 100.0, "qty": 5}], tax_rate=0.1) == 440.0

