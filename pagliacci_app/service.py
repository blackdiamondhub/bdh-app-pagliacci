"""Pagliacci's ordering API, behind one cached session.

Everything that talks to Pagliacci goes through here so tests can swap it
out: login (email setting + password secret), the store, menu, saved
addresses and cards, time slots, order history, quotes and placing orders.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import threading
import time
from collections import Counter

from bdh_sdk import GUEST, secrets
from bdh_sdk.plugins import normalize_mode
from bdh_sdk.settings import app_setting, as_bool
from bdh_sdk.storage import app_state
from pagliacci import submit as psubmit
from pagliacci.buildings import list_buildings
from pagliacci.client import Client
from pagliacci.customer import get_customer_profile
from pagliacci.exceptions import AuthError, OrderSubmitError, OrderVerifyError, PagliacciError
from pagliacci.menu import get_menu
from pagliacci.orders import list_orders
from pagliacci.payments import list_stored_credits
from pagliacci.pricing import price_order
from pagliacci.scheduling import InvalidSlotError, list_open_slots, normalize_slot

from . import cart as cartlib
from .plugin import APP_ID, DEFAULT_TIP

try:
    from zoneinfo import ZoneInfo
    STORE_TZ = ZoneInfo("America/Los_Angeles")
except Exception:  # pragma: no cover - tzdata missing
    STORE_TZ = None

log = logging.getLogger(__name__)

MENU_TTL = 3600
ACCOUNT_TTL = 600
HISTORY_TTL = 3 * 3600
# A second order with the same cart within this window is refused as a
# double tap / repeated "yes", on top of Pagliacci's own pending-order check.
RECENT_ORDER_WINDOW = 10 * 60


class NotConfigured(PagliacciError):
    """No Pagliacci email/password in Settings yet."""


class OrderError(PagliacciError):
    """The order can't be placed as asked; the message says why."""


UNAVAILABLE = "Pagliacci isn't answering right now. Try again in a minute."


def explain(error):
    """What to tell the user about a failed Pagliacci call.

    A 4xx with ``[{"Message": ...}]`` is Pagliacci refusing the order as built
    (e.g. "Pepperoni cannot be removed from this line."): pass that on so it
    can be fixed. Anything else is an outage.
    """
    m = re.search(r"HTTP 4\d\d: (.*)$", str(error), re.S)
    if m:
        # The library keeps only the first 200 characters of the body, so
        # this can be cut-off JSON: pick the complete messages out of it.
        said = []
        for raw in re.findall(r'"Message"\s*:\s*"((?:[^"\\]|\\.)*)"', m.group(1)):
            text = raw.replace('\\"', '"').strip()
            if text and text not in said:
                said.append(text)
        if said:
            return "Pagliacci says: " + " ".join(said)
    return UNAVAILABLE


def local_now():
    """Store-local wall time (naive), which is what Pagliacci's slots and dates use.

    The container runs in UTC; Pagliacci is in Seattle.
    """
    if STORE_TZ is None:  # pragma: no cover
        return dt.datetime.now()
    return dt.datetime.now(STORE_TZ).replace(tzinfo=None)


def state():
    return app_state(APP_ID)


def setting(key, default=None, cast=None):
    return app_setting(APP_ID, key, default, cast=cast)


def default_tip():
    try:
        return max(0, min(50, int(setting("default_tip", DEFAULT_TIP))))
    except (TypeError, ValueError):
        return DEFAULT_TIP


def pin_required(mode):
    return normalize_mode(mode) == GUEST and bool(setting("require_pin_guest", False, cast=as_bool))


def check_pin(pin):
    expected = secrets.get("order_pin", app=APP_ID) or ""
    if not expected:
        return False
    return hashlib.sha256(str(pin or "").encode()).digest() == hashlib.sha256(expected.encode()).digest()


