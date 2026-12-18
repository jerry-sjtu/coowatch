"""Opt-in smoke test against a live Django server and real browser."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connections
from django.test import override_settings

from apps.accounts.models import Admission
from apps.assets.services import process_one

from .tests import archive, photo, state


def check_upload():
    try:
        return process_one()
    finally:
        connections.close_all()


@unittest.skipUnless(
    os.getenv("BROWSER_TESTS"), "Set BROWSER_TESTS=1 and install Playwright"
)
@override_settings(
    S3_BUCKET="",
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
    SECURE_SSL_REDIRECT=False,
    OAUTH={p: {"id": "test", "secret": "test"} for p in ("github", "google", "apple")},
)
class Browser(StaticLiveServerTestCase):
    def test_registration(self):
        from playwright.sync_api import sync_playwright

        Admission.objects.create(
            provider="github", uid="123", display_name="Lin", initial_role="owner"
        )
        self.client.get("/api/v1/me")
        token = state(self.client.post("/auth/github/start"))
        with patch("apps.accounts.providers.exchange", return_value="123"):
            self.client.get("/auth/github/callback", {"state": token, "code": "dummy"})
        with (
            ThreadPoolExecutor(max_workers=1) as worker,
            tempfile.TemporaryDirectory() as folder,
            override_settings(PRIVATE_ROOT=Path(folder)),
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch(
                executable_path=os.environ.get("CHROMIUM_PATH")
            )
            page = browser.new_page(viewport={"width": 1280, "height": 850})
            page.set_default_timeout(6000)
            page.on("pageerror", lambda e: print(str(e)))
            page.goto(self.live_server_url)
            page.get_by_text("Sign in to Watch Face Studio").wait_for()

            def capture(name):
                if os.getenv("SNAPSHOTS"):
                    page.screenshot(
                        path=os.environ["SNAPSHOTS"] + "/" + name + ".png",
                        full_page=True,
                    )

            capture("login")
            page.context.add_cookies(
                [
                    {
                        "name": "sessionid",
                        "value": self.client.cookies["sessionid"].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            page.reload()
            page.get_by_role("button", name="Packages & Tests").click()
            page.get_by_text("No packages registered yet").wait_for()
            capture("studio")

            def submit(data, name, mime):
                page.locator('[name="file"]').set_input_files(
                    {"name": name, "mimeType": mime, "buffer": data}
                )
                with page.expect_response(
                    lambda r: r.url.endswith("/complete")
                ) as wait:
                    page.get_by_text("Save Entry").click()
                self.assertEqual(wait.value.status, 202)
                self.assertTrue(worker.submit(check_upload).result())
                page.locator("dialog").wait_for(state="detached")

            for platform in ("huawei", "apple"):
                if platform == "apple":
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.get_by_role("button", name="Apple Watch").click()
                page.get_by_text("+ Register Package").click()
                page.locator('[name="version"]').fill("1.0")
                fields = (
                    {"base": "Photos", "dependencies": "None"}
                    if platform == "apple"
                    else {"publisher": "Pilot", "region": "CN"}
                )
                for k, v in fields.items():
                    page.locator('[name="' + k + '"]').fill(v)
                submit(
                    archive(platform),
                    "demo.watchface" if platform == "apple" else "demo.hwt",
                    "application/octet-stream",
                )
                page.get_by_text("Log Device Test").click()
                for key in ["device", "watch_os", "notes"] + (
                    ["phone_os"] if platform == "apple" else []
                ):
                    page.locator('[name="' + key + '"]').fill("Test")
                page.locator("select[name=result]").select_option("pass")
                submit(photo(), "example.jpg", "image/jpeg")
                page.get_by_text("Test · Passed", exact=False).wait_for()
                self.assertTrue(
                    page.evaluate(
                        "document.documentElement.scrollWidth<=window.innerWidth"
                    )
                )
                capture(platform)
            page.get_by_text("Sign out", exact=True).click()
            page.get_by_text("Sign in to Watch Face Studio").wait_for()
            browser.close()
