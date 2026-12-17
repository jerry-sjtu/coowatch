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
            expect(page).to_have_title("潮汐")
            page.get_by_label("实测设备").select_option(index=1)
            expect(
                page.get_by_text("在华为官方表盘市场搜索", exact=False)
            ).to_be_visible()
            page.locator("summary").click()
            page.locator("textarea").fill("请求适配")
            page.get_by_text("提交反馈").click()
            expect(page.get_by_text("反馈已收到，谢谢。")).to_be_visible()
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
            page.get_by_text("发行与收益", exact=True).click()
            expect(page.get_by_text("打开分享页", exact=False)).to_be_visible()
            page.get_by_text("渠道对账").click()
            expect(page.get_by_text("导入华为脱敏报表")).to_be_visible()
            page.get_by_text("结算与争议", exact=True).click()
            expect(page.get_by_text("试点复盘",exact=True)).to_be_visible()
            self.assertFalse(errors)
            browser.close()
