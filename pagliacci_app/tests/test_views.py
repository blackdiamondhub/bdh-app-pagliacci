"""The ordering screen's JSON API, the voice confirm page, the manifest and the page layout."""

import json
import pathlib
import re
from unittest.mock import patch

from bdh_sdk.plugins import ADMIN
from django.test import Client, TransactionTestCase
from django.urls import reverse
from pagliacci.models import PendingOrder

from pagliacci_app import assistant, service

from .fakes import CAESAR, EXTRA_PEPPERONI, MARGHERITA, MUSHROOMS
from .test_assistant import BrokerMixin, plain, run

HALF = {"cat": 1, "size": 3, "qty": 1, "halves": [{"item": MARGHERITA, "toppings": {str(MUSHROOMS): 1}},
                                                   {"item": EXTRA_PEPPERONI, "toppings": {}}]}
CART = [HALF, {"cat": 345, "halves": [{"item": CAESAR, "toppings": {}}]}]


class ManifestTests(TransactionTestCase):
    def test_manifest(self):
        from bdh_sdk.testing import assert_plugin_importable

        from pagliacci_app.plugin import spec

        assert_plugin_importable("pagliacci_app.plugin")
        m = spec.manifest()
        self.assertEqual((m["network"], m["lifecycle"]), ("outbound", "on_demand"))
        self.assertEqual(m["permissions"], ["prefs.read"])
        types = {s.key: s.type for s in spec.settings}
        self.assertEqual(types, {"email": "str", "password": "secret", "default_tip": "int", "store_id": "int",
                                 "require_pin_guest": "bool", "order_pin": "secret"})
        self.assertEqual(next(s.default for s in spec.settings if s.key == "default_tip"), 20)
        self.assertFalse(next(s.default for s in spec.settings if s.key == "require_pin_guest"))


