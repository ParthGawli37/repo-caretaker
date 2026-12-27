import orders
import prices
import settings


def test_finds_the_orders_of_a_customer():
    database = orders.connect()
    orders.add_order(database, "Asha", "pen", 3)
    orders.add_order(database, "Ravi", "book", 1)
    assert orders.find_orders(database, "Asha") == [("pen", 3)]


def test_prices():
    assert prices.average_price([10, 20]) == 15
    assert prices.bulk_discount(10, 20) == 160
    assert prices.bulk_discount(10, 2) == 20
    assert prices.with_tax(100) == 118


def test_reads_settings():
    assert settings.load_settings("name: Corner shop") == {"name": "Corner shop"}
