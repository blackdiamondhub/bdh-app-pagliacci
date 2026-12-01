from bdh_sdk import PluginSpec, Setting, Tile
from bdh_sdk.grants import PREFS_READ
from bdh_sdk.plugins import BOOL, INT, LIFECYCLE_ON_DEMAND, NETWORK_OUTBOUND, SECRET

APP_ID = "pagliacci"
DEFAULT_TIP = 20

spec = PluginSpec(
    id="pagliacci",  # the catalog reads the id from the source, so it must be a literal
    app="pagliacci_app",
    urls="pagliacci_app.urls",
    # Ordering by voice: look up the menu and past orders, build a cart, quote
    # it with a read-back, and place it only with the read-back's token.
    tools="pagliacci_app.assistant.tools",
    run_tool="pagliacci_app.assistant.run_tool",
    tiles=(
        Tile(
            title="Pagliacci",
            url_name="pagliacci",
            icon="pagliacci/hub/icon.svg",
            section="lodge",
            subtitle="Order pizza",
            order=60,
        ),
    ),
    settings=(
        Setting("email", "Pagliacci account email",
                help="The account orders are placed and paid with (its saved addresses and cards)."),
        Setting("password", "Pagliacci password", type=SECRET),
        Setting("default_tip", "Default tip %", type=INT, default=DEFAULT_TIP, minimum=0, maximum=50),
        Setting("store_id", "Store number", type=INT, default=0, minimum=0,
                help="Leave at 0 to use the store you order from most."),
        Setting("require_pin_guest", "Require PIN to order in guest mode", type=BOOL, default=False,
                help="Guests can always browse; with this on, placing an order asks for the PIN below."),
        Setting("order_pin", "Ordering PIN", type=SECRET,
                help="Digits asked for before a guest-mode order when the option above is on."),
    ),
    api_version=2,
    # Reads its own settings and secrets, and the household's preferences ("no olives",
    # "nut allergy"), which the hub passes to its voice tools only in an owner
    # conversation while Preferences is on. Never stored: only the item changes are.
    permissions=(PREFS_READ,),
    # Talks to Pagliacci's ordering API and loads menu photos from its CDN.
    network=NETWORK_OUTBOUND,
    # Nothing runs in the background: menu, history and quotes are fetched
    # when someone opens the page or asks the assistant.
    lifecycle=LIFECYCLE_ON_DEMAND,
    memory_mb=128,
)
