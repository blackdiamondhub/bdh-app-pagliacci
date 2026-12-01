"""The cart: plain JSON lines, turned into Pagliacci order lines and words.

A cart line is a dict (it travels through the browser and app state)::

    {"cat": 1, "size": 3, "qty": 1, "mods": [154],
     "halves": [{"item": 6559, "toppings": {"132": 1, "453": 0}},
                {"item": 70, "toppings": {}}]}

One half is a whole item; two halves (pizza only) are half & half.
``toppings`` holds only the changes from the recipe, as levels:
0 = none (removes a recipe topping), 1 = normal (adds a topping that isn't
in the recipe), 2 = extra.
"""

from __future__ import annotations

import datetime as dt
import difflib
import re

from pagliacci.models import OrderLine, Side

NONE, NORMAL, EXTRA = 0, 1, 2

TABS = (
    ("pizza", "Pizza", ("PIZZA",)),
    ("salads", "Salads", ("SALAD",)),
    ("sides", "Sides", ("SIDEDISH", "MAINDISH", "EXTRA")),
    ("desserts", "Desserts", ("DESSERT",)),
    ("drinks", "Drinks", ("BEVERAGE",)),
    ("beer-wine", "Beer & Wine", ("ALCOHOL",)),
)
HIDDEN_CODES = {"GIFTCARD"}
HIDDEN_NAMES = {"gear", "tableware", "gift card"}


class CartError(ValueError):
    """A cart line that doesn't fit the menu; the message says why."""


# --- menu lookups ------------------------------------------------------------


def category(menu, cat_id):
    cat = menu.find_category(int(cat_id))
    if cat is None:
        raise CartError("That part of the menu isn't available right now.")
    return cat


def item_of(cat, item_id):
    it = cat.find_item(int(item_id))
    if it is None:
        raise CartError("That item isn't on the menu right now.")
    return it


def is_pizza(cat):
    return (cat.CategoryCode or "").upper() == "PIZZA"


def tab_of(cat):
    code = (cat.CategoryCode or "").upper()
    if code in HIDDEN_CODES or cat.Name.strip().lower() in HIDDEN_NAMES:
        return None
    for key, _label, codes in TABS:
        if code in codes:
            return key
    # Sauces, dressings and other small extras ride along with the sides.
    return "sides"


def recipe(it):
    return {abs(int(p)) for p in it.Parts}


def item_sizes(cat, it):
    """Sizes this item comes in that have a price, in menu order."""
    allowed = set(getattr(it, "Sizes", None) or [])
    priced = {p.SizeID for p in cat.Prices if p.ItemID == it.ID}
    return [s.ID for s in cat.Sizes if (not allowed or s.ID in allowed) and s.ID in priced]


def default_size(cat, it):
    sizes = item_sizes(cat, it)
    if not sizes:
        raise CartError(f"{it.Name} can't be ordered right now.")
    return cat.DefaultSize if cat.DefaultSize in sizes else sizes[0]


def size_name(cat, size_id):
    s = next((s for s in cat.Sizes if s.ID == int(size_id)), None)
    return s.Name if s else ""


def spoken_size(cat, size_id):
    name = size_name(cat, size_id)
    m = re.fullmatch(r'\s*(\d+)\s*"?\s*', name)
    return f"{m.group(1)}-inch" if m else name.lower()


def from_price(cat, it):
    prices = [p.Price for p in cat.Prices if p.ItemID == it.ID and p.Price]
    return min(prices) if prices else None


def topping_price(cat, it, size_id):
    p = next((p for p in cat.Prices if p.ItemID == it.ID and p.SizeID == int(size_id)), None)
    return p.ToppingPrice if p else 0.0


def is_seasonal(cat, it, today=None):
    """Seasonal the way the Pagliacci MCP server decides it: the item is, or a recipe topping is."""
    if _flag(it):
        return True
    for tid in recipe(it):
        t = cat.find_topping(tid)
        if t is not None and t.Seasonal and not _expired(t.SeasonalEndDate, today):
            return True
    return False


def _flag(obj):
    return bool(getattr(obj, "Seasonal", False) or (obj.model_extra or {}).get("Seasonal"))


def _expired(end, today=None):
    if not end:
        return False
    try:
        return dt.datetime.fromisoformat(str(end)).date() < (today or dt.date.today())
    except ValueError:
        return False


def image(obj, kind="ItemImage", size="Medium"):
    img = (obj.model_extra or {}).get(kind) or {}
    return img.get(size) or img.get("Large") or ""


def orderable(cat, it):
    return bool(item_sizes(cat, it))


# --- name matching (voice) -----------------------------------------------------


def _norm(text):
    text = (text or "").casefold().replace("&", "and")
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    text = re.sub(r"\b(pizza|pie|the|a|an|primo)\b", " ", text)
    return " ".join(text.split())


def _best(name, candidates, key, cutoff=0.6):
    want = _norm(name)
    if not want:
        return None
    scored = []
    for c in candidates:
        have = _norm(key(c))
        if have == want:
            return c
        score = difflib.SequenceMatcher(None, want, have).ratio()
        if want in have or have in want:
            score = max(score, 0.85)
        scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    if scored and scored[0][0] >= cutoff:
        return scored[0][1]
    return None


def find_item(menu, name, *, pizza=None):
    """The orderable menu item best matching ``name``; ``pizza`` limits the search."""
    pool = []
    for cat in menu.Categories:
        if tab_of(cat) is None or (pizza is not None and is_pizza(cat) != pizza):
            continue
        pool.extend((cat, it) for it in cat.Items if orderable(cat, it))
    hit = _best(name, pool, key=lambda ci: ci[1].Name)
    if hit is None:
        raise CartError(f"Couldn't find {name!r} on the menu.")
    return hit


def find_topping(cat, name):
    t = _best(name, [t for t in cat.Toppings if t.TopOK and not t.Name.lower().startswith("side of")],
              key=lambda t: t.Name, cutoff=0.7)
    if t is None:
        raise CartError(f"Couldn't find the topping {name!r}.")
    return t


def find_size(cat, it, text):
    if text in (None, ""):
        return default_size(cat, it)
    sizes = item_sizes(cat, it)
    raw = str(text).strip().lower()
    digits = re.match(r"(\d+)", raw)
    words = {"small": 0, "medium": 1, "large": -1, "big": -1}
    for sid in sizes:
        name = size_name(cat, sid).lower()
        if digits and re.match(rf"{digits.group(1)}\b", name.replace('"', " ")):
            return sid
        if name.strip('"') == raw.strip('"') or name == raw:
            return sid
    if is_pizza(cat) and raw in words and sizes:
        return sizes[words[raw]]
    for sid in sizes:
        if raw in size_name(cat, sid).lower():
            return sid
    names = ", ".join(size_name(cat, s) for s in sizes)
    raise CartError(f"{it.Name} comes in {names}.")


# --- lines -------------------------------------------------------------------------


def normalize(menu, line):
    """Validate one cart line against the menu and fill in defaults."""
    try:
        cat = category(menu, line["cat"])
        halves = list(line.get("halves") or [])
    except (KeyError, TypeError, ValueError) as e:
        raise CartError("That cart line is incomplete.") from e
    if not halves or len(halves) > 2:
        raise CartError("A line is one item or two halves.")
    if len(halves) == 2 and not cat.TwoSides:
        raise CartError(f"{cat.Name} can't be split in halves.")
    out_halves = []
    for half in halves:
        it = item_of(cat, half["item"])
        out_halves.append({"item": it.ID, "toppings": _toppings(cat, it, half.get("toppings") or {})})
    first = item_of(cat, out_halves[0]["item"])
    size = int(line.get("size") or default_size(cat, first))
    for half in out_halves:
        if size not in item_sizes(cat, item_of(cat, half["item"])):
            raise CartError(f"{item_of(cat, half['item']).Name} doesn't come in {size_name(cat, size) or 'that size'}.")
    try:
        qty = int(line.get("qty") or 1)
    except (TypeError, ValueError) as e:
        raise CartError("Quantity must be a number.") from e
    max_qty = int((cat.model_extra or {}).get("MaxPerOrder") or 25)
    if not 1 <= qty <= max_qty:
        raise CartError(f"Order between 1 and {max_qty} of those.")
    mod_ids = {m.ID for m in cat.Modifiers}
    mods = sorted({int(m) for m in line.get("mods") or [] if int(m) in mod_ids})
    return {"cat": cat.ID, "size": size, "qty": qty, "mods": mods, "halves": out_halves}


def _toppings(cat, it, changes):
    base = recipe(it)
    out = {}
    for key, level in dict(changes).items():
        tid = abs(int(key))
        level = int(level)
        t = cat.find_topping(tid)
        if t is None:
            raise CartError("One of those toppings isn't available right now.")
        if level not in (NONE, NORMAL, EXTRA):
            raise CartError("Topping amounts are none, normal or extra.")
        if level == EXTRA and not t.Double:
            level = NORMAL
        default = NORMAL if tid in base else NONE
        if level != default:
            out[str(tid)] = level
    return out