class _Session:
    def __init__(self):
        self._lock = threading.RLock()
        self._client = None
        self._key = None
        self._cache = {}

    def _credentials(self):
        email = (setting("email", "") or "").strip()
        password = secrets.get("password", app=APP_ID) or ""
        if not email or not password:
            raise NotConfigured("Add the Pagliacci account email and password in Settings.")
        key = hashlib.sha256(f"{email}\0{password}".encode()).hexdigest()
        return email, password, key

    def client(self):
        email, password, key = self._credentials()
        with self._lock:
            if self._client is None or self._key != key:
                self.reset()
                log.info("logging in to Pagliacci")
                self._client = Client.login(email, password)
                self._key = key
                self._client.store_id = self._store_id(self._client)
            return self._client

    def _store_id(self, client):
        configured = setting("store_id", 0, cast=int) or 0
        if configured:
            return int(configured)
        try:
            orders = list_orders(client, page=1, page_size=50)
        except PagliacciError as e:
            log.warning("could not infer the store from order history: %s", e)
            return client.store_id
        self._cache["orders"] = (time.monotonic() + HISTORY_TTL, orders)
        return infer_store(orders, client.store_id)

    def reset(self):
        with self._lock:
            if self._client is not None:
                try:
                    self._client.close()
                except Exception:  # noqa: BLE001 - best effort
                    pass
            self._client = None
            self._key = None
            self._cache.clear()

    def cached(self, name, ttl, fn):
        with self._lock:
            hit = self._cache.get(name)
            if hit and hit[0] > time.monotonic():
                return hit[1]
        value = call(fn)
        with self._lock:
            self._cache[name] = (time.monotonic() + ttl, value)
        return value

    def forget(self, *names):
        with self._lock:
            for name in names:
                self._cache.pop(name, None)


session = _Session()
_place_lock = threading.Lock()


def call(fn):
    """Run ``fn(client)``, logging in again once if the token expired."""
    try:
        return fn(session.client())
    except AuthError:
        log.info("Pagliacci token rejected; logging in again")
        session.reset()
        return fn(session.client())


def infer_store(orders, fallback):
    """The store ordered from most, ties going to the most recent (as the MCP server does)."""
    if not orders:
        return fallback
    counts = Counter(o.Store for o in orders)
    first = {}
    for i, o in enumerate(orders):
        first.setdefault(o.Store, i)
    return min(counts, key=lambda s: (-counts[s], first[s]))


# --- reads -----------------------------------------------------------------


def store_id():
    return session.client().store_id


def menu():
    return session.cached("menu", MENU_TTL, lambda c: get_menu(c, store_id=c.store_id))


def buildings():
    return session.cached("buildings", ACCOUNT_TTL, list_buildings)


def cards():
    return session.cached("cards", ACCOUNT_TTL, list_stored_credits)


def orders():
    return session.cached("orders", HISTORY_TTL, lambda c: list_orders(c, page=1, page_size=50))


def profile_phone():
    profile = session.cached("profile", ACCOUNT_TTL, get_customer_profile)
    return "".join(ch for ch in (profile.Phone or "") if ch.isdigit())


def slots(delivery=True, date=None):
    """Open delivery/pickup times for one store-local day (today by default)."""
    day = date or local_now().date()
    return call(lambda c: list_open_slots(c, c.store_id, delivery=delivery, date=day))


def forget_history():
    session.forget("orders")
    state().delete("context")


def context():
    """Order-history summary (see :mod:`pagliacci_app.history`), cached in app state."""
    from . import history

    cached = state().get("context")
    today = local_now().date().isoformat()
    if cached and cached.get("day") == today and time.time() - cached.get("at", 0) < HISTORY_TTL:
        return cached
    data = history.derive(orders(), menu(), local_now().date())
    value = {"at": time.time(), "day": today, "data": data, "text": history.summary_text(data, default_tip())}
    state().set("context", value)
    return value


def menu_payload():
    """Everything the ordering screen draws the menu from."""
    m = menu()
    try:
        ctx = context()["data"]
    except PagliacciError as e:
        log.warning("order history unavailable: %s", e)
        ctx = None
    return cartlib.menu_view(m, ctx, today=local_now().date())


# --- when ----------------------------------------------------------------------

_CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?\b")


