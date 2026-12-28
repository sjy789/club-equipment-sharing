"""Run via manage.py test tools.sharing_browser_check (isolated Django test DB)."""
import secrets
from datetime import timedelta
from pathlib import Path

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from playwright.sync_api import sync_playwright, expect

from club.tests import FixtureMixin, image_file


class SharingBrowserCheck(FixtureMixin, StaticLiveServerTestCase):
    host = "127.0.0.1"

    def setUp(self):
        self.fixture()
        # Keep the simulated pickup inside the two-hour login session.
        self.start = self.now + timedelta(minutes=30)
        self.end = self.start + timedelta(hours=2)
        self.password = secrets.token_urlsafe(20)
        for user in (self.member, self.other):
            user.set_password(self.password)
            user.save()
        self.errors = []
        self.output = Path(__file__).resolve().parent.parent / "artifacts"
        self.output.mkdir(exist_ok=True)

    def login(self, browser, user, width):
        page = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
        page.set_default_timeout(7000)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("response", lambda response: self.errors.append(response.url) if response.status >= 500 else None)
        page.goto(self.live_server_url + "/")
        page.locator("#username").fill(user.username)
        page.locator("#password").fill(self.password)
        page.get_by_role("button", name="登录工作台", exact=True).click()
        page.wait_for_url("**/workspace/")
        return page

    def capture(self, page, name):
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=str(self.output / f"sharing-{name}.png"), full_page=True)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name)

    def test_personal_lending(self):
        def stamp(point):
            return point.strftime("%Y-%m-%dT%H:%M")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            lender = self.login(browser, self.other, 1400)
            borrower = self.login(browser, self.member, 390)
            lender.locator('a[href="/sharing/"]').first.click()
            lender.get_by_text("发布个人物品", exact=True).first.click()
            lender.locator("#id_name").fill("便携微单")
            lender.locator("#id_category").select_option(str(self.category.pk))
            lender.locator("#id_location").fill("社团活动室门口")
            lender.locator("#id_description").fill("交接时请核对相机外观。")
            lender.locator("#id_min_trust").fill("80")
            lender.locator("#id_max_loan_hours").fill("3")
            lender.locator("#id_condition").fill("镜头完好，机身轻微磨损")
            lender.locator("#id_picture").set_input_files(
                {"name": "photo.png", "mimeType": "image/png", "buffer": image_file().read()})
            expect(lender.locator('[data-photo-preview="picture"] img')).to_be_visible()
            lender.locator("#id_windows-0-weeks").fill("3")
            lender.locator("#id_windows-0-start").fill(stamp(self.start))
            lender.locator("#id_windows-0-end").fill(stamp(self.end))
            lender.get_by_text("添加共享时段").click()
            lender.locator("#id_windows-1-start").fill(stamp(self.start + timedelta(days=1)))
            lender.locator("#id_windows-1-end").fill(stamp(self.end + timedelta(days=1)))
            self.capture(lender, "publish")
            lender.set_viewport_size({"width": 390, "height": 844})
            self.capture(lender, "publish-mobile")
            lender.set_viewport_size({"width": 1400, "height": 900})
            lender.get_by_role("button", name="确认发布").click()
            expect(lender.get_by_text("物主公布的共享时段")).to_be_visible()
            borrower.goto(self.live_server_url + "/items/")
            borrower.locator('[name="source"]').select_option("personal")
            borrower.get_by_role("button", name="筛选").click()
            self.capture(borrower, "catalog-mobile")
            borrower.get_by_text("便携微单", exact=True).click()
            borrower.get_by_role("button", name="☆ 收藏物品").click()
            expect(borrower.get_by_role("button", name="★ 取消收藏")).to_be_visible()
            borrower.locator(".qr-image").evaluate("img => img.decode()")
            self.assertTrue(borrower.locator(".qr-image").evaluate("img => img.naturalWidth > 0"))
            self.capture(borrower, "detail-mobile")
            expect(borrower.locator(".windows-scroll .window-row")).to_have_count(4)
            borrower.get_by_text("按此时段预约").first.click()
            expect(borrower.locator("#id_start")).to_have_value(stamp(self.start))
            borrower.locator("#id_purpose").fill("摄影社外拍")
            borrower.get_by_role("button", name="提交预约").click()
            expect(borrower.get_by_text("待审批", exact=True)).to_be_visible()
            lender.goto(self.live_server_url + "/sharing/?tab=pending")
            self.capture(lender, "requests")
            lender.get_by_text("查看详情").click()
            lender.get_by_role("button", name="批准整组方案").click()
            checkout_link = lender.get_by_role("link", name="办理整组领用", exact=True)
            expect(checkout_link).to_be_visible()
            self.now = self.start + timedelta(minutes=1)
            checkout_link.click()
            lender.locator('input[name^="confirmed_"]').check()
            lender.get_by_role("button", name="确认整组领用").click()
            borrower.reload()
            self.capture(borrower, "receive")
            borrower.get_by_role("button", name="确认整组收货").click()
            borrower.get_by_role("button", name="申请归还这件物品").click()
            lender.reload()
            lender.get_by_text("确认这件归还").click()
            lender.locator('input[name^="confirmed_"]').check()
            lender.get_by_role("button", name="确认这件已实际归还").click()
            borrower.reload()
            expect(borrower.get_by_text("已完成", exact=True)).to_be_visible()
            borrower.get_by_text("查看信任分明细").click()
            expect(borrower.get_by_text("按时归还", exact=True)).to_be_visible()
            self.capture(borrower, "trust")
            lender.goto(self.live_server_url + "/sharing/")
            lender.get_by_text("暂停共享", exact=True).click()
            expect(lender.get_by_text("恢复共享", exact=True)).to_be_visible()
            lender.get_by_text("恢复共享", exact=True).click()
            expect(lender.get_by_text("暂停共享", exact=True)).to_be_visible()
            browser.close()
        self.assertEqual(self.errors, [])
