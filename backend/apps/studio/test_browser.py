import os
import unittest
from concurrent.futures import ThreadPoolExecutor

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connections

from .jobs import work
from .tests import StudioSetup


def worker():
    try:
        return work()
    finally:
        connections.close_all()


@unittest.skipUnless(os.getenv("BROWSER_TESTS"), "Opt in with BROWSER_TESTS=1")
class Browser(StudioSetup, StaticLiveServerTestCase):
    def test_pair(self):
        from playwright.sync_api import expect, sync_playwright

        errors = []
        with sync_playwright() as pw, ThreadPoolExecutor(max_workers=1) as pool:
            browser = pw.chromium.launch(
                executable_path=os.environ.get("CHROMIUM_PATH")
            )

            def page(user):
                ctx = browser.new_context(viewport={"width": 1350, "height": 900})
                ctx.add_cookies(
                    [
                        {
                            "name": "sessionid",
                            "value": self.clients[user].cookies["sessionid"].value,
                            "url": self.live_server_url,
                        }
                    ]
                )
                p = ctx.new_page()
                p.set_default_timeout(7000)
                p.on("pageerror", lambda e: errors.append(str(e)))
                return p

            def click(p, name):
                p.get_by_role("button", name=name, exact=True).click()

            def capture(p, name):
                if os.getenv("SNAPSHOTS"):
                    p.screenshot(
                        path=os.environ["SNAPSHOTS"] + "/" + name + ".png",
                        full_page=True,
                    )

            a, b = page(self.a), page(self.b)
            a.goto(self.live_server_url)
            a.locator(".device canvas").wait_for()
            a.wait_for_load_state("networkidle")
            capture(a, "design")
            a.context.set_offline(True)
            click(a, "Dusk")
            a.get_by_text("Offline · Pending sync", exact=False).wait_for()
            expect(a.get_by_text("Save Mainline Version", exact=True)).to_be_disabled()
            a.context.set_offline(False)
            click(a, "Save Mainline Version")
            a.get_by_text("Saved mainline version", exact=True).wait_for()
            click(a, "Versions & Collaboration")
            a.get_by_placeholder("Ask them to copy from Account page").fill(str(self.b.public_id))
            click(a, "Generate Invite Link")
            url = a.locator(".collab input[readonly]").input_value()
            b.goto(url)
            click(b, "Accept Invite")
            b.locator(".device canvas").wait_for()
            click(a, "Design")
            a.locator(".props input[type=range]").first.fill("0.46")
            click(a, "Save Mainline Version")
            a.get_by_text("Mainline v2 · Saved").wait_for()
            b.locator(".props input[type=range]").first.fill("0.54")
            click(b, "Submit Proposal")
            b.get_by_text("Awaiting merge", exact=True).wait_for()
            click(a, "Refresh")
            click(a, "Versions & Collaboration")
            a.locator(".version").filter(has_text="Proposal").first.click()
            a.locator(".collab select").select_option("proposal")
            capture(a, "compare")
            click(a, "Merge Proposal")
            a.get_by_text("Mainline v4 · Saved").wait_for()
            pool.submit(self.package).result()
            a.reload()
            click(a, "Preflight & Sign-off")
            a.get_by_label("Price (minor units)").fill("199")
            with a.expect_response(lambda r: r.url.endswith("/preflight")) as response:
                click(a, "Run Preflight")
            self.assertEqual(response.value.status, 202)
            self.assertTrue(pool.submit(worker).result())
            a.get_by_label("Package vs. Mainline & Test Differences").fill("None")
            a.get_by_label("Lin · ").fill("6000")
            a.get_by_label("He · ").fill("4000")
            click(a, "Initiate Joint Sign-off")
            a.get_by_role("checkbox", name="I have verified the rights, attribution, and revenue split for this version").check()
            click(a, "Confirm My Sign-off")
            a.get_by_text("60% · Confirmed").wait_for()
            b.reload()
            b.set_viewport_size({"width": 390, "height": 844})
            click(b, "Preflight & Sign-off")
            b.get_by_role("checkbox", name="I have verified the rights, attribution, and revenue split for this version").check()
            click(b, "Confirm My Sign-off")
            b.get_by_text("All Confirmed · Ready to Submit").wait_for()
            self.assertTrue(
                b.evaluate("document.documentElement.scrollWidth<=innerWidth")
            )
            capture(b, "signed")
            self.assertEqual(errors, [])
            browser.close()

    def test_two_tabs(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.environ.get("CHROMIUM_PATH")
            )
            ctx = browser.new_context()
            ctx.add_cookies(
                [
                    {
                        "name": "sessionid",
                        "value": self.clients[self.a].cookies["sessionid"].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            first, second = ctx.new_page(), ctx.new_page()
            for tab in (first, second):
                tab.set_default_timeout(7000)
                tab.goto(self.live_server_url)
                tab.locator(".device canvas").wait_for()
            with first.expect_response(lambda r: r.request.method == "PUT"):
                first.get_by_role("button", name="Jade").click()
            second.get_by_role("button", name="Ember").click()
            second.get_by_text("Edits detected in another window").wait_for()
            second.get_by_text("Use cloud draft").click()
            self.assertEqual(
                second.get_by_role("button", name="Jade").get_attribute("aria-pressed"),
                "true",
            )
            browser.close()

    def test_lost_generation_response(self):
        from playwright.sync_api import sync_playwright

        from .models import Task

        requests = []

        def intercept(route):
            response = route.fetch()
            requests.append(
                (route.request.headers["idempotency-key"], response.json()["id"])
            )
            if len(requests) == 1:
                route.abort()
            else:
                route.fulfill(response=response)

        with sync_playwright() as pw, ThreadPoolExecutor(max_workers=1) as pool:
            browser = pw.chromium.launch(
                executable_path=os.environ.get("CHROMIUM_PATH")
            )
            ctx = browser.new_context()
            ctx.add_cookies(
                [
                    {
                        "name": "sessionid",
                        "value": self.clients[self.a].cookies["sessionid"].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            page = ctx.new_page()
            page.set_default_timeout(9000)
            page.route("**/api/v1/ai/jobs", intercept)
            page.goto(self.live_server_url)
            page.get_by_text("Generate Background · ", exact=False).click()
            page.get_by_placeholder("Deep blue ocean", exact=False).fill("moon")
            generate = page.get_by_role("button", name="Generate 2 Candidates")
            generate.click()
            page.get_by_role("alert").wait_for()
            with page.expect_response(lambda r: r.url.endswith("/ai/jobs")):
                generate.click()
            self.assertTrue(pool.submit(worker).result())
            page.get_by_role("button", name="Upscale HD").first.wait_for()
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[0], requests[1])
            browser.close()
        self.assertEqual(Task.objects.count(), 1)
