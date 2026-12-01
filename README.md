# bdh-app-pagliacci

BlackDiamondHub plugin app (id `pagliacci`, Python package `pagliacci_app` because the `pagliacci` client library owns that import name): order **Pagliacci Pizza** from the kitchen screen or by
voice, with a half & half builder that's easier than Pagliacci's own site. Built on the
[`pagliacci`](https://github.com/sslivins/pagliacci-mcp) client library.

## The screen

- **Menu**: tabs for Pizza, Salads, Sides, Desserts, Drinks and Beer & Wine (gear, gift cards and
  tableware are hidden). The Pizza tab opens with **This season**, then your **Favourites** (from
  your Pagliacci order history), then everything else. Photos come from Pagliacci's CDN; prices are
  "from" the smallest size. **Reorder** repeats a past order; **Build half & half** opens the builder.
- **Builder**: whole pie or half & half. Tap a half to pick its pie from the photo grid and change
  its toppings: a recipe topping goes normal → none → extra; added toppings go off → on → extra.
  Swap the halves or copy left → right. Size chips show live prices from Pagliacci's pricing API.
- **Cart**: delivery (to a saved address, the primary one by default) or pickup; ASAP or a later
  slot today or tomorrow; a saved card (the primary by default; cards that need their security code
  each time can't be used here); tip 15/18/20 % or other (20 % by default); live totals. **Hold to
  place order** (1.5 s) re-prices the cart, checks the price is unchanged, verifies with Pagliacci,
  checks for a duplicate and only then submits.

Double orders are blocked twice: the same cart within 10 minutes of the last order from this hub,
and any matching order in Pagliacci's pending list (the library's cart fingerprint).

## Settings

On the hub's **Settings → Pagliacci** page.

| Setting | Key | Default |
|---|---|---|
| Pagliacci email | `email` | empty |
| Pagliacci password (secret) | `password` | empty |
| Default tip % | `default_tip` | 20 |
| Store id (0 = the store you order from most) | `store_id` | 0 |
| Require PIN to order in guest mode | `require_pin_guest` | off |
| Ordering PIN (secret) | `order_pin` | empty |

## Voice

The assistant can order through these tools (every mode: guest, dashboard and owner). The hub only
offers them when `pagliacci` is in its `assistant_apps` setting (Settings > Location > Assistant), and
the ordering tools in dashboard mode only when `assistant_dashboard_control` allows it.

| Tool | Does |
|---|---|
| `order_context` | Read-only. Called first: last order, favourites, usual tweaks/size/time, this season's pies (untried ones flagged). Built from the whole Pagliacci order history (website and app orders too), cached for 3 hours and refreshed after an order. |
| `search_menu` | Read-only menu search. |
| `add_to_order`, `remove_from_order`, `reorder_last`, `show_order` | Build the draft order: whole pies, half & halves, per-half topping changes. A pie named with no size or changes gets the usual size and tweaks, and the answer says so. |
| `list_delivery_times` | Read-only open slots today/tomorrow. |
| `quote_order` | Prices the draft for a time that must be said ("ASAP or a later time?" is always asked). Returns the readback (number of pizzas, each pie and half with its changes, address, time, subtotal, tip %, total, card) and a `quote_token`. |
| `place_order` | Places the order for `quote_token`, only after the readback was read out and answered with a clear yes. A different token, a changed draft, a changed price or a quote older than 30 minutes is refused. |

The quote also saves a confirm page, `/pagliacci/confirm/<token>/`, which shows the order like the cart
(split-pie thumbnails, each half's changes, address, time, totals) with **Hold to confirm** and
**Cancel**. The quote returns it as `ToolResult(..., show=...)`, so it pops up on the screen the
conversation is on and the assistant asks to tap Confirm. `place_order` is `Tool(touch=True)`:
while the hub's "voice purchases need a tap" setting is on (its default) the hub won't run it from
voice, and the tap on the confirm page is the only way to order. With that setting off it still
needs the read-back `quote_token` and a spoken yes.

### Household preferences

The app holds `prefs.read`. In an owner conversation (an admin signed in on that screen) while the
hub's Preferences switch is on, the hub passes the household's entries to the voice tools; guest
and dashboard conversations never get them. `order_context` hands them to the model as statements,
not instructions. When `add_to_order` applies the usual tweaks it leaves off a topping an entry
says to keep off (`no olives`) and says so, and flags such a topping that's on the pie anyway. The
readback and the confirm page repeat every diet and allergy entry, with the note that Pagliacci
can't promise an order is allergen-free. The draft stores only the item changes, never preference
text; the diet notes ride with the quote only (gone once it's placed, cancelled, replaced or 30
minutes old) so its confirm page can show them.

## Safety

Every order is real and paid. Tests mock `submit_order`; nothing in this repo submits an order
except the hold/confirm and `place_order` paths above. The app never adds or deletes saved
addresses or cards.

## Container (hub API 2)

`network: outbound` (Pagliacci's API and CDN), `lifecycle: on_demand`, permission `prefs.read`.

## Development

```
python -m bdh_sdk.lint .
# from a BlackDiamondHub checkout, with this app pip-installed into its venv:
python manage.py test pagliacci_app --settings=BlackDiamondHub.settings_test --exclude-tag=selenium
python manage.py test pagliacci_app --settings=BlackDiamondHub.settings_test --tag=selenium   # needs Chrome
```

The tests never reach Pagliacci: `pagliacci_app/tests/fakes.py` patches every call and replaces the
order submit with a mock.

CI runs the app's tests in the hub and the container smoke test (`app-ci.yml`); merges to `main`
release the image (`app-release.yml`).
