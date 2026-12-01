"""What Stefan usually orders, from his Pagliacci order history.

The history includes orders from the website and app, not just this hub.
``order_context`` boils it down to a few hundred tokens for the assistant:
the last order, favourites with counts, the tweaks he makes to a pie every
time, his usual size and delivery/pickup, and this season's pies (flagging
ones he hasn't tried).
"""

from __future__ import annotations

import datetime as dt
from collections import Counter, defaultdict

from . import cart as cartlib

# Keep the summary small: it goes into the voice model's context.
MAX_TEXT = 1400
MAX_FAVOURITES = 4
MAX_SEASONAL = 4


def _when(raw):
    try:
        return dt.datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def _clock(when):
    return when.strftime("%I:%M %p").lstrip("0")


def _short(text, limit=70):
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;.")
    return cut + "..."


def _lines(menu, order):
    """Cart lines for an order still on the menu, plus words for every line."""
    lines, words = [], []
    for raw in order.Lines:
        data = raw.model_dump()
        sides = [s for s in (data.get("Side1"), data.get("Side2")) if s]
        line = cartlib.from_wire(menu, data["Cat"], data["Size"], data.get("Qty") or 1, sides,
                                 data.get("Modifiers") or [])
        if line is not None:
            lines.append(line)
            words.append(cartlib.describe(menu, line)["text"])
        else:
            names = [s.get("Name") for s in sides if s.get("Name") and int(s.get("MenuItem", -1)) >= 0]
            label = " / ".join(names) or data.get("CatName") or "item"
            qty = f"{data.get('Qty')} x " if (data.get("Qty") or 1) > 1 else ""
            words.append(f"{qty}{data.get('SizeName') or ''} {label} (no longer on the menu)".strip())
    return lines, words


