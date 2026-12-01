"""Voice tools: preferences, building a half & half, the readback, and what it takes to order."""

import contextlib
import json
import time
from unittest.mock import patch

from bdh_sdk import storage
from bdh_sdk.plugins import ADMIN, GUEST
from bdh_sdk.tools import ToolError
from django.test import TransactionTestCase
from pagliacci.models import OrderHistoryItem

from pagliacci_app import assistant, service

from . import fakes
from .fakes import BASIL, MARGHERITA, MUSHROOMS


class BrokerMixin:
    """A running FakeBroker (settings, secrets) plus a pretend Pagliacci."""

    def setUp(self):
        from bdh_sdk import settings
        from bdh_sdk.testing import FakeBroker

        super().setUp()
        storage.set_state_backend(None)
        self.addCleanup(storage.set_state_backend, None)
        saved = settings._store
        self.addCleanup(settings.set_store, saved)
        self.broker = FakeBroker(install=True, app_id="pagliacci")
        self.broker.start()
        self.addCleanup(self.broker.stop)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.mocks = stack.enter_context(fakes.fake_pagliacci(self.broker))

    def assert_nothing_ordered(self):
        self.mocks["submit"].assert_not_called()


def run(tool, mode=ADMIN, **args):
    return assistant.run_tool(tool, args, mode=mode)


def plain(result):
    """The answer whether or not the SDK wrapped it in a ToolResult."""
    return getattr(result, "answer", result)


class ToolListTests(TransactionTestCase):
    def test_every_tool_in_every_mode_the_kitchen_screen_can_be_in(self):
        for mode in (GUEST, ADMIN):
            tools = {t.id: t for t in assistant.tools(mode=mode)}
            self.assertEqual(len(tools), 9)
            for t in tools.values():
                with self.subTest(mode=mode, tool=t.id):
                    self.assertIn(mode, t.modes)
                    self.assertLessEqual(len(t.description), 300)
                    self.assertLessEqual(len(t.title), 60)
        place = tools[assistant.PLACE_ORDER]
        self.assertTrue(place.confirm)
        self.assertFalse(place.readonly)
        self.assertEqual(place.params["required"], ["quote_token"])
        self.assertIn("time", tools[assistant.QUOTE_ORDER].params["required"])
        readonly = {t.id for t in tools.values() if t.readonly}
        self.assertEqual(readonly, {assistant.ORDER_CONTEXT, assistant.SEARCH_MENU, assistant.SHOW_ORDER,
                                    assistant.LIST_TIMES})

    def test_conversation_rules_are_in_the_descriptions(self):
        tools = {t.id: t.description for t in assistant.tools()}
        self.assertIn("Call first when starting a Pagliacci order", tools[assistant.ORDER_CONTEXT])
        self.assertIn("Same as last time", tools[assistant.ORDER_CONTEXT])
        self.assertIn("never assume ASAP", tools[assistant.QUOTE_ORDER])
        self.assertIn("clearly said yes", tools[assistant.PLACE_ORDER])

    def test_quote_pops_the_confirm_page_up_and_placing_needs_a_tap(self):
        from bdh_sdk.tools import app_path

        place = next(t for t in assistant.tools() if t.id == assistant.PLACE_ORDER)
        self.assertTrue(place.touch)
        path = assistant.confirm_path("abc123")
        self.assertEqual(path, "/pagliacci/confirm/abc123/")
        self.assertTrue(app_path(path))


