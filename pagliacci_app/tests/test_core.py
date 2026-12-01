"""Cart lines, wire encoding, the menu screen and the order-history summary (no network, no broker)."""

import ast
import copy
import datetime as dt
import re
from pathlib import Path

from django.test import SimpleTestCase
from pagliacci.models import OrderHistoryItem

from pagliacci_app import cart as cartlib
from pagliacci_app import history

from . import fakes
from .fakes import BASIL, BROOKLYN, CAESAR, EXTRA_PEPPERONI, MARGHERITA, MUSHROOMS, OLIVES

TODAY = fakes.NOW.date()


def half_and_half(left=MARGHERITA, right=EXTRA_PEPPERONI, size=3, lt=None, rt=None, qty=1):
    return {"cat": 1, "size": size, "qty": qty,
            "halves": [{"item": left, "toppings": lt or {}}, {"item": right, "toppings": rt or {}}]}


class PluginSourceTests(SimpleTestCase):
    def test_the_spec_id_is_a_literal_the_catalog_can_read(self):
        from pagliacci_app.plugin import APP_ID

        source = (Path(__file__).resolve().parent.parent / "plugin.py").read_text(encoding="utf-8")
        calls = [n for n in ast.walk(ast.parse(source))
                 if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "PluginSpec"]
        ids = [k.value for call in calls for k in call.keywords if k.arg == "id"]
        self.assertEqual(len(ids), 1)
        self.assertIsInstance(ids[0], ast.Constant)
        self.assertEqual(ids[0].value, APP_ID)

    def test_nothing_still_uses_the_old_pizza_id(self):
        # The app was renamed pizza -> pagliacci; "pizza" stays only as food (the Pizza tab, is_pizza...).
        old_id = re.compile(
            r"(from|import) pizza\b|\bpizza\.(plugin|urls|assistant|service|views|history|cart|tests)\b"
            r"|/pizza/|\bpizza__|['\"]pizza_(menu|token|price|quote|slots|place|confirm)"
            r"|^\s*pizza\s*=\s*\"|(url|reverse\()\s*['\"]pizza['\"]|app_id\s*[=:]\s*['\"]?pizza\b|\bid\s*=\s*['\"]pizza['\"]"
            r"|\(['\"]pizza['\"],\s*['\"](email|password|default_tip|store_id|require_pin_guest|order_pin)")
        package = Path(__file__).resolve().parent.parent
        root = package.parent
        files = [p for p in package.rglob("*") if p.suffix in {".py", ".html", ".js", ".css", ".json"}
                 and p != Path(__file__).resolve() and "fixtures" not in p.parts]
        files += [p for p in [root / "pyproject.toml", root / "README.md", *root.glob(".github/workflows/*.yml")]
                  if p.exists()]
        hits = [f"{p.relative_to(root)}:{n}: {line.strip()}" for p in files
                for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if old_id.search(line)]
        self.assertEqual(hits, [])


class WireTests(SimpleTestCase):
    def setUp(self):
        self.menu = fakes.menu()
        self.cat = self.menu.find_category(1)

    def test_topping_changes_on_the_wire(self):
        """Remove = -id, add = id, extra of a recipe topping = id once, extra of an added one = id twice."""
        it = self.cat.find_item(MARGHERITA)
        changes = {str(BASIL): cartlib.NONE, str(MUSHROOMS): cartlib.EXTRA, "4558": cartlib.EXTRA,
                   str(OLIVES): cartlib.NORMAL}
        self.assertEqual(cartlib.wire_toppings(self.cat, it, changes),
                         [MUSHROOMS, MUSHROOMS, OLIVES, -BASIL, 4558])

    def test_every_line_gets_its_own_pos_and_whole_pies_have_an_empty_second_side(self):
        lines = cartlib.order_lines(self.menu, [
            half_and_half(),
            {"cat": 1, "size": 3, "halves": [{"item": MARGHERITA, "toppings": {}}]},
            {"cat": 345, "halves": [{"item": CAESAR, "toppings": {}}]},
        ])
        self.assertEqual([ln.Pos for ln in lines], [0, 1, 2])
        self.assertEqual((lines[0].Side1.MenuItem, lines[0].Side2.MenuItem), (MARGHERITA, EXTRA_PEPPERONI))
        self.assertEqual(lines[1].Side2.MenuItem, -1)

    def test_history_lines_round_trip(self):
        line = half_and_half(lt={str(MUSHROOMS): cartlib.NORMAL, str(BASIL): cartlib.NONE})
        wire = cartlib.order_lines(self.menu, [line])[0]
        sides = [wire.Side1.model_dump(), wire.Side2.model_dump()]
        back = cartlib.from_wire(self.menu, wire.Cat, wire.Size, wire.Qty, sides)
        self.assertEqual(back, cartlib.normalize(self.menu, line))

    def test_gone_items_drop_out_of_history(self):
        self.assertIsNone(cartlib.from_wire(self.menu, 1, 3, 1, [{"MenuItem": 2862, "Toppings": []}]))

    def test_bad_lines_are_refused_in_words(self):
        with self.assertRaisesRegex(cartlib.CartError, "halves"):
            cartlib.normalize(self.menu, {"cat": 345, "halves": [{"item": CAESAR}, {"item": CAESAR}]})
        with self.assertRaisesRegex(cartlib.CartError, "doesn't come in"):
            cartlib.normalize(self.menu, {"cat": 1, "size": 702, "halves": [{"item": MARGHERITA}]})

    def test_describe_half_and_half(self):
        d = cartlib.describe(self.menu, half_and_half(lt={str(MUSHROOMS): 1, str(BASIL): 0}, qty=2))
        self.assertTrue(d["split"])
        self.assertEqual(d["text"], "2 x 17-inch half Margherita (add mushrooms, no basil (after baking)), "
                                    "half Extra Pepperoni")
        self.assertTrue(d["halves"][0]["image"].startswith("https://"))

    def test_voice_names_are_forgiving(self):
        self.assertEqual(cartlib.find_item(self.menu, "margarita")[1].ID, MARGHERITA)
        self.assertEqual(cartlib.find_item(self.menu, "brooklyn bridge pizza")[1].ID, BROOKLYN)
        self.assertEqual(cartlib.find_topping(self.cat, "mushroom").ID, MUSHROOMS)
        it = self.cat.find_item(MARGHERITA)
        self.assertEqual([cartlib.find_size(self.cat, it, s) for s in ("11", "13 inch", "large", '17"')],
                         [1, 2, 3, 3])