def derive(orders, menu, today=None):
    """The structured summary (see :func:`summary_text` for the words)."""
    today = today or dt.date.today()
    orders = sorted(orders, key=lambda o: o.OrderDate, reverse=True)
    pizza_cat = next((c for c in menu.Categories if cartlib.is_pizza(c)), None)
    out = {"orders": len(orders), "last": None, "favourites": [], "tweaks": {}, "usual": {},
           "seasonal": []}

    if orders:
        last = orders[0]
        lines, words = _lines(menu, last)
        when = _when(last.OrderDate)
        out["last"] = {
            "id": last.ID,
            "date": when.date().isoformat() if when else "",
            "label": (f"{when.strftime('%a %b')} {when.day}, {_clock(when)}" if when else ""),
            "delivery": bool(last.Delivery),
            "items": words,
            "cart": lines,
            "complete": len(lines) == len(last.Lines),
            "total": last.Price,
        }

    favourites = Counter()
    fav_lines = {}
    appearances = Counter()
    tweak_orders = defaultdict(Counter)
    sizes = Counter()
    hours = Counter()
    delivery = Counter()
    tried = set()
    for order in orders:
        delivery["delivery" if order.Delivery else "pickup"] += 1
        when = _when(order.OrderDate)
        if when:
            hours[when.replace(minute=(when.minute // 15) * 15, second=0).strftime("%H:%M")] += 1
        seen_tweaks = defaultdict(set)
        seen_items = set()
        for raw in order.Lines:
            data = raw.model_dump()
            sides = [s for s in (data.get("Side1"), data.get("Side2")) if s]
            for s in sides:
                if int(s.get("MenuItem", -1)) >= 0:
                    tried.add(int(s["MenuItem"]))
            line = cartlib.from_wire(menu, data["Cat"], data["Size"], 1, sides, data.get("Modifiers") or [])
            if line is None:
                continue
            cat = cartlib.category(menu, line["cat"])
            plain = dict(line, halves=[{"item": h["item"], "toppings": {}} for h in line["halves"]])
            key = repr(sorted(h["item"] for h in plain["halves"])) + f"|{line['cat']}"
            favourites[key] += int(data.get("Qty") or 1)
            fav_lines.setdefault(key, plain)
            if cartlib.is_pizza(cat):
                sizes[line["size"]] += 1
            for half in line["halves"]:
                seen_items.add(half["item"])
                for tid, level in half["toppings"].items():
                    seen_tweaks[half["item"]].add((tid, level))
        for item_id in seen_items:
            appearances[item_id] += 1
        for item_id, tweaks in seen_tweaks.items():
            for tw in tweaks:
                tweak_orders[item_id][tw] += 1

    for key, count in favourites.most_common(MAX_FAVOURITES):
        line = fav_lines[key]
        desc = cartlib.describe(menu, line)
        name = desc["title"].replace(" / ", " + ") + (" half & half" if desc["split"] else "")
        out["favourites"].append({"name": name, "count": count, "cart": line})

    # A tweak is "usual" when it's on that pie in at least two orders and in
    # most of the orders the pie appears in.
    if pizza_cat is not None:
        for item_id, counts in tweak_orders.items():
            usual = {tid: level for (tid, level), n in counts.items()
                     if n >= 2 and n * 2 >= appearances[item_id]}
            it = pizza_cat.find_item(item_id)
            if usual and it is not None:
                out["tweaks"][str(item_id)] = {"name": it.Name, "toppings": usual,
                                               "text": cartlib.changes_text(pizza_cat, it, usual)}

    if sizes and pizza_cat is not None:
        size_id, _ = sizes.most_common(1)[0]
        out["usual"]["size"] = size_id
        out["usual"]["size_label"] = cartlib.spoken_size(pizza_cat, size_id)
    if delivery:
        kind, n = delivery.most_common(1)[0]
        out["usual"]["method"] = kind
        out["usual"]["method_share"] = f"{n} of {len(orders)}"
    if hours:
        hhmm, _ = hours.most_common(1)[0]
        out["usual"]["time"] = _clock(dt.datetime.strptime(hhmm, "%H:%M"))

    if pizza_cat is not None:
        seasonal = [it for it in pizza_cat.Items
                    if cartlib.orderable(pizza_cat, it) and cartlib.is_seasonal(pizza_cat, it, today)]
        # Pies he's never had first: those are the ones worth suggesting.
        seasonal.sort(key=lambda it: it.ID in tried)
        for it in seasonal[:MAX_SEASONAL]:
            out["seasonal"].append({"item": it.ID, "name": it.Name, "about": _short(it.Description, 60),
                                    "tried": it.ID in tried})
    return out


def summary_text(data, tip_pct):
    """A compact plain-text version for the assistant."""
    if not data["orders"]:
        parts = ["No past Pagliacci orders on this account."]
    else:
        last = data["last"]
        how = "delivery" if last["delivery"] else "pickup"
        parts = [f"Last order ({last['label']}, {how}): " + "; ".join(last["items"]) + "."]
        if not last["complete"]:
            parts.append("Some of it is no longer on the menu.")
        favs = ", ".join(f"{f['name']} x{f['count']}" for f in data["favourites"])
        if favs:
            parts.append(f"Favourites over {data['orders']} orders: {favs}.")
        tweaks = "; ".join(f"{t['name']}: usually {t['text']}" for t in data["tweaks"].values())
        if tweaks:
            parts.append(f"Usual tweaks: {tweaks}.")
        usual = data["usual"]
        bits = []
        if usual.get("size_label"):
            bits.append(f"{usual['size_label']} pizzas")
        if usual.get("method"):
            bits.append(f"{usual['method']} ({usual['method_share']})")
        if usual.get("time"):
            bits.append(f"around {usual['time']}")
        if bits:
            parts.append("Usually " + ", ".join(bits) + ".")
    parts.append(f"Tip default {tip_pct}%.")
    seasonal = data["seasonal"]
    if seasonal:
        parts.append("This season: " + "; ".join(
            f"{s['name']}{'' if s['tried'] else ' (never tried)'} - {s['about']}" for s in seasonal) + ".")
    text = " ".join(parts)
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 3].rsplit(" ", 1)[0] + "..."
    return text