def resolve_time(text, *, delivery=True):
    """'asap', a slot, or words like '5:15', '6 pm tomorrow' -> None (ASAP) or a slot string.

    Only times Pagliacci offers count; otherwise the error lists the nearest.
    """
    raw = " ".join(str(text or "").lower().replace(".", "").split())
    if not raw:
        raise OrderError("Say when: ASAP or a time like 5:15 PM.")
    if raw in ("asap", "now", "as soon as possible", "soon", "right away"):
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}t\d{2}:\d{2}(:\d{2})?", raw):
        return canonical_slot(raw.upper())
    return _from_words(raw, delivery)


def _from_words(raw, delivery):
    today = local_now().date()
    day = today + dt.timedelta(days=1) if "tomorrow" in raw else today
    m = _CLOCK.search(raw.replace("tomorrow", "").replace("today", "").replace("tonight", ""))
    if not m:
        raise OrderError("Say a time like 5:15 PM, or ASAP.")
    hour, minute, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "")
    if half.startswith("p") and hour < 12:
        hour += 12
    elif half.startswith("a") and hour == 12:
        hour = 0
    elif not half and hour < 11:
        # "5:15" for pizza means the evening.
        hour += 12
    if hour > 23 or minute > 59:
        raise OrderError("That isn't a time.")
    wanted = dt.datetime.combine(day, dt.time(hour, minute))
    open_slots = slots(delivery=delivery, date=day)
    windows = [w["slot"] for w in open_slots.get("windows") or []]
    for slot in windows:
        if dt.datetime.fromisoformat(slot) == wanted:
            return canonical_slot(slot)
    how = "delivery" if delivery else "pickup"
    if not windows:
        nxt = open_slots.get("next_available_date")
        more = f" The next open day is {nxt}." if nxt else ""
        raise OrderError(f"No {how} times are open {'tomorrow' if day != today else 'today'}.{more}")
    near = sorted(windows, key=lambda s: abs((dt.datetime.fromisoformat(s) - wanted).total_seconds()))[:3]
    labels = ", ".join(slot_label(s) for s in sorted(near))
    raise OrderError(f"{slot_label(wanted.isoformat())} isn't open for {how}. Nearest: {labels}.")


# --- choosing where, when and how to pay --------------------------------------


def building_label(b):
    addr = " ".join(x for x in (b.Address, b.Unit) if x).strip()
    return addr or b.Name or f"Address {b.Building}"


def building_view(b):
    return {"id": b.Building, "name": b.Name, "label": building_label(b), "primary": b.Primary,
            "allow": b.Allow, "city": b.City}


def card_view(c):
    return {"id": c.ID, "brand": c.Type, "last4": c.LastFour, "primary": c.Primary,
            "delivery": c.Delivery, "pickup": c.Pickup, "needs_cvv": c.NeedsCCV,
            "usable": not c.NeedsCCV}


def pick_building(building_id=None):
    blds = buildings()
    if building_id:
        found = next((b for b in blds if b.Building == int(building_id)), None)
        if found is None:
            raise OrderError("That delivery address isn't saved on the Pagliacci account.")
        return found
    primary = next((b for b in blds if b.Primary), None) or (blds[0] if blds else None)
    if primary is None:
        raise OrderError("There's no saved delivery address on the Pagliacci account.")
    return primary


def pick_card(card_id=None, *, delivery=True):
    all_cards = cards()
    if card_id:
        card = next((c for c in all_cards if c.ID == int(card_id)), None)
        if card is None:
            raise OrderError("That card isn't saved on the Pagliacci account.")
    else:
        card = next((c for c in all_cards if c.Primary), None) or next(
            (c for c in all_cards if not c.NeedsCCV), None)
        if card is None:
            raise OrderError("There's no saved card on the Pagliacci account.")
    if card.NeedsCCV:
        raise OrderError(f"The {card.Type} ending {card.LastFour} needs its security code each time, "
                         "which can't be entered here. Pick another card or order on pagliacci.com.")
    if delivery and not card.Delivery:
        raise OrderError(f"The {card.Type} ending {card.LastFour} can't be used for delivery.")
    if not delivery and not card.Pickup:
        raise OrderError(f"The {card.Type} ending {card.LastFour} can't be used for pickup.")
    return card