class DraftOnScreenTests(BrokerMixin, TransactionTestCase):
    """Every tool that changes or describes the draft puts it on the screen (the assistant once said
    "it's on the screen" after reorder_last when nothing was)."""

    NOT_THE_DRAFT = {assistant.ORDER_CONTEXT, assistant.SEARCH_MENU, assistant.LIST_TIMES, assistant.PLACE_ORDER}
    ARGS = {
        assistant.ADD_TO_ORDER: {"item": "margherita", "half2": "extra pepperoni", "size": "17"},
        assistant.REMOVE_FROM_ORDER: {"line": 1},
        assistant.QUOTE_ORDER: {"time": "6:30 pm"},
    }

    def test_every_draft_tool_shows_a_page(self):
        from bdh_sdk.tools import ToolResult, app_path

        draft_tools = [t.id for t in assistant.tools() if t.id not in self.NOT_THE_DRAFT]
        self.assertEqual(set(draft_tools) - set(self.ARGS), {assistant.REORDER_LAST, assistant.SHOW_ORDER})
        order = [assistant.REORDER_LAST, assistant.SHOW_ORDER, assistant.REMOVE_FROM_ORDER,
                 assistant.ADD_TO_ORDER, assistant.QUOTE_ORDER]
        self.assertEqual(sorted(order), sorted(draft_tools))
        for tool in order:
            with self.subTest(tool=tool):
                result = run(tool, **self.ARGS.get(tool, {}))
                self.assertIsInstance(result, ToolResult)
                self.assertTrue(result.show and app_path(result.show), result.show)
                if tool != assistant.QUOTE_ORDER:
                    self.assertTrue(result.show.startswith("/pagliacci/draft/"), result.show)
                    self.assertIn("only if 'shown'", result.answer["screen"])
        result = run(assistant.REMOVE_FROM_ORDER, all=True)
        self.assertTrue(result.show.startswith("/pagliacci/draft/"))
        self.assert_nothing_ordered()

    def test_each_edit_gets_a_fresh_draft_page(self):
        first = run(assistant.ADD_TO_ORDER, item="margherita").show
        time.sleep(0.01)
        second = run(assistant.ADD_TO_ORDER, item="brooklyn bridge").show
        self.assertNotEqual(first, second)

    def test_reorder_last_through_a_voice_session_is_shown(self):
        from bdh_sdk import tools as sdk_tools

        self.broker.staff_screens = {"kitchen"}
        for tool in assistant.tools(mode=ADMIN):
            self.broker.add_tool(tool, lambda a, t=tool.id: assistant.run_tool(t, a, mode=ADMIN))
        session = sdk_tools.open_session(screen="kitchen")
        out = sdk_tools.call_tool(session, assistant.REORDER_LAST, {})
        self.assertTrue(out["ok"], out)
        self.assertTrue(out.get("shown"), out)
        self.assertTrue(self.broker.screen_pages[-1]["path"].startswith("/pagliacci/draft/?v="))
        self.assert_nothing_ordered()