class HubFrameLayoutTests(TransactionTestCase):
    """The app renders inside the hub's iframe, already below the hub navbar."""

    def test_no_hub_navbar_offsets(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        pattern = re.compile(r"top\s*:\s*(6[0-9]|118)px|100vh\s*-\s*(6[0-9]|118)px|\.navbar(?![-\w])")
        hits = []
        for path in list(root.glob("templates/**/*.html")) + list(root.glob("static/**/*.css")):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{path.relative_to(root)}:{n}: {line.strip()}")
        self.assertEqual(hits, [])


class ApiTests(BrokerMixin, TransactionTestCase):
    def post(self, name, body, *args):
        return self.client.post(reverse(name, args=args), json.dumps(body), content_type="application/json")

    def quote(self, **extra):
        r = self.post("pagliacci_quote", {"cart": CART, **extra})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_page_and_menu(self):
        self.assertContains(self.client.get(reverse("pagliacci")), 'id="pz"')
        data = self.client.get(reverse("pagliacci_menu")).json()
        self.assertEqual(data["tabs"][0]["label"], "Pizza")
        self.assertEqual(data["account"]["tip"], 20)
        self.assertEqual([c["usable"] for c in data["account"]["cards"]], [True, False])
        self.assertTrue(any(b["primary"] for b in data["account"]["buildings"]))
        self.assertFalse(data["account"]["pin_required"])

    def test_not_configured(self):
        del self.broker.secrets[("pagliacci", "password")]
        r = self.client.get(reverse("pagliacci_menu"))
        self.assertEqual(r.status_code, 409)
        self.assertIn("Settings", r.json()["error"])

    def test_a_stale_csrf_token_can_be_refreshed(self):
        client = Client(enforce_csrf_checks=True)
        url, body = reverse("pagliacci_price"), json.dumps({"line": HALF})
        stale = client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN="stale" * 8)
        self.assertEqual(stale.status_code, 403)
        self.assertNotIn("json", stale["Content-Type"])  # how the JS tells it from a PIN refusal
        token = client.get(reverse("pagliacci_token")).json()["token"]
        r = client.post(url, body, content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200, r.content)

    def test_price_every_size(self):
        r = self.post("pagliacci_price", {"line": HALF}).json()
        self.assertEqual(sorted(r["sizes"]), ["1", "2", "3"])
        self.assertEqual(r["price"], r["sizes"]["3"])

    def test_pagliacci_refusing_a_line_says_why(self):
        from pagliacci.exceptions import PagliacciError

        refused = PagliacciError('POST /api/OrderPrice -> HTTP 400: [{"Message":"Pepperoni cannot be removed from '
                                 'this line."},{"Message":"Pepperoni cannot be removed from this line."},{"Mess')
        with patch("pagliacci_app.service.price_order", side_effect=refused):
            r = self.post("pagliacci_price", {"line": HALF})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "Pagliacci says: Pepperoni cannot be removed from this line.")
        unavailable = PagliacciError("POST /api/OrderPrice -> HTTP 503: x")
        with patch("pagliacci_app.service.price_order", side_effect=unavailable):
            r = self.post("pagliacci_price", {"line": HALF})
        self.assertEqual(r.status_code, 502)
        self.assertIn("isn't answering", r.json()["error"])

    def test_quote_defaults_and_no_fingerprint(self):
        q = self.quote()
        self.assertNotIn("fingerprint", q)
        self.assertEqual((q["tip_pct"], q["card"]["last4"], q["delivery"], q["slot"]), (20, "4242", True, None))
        self.assertTrue(q["building"]["primary"])
        self.assertAlmostEqual(q["total"], q["base"] + q["tip"])
        self.assertAlmostEqual(q["tip"], round(q["subtotal"] * 0.2, 2))
        self.assertEqual(len(q["lines"]), 2)
        self.assertTrue(q["lines"][0]["split"])

    def test_card_that_needs_its_code_is_refused_in_words(self):
        r = self.post("pagliacci_quote", {"cart": CART, "card": 502})
        self.assertEqual(r.status_code, 400)
        self.assertIn("security code", r.json()["error"])

    def test_slots_for_later(self):
        r = self.client.get(reverse("pagliacci_slots"), {"day": "tomorrow"}).json()
        self.assertEqual(r["date"], "2026-05-21")
        self.assertEqual(r["windows"][0]["label"], "4:00 PM")

    def test_place_needs_a_quote_and_dedups(self):
        r = self.post("pagliacci_place", {"cart": CART})
        self.assertEqual(r.status_code, 400)
        q = self.quote(slot="2026-05-20T17:15:00")
        body = {"cart": CART, "slot": "2026-05-20T17:15:00", "token": q["token"]}
        r = self.post("pagliacci_place", body)
        self.assertEqual(r.json()["status"], "placed", r.content)
        self.assertEqual(r.json()["order_id"], 777001)
        # A second hold on the same order is a duplicate, not a second order.
        again = self.post("pagliacci_place", body).json()
        self.assertEqual(again["status"], "duplicate")
        self.mocks["submit"].assert_called_once()

    def test_pagliacci_pending_order_dedup(self):
        q = self.quote()
        pending = PendingOrder.model_validate({"ID": 9001, "OrderDate": "2026-05-20T14:59:30"})
        with patch("pagliacci.submit.find_pending_match", return_value=pending):
            r = self.post("pagliacci_place", {"cart": CART, "token": q["token"]}).json()
        self.assertEqual((r["status"], r["order_id"]), ("duplicate", 9001))
        self.assert_nothing_ordered()

    def test_changed_cart_is_not_placed(self):
        q = self.quote()
        r = self.post("pagliacci_place", {"cart": CART[:1], "token": q["token"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("changed", r.json()["error"])
        self.assert_nothing_ordered()

    def test_guest_pin(self):
        self.broker.settings[("pagliacci", "require_pin_guest")] = True
        self.broker.secrets[("pagliacci", "order_pin")] = "2468"
        q = self.quote()
        with patch("pagliacci_app.views._mode", return_value="guest"):
            r = self.post("pagliacci_place", {"cart": CART, "token": q["token"], "pin": "0000"})
            self.assertEqual(r.status_code, 403)
            self.assert_nothing_ordered()
            r = self.post("pagliacci_place", {"cart": CART, "token": q["token"], "pin": "2468"})
        self.assertEqual(r.json()["status"], "placed")


class ConfirmPageTests(BrokerMixin, TransactionTestCase):
    def voice_quote(self):
        run(assistant.ADD_TO_ORDER, ADMIN, item="margherita", half2="extra pepperoni", size="17",
            add="mushrooms")
        run(assistant.ADD_TO_ORDER, ADMIN, item="margherita", size="13", as_usual=False)
        return plain(run(assistant.QUOTE_ORDER, ADMIN, time="6:30 pm"))["quote_token"]

    def act(self, token, body):
        return self.client.post(reverse("pagliacci_confirm_place", args=[token]), json.dumps(body),
                                content_type="application/json")

    def test_shows_what_was_read_back(self):
        token = self.voice_quote()
        view = self.client.get(reverse("pagliacci_confirm", args=[token]))
        self.assertEqual(view.status_code, 200)
        q = view.context["q"]
        self.assertEqual(q["pizzas"], 2)
        for text in ("Hold to confirm", "Cancel", "Margherita", "Extra Pepperoni", "mushrooms", "6:30 PM",
                     f"${q['total']:.2f}", "20%", "4242"):
            self.assertContains(view, text)
        self.assert_nothing_ordered()

    def test_repeats_the_diet_notes_from_the_readback(self):
        token = self.voice_quote()
        self.assertNotContains(self.client.get(reverse("pagliacci_confirm", args=[token])), "pz-diet")
        assistant.run_tool(assistant.QUOTE_ORDER, {"time": "6:30 pm"}, mode=ADMIN,
                           prefs=[{"text": "Nut allergy (Ana)", "kind": "diet"},
                                  {"text": "No olives", "kind": "likes"}])
        token = service.state().get(assistant.QUOTE_KEY)["token"]
        view = self.client.get(reverse("pagliacci_confirm", args=[token]))
        self.assertContains(view, 'id="pz-diet"')
        self.assertContains(view, "Nut allergy (Ana)")
        self.assertContains(view, "free of allergens")
        self.assertNotContains(view, "No olives")
        self.assert_nothing_ordered()

    def test_stale_link_says_nothing_was_ordered(self):
        view = self.client.get(reverse("pagliacci_confirm", args=["deadbeef00"]))
        self.assertContains(view, "Nothing was ordered")
        self.assertContains(view, "Ask the assistant to read the order back again.")
        self.assertNotContains(view, "Hold to confirm")

    def test_confirm_places_once(self):
        token = self.voice_quote()
        r = self.act(token, {})
        self.assertEqual(r.json()["status"], "placed", r.content)
        self.mocks["submit"].assert_called_once()
        again = self.act(token, {})
        self.assertEqual(again.status_code, 409)
        self.mocks["submit"].assert_called_once()

    def test_cancel(self):
        token = self.voice_quote()
        self.assertEqual(self.act(token, {"cancel": True}).json()["status"], "cancelled")
        self.assertEqual(self.act(token, {}).status_code, 409)
        self.assert_nothing_ordered()

    def test_guest_pin(self):
        self.broker.settings[("pagliacci", "require_pin_guest")] = True
        self.broker.secrets[("pagliacci", "order_pin")] = "2468"
        token = self.voice_quote()
        with patch("pagliacci_app.views._mode", return_value="guest"):
            self.assertContains(self.client.get(reverse("pagliacci_confirm", args=[token])), 'data-pin="1"')
            self.assertEqual(self.act(token, {"pin": "1"}).status_code, 403)
            self.assert_nothing_ordered()
            self.assertEqual(self.act(token, {"pin": "2468"}).json()["status"], "placed")




class DraftPageTests(BrokerMixin, TransactionTestCase):
    def test_shows_the_draft_with_nothing_to_tap(self):
        run(assistant.ADD_TO_ORDER, ADMIN, item="margherita", half2="extra pepperoni", size="17",
            add="mushrooms")
        run(assistant.ADD_TO_ORDER, ADMIN, item="caesar salad")
        view = self.client.get(reverse("pagliacci_draft"))
        self.assertEqual(view.status_code, 200)
        self.assertEqual(view["Cache-Control"], "no-store")
        for text in ("1 pizza so far", "Half &amp; half", "Margherita", "Extra Pepperoni", "mushrooms",
                     "Caesar Salad", "to price it"):
            self.assertContains(view, text)
        for control in ("pz-hold", "Hold to confirm", "Confirm", "<button", "<form", "confirm.js"):
            self.assertNotContains(view, control)
        self.assert_nothing_ordered()

    def test_empty_draft(self):
        view = self.client.get(reverse("pagliacci_draft"))
        self.assertContains(view, "Nothing in the order yet")
        self.assertNotContains(view, "<button")