def canonical_slot(slot):
    if not slot or str(slot).lower() == "asap":
        return None
    try:
        return normalize_slot(str(slot))
    except InvalidSlotError as e:
        raise OrderError(str(e)) from e


# --- quotes and orders -----------------------------------------------------------


def price_lines(lines, *, delivery=True, building=None):
    """Price wire lines; returns the raw PriceResult as a dict."""
    if delivery:
        target = building or pick_building().Building
        result = call(lambda c: price_order(c, lines, delivery=True, building=target))
    else:
        result = call(lambda c: price_order(c, lines, delivery=False))
    return result.model_dump()


def price_one(line):
    """Prices of one cart line in every size of its item, in a single request.

    Returns ``{"price": <this size>, "sizes": {size_id: price}}``, each for the
    line's quantity of one.
    """
    m = menu()
    line = cartlib.normalize(m, line)
    sizes = cartlib.sizes_for(m, line)
    variants = []
    for size_id in sizes:
        v = dict(line, size=size_id, qty=1)
        variants.append(v)
    wires = cartlib.order_lines(m, variants)
    delivery, building = True, None
    try:
        building = pick_building().Building
    except OrderError:
        delivery = False
    priced = price_lines(wires, delivery=delivery, building=building)
    by_pos = {p.get("Pos"): p for p in priced.get("Lines") or []}
    out = {}
    for i, size_id in enumerate(sizes):
        p = by_pos.get(i)
        if p is not None:
            out[str(size_id)] = round(float(p.get("DiscPrice", p.get("BasePrice")) or 0), 2)
    return {"price": out.get(str(line["size"])), "sizes": out}


def quote(cart_lines, *, delivery=True, building_id=None, slot=None, tip_pct=None, card_id=None):
    """Price the whole cart the way it would be ordered.

    Returns totals, the chosen address/card/time, per-line prices and a
    ``fingerprint`` of exactly what would be submitted.
    """
    m = menu()
    lines = [cartlib.normalize(m, ln) for ln in cart_lines]
    if not lines:
        raise OrderError("The order is empty.")
    wires = cartlib.order_lines(m, lines)
    bld = pick_building(building_id) if delivery else None
    if bld is not None and not bld.Allow:
        raise OrderError(f"Pagliacci isn't delivering to {building_label(bld)} right now.")
    card = pick_card(card_id, delivery=delivery)
    scheduled = canonical_slot(slot)
    pct = default_tip() if tip_pct is None else max(0, min(50, int(tip_pct)))
    priced = price_lines(wires, delivery=delivery, building=bld.Building if bld else None)
    subtotal = float(priced.get("Subtotal") or priced.get("SubTotal") or 0)
    base = round(float(priced.get("Total") or 0), 2)
    tip = round(subtotal * pct / 100.0, 2)
    by_pos = {p.get("Pos"): p for p in priced.get("Lines") or []}
    target = bld.Building if bld else store_id()
    fingerprint = psubmit.fingerprint_cart(building=target, lines=wires, scheduled_for=scheduled)
    return {
        "lines": [
            {**cartlib.describe(m, ln),
             # DiscPrice is the whole line (all of its quantity), after discounts.
             "price": round(float((by_pos.get(i) or {}).get("DiscPrice") or 0), 2)}
            for i, ln in enumerate(lines)
        ],
        "cart": lines,
        "delivery": delivery,
        "building": building_view(bld) if bld else None,
        "store_id": store_id(),
        "card": card_view(card),
        "slot": scheduled,
        "slot_label": slot_label(scheduled),
        "subtotal": round(subtotal, 2),
        "tax": round(float(priced.get("Tax") or 0), 2),
        "delivery_fee": round(float(priced.get("DeliveryCharge") or priced.get("DeliveryFee") or 0), 2),
        "discount": round(float(priced.get("Discount") or 0), 2),
        "base": base,
        "tip_pct": pct,
        "tip": tip,
        "total": round(base + tip, 2),
        "fingerprint": fingerprint,
        "token": quote_token(fingerprint, delivery, target, scheduled, pct, card.ID, base),
    }