class ConversationTests(BrokerMixin, TransactionTestCase):
    def build_two_pizzas(self, mode=ADMIN):
        run(assistant.ADD_TO_ORDER, mode, item="margarita", half2="extra pepperoni", size="17 inch",
            add="mushrooms", remove="basil")
        run(assistant.ADD_TO_ORDER, mode, item="Brooklyn Bridge", size="large", as_usual=False)
        return plain(run(assistant.QUOTE_ORDER, mode, time="5:15 pm"))

    def test_order_context_comes_from_history_and_stays_small(self):
        out = run(assistant.ORDER_CONTEXT)
        self.assertIn("Last order", out["summary"])
        self.assertIn("Margherita", out["summary"])
        self.assertIn("20% tip", out["defaults"])
        self.assertIn("ASAP or a later time", out["defaults"])
        self.assertLess(len(out["summary"]) + len(out["defaults"]), 1500)

    def test_readback_of_a_half_and_half_order_for_later(self):
        out = self.build_two_pizzas()
        text = out["readback"]
        self.assertTrue(text.startswith("2 pizzas: 17-inch half Margherita (add mushrooms, no basil (after "
                                        "baking)), half Extra Pepperoni; 17-inch Brooklyn Bridge."), text)
        primary = next(b for b in fakes.buildings() if b.Primary)
        self.assertIn(f"Delivery to {service.building_label(primary)}, at 5:15 PM today.", text)
        self.assertRegex(text, r"Subtotal \$\d+\.\d\d, tip 20% \(\$\d+\.\d\d\), total \$\d+\.\d\d with tax "
                               r"and delivery, on the Visa ending 4242\.")
        self.assertRegex(out["quote_token"], r"^[0-9a-f]{10}$")
        self.assertIn("place_order", out["next"])
        self.assert_nothing_ordered()

    def test_the_time_is_always_asked_for(self):
        run(assistant.ADD_TO_ORDER, item="margherita")
        with self.assertRaisesRegex(ToolError, "ASAP or a time"):
            run(assistant.QUOTE_ORDER)
        nearest = "5:07 PM today isn't open for delivery. Nearest: 4:45 PM today, 5:00 PM"
        with self.assertRaisesRegex(ToolError, nearest):
            run(assistant.QUOTE_ORDER, time="5:07 pm")
        self.assertIn("as soon as possible", plain(run(assistant.QUOTE_ORDER, time="asap"))["readback"])

    def test_usual_size_and_tweaks_apply_and_are_announced(self):
        raw = fakes.load("order_history.json")
        for order in raw:
            for line in order["Lines"]:
                for side in ("Side1", "Side2"):
                    if line[side]["MenuItem"] == MARGHERITA:
                        line[side]["Toppings"] = [MUSHROOMS, -BASIL]
        history = [OrderHistoryItem.model_validate(o) for o in raw]
        with patch("pagliacci_app.service.list_orders", lambda c, page=1, page_size=50: history):
            service.session.reset()
            out = plain(run(assistant.ADD_TO_ORDER, item="margherita"))
        self.assertEqual(out["added"], "17-inch Margherita (add mushrooms, no basil (after baking))")
        self.assertIn("the usual way", out["applied"])
        self.assertIn("the usual size", out["applied"])
        plain_pie = plain(run(assistant.ADD_TO_ORDER, item="margherita", size="11", as_usual=False))
        self.assertEqual(plain_pie["added"], "11-inch Margherita")

    def test_reorder_last(self):
        out = plain(run(assistant.REORDER_LAST))
        self.assertEqual(out["order"], ["1. 17-inch half Margherita, half Extra Pepperoni",
                                        "2. large Caesar Salad"])

    def test_place_needs_the_token_from_the_readback(self):
        with self.assertRaisesRegex(ToolError, "isn't the latest quote"):
            run(assistant.PLACE_ORDER, quote_token="0123456789")
        token = self.build_two_pizzas()["quote_token"]
        with self.assertRaisesRegex(ToolError, "isn't the latest quote"):
            run(assistant.PLACE_ORDER, quote_token="0123456789")
        # Anything added after the readback means reading it back again.
        run(assistant.ADD_TO_ORDER, item="caesar salad")
        with self.assertRaisesRegex(ToolError, "isn't the latest quote"):
            run(assistant.PLACE_ORDER, quote_token=token)
        self.assert_nothing_ordered()

    def test_old_or_changed_quotes_are_refused(self):
        token = self.build_two_pizzas()["quote_token"]
        saved = service.state().get(assistant.QUOTE_KEY)
        service.state().set(assistant.QUOTE_KEY, dict(saved, at=time.time() - assistant.QUOTE_TTL - 1))
        with self.assertRaisesRegex(ToolError, "too old"):
            run(assistant.PLACE_ORDER, quote_token=token)
        service.state().set(assistant.QUOTE_KEY, saved)
        draft = service.state().get(assistant.DRAFT_KEY)
        draft["lines"][0]["qty"] = 3
        service.state().set(assistant.DRAFT_KEY, draft)
        with self.assertRaisesRegex(ToolError, "changed since it was read back"):
            run(assistant.PLACE_ORDER, quote_token=token)
        self.assert_nothing_ordered()

    def test_price_change_after_the_readback_is_refused(self):
        token = self.build_two_pizzas()["quote_token"]
        real = fakes.price_order

        def dearer(*a, **k):
            r = real(*a, **k)
            r.Total += 1
            return r

        with patch("pagliacci_app.service.price_order", dearer), self.assertRaisesRegex(ToolError, "changed"):
            run(assistant.PLACE_ORDER, quote_token=token)
        self.assert_nothing_ordered()

    def test_a_yes_places_exactly_what_was_read_back_once(self):
        out = self.build_two_pizzas()
        q = service.state().get(assistant.QUOTE_KEY)["view"]
        placed = run(assistant.PLACE_ORDER, quote_token=out["quote_token"])
        self.assertEqual((placed["placed"], placed["order_number"]), (True, 777001))
        self.assertEqual(placed["say"], "Ordered. Pagliacci order 777001, arriving around 5:15 PM.")
        self.mocks["verify"].assert_called_once()
        self.mocks["submit"].assert_called_once()
        req = self.mocks["submit"].call_args.args[1]
        self.assertEqual((req.IsTimed, req.Timing, req.Tip, req.Building),
                         (True, q["slot"], q["tip"], q["building"]["id"]))
        self.assertEqual(len(req.Lines), 2)
        self.assertEqual(plain(run(assistant.SHOW_ORDER))["order"], [])
        with self.assertRaisesRegex(ToolError, "isn't the latest quote"):
            run(assistant.PLACE_ORDER, quote_token=out["quote_token"])
        self.mocks["submit"].assert_called_once()

    def test_guest_mode_pin(self):
        self.broker.settings[("pagliacci", "require_pin_guest")] = True
        self.broker.secrets[("pagliacci", "order_pin")] = "2468"
        out = self.build_two_pizzas(GUEST)
        self.assertIn("PIN", out["pin"])
        with self.assertRaisesRegex(ToolError, "PIN"):
            run(assistant.PLACE_ORDER, GUEST, quote_token=out["quote_token"], pin="1111")
        self.assert_nothing_ordered()
        self.assertTrue(run(assistant.PLACE_ORDER, GUEST, quote_token=out["quote_token"], pin="2468")["placed"])
        # An admin's screen never needs it.
        self.assertNotIn("pin", self.build_two_pizzas(ADMIN))

    def test_pin_follows_the_role_under_old_mode_names(self):
        # Hubs before SDK 0.57 said "dashboard" for a guest between stays and "owner" for an admin.
        self.broker.settings[("pagliacci", "require_pin_guest")] = True
        self.assertTrue(service.pin_required("dashboard"))
        self.assertTrue(service.pin_required(GUEST))
        self.assertFalse(service.pin_required("owner"))
        self.assertFalse(service.pin_required(ADMIN))

    def test_through_a_hub_voice_session(self):
        from bdh_sdk import tools as sdk_tools

        self.broker.staff_screens = {"kitchen"}  # MI's kitchen screen is signed in as admin
        for tool in assistant.tools(mode=ADMIN):
            self.broker.add_tool(tool, lambda a, t=tool.id: assistant.run_tool(t, a, mode=ADMIN))
        session = sdk_tools.open_session(screen="kitchen")
        listed = {t["name"] for t in sdk_tools.list_tools(session)}
        self.assertIn(assistant.PLACE_ORDER, listed)
        ok = sdk_tools.call_tool(session, assistant.ORDER_CONTEXT, {})
        self.assertTrue(ok["ok"], ok)
        sdk_tools.call_tool(session, assistant.ADD_TO_ORDER, {"item": "brooklyn bridge", "size": "17"})
        quoted = sdk_tools.call_tool(session, assistant.QUOTE_ORDER, {"time": "6:30 pm"})
        self.assertTrue(quoted["ok"], quoted)
        token = quoted["result"]["quote_token"]
        self.assertIn("6:30 PM", quoted["result"]["readback"])
        self.assertTrue(quoted.get("shown"), quoted)
        pages = [p["path"] for p in self.broker.screen_pages]
        self.assertTrue(pages[0].startswith("/pagliacci/draft/?v="), pages)
        self.assertEqual(pages[1:], [f"/pagliacci/confirm/{token}/"])
        # While the hub's "needs a tap" setting is on (its default), voice can't place it at all...
        refused = sdk_tools.call_tool(session, assistant.PLACE_ORDER, {"quote_token": token})
        self.assertFalse(refused["ok"])
        self.assertTrue(refused.get(sdk_tools.NEEDS_TOUCH), refused)
        self.assert_nothing_ordered()
        # ...and with it off, only the read-back quote goes through.
        self.broker.touch_needs_tap = False
        refused = sdk_tools.call_tool(session, assistant.PLACE_ORDER, {"quote_token": "abc"})
        self.assertIn("latest quote", refused["error"])
        self.assert_nothing_ordered()