class MenuScreenTests(SimpleTestCase):
    def setUp(self):
        self.menu = fakes.menu()
        ctx = history.derive(fakes.orders(), self.menu, TODAY)
        self.view = cartlib.menu_view(self.menu, ctx, today=TODAY)

    def test_tabs_and_hidden_categories(self):
        self.assertEqual([t["label"] for t in self.view["tabs"]],
                         ["Pizza", "Salads", "Sides", "Desserts", "Drinks", "Beer & Wine"])
        names = {s["title"] for t in self.view["tabs"] for s in t["sections"]}
        self.assertFalse({"Gift Card", "Gear", "Tableware"} & names, names)

    def test_pizza_tab_leads_with_the_season_then_favourites(self):
        pizza = self.view["tabs"][0]
        self.assertEqual([s["kind"] for s in pizza["sections"]], ["season", "fav", "all"])
        season = pizza["sections"][0]["items"]
        self.assertTrue(all(i["seasonal"] for i in season))
        self.assertIn("Pear Primo", [i["name"] for i in season])
        favs = [i["id"] for i in pizza["sections"][1]["items"]]
        self.assertEqual(favs[:2], [EXTRA_PEPPERONI, MARGHERITA])
        marg = next(i for i in pizza["sections"][1]["items"] if i["id"] == MARGHERITA)
        self.assertTrue(marg["veg"])
        self.assertEqual((marg["from"], [s["id"] for s in marg["sizes"]]), (23.99, [1, 2, 3]))

    def test_reorder_shortcut_is_the_last_order(self):
        r = self.view["reorder"]
        self.assertTrue(r["complete"])
        self.assertEqual([d["title"] for d in r["lines"]], ["Margherita / Extra Pepperoni", "Caesar Salad"])


class HistoryTests(SimpleTestCase):
    def setUp(self):
        self.menu = fakes.menu()

    def test_favourites_usual_and_seasonal_from_real_shaped_history(self):
        data = history.derive(fakes.orders(), self.menu, TODAY)
        self.assertEqual([(f["name"], f["count"]) for f in data["favourites"]], [
            ("Extra Pepperoni", 6), ("Margherita + Extra Pepperoni half & half", 5), ("Caesar Salad", 5),
            ("Margherita", 3)])
        self.assertEqual(data["usual"]["size_label"], "17-inch")
        self.assertEqual(data["usual"]["method"], "delivery")
        self.assertEqual(data["tweaks"], {})
        self.assertTrue(data["seasonal"])
        self.assertFalse(data["seasonal"][0]["tried"], "untried seasonal pies come first")

    def test_recurring_tweaks_become_usual(self):
        raw = fakes.load("order_history.json")
        for order in raw:
            for line in order["Lines"]:
                for side in ("Side1", "Side2"):
                    if line[side]["MenuItem"] == MARGHERITA:
                        line[side]["Toppings"] = [MUSHROOMS, -BASIL]
        # One order with a different one-off change doesn't count.
        raw[0]["Lines"][0]["Side2"]["Toppings"] = [OLIVES]
        data = history.derive([OrderHistoryItem.model_validate(o) for o in raw], self.menu, TODAY)
        self.assertEqual(list(data["tweaks"]), [str(MARGHERITA)])
        self.assertEqual(data["tweaks"][str(MARGHERITA)]["text"], "add mushrooms, no basil (after baking)")
        self.assertIn("Margherita: usually add mushrooms, no basil", history.summary_text(data, 20))

    def test_seasonal_pie_already_tried_is_marked(self):
        data = history.derive(fakes.orders(), self.menu, TODAY)
        pick = data["seasonal"][0]["item"]
        raw = fakes.load("order_history.json")
        raw[3]["Lines"][0]["Side1"]["MenuItem"] = pick
        data = history.derive([OrderHistoryItem.model_validate(o) for o in raw], self.menu, TODAY)
        tried = {s["item"]: s["tried"] for s in data["seasonal"]}
        if pick in tried:
            self.assertTrue(tried[pick])
        self.assertFalse(data["seasonal"][0]["tried"])

    def test_summary_stays_small(self):
        data = history.derive(fakes.orders(), self.menu, TODAY)
        text = history.summary_text(data, 20)
        self.assertIn("Tip default 20%", text)
        self.assertLess(len(text), 1000)
        huge = copy.deepcopy(data)
        huge["last"]["items"] = ["17-inch Margherita with a very long list of changes"] * 80
        self.assertLessEqual(len(history.summary_text(huge, 20)), history.MAX_TEXT)

    def test_no_history(self):
        data = history.derive([], self.menu, TODAY)
        self.assertIsNone(data["last"])
        self.assertTrue(history.summary_text(data, 20).startswith("No past Pagliacci orders"))

    def test_last_order_words(self):
        data = history.derive(fakes.orders(), self.menu, dt.date(2026, 5, 20))
        self.assertEqual(data["last"]["items"][0], "17-inch half Margherita, half Extra Pepperoni")