def quote_token(fingerprint, delivery, target, scheduled, pct, card_id, base):
    raw = f"{fingerprint}|{int(bool(delivery))}|{target}|{scheduled}|{pct}|{card_id}|{base:.2f}"
    return hashlib.sha256(raw.encode()).hexdigest()[:10]


def slot_label(slot, today=None):
    if not slot:
        return "ASAP"
    when = dt.datetime.fromisoformat(slot)
    today = today or local_now().date()
    clock = when.strftime("%I:%M %p").lstrip("0")
    if when.date() == today:
        return f"{clock} today"
    if when.date() == today + dt.timedelta(days=1):
        return f"{clock} tomorrow"
    return f"{clock} {when.strftime('%a %b')} {when.day}"


def place(cart_lines, *, delivery=True, building_id=None, slot=None, tip_pct=None, card_id=None,
          expected_token=None):
    """Verify, check for a duplicate, then submit the order for real.

    ``expected_token`` must match a fresh quote's token: what was shown or
    read back is exactly what gets ordered, at that price.
    """
    with _place_lock:
        q = quote(cart_lines, delivery=delivery, building_id=building_id, slot=slot, tip_pct=tip_pct,
                  card_id=card_id)
        if expected_token is not None and expected_token != q["token"]:
            raise OrderError("The order or its price changed since it was confirmed. Check it again.")
        m = menu()
        wires = cartlib.order_lines(m, q["cart"])
        target = q["building"]["id"] if delivery else q["store_id"]
        phone = profile_phone() if delivery else ""
        if delivery and not phone:
            raise OrderError("The Pagliacci account has no phone number for the driver.")
        req = psubmit.build_submit_request(
            delivery=delivery, building=target, lines=wires, payment_card_id=q["card"]["id"],
            base_amount=q["base"], tip=q["tip"], alt_phone=phone, scheduled_for=q["slot"])
        recent = state().get("last_order") or {}
        if recent.get("fingerprint") == q["fingerprint"] and time.time() - recent.get("at", 0) < RECENT_ORDER_WINDOW:
            return {"status": "duplicate", "order_id": recent.get("order_id"), "quote": q,
                    "message": f"That exact order was just placed (#{recent.get('order_id')})."}
        try:
            call(lambda c: psubmit.verify_order(c, req))
        except OrderVerifyError as e:
            raise OrderError(f"Pagliacci won't take this order: {_reason(e)}") from e
        pending = call(psubmit.list_pending_orders)
        dup = psubmit.find_pending_match(pending, q["fingerprint"], now=local_now())
        if dup is not None:
            return {"status": "duplicate", "order_id": dup.ID, "quote": q,
                    "message": f"That exact order was just placed (#{dup.ID})."}
        try:
            resp = call(lambda c: psubmit.submit_order(c, req))
        except OrderSubmitError as e:
            log.error("order submit failed: %s", e)
            raise OrderError("Pagliacci didn't confirm the order. Check pagliacci.com before trying again; "
                             "it may have gone through.") from e
        state().set("last_order", {"fingerprint": q["fingerprint"], "at": time.time(),
                                   "order_id": resp.OrderID})
        forget_history()
        log.info("placed Pagliacci order %s", resp.OrderID)
        return {"status": "placed", "order_id": resp.OrderID, "nightly_id": resp.NightlyID,
                "promise_time": resp.PromiseTime, "promise_label": promise_label(resp.PromiseTime),
                "quote": q, "message": f"Order #{resp.OrderID} placed."}


def promise_label(value):
    try:
        when = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value or "")
    return when.strftime("%I:%M %p").lstrip("0")


def _reason(err):
    text = str(err)
    if '"Message":"' in text:
        return text.split('"Message":"', 1)[1].split('"', 1)[0]
    return text.split(": ", 1)[-1][:200]
