"""The ordering screen and the voice confirm page in a real browser (Pagliacci faked, nothing ordered)."""

import contextlib
import os
import pathlib

from bdh_sdk import storage
from bdh_sdk.plugins import OWNER
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import tag
from django.urls import reverse

from pizza import assistant

from . import fakes
from .test_assistant import plain, run

# Set PZ_SHOTS to a directory to keep screenshots of each step.
SHOTS = os.environ.get("PZ_SHOTS")


@tag("selenium")
class BrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from selenium import webdriver

        options = webdriver.ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--window-size=1280,800"):
            options.add_argument(arg)
        options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
        cls.driver = webdriver.Chrome(options=options)

    @classmethod
    def tearDownClass(cls):
        cls.driver.quit()
        super().tearDownClass()

    def setUp(self):
        from bdh_sdk import settings
        from bdh_sdk.testing import FakeBroker
        from selenium.webdriver.support.ui import WebDriverWait

        storage.set_state_backend(None)
        self.addCleanup(storage.set_state_backend, None)
        self.addCleanup(settings.set_store, settings._store)
        self.broker = FakeBroker(install=True, app_id="pizza").start()
        self.addCleanup(self.broker.stop)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.mocks = stack.enter_context(fakes.fake_pagliacci(self.broker))
        self.wait = WebDriverWait(self.driver, 15)
        # A fresh session per test: the shared browser would otherwise carry the last one over.
        if self.driver.current_url.startswith("http"):
            self.driver.delete_all_cookies()

    def shot(self, name):
        if SHOTS:
            pathlib.Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.driver.save_screenshot(str(pathlib.Path(SHOTS) / f"{name}.png"))

    def css(self, selector):
        from selenium.webdriver.common.by import By

        return self.driver.find_element(By.CSS_SELECTOR, selector)

    def click(self, selector):
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC

        self.until(EC.element_to_be_clickable((By.CSS_SELECTOR, selector)), f"{selector} clickable").click()

    def text_in(self, selector, text):
        """Wait for ``text`` in the element, ignoring case (headings are styled upper-case)."""
        self.until(lambda d: text.lower() in self.css(selector).text.lower(), f"{text!r} in {selector}")

    def until(self, cond, what):
        from selenium.common.exceptions import TimeoutException

        try:
            return self.wait.until(cond)
        except TimeoutException:
            self.shot("failure")
            d = self.driver
            page = d.find_element("tag name", "body").text
            state = d.execute_script("return document.readyState")
            try:
                logs = [e["message"] for e in d.get_log("browser")]
            except Exception:  # noqa: BLE001 - diagnostics only
                logs = []
            raise AssertionError(
                f"timed out waiting for {what} at {d.current_url} ({state}); page says:\n{page}\n"
                f"console: {logs}\nsource: {d.page_source[:3000]}"
            ) from None

    def hold(self, selector):
        from selenium.webdriver.common.action_chains import ActionChains

        ActionChains(self.driver).click_and_hold(self.css(selector)).pause(2).release().perform()

    def test_half_and_half_to_a_placed_order(self):
        d = self.driver
        d.get(self.live_server_url + reverse("pizza"))
        d.execute_script("localStorage.clear()")
        d.refresh()
        self.text_in("#pz-tabs", "Beer & Wine")
        self.text_in("#pz-grid", "This season")
        self.shot("1-menu")

        self.click('.pz-tab[data-act="half"]')
        self.text_in("#pz-right", "Right half")
        self.click('.pz-tap.l')
        self.text_in("#pz-right", "Left half")
        self.click(f'.pz-pk[data-pick="{fakes.MARGHERITA}"]')
        self.text_in("#pz-right", "Margherita")
        # Basil off the left half, mushrooms on it.
        self.click(f'.pz-chip[data-top="{fakes.BASIL}"]')
        self.click(f'.pz-chip[data-top="{fakes.MUSHROOMS}"]')
        self.text_in("#pz-sum", "mushrooms")
        self.text_in("#pz-sizes", "$")
        self.shot("2-builder")
        self.text_in("#pz-add", "$")
        self.click("#pz-add")

        self.click("#pz-cartbtn")
        self.text_in("#pz-lines", "Half & half")
        self.text_in("#pz-totals", "Total")
        self.assertIn("on", self.css('#pz-tips button[data-tip="20"]').get_attribute("class"))
        self.click("#pz-when")
        self.click('.pz-slot[data-slot="2026-05-20T17:15:00"]')
        self.text_in("#pz-when-v", "5:15 PM")
        self.wait.until(lambda drv: self.css("#pz-hold").is_enabled())
        self.shot("3-cart")

        self.hold("#pz-hold")
        self.text_in("#pz-sheet", "777001")
        self.shot("4-placed")
        self.mocks["submit"].assert_called_once()
        req = self.mocks["submit"].call_args.args[1]
        self.assertEqual((req.IsTimed, req.Timing), (True, "2026-05-20T17:15:00"))
        side = req.Lines[0].Side1
        self.assertEqual((side.MenuItem, sorted(side.Toppings)), (fakes.MARGHERITA,
                                                                   sorted([fakes.MUSHROOMS, -fakes.BASIL])))

    def test_a_short_tap_does_not_order(self):
        d = self.driver
        d.get(self.live_server_url + reverse("pizza"))
        d.execute_script("localStorage.clear()")
        d.refresh()
        self.text_in("#pz-grid", "Extra Pepperoni")
        # The session the page's CSRF token came from expires (a screen left on for days).
        d.delete_all_cookies()
        self.click(f'.pz-it[data-id="{fakes.EXTRA_PEPPERONI}"]')
        self.text_in("#pz-add", "$")
        self.click("#pz-add")
        self.click("#pz-cartbtn")
        self.wait.until(lambda drv: self.css("#pz-hold").is_enabled())
        self.click("#pz-hold")
        self.assertIn("Hold to place order", self.css("#pz-hold-text").text)
        self.mocks["submit"].assert_not_called()

    def test_voice_confirm_page(self):
        run(assistant.ADD_TO_ORDER, OWNER, item="margherita", half2="extra pepperoni", size="17",
            add="mushrooms")
        run(assistant.ADD_TO_ORDER, OWNER, item="brooklyn bridge", size="17", as_usual=False)
        token = plain(run(assistant.QUOTE_ORDER, OWNER, time="6:30 pm"))["quote_token"]
        self.driver.get(self.live_server_url + reverse("pizza_confirm", args=[token]))
        self.text_in("#pz-confirm-body", "6:30 PM")
        self.shot("5-confirm")
        self.hold("#pz-hold")
        self.text_in("#pz-result", "777001")
        self.shot("6-confirmed")
        self.mocks["submit"].assert_called_once()
