"""A pretend Pagliacci for tests: fixture menu/history/addresses, fake prices and slots.

Nothing here talks to the network, and ``submit_order`` is a mock: no test
can place a real order.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import pathlib
from unittest.mock import MagicMock, patch

from pagliacci.models import (
    Building,
    CustomerProfile,
    Menu,
    OrderHistoryItem,
    OrderSubmitResponse,
    PriceResult,
    StoredCredit,
)

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures"
# A Wednesday afternoon in Seattle.
NOW = dt.datetime(2026, 5, 20, 15, 0)

MARGHERITA, EXTRA_PEPPERONI, CHEESE, BROOKLYN = 6559, 70, 69, 114
CAESAR = 6660
MUSHROOMS, BASIL, PEPPERONI, OLIVES = 132, 453, 135, 133


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


_menu = None


def menu():
    global _menu
    if _menu is None:
        _menu = Menu.from_raw(load("menu_cache.json"))
    return _menu


def orders():
    return [OrderHistoryItem.model_validate(o) for o in load("order_history.json")]


def buildings():
    return [Building.model_validate(b) for b in load("buildings.json")]


CARDS = [
    {"ID": 501, "Type": "Visa", "LastFour": "4242", "Primary": True, "Delivery": True, "Pickup": True,
     "NeedsCCV": False},
    {"ID": 502, "Type": "Amex", "LastFour": "0005", "Primary": False, "Delivery": True, "Pickup": True,
     "NeedsCCV": True},
]


def cards():
    return [StoredCredit.model_validate(c) for c in CARDS]


def line_price(m, line):
    """Average of the halves' prices plus topping charges (halved on a half)."""
    cat = m.find_category(line.Cat)
    sides = [s for s in (line.Side1, line.Side2) if s is not None and s.MenuItem > 0]
    base = sum(cat.base_price(s.MenuItem, line.Size) or 0 for s in sides) / len(sides)
    tp = next((p.ToppingPrice for p in cat.Prices if p.ItemID == sides[0].MenuItem and p.SizeID == line.Size), 0)
    extra = sum(len([t for t in s.Toppings if t > 0]) * (tp or 0) / len(sides) for s in sides)
    return round((base + extra) * line.Qty, 2)


def price_order(client, lines, *, delivery=True, building=None, tip=None):
    m = menu()
    priced = [{"Pos": ln.Pos, "Qty": ln.Qty, "BasePrice": line_price(m, ln) / ln.Qty,
               "DiscPrice": line_price(m, ln)} for ln in lines]
    subtotal = round(sum(p["DiscPrice"] for p in priced), 2)
    tax = round(subtotal * 0.1, 2)
    fee = 5.0 if delivery else 0.0
    return PriceResult.model_validate({"Total": round(subtotal + tax + fee, 2), "Subtotal": subtotal,
                                       "SubTotal": None, "Tax": tax, "DeliveryCharge": fee, "Discount": 0,
                                       "Lines": priced})


def open_slots(client, store_id, *, delivery=True, date=None):
    day = date or NOW.date()
    start = dt.datetime.combine(day, dt.time(16, 0))
    windows = []
    for i in range(21):  # 4:00 to 9:00 PM every 15 minutes
        when = start + dt.timedelta(minutes=15 * i)
        windows.append({"slot": when.strftime("%Y-%m-%dT%H:%M:%S"),
                        "label": when.strftime("%I:%M %p").lstrip("0")})
    return {"date": day.isoformat(), "windows": windows}


class FakeClient:
    store_id = 381

    def close(self):
        pass


@contextlib.contextmanager
def fake_pagliacci(broker=None, *, now=NOW, configured=True):
    """Patch every Pagliacci call the app makes. Yields the submit mocks."""
    from pagliacci_app import service

    if broker is not None and configured:
        broker.settings[("pagliacci", "email")] = "family@example.com"
        broker.secrets[("pagliacci", "password")] = "not-a-real-password"
    service.session.reset()
    submit = MagicMock(return_value=OrderSubmitResponse(OrderID=777001, NightlyID=42,
                                                        PromiseTime="2026-05-20T17:15:00"))
    mocks = {"submit": submit, "verify": MagicMock(return_value=None), "pending": MagicMock(return_value=[])}
    with contextlib.ExitStack() as stack:
        for target, value in (
            ("pagliacci_app.service.Client.login", MagicMock(side_effect=lambda *a, **k: FakeClient())),
            ("pagliacci_app.service.get_menu", lambda c, store_id=None: menu()),
            ("pagliacci_app.service.list_buildings", lambda c: buildings()),
            ("pagliacci_app.service.list_stored_credits", lambda c: cards()),
            ("pagliacci_app.service.list_orders", lambda c, page=1, page_size=50: orders()),
            ("pagliacci_app.service.get_customer_profile",
             lambda c: CustomerProfile(ID=1, Phone="(206) 555-0100", Email="family@example.com")),
            ("pagliacci_app.service.list_open_slots", open_slots),
            ("pagliacci_app.service.price_order", price_order),
            ("pagliacci_app.service.local_now", lambda: now),
            ("pagliacci.submit.verify_order", mocks["verify"]),
            ("pagliacci.submit.list_pending_orders", mocks["pending"]),
            ("pagliacci.submit.submit_order", submit),
        ):
            stack.enter_context(patch(target, value))
        try:
            yield mocks
        finally:
            service.session.reset()
