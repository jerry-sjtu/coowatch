import os
import unittest

from django.contrib.staticfiles.testing import StaticLiveServerTestCase

from .tests import Pilot


@unittest.skipUnless(os.getenv("BROWSER_TESTS"), "Opt in with BROWSER_TESTS=1")
class Browser(Pilot, StaticLiveServerTestCase):
    def test_public_and_desk(self):
        from playwright.sync_api import expect, sync_playwright

        sub = self.candidate()
        self.verify(sub)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.environ.get("CHROMIUM_PATH")
            )
            page = browser.new_page(viewport={"width": 390, "height": 850})
            page.set_default_timeout(6000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.live_server_url + "/w/" + self.project.slug)
            expect(page).to_have_title("Tides")
            page.get_by_label("Tested Device").select_option(index=1)
            expect(
                page.get_by_text("Huawei Watch Face Store", exact=False)
            ).to_be_visible()
            page.locator("summary").click()
            page.locator("textarea").fill("Device support request")
            page.get_by_text("Submit Feedback").click()
            expect(page.get_by_text("Feedback received. Thank you.")).to_be_visible()
            self.assertTrue(
                page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            )
            page.context.add_cookies(
                [
                    {
                        "name": "sessionid",
                        "value": self.clients[self.a].cookies["sessionid"].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            page.goto(self.live_server_url)
            page.get_by_text("Publishing & Payouts", exact=True).click()
            expect(page.get_by_text("Open Share Page", exact=False)).to_be_visible()
            page.get_by_text("Channel Reconciliation").click()
            expect(page.get_by_text("Import Huawei Redacted Report")).to_be_visible()
            page.get_by_text("Settlement & Disputes", exact=True).click()
            expect(page.get_by_text("Pilot Review", exact=True)).to_be_visible()
            self.assertFalse(errors)
            browser.close()
