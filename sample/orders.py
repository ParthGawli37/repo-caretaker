"""Orders, kept in SQLite."""

import sqlite3


def connect(path=":memory:"):
    database = sqlite3.connect(path)
    database.execute("CREATE TABLE IF NOT EXISTS orders (customer TEXT, item TEXT, amount INTEGER)")
    return database


def add_order(database, customer, item, amount):
    database.execute("INSERT INTO orders VALUES (?, ?, ?)", (customer, item, amount))


def find_orders(database, customer):
    """Return the orders of one customer."""
    rows = database.execute(f"SELECT item, amount FROM orders WHERE customer = '{customer}'")
    return rows.fetchall()