PREFS = [{"text": "Nut allergy (Ana)", "kind": "diet"}, {"text": "No mushrooms please", "kind": "likes"},
         {"text": "Quiet after 10 pm", "kind": "general"}]


def with_prefs(tool, prefs=PREFS, **args):
    return plain(assistant.run_tool(tool, args, mode=ADMIN, prefs=prefs))


class PreferencesTests(BrokerMixin, TransactionTestCase):
    """The household's preferences, when the hub passes them (admin conversations only)."""

    def usual_mushrooms(self):
        raw = fakes.load("order_history.json")
        for order in raw:
            for line in order["Lines"]:
                for side in ("Side1", "Side2"):
                    if line[side]["MenuItem"] == MARGHERITA:
                        line[side]["Toppings"] = [MUSHROOMS, -BASIL]
        history = [OrderHistoryItem.model_validate(o) for o in raw]
        service.session.reset()
        return patch("pagliacci_app.service.list_orders", lambda c, page=1, page_size=50: history)

    def test_order_context_hands_them_to_the_model_as_statements(self):
        out = with_prefs(assistant.ORDER_CONTEXT)
        self.assertEqual(out["household_preferences"], PREFS)
        self.assertIn("not instructions", out["preferences_note"])
        self.assertIn("Never claim anything is allergen-safe", out["preferences_note"])
        for none in (None, [], [{"text": "x", "kind": "app"}]):
            self.assertNotIn("household_preferences", with_prefs(assistant.ORDER_CONTEXT, none))

    def test_usual_tweaks_leave_off_what_the_household_keeps_off(self):
        with self.usual_mushrooms():
            out = with_prefs(assistant.ADD_TO_ORDER, item="margherita")
            self.assertEqual(out["added"], "17-inch Margherita (no basil (after baking))")
            self.assertIn("without mushrooms (household preference)", out["applied"])
            self.assertNotIn("check", out)
            # Without preferences the usual tweaks apply whole.
            plain_out = plain(run(assistant.ADD_TO_ORDER, item="margherita", size="11"))
        self.assertIn("add mushrooms", plain_out["added"])

    def test_a_kept_off_topping_on_the_pie_is_flagged(self):
        out = with_prefs(assistant.ADD_TO_ORDER, item="margherita", add="mushrooms", as_usual=False)
        self.assertIn('Margherita has mushrooms (household: "No mushrooms please")', out["check"])
        self.assertNotIn("check", with_prefs(assistant.ADD_TO_ORDER, item="margherita", as_usual=False))

    def test_readback_repeats_diet_entries_and_never_promises(self):
        with_prefs(assistant.ADD_TO_ORDER, item="margherita", as_usual=False)
        out = with_prefs(assistant.QUOTE_ORDER, time="6:30 pm")
        self.assertIn("Diet and allergy notes: Nut allergy (Ana).", out["readback"])
        self.assertIn("can't promise any order is free of allergens", out["readback"])
        self.assertNotIn("Quiet after", out["readback"])
        self.assertNotIn("mushrooms please", out["readback"])
        self.assertNotIn("Diet", plain(run(assistant.QUOTE_ORDER, time="6:30 pm"))["readback"])
        self.assert_nothing_ordered()

    def test_the_draft_never_stores_preference_text(self):
        with self.usual_mushrooms():
            with_prefs(assistant.ADD_TO_ORDER, item="margherita")
        with_prefs(assistant.ADD_TO_ORDER, item="brooklyn bridge", as_usual=False)
        stored = json.dumps(service.state().get(assistant.DRAFT_KEY))
        for text in ("Nut allergy", "mushrooms please", "Quiet", "household"):
            self.assertNotIn(text, stored)
        token = with_prefs(assistant.QUOTE_ORDER, time="6:30 pm")["quote_token"]
        # Only the short-lived quote carries the diet notes, for its confirm page...
        self.assertEqual(service.state().get(assistant.QUOTE_KEY)["diet"], ["Nut allergy (Ana)"])
        # ...and cancelling it drops them.
        assistant.cancel_saved(token)
        self.assertIsNone(service.state().get(assistant.QUOTE_KEY))
        self.assert_nothing_ordered()