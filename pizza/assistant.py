"""Ordering Pagliacci by voice.

The flow the tool descriptions steer the assistant through:

1. ``order_context`` first: what he usually orders and this season's pies,
   so it can offer "same as last time?" or a seasonal pie.
2. ``add_to_order`` (and ``remove_from_order`` / ``reorder_last``) build a
   draft order kept in app state. Naming a pie without details applies his
   usual size and tweaks for it.
3. ``quote_order`` needs a time (ASAP or a slot; never assumed) and returns
   a read-back plus a ``quote_token``.
4. The quote is also a confirm page (``/pizza/confirm/<quote_token>/``);
   with an SDK that has ``ToolResult(show=...)`` it pops up on the screen the
   conversation is on, and tapping Confirm there places the order.
5. ``place_order`` (voice) only takes that token, so what gets ordered is
   exactly what was read back, at that price. It's flagged ``touch``: while
   the hub's "needs a physical tap" setting is on, the hub won't run it from
   voice and the tap on the confirm page is the only way to order.

Defaults: delivery to the saved home address, his default tip (20%), the
primary card.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import inspect
import logging
import time

from bdh_sdk import DASHBOARD, GUEST, OWNER
from bdh_sdk import tools as sdk_tools
from bdh_sdk.tools import Tool, ToolError
from django.urls import reverse
from pagliacci.exceptions import PagliacciError

from . import cart as cartlib
from . import service

log = logging.getLogger(__name__)

# Newer SDKs: ToolResult(answer, show=...) pops an app page up on the screen
# the conversation is on, and Tool(touch=True) marks tools that need a tap.
# Older ones have neither; the tools then answer plainly.
ToolResult = getattr(sdk_tools, "ToolResult", None)


def _tool_accepts(name):
    if dataclasses.is_dataclass(Tool):
        return name in {f.name for f in dataclasses.fields(Tool)}
    try:
        return name in inspect.signature(Tool).parameters
    except (TypeError, ValueError):
        return False


TOUCH = {"touch": True} if _tool_accepts("touch") else {}


def can_show():
    return ToolResult is not None


def answer(data, *, show=None):
    """``data``, with ``show`` popped up on screen when the SDK can."""
    if show and ToolResult is not None:
        return ToolResult(data, show=show)
    return data

MODES = frozenset({GUEST, DASHBOARD, OWNER})
DRAFT_KEY = "voice_cart"
QUOTE_KEY = "voice_quote"
# A draft nobody touched for this long is someone else's old order.
DRAFT_TTL = 3 * 3600
QUOTE_TTL = 30 * 60
MAX_RESULTS = 6

ORDER_CONTEXT = "order_context"
SEARCH_MENU = "search_menu"
ADD_TO_ORDER = "add_to_order"
REMOVE_FROM_ORDER = "remove_from_order"
REORDER_LAST = "reorder_last"
SHOW_ORDER = "show_order"
LIST_TIMES = "list_delivery_times"
QUOTE_ORDER = "quote_order"
PLACE_ORDER = "place_order"


def _p(description):
    return {"type": "string", "maxLength": 120, "description": description}


def tools(mode=None):
    return [
        Tool(ORDER_CONTEXT, "Pagliacci: what we usually order",
             "Call FIRST whenever someone wants Pagliacci pizza. Returns their last order, favourites, usual "
             "tweaks/size and this season's pies. Open with: 'Same as last time - <describe it>? Or try a "
             "seasonal pie like <X>?' Offer, don't assume; they don't always order the same thing.",
             modes=MODES, readonly=True),
        Tool(SEARCH_MENU, "Search the Pagliacci menu",
             "Find pizzas, salads, sides, desserts or drinks on the Pagliacci menu by name, topping or kind "
             "(e.g. 'mushroom', 'vegetarian', 'seasonal', 'salad'). Gives prices and what's on each pie.",
             params={"type": "object", "properties": {"query": _p("Words to look for.")},
                     "required": ["query"]},
             modes=MODES, readonly=True),
        Tool(ADD_TO_ORDER, "Add to the Pagliacci order",
             "Add a pizza, half & half (set half2) or other item to the draft order. Toppings are comma lists "
             "per half. If they name a pie with no size/changes, their usual size and tweaks apply (say so). "
             "Not placed until quote_order and place_order.",
             params={"type": "object", "properties": {
                 "item": _p("The pie or item, e.g. 'Margherita', 'Caesar salad', 'Coke'."),
                 "half2": _p("Second half's pie for a half & half; leave out for a whole pie."),
                 "size": _p("Size in their words: 11, 13, 17 inch, small, large, party. Leave out for usual."),
                 "qty": {"type": "integer", "minimum": 1, "maximum": 10, "description": "How many (default 1)."},
                 "add": _p("Toppings to add to the item / first half."),
                 "remove": _p("Recipe toppings to leave off the item / first half."),
                 "extra": _p("Toppings to make extra on the item / first half."),
                 "add2": _p("Toppings to add to the second half."),
                 "remove2": _p("Toppings to leave off the second half."),
                 "extra2": _p("Toppings to make extra on the second half."),
                 "as_usual": {"type": "boolean",
                              "description": "Apply their usual tweaks for this pie when none are given "
                                             "(default true). False for the plain recipe."},
             }, "required": ["item"]},
             modes=MODES),
        Tool(REMOVE_FROM_ORDER, "Remove from the Pagliacci order",
             "Remove one line (its number from show_order) from the draft order, or all of it.",
             params={"type": "object", "properties": {
                 "line": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Line number."},
                 "all": {"type": "boolean", "description": "True to empty the whole draft order."},
             }},
             modes=MODES),
        Tool(REORDER_LAST, "Reorder the last Pagliacci order",
             "Replace the draft order with everything from their last Pagliacci order (when they say 'same "
             "as last time'). Then still confirm the time and read back with quote_order.",
             modes=MODES),
        Tool(SHOW_ORDER, "Show the Pagliacci draft order",
             "What's in the draft order so far, numbered, without prices.",
             modes=MODES, readonly=True),
        Tool(LIST_TIMES, "Pagliacci delivery times",
             "Open delivery (or pickup) times for today or tomorrow, to help pick a later time.",
             params={"type": "object", "properties": {
                 "day": {"type": "string", "enum": ["today", "tomorrow"], "description": "Default today."},
                 "pickup": {"type": "boolean", "description": "True for pickup times."},
             }},
             modes=MODES, readonly=True),
        Tool(QUOTE_ORDER, "Price the Pagliacci order",
             "Price the draft. Needs a time: if they didn't say, ask 'ASAP or a later time?' (never assume "
             "ASAP). Read the readback fully: pizza count, each pie/half + changes, address, time, subtotal, "
             "tip %, total. Then follow 'next'.",
             params={"type": "object", "properties": {
                 "time": _p("'asap' or the time they said, e.g. '5:15 pm', '6 pm tomorrow'."),
                 "pickup": {"type": "boolean", "description": "True for pickup (default delivery to home)."},
                 "tip_percent": {"type": "integer", "minimum": 0, "maximum": 50,
                                 "description": "Only if they asked for a different tip."},
             }, "required": ["time"]},
             modes=MODES),
        Tool(PLACE_ORDER, "Place the Pagliacci order",
             "Places and pays for the real order. Only after quote_order's readback was read out and they "
             "clearly said yes. quote_token must be that quote's token; if anything changed, quote again. "
             "If refused for needing a tap, tell them to tap Confirm on the screen.",
             params={"type": "object", "properties": {
                 "quote_token": {"type": "string", "maxLength": 20, "description": "From quote_order."},
                 "pin": {"type": "string", "maxLength": 12,
                         "description": "Ordering PIN, only when quote_order said one is needed."},
             }, "required": ["quote_token"]},
             modes=MODES, confirm=True, **TOUCH),
    ]


def run_tool(tool_id, args, mode=None):
    runner = _RUNNERS.get(tool_id)
    if runner is None:
        raise ToolError(f"Unknown tool {tool_id!r}")
    try:
        return runner(args or {}, mode)
    except (cartlib.CartError, service.OrderError, service.NotConfigured) as e:
        raise ToolError(str(e)) from e
    except PagliacciError as e:
        log.warning("Pagliacci tool %s failed: %s", tool_id, e)
        raise ToolError("Pagliacci isn't answering right now. Try again in a minute.") from e


# --- draft --------------------------------------------------------------------


def _draft():
    draft = service.state().get(DRAFT_KEY) or {}
    if time.time() - draft.get("at", 0) > DRAFT_TTL:
        return []
    return list(draft.get("lines") or [])


def _save(lines):
    service.state().set(DRAFT_KEY, {"at": time.time(), "lines": lines})
    service.state().delete(QUOTE_KEY)


def _order_state(menu, lines):
    if not lines:
        return {"order": [], "note": "The draft order is empty."}
    return {"order": [f"{i}. {cartlib.describe(menu, ln)['text']}" for i, ln in enumerate(lines, 1)]}


# --- runners ---------------------------------------------------------------------


def _order_context(args, mode):
    ctx = service.context()
    return {"summary": ctx["text"],
            "defaults": f"Delivery to the saved home address, {service.default_tip()}% tip, primary card. "
                        "Always ask: ASAP or a later time?"}


def _search_menu(args, mode):
    menu = service.menu()
    today = service.local_now().date()
    query = cartlib._norm(args.get("query"))
    words = query.split()
    hits = []
    for cat in menu.Categories:
        if cartlib.tab_of(cat) is None:
            continue
        for it in cat.Items:
            if not cartlib.orderable(cat, it):
                continue
            tops = [t.Name for t in (cat.find_topping(tid) for tid in cartlib.recipe(it)) if t]
            seasonal = cartlib.is_seasonal(cat, it, today)
            hay = cartlib._norm(" ".join([it.Name, it.Description or "", cat.Name, " ".join(tops),
                                          "vegetarian veggie" if it.Vegetarian else "",
                                          "seasonal season" if seasonal else ""]))
            score = sum(1 for w in words if w in hay) + (2 if query and query in cartlib._norm(it.Name) else 0)
            if score:
                hits.append((score, cat, it, tops, seasonal))
    hits.sort(key=lambda h: (-h[0], h[2].Name))
    if not hits:
        return {"results": [], "note": "Nothing on the menu matches that."}
    out = []
    for _, cat, it, tops, seasonal in hits[:MAX_RESULTS]:
        sizes = ", ".join(f"{cartlib.size_name(cat, s)} ${cat.base_price(it.ID, s):.2f}"
                          for s in cartlib.item_sizes(cat, it))
        entry = {"name": it.Name, "prices": sizes}
        if cartlib.is_pizza(cat):
            entry["toppings"] = ", ".join(tops)
        else:
            entry["about"] = (it.Description or "")[:120]
        if seasonal:
            entry["seasonal"] = True
        if it.Vegetarian:
            entry["vegetarian"] = True
        out.append(entry)
    return {"results": out}


def _split(text):
    return [p.strip() for p in str(text or "").replace(" and ", ",").split(",") if p.strip()]


def _half(cat, it, add, remove, extra):
    base = cartlib.recipe(it)
    changes = {}
    for name in _split(remove):
        t = cartlib.find_topping(cat, name)
        if t.ID not in base:
            raise cartlib.CartError(f"{it.Name} doesn't have {t.Name.lower()} to leave off.")
        changes[str(t.ID)] = cartlib.NONE
    for name in _split(add):
        t = cartlib.find_topping(cat, name)
        if t.ID not in base:
            changes[str(t.ID)] = cartlib.NORMAL
    for name in _split(extra):
        t = cartlib.find_topping(cat, name)
        if not t.Double:
            raise cartlib.CartError(f"{t.Name} can't be extra.")
        changes[str(t.ID)] = cartlib.EXTRA
    return {"item": it.ID, "toppings": changes}


def _usual():
    try:
        return service.context()["data"]
    except PagliacciError:
        return {}


def _add_to_order(args, mode):
    menu = service.menu()
    cat, it = cartlib.find_item(menu, args["item"])
    pizza = cartlib.is_pizza(cat)
    usual = _usual() if pizza else {}
    as_usual = args.get("as_usual", True) is not False
    notes = []
    halves = [(it, args.get("add"), args.get("remove"), args.get("extra"))]
    if args.get("half2"):
        if not cat.TwoSides:
            raise cartlib.CartError(f"{it.Name} can't be half & half.")
        _, it2 = cartlib.find_item(menu, args["half2"], pizza=True)
        halves.append((it2, args.get("add2"), args.get("remove2"), args.get("extra2")))
    built = []
    for item, add, remove, extra in halves:
        half = _half(cat, item, add, remove, extra)
        tweak = (usual.get("tweaks") or {}).get(str(item.ID))
        if as_usual and tweak and not (add or remove or extra):
            half["toppings"] = dict(tweak["toppings"])
            notes.append(f"{item.Name} the usual way ({tweak['text']})")
        built.append(half)
    if args.get("size"):
        size = cartlib.find_size(cat, it, args["size"])
    elif pizza and (usual.get("usual") or {}).get("size"):
        size = usual["usual"]["size"]
        notes.append(f"{usual['usual']['size_label']}, the usual size")
    else:
        size = cartlib.default_size(cat, it)
    line = cartlib.normalize(menu, {"cat": cat.ID, "size": size, "qty": args.get("qty") or 1,
                                    "halves": built})
    lines = _draft()
    for existing in lines:
        if cartlib.same_pie(existing, line):
            existing["qty"] += line["qty"]
            cartlib.normalize(menu, existing)
            break
    else:
        lines.append(line)
    _save(lines)
    out = {"added": cartlib.describe(menu, line)["text"], **_order_state(menu, lines)}
    if notes:
        out["applied"] = "; ".join(notes) + ". Mention this in the readback."
    if cartlib.tab_of(cat) == "beer-wine":
        out["note"] = "Alcohol: someone 21+ with ID must take the delivery."
    return out


def _remove_from_order(args, mode):
    menu = service.menu()
    lines = _draft()
    if args.get("all"):
        _save([])
        return {"order": [], "note": "Emptied the draft order."}
    n = args.get("line")
    if not n or not 1 <= n <= len(lines):
        raise ToolError("Say which line to remove (see show_order), or all.")
    gone = lines.pop(n - 1)
    _save(lines)
    return {"removed": cartlib.describe(menu, gone)["text"], **_order_state(menu, lines)}


def _reorder_last(args, mode):
    menu = service.menu()
    last = service.context()["data"].get("last")
    if not last or not last.get("cart"):
        raise ToolError("There's no past order on this Pagliacci account to repeat.")
    lines = [cartlib.normalize(menu, ln) for ln in last["cart"]]
    _save(lines)
    out = {"from": last["label"], **_order_state(menu, lines)}
    if not last["complete"]:
        out["note"] = "Part of the last order is no longer on the menu and was left out; say so."
    return out


def _show_order(args, mode):
    return _order_state(service.menu(), _draft())


def _list_times(args, mode):
    delivery = not args.get("pickup")
    day = service.local_now().date()
    if args.get("day") == "tomorrow":
        day += dt.timedelta(days=1)
    open_slots = service.slots(delivery=delivery, date=day)
    labels = [w["label"] for w in open_slots.get("windows") or []]
    if not labels:
        nxt = open_slots.get("next_available_date")
        return {"times": [], "note": "No open times that day." + (f" Next open day: {nxt}." if nxt else "")}
    return {"first": labels[0], "last": labels[-1], "times": labels}


def readback(q):
    """The words read out before ordering. Every number in them comes from the quote."""
    pies = [d for d in q["lines"] if d["pizza"]]
    others = [d for d in q["lines"] if not d["pizza"]]
    pizzas = sum(d["qty"] for d in pies)
    parts = []
    if pies:
        parts.append(f"{pizzas} pizza{'s' if pizzas != 1 else ''}: " + "; ".join(d["text"] for d in pies) + ".")
    if others:
        parts.append(("Plus " if pies else "") + "; ".join(d["text"] for d in others) + ".")
    when = "as soon as possible" if not q["slot"] else f"at {q['slot_label']}"
    if q["delivery"]:
        parts.append(f"Delivery to {q['building']['label']}, {when}.")
    else:
        parts.append(f"Pickup at the store, {when}.")
    parts.append(f"Subtotal ${q['subtotal']:.2f}, tip {q['tip_pct']}% (${q['tip']:.2f}), "
                 f"total ${q['total']:.2f} with tax{' and delivery' if q['delivery'] else ''}, "
                 f"on the {q['card']['brand']} ending {q['card']['last4']}.")
    return " ".join(parts)


def confirm_path(token):
    return reverse("pizza_confirm", args=[token])


def _quote_order(args, mode):
    lines = _draft()
    if not lines:
        raise ToolError("The draft order is empty. Add something first.")
    delivery = not args.get("pickup")
    slot = service.resolve_time(args.get("time"), delivery=delivery)
    q = service.quote(lines, delivery=delivery, slot=slot, tip_pct=args.get("tip_percent"))
    view = {k: v for k, v in q.items() if k not in ("fingerprint", "cart")}
    service.state().set(QUOTE_KEY, {"token": q["token"], "lines": lines, "delivery": delivery,
                                    "slot": q["slot"], "tip_pct": q["tip_pct"], "card": q["card"]["id"],
                                    "building": q["building"]["id"] if q["building"] else None,
                                    "at": time.time(), "view": view})
    out = {"readback": readback(q), "quote_token": q["token"]}
    if can_show():
        out["next"] = ("Read the readback out in full, then say: 'I've put it on the screen - tap Confirm if it "
                       "looks right.' Or, on a clear spoken yes, call place_order with this quote_token.")
    else:
        out["next"] = ("Read the readback out in full, then ask 'Sound good?'. Only on a clear yes, call "
                       "place_order with this quote_token.")
    if service.pin_required(mode):
        out["pin"] = "Guest ordering needs the ordering PIN: ask for it and pass it to place_order."
    return answer(out, show=confirm_path(q["token"]))


def saved_quote(token):
    """The saved voice quote for ``token``, if it still stands; else ToolError saying why."""
    saved = service.state().get(QUOTE_KEY) or {}
    token = str(token or "").strip()
    if not saved or not token or token != saved.get("token"):
        raise ToolError("That isn't the latest quote. Call quote_order, read it back and get a yes first.")
    if time.time() - saved.get("at", 0) > QUOTE_TTL:
        raise ToolError("That quote is too old. Quote it again and read it back.")
    if saved["lines"] != _draft():
        raise ToolError("The order changed since it was read back. Quote it again and read it back.")
    return saved


def place_saved(token, pin, mode):
    """Place the saved voice quote: from place_order, or a tap on the confirm page."""
    saved = saved_quote(token)
    if service.pin_required(mode) and not service.check_pin(pin):
        raise ToolError("Ordering here needs the right PIN.")
    result = service.place(saved["lines"], delivery=saved["delivery"], building_id=saved["building"],
                           slot=saved["slot"], tip_pct=saved["tip_pct"], card_id=saved["card"],
                           expected_token=saved["token"])
    service.state().delete(QUOTE_KEY)
    if result["status"] == "placed":
        service.state().set(DRAFT_KEY, {"at": time.time(), "lines": []})
    return result


def cancel_saved(token):
    saved = service.state().get(QUOTE_KEY) or {}
    if saved.get("token") == token:
        service.state().delete(QUOTE_KEY)


def _place_order(args, mode):
    result = place_saved(args.get("quote_token"), args.get("pin"), mode)
    if result["status"] == "placed":
        when = f", arriving around {result['promise_label']}" if result.get("promise_label") else ""
        return {"placed": True, "order_number": result["order_id"],
                "say": f"Ordered. Pagliacci order {result['order_id']}{when}."}
    return {"placed": False, "order_number": result.get("order_id"), "say": result["message"]}


_RUNNERS = {
    ORDER_CONTEXT: _order_context,
    SEARCH_MENU: _search_menu,
    ADD_TO_ORDER: _add_to_order,
    REMOVE_FROM_ORDER: _remove_from_order,
    REORDER_LAST: _reorder_last,
    SHOW_ORDER: _show_order,
    LIST_TIMES: _list_times,
    QUOTE_ORDER: _quote_order,
    PLACE_ORDER: _place_order,
}
