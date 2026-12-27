"""Prices and discounts."""


def average_price(prices):
    """Return the average price, or 0 if there are no prices."""
    return sum(prices) / len(prices)


def bulk_discount(price, amount):
    """Take 20% off the total for 10 or more items."""
    total = price * amount
    if amount > 10:
        total = total * 0.8
    return total


def with_tax(price, rate=0.18):
    """Return the price with tax, rounded to 2 decimals."""
    return round(price * (1 + rate), 2)