def wire_toppings(cat, it, changes):
    """Pagliacci's topping list for one side.

    Removing a recipe topping is its negative id; adding one is its id;
    extra of a recipe topping is its id once (it's already on the pie),
    extra of anything else is its id twice.
    """
    base = recipe(it)
    out = []
    for key, level in sorted(changes.items(), key=lambda kv: int(kv[0])):
        tid = int(key)
        if tid in base:
            if level == NONE:
                out.append(-tid)
            elif level == EXTRA:
                out.append(tid)
        elif level == NORMAL:
            out.append(tid)
        elif level == EXTRA:
            out.extend([tid, tid])
    return out


def order_lines(menu, lines):
    """Wire ``OrderLine``s, numbered ``Pos`` 0.. (Pagliacci refuses duplicate numbers)."""
    out = []
    for pos, raw in enumerate(lines):
        line = normalize(menu, raw)
        cat = category(menu, line["cat"])
        sides = []
        for half in line["halves"]:
            it = item_of(cat, half["item"])
            sides.append(Side(MenuItem=it.ID, Toppings=wire_toppings(cat, it, half["toppings"])))
        if cat.TwoSides and len(sides) == 1:
            sides.append(Side(MenuItem=-1, Toppings=[]))
        out.append(OrderLine(Pos=pos, Qty=line["qty"], Cat=cat.ID, Size=line["size"], Side1=sides[0],
                             Side2=sides[1] if len(sides) > 1 else None, Modifiers=line["mods"]))
    return out


def from_wire(menu, cat_id, size, qty, sides, mods=()):
    """A cart line from Pagliacci's own line (order history), or None if it's no longer on the menu."""
    cat = menu.find_category(int(cat_id))
    if cat is None:
        return None
    halves = []
    for side in sides:
        item_id = int(side.get("MenuItem", -1))
        if item_id < 0:
            continue
        it = cat.find_item(item_id)
        if it is None:
            return None
        base = recipe(it)
        counts = {}
        for raw in side.get("Toppings") or []:
            counts[int(raw)] = counts.get(int(raw), 0) + 1
        changes = {}
        for tid, n in counts.items():
            if tid < 0:
                changes[str(-tid)] = NONE
            elif tid in base:
                changes[str(tid)] = EXTRA
            else:
                changes[str(tid)] = EXTRA if n > 1 else NORMAL
        halves.append({"item": it.ID, "toppings": changes})
    if not halves:
        return None
    try:
        return normalize(menu, {"cat": cat.ID, "size": int(size), "qty": int(qty or 1),
                                "mods": list(mods or []), "halves": halves})
    except CartError:
        return None


def sizes_for(menu, line):
    """Sizes every half of ``line`` comes in."""
    cat = category(menu, line["cat"])
    sizes = None
    for half in line["halves"]:
        mine = item_sizes(cat, item_of(cat, half["item"]))
        sizes = mine if sizes is None else [s for s in sizes if s in mine]
    return sizes or []


def same_pie(a, b):
    """Same thing, ignoring quantity (for merging repeated adds)."""
    return {k: v for k, v in a.items() if k != "qty"} == {k: v for k, v in b.items() if k != "qty"}


# --- words ----------------------------------------------------------------------------


def changes_text(cat, it, changes):
    """'add mushrooms, extra basil, no olives'."""
    parts = []
    for key, level in sorted(changes.items(), key=lambda kv: (kv[1] == NONE, int(kv[0]))):
        t = cat.find_topping(int(key))
        name = (t.Name if t else f"topping {key}").lower()
        if level == NONE:
            parts.append(f"no {name}")
        elif level == EXTRA:
            parts.append(f"extra {name}")
        else:
            parts.append(f"add {name}")
    return ", ".join(parts)


def describe(menu, line):
    """Words and pictures for one line, for the screen and for reading back."""
    line = normalize(menu, line)
    cat = category(menu, line["cat"])
    halves = []
    for half in line["halves"]:
        it = item_of(cat, half["item"])
        halves.append({"item": it.ID, "name": it.Name, "image": image(it, "ThumbnailImage"),
                       "photo": image(it), "changes": changes_text(cat, it, half["toppings"]),
                       "veg": bool(it.Vegetarian)})
    mods = [m.Name.lower() for m in cat.Modifiers if m.ID in line["mods"]]
    size = size_name(cat, line["size"])

    def piece(h):
        return h["name"] + (f" ({h['changes']})" if h["changes"] else "")

    if len(halves) == 2:
        what = f"half {piece(halves[0])}, half {piece(halves[1])}"
        title = f"{halves[0]['name']} / {halves[1]['name']}"
    else:
        what = piece(halves[0])
        title = halves[0]["name"]
    pizza = is_pizza(cat)
    spoken_sz = spoken_size(cat, line["size"]) if size else ""
    if pizza:
        spoken = f"{spoken_sz} {what}".strip()
    elif size and len(item_sizes(cat, item_of(cat, line["halves"][0]["item"]))) > 1:
        spoken = f"{spoken_sz} {what}".strip()
    else:
        spoken = what
    if mods:
        spoken += f", {', '.join(mods)}"
    count = f"{line['qty']} x " if line["qty"] > 1 else ""
    shown_size = size if size not in ("Each", "Single", "Regular", "No Size", "None") else ""
    changes = [h["changes"] and f"{h['name']}: {h['changes']}" if len(halves) == 2 else h["changes"]
               for h in halves]
    detail = ", ".join(x for x in [shown_size, *changes, *mods] if x)
    return {"title": title, "detail": detail, "size": size, "qty": line["qty"], "halves": halves,
            "pizza": pizza, "split": len(halves) == 2, "text": count + spoken, "line": line}

