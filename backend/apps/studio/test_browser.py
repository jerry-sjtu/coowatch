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
            click(a, "暮色")
            a.get_by_text("离线 · 待同步", exact=False).wait_for()
            expect(a.get_by_text("保存主线版本", exact=True)).to_be_disabled()
            a.context.set_offline(False)
            click(a, "保存主线版本")
            a.get_by_text("已保存主线版本", exact=True).wait_for()
            click(a, "版本与协作")
            a.get_by_placeholder("请对方从账号页复制").fill(str(self.b.public_id))
            click(a, "生成邀请链接")
            url = a.locator(".collab input[readonly]").input_value()
            b.goto(url)
            click(b, "接受邀请")
            b.locator(".device canvas").wait_for()
            click(a, "设计")
            a.locator(".props input[type=range]").first.fill("0.46")
            click(a, "保存主线版本")
            a.get_by_text("主线 v2 · 已保存").wait_for()
            b.locator(".props input[type=range]").first.fill("0.54")
            click(b, "提交修改稿")
            b.get_by_text("等待采纳", exact=True).wait_for()
            click(a, "刷新")
            click(a, "版本与协作")
            a.locator(".version").filter(has_text="修改稿").first.click()
            a.locator(".collab select").select_option("proposal")
            capture(a, "compare")
            click(a, "采纳修改稿")
            a.get_by_text("主线 v4 · 已保存").wait_for()
            pool.submit(self.package).result()
            a.reload()
            click(a, "预检与签署")
            a.get_by_label("价格（最小货币单位）").fill("199")
            with a.expect_response(lambda r: r.url.endswith("/preflight")) as response:
                click(a, "运行预检")
            self.assertEqual(response.value.status, 202)
            self.assertTrue(pool.submit(worker).result())
            a.get_by_label("终包与主线、实测差异确认").fill("一致")
            a.get_by_label("林 · ").fill("6000")
            a.get_by_label("禾 · ").fill("4000")
            click(a, "发起共同签署")
            a.get_by_role("checkbox", name="我已核对该版本的授权、署名与分配").check()
            click(a, "确认本人签署")
            a.get_by_text("60% · 已确认").wait_for()
            b.reload()
            b.set_viewport_size({"width": 390, "height": 844})
            click(b, "预检与签署")
            b.get_by_role("checkbox", name="我已核对该版本的授权、署名与分配").check()
            click(b, "确认本人签署")
            b.get_by_text("全员已确认 · 待发行").wait_for()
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
                first.get_by_role("button", name="松石").click()
            second.get_by_role("button", name="余晖").click()
            second.get_by_text("检测到另一窗口的修改").wait_for()
            second.get_by_text("采用云端草稿").click()
            self.assertEqual(
                second.get_by_role("button", name="松石").get_attribute("aria-pressed"),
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
            page.get_by_text("生成背景 · 剩余", exact=False).click()
            page.get_by_placeholder("深蓝海面", exact=False).fill("月亮")
            generate = page.get_by_role("button", name="生成两张候选图")
            generate.click()
            page.get_by_role("alert").wait_for()
            with page.expect_response(lambda r: r.url.endswith("/ai/jobs")):
                generate.click()
            self.assertTrue(pool.submit(worker).result())
            page.get_by_role("button", name="生成高清").first.wait_for()
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[0], requests[1])
            browser.close()
        self.assertEqual(Task.objects.count(), 1)
