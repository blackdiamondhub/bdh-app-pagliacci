import json
import logging

from bdh_sdk import ADMIN
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST
from pagliacci.exceptions import PagliacciError

from . import cart as cartlib
from . import service

log = logging.getLogger(__name__)


@require_GET
def token(request):
    """A fresh CSRF token. The hub keeps CSRF in the session, so a screen left on the app for
    days outlives the token baked into the page; the JS fetches a new one and retries once."""
    response = JsonResponse({"token": get_token(request)})
    response["Cache-Control"] = "no-store"
    return response


def _body(request):
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = None
    return data if isinstance(data, dict) else {}


def _error(msg, status=400):
    return JsonResponse({"error": str(msg)}, status=status)


def _mode(request):
    return getattr(request, "bdh_mode", None) or ADMIN


def _guarded(fn):
    """Turn Pagliacci problems into JSON errors the page can show."""

    def view(request, *args, **kwargs):
        try:
            return fn(request, *args, **kwargs)
        except service.NotConfigured as e:
            return _error(e, status=409)
        except (cartlib.CartError, service.OrderError) as e:
            return _error(e)
        except PagliacciError as e:
            log.warning("Pagliacci request failed: %s", e)
            said = service.explain(e)
            return _error(said, status=502 if said == service.UNAVAILABLE else 400)
        except Exception:
            log.exception("%s failed", fn.__name__)
            raise

    view.__name__ = fn.__name__
    return view


def index(request):
    return render(request, "pagliacci/index.html", {"pin_required": service.pin_required(_mode(request))})


@require_GET
@_guarded
def menu(request):
    data = service.menu_payload()
    blds = service.buildings()
    data["account"] = {
        "buildings": [service.building_view(b) for b in blds],
        "cards": [service.card_view(c) for c in service.cards()],
        "tip": service.default_tip(),
        "pin_required": service.pin_required(_mode(request)),
    }
    return JsonResponse(data)


@require_POST
@_guarded
def price(request):
    """Prices for one line in every size (the builder's size chips and Add button)."""
    line = _body(request).get("line") or {}
    return JsonResponse(service.price_one(line))


def _order_args(data):
    return {
        "delivery": data.get("delivery", True) is not False,
        "building_id": data.get("building") or None,
        "slot": data.get("slot") or None,
        "tip_pct": data.get("tip"),
        "card_id": data.get("card") or None,
    }


@require_POST
@_guarded
def quote(request):
    data = _body(request)
    q = service.quote(data.get("cart") or [], **_order_args(data))
    q.pop("fingerprint", None)
    return JsonResponse(q)


@require_GET
@_guarded
def slots(request):
    delivery = request.GET.get("pickup") != "1"
    day = service.local_now().date()
    if request.GET.get("day") == "tomorrow":
        day = day.fromordinal(day.toordinal() + 1)
    found = service.slots(delivery=delivery, date=day)
    for w in found.get("windows") or []:
        w["label"] = w.get("label") or service.slot_label(w["slot"])
    return JsonResponse(found)


@require_POST
@_guarded
def place(request):
    data = _body(request)
    token = str(data.get("token") or "")
    if not token:
        return _error("Check the order total first.")
    if service.pin_required(_mode(request)) and not service.check_pin(data.get("pin")):
        return _error("That PIN isn't right.", status=403)
    result = service.place(data.get("cart") or [], expected_token=token, **_order_args(data))
    result.pop("quote", None)
    return JsonResponse(result)

# --- the voice order's confirm page (also shown as a popup) ----------------------


def _screen_msg(err):
    """The assistant's wording, for someone looking at the screen instead."""
    text = str(err)
    for spoken in ("Call quote_order, read it back and get a yes first.", "Quote it again and read it back."):
        text = text.replace(spoken, "Ask the assistant to read the order back again.")
    return text


def confirm(request, token):
    """The order the assistant just read back, with Confirm / Cancel."""
    from bdh_sdk.tools import ToolError

    from . import assistant

    try:
        saved = assistant.saved_quote(token)
        q, problem = dict(saved["view"]), ""
        q["fees"] = round(q["base"] - q["subtotal"] + (q.get("discount") or 0), 2)
        q["pizzas"] = sum(d["qty"] for d in q["lines"] if d["pizza"])
    except ToolError as e:
        q, problem = None, _screen_msg(e)
        saved = {}
    return render(request, "pagliacci/confirm.html", {
        "q": q, "problem": problem, "token": token,
        "diet": saved.get("diet") or [] if q else [], "allergen_note": assistant.ALLERGEN_NOTE,
        "pin_required": service.pin_required(_mode(request)),
    })


@require_POST
@_guarded
def confirm_place(request, token):
    from bdh_sdk.tools import ToolError

    from . import assistant

    data = _body(request)
    if data.get("cancel"):
        assistant.cancel_saved(token)
        return JsonResponse({"status": "cancelled"})
    try:
        result = assistant.place_saved(token, data.get("pin"), _mode(request))
    except ToolError as e:
        status = 403 if "PIN" in str(e) else 409
        return _error(_screen_msg(e), status=status)
    result.pop("quote", None)
    return JsonResponse(result)


def draft(request):
    """The voice order so far (popped up while it's being built): no prices, nothing to tap."""
    from . import assistant

    lines, problem = assistant._draft(), ""
    try:
        shown = [cartlib.describe(service.menu(), ln) for ln in lines] if lines else []
    except (service.NotConfigured, PagliacciError) as e:
        shown, problem = [], service.explain(e) if isinstance(e, PagliacciError) else str(e)
    response = render(request, "pagliacci/draft.html", {
        "lines": shown, "problem": problem, "pizzas": sum(d["qty"] for d in shown if d["pizza"]),
    })
    response["Cache-Control"] = "no-store"
    return response