# --- the menu screen ----------------------------------------------------------------


def _item_view(cat, it, today):
    sizes = [{"id": s, "name": size_name(cat, s), "price": cat.base_price(it.ID, s)}
             for s in item_sizes(cat, it)]
    return {
        "cat": cat.ID, "id": it.ID, "name": it.Name, "desc": (it.Description or "").strip(),
        "img": image(it, "ItemImage", "Medium"), "thumb": image(it, "ThumbnailImage", "Medium"),
        "veg": bool(it.Vegetarian), "vegan": bool(it.Vegan), "seasonal": is_seasonal(cat, it, today),
        "from": from_price(cat, it), "sizes": sizes,
        "default_size": cat.DefaultSize if cat.DefaultSize in [s["id"] for s in sizes] else (
            sizes[0]["id"] if sizes else None),
        "recipe": sorted(recipe(it)), "pizza": is_pizza(cat),
        "age": bool((cat.model_extra or {}).get("AgeRestricted")),
        "toppings": bool(cat.WithToppings and not is_pizza(cat) and cat.Toppings),
    }


def menu_view(menu, ctx=None, today=None):
    """Tabs of item cards plus what the pizza builder needs."""
    today = today or dt.date.today()
    tabs = {key: {"key": key, "label": label, "sections": []} for key, label, _ in TABS}
    pizza = None
    cats = {}
    for cat in menu.Categories:
        key = tab_of(cat)
        if key is None:
            continue
        items = [_item_view(cat, it, today) for it in cat.Items if orderable(cat, it)]
        if not items:
            continue
        cats[str(cat.ID)] = {
            "id": cat.ID, "name": cat.Name, "two_sides": bool(cat.TwoSides),
            "sizes": [{"id": s.ID, "name": s.Name, "serve": s.Serve or ""} for s in cat.Sizes],
            "mods": [{"id": m.ID, "name": m.Name} for m in cat.Modifiers],
            "toppings": [
                {"id": t.ID, "name": t.Name, "group": t.Group or "", "double": bool(t.Double),
                 "veg": bool(t.Vegetarian), "img": image(t, "ThumbnailImage", "Medium")}
                for t in sorted(cat.Toppings, key=lambda t: (t.Sort or 0, t.Name))
                if t.TopOK and not t.Name.lower().startswith("side of")
            ],
        }
        if is_pizza(cat):
            pizza = cat.ID
            ranked = _favourite_items(ctx)
            seasonal = [i for i in items if i["seasonal"]]
            favs = sorted((i for i in items if i["id"] in ranked and not i["seasonal"]),
                          key=lambda i: ranked.index(i["id"]))
            rest = [i for i in items if not i["seasonal"] and i["id"] not in ranked]
            for title, group, kind in (("This season", seasonal, "season"), ("Your favourites", favs, "fav"),
                                       ("All pizzas", rest, "all")):
                if group:
                    tabs[key]["sections"].append({"title": title, "kind": kind, "items": group})
        else:
            tabs[key]["sections"].append({"title": cat.Name, "kind": "cat", "items": items})
    return {
        "tabs": [t for t in tabs.values() if t["sections"]],
        "cats": cats,
        "pizza_cat": pizza,
        "reorder": _reorder_view(menu, ctx),
    }


def _favourite_items(ctx):
    """Pizza ids from the favourites, most ordered first."""
    out = []
    for fav in (ctx or {}).get("favourites") or []:
        for half in fav["cart"]["halves"]:
            if half["item"] not in out:
                out.append(half["item"])
    return out


def _reorder_view(menu, ctx):
    last = (ctx or {}).get("last")
    if not last or not last.get("cart"):
        return None
    lines = []
    for line in last["cart"]:
        try:
            lines.append(describe(menu, line))
        except CartError:
            continue
    return {"label": last["label"], "delivery": last["delivery"], "complete": last["complete"],
            "lines": lines, "cart": [d["line"] for d in lines],
            "favourites": [{"name": f["name"], "count": f["count"], "cart": f["cart"]}
                           for f in (ctx or {}).get("favourites") or []]}
