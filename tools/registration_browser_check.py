"""Run with manage.py test tools.registration_browser_check in a disposable database."""
from pathlib import Path
import secrets

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from playwright.sync_api import expect, sync_playwright

from accounts.models import User


class RegistrationBrowserCheck(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def setUp(self):
        self.password = secrets.token_urlsafe(20)
        User.objects.create_user("reviewer", role="manager", display_name="社团管理员", password=self.password)
        self.output = Path(__file__).resolve().parent.parent / "artifacts"
        self.output.mkdir(exist_ok=True)
        self.errors = []

    def capture(self, page, name):
        page.evaluate("window.scrollTo(0,0)")
        page.screenshot(path=str(self.output / f"registration-{name}.png"), full_page=True)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name)

    def login(self, page, name, path):
        page.locator("#username").fill(name)
        page.locator("#password").fill(self.password)
        page.get_by_role("button", name="登录工作台", exact=True).click()
        page.wait_for_url("**" + path)

    def register(self, page, name, number, account, code):
        page.get_by_text("立即注册", exact=True).click()
        for field, value in {"display_name": name, "student_id": number, "username": account,
                             "invite_code": code, "password1": self.password, "password2": self.password}.items():
            page.locator(f"#id_{field}").fill(value)
        page.locator("#id_agree").check()
        page.get_by_role("button", name="注册账号", exact=True).click()
        expect(page.locator(".notice-box")).to_contain_text("注册成功")

    def test_join_and_review(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            admin = browser.new_page(viewport={"width": 1440, "height": 960}, reduced_motion="reduce")
            guest = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            for page in (admin, guest):
                page.set_default_timeout(9000)
                page.on("pageerror", lambda error: self.errors.append(str(error)))
                page.on("response", lambda response: self.errors.append(response.url) if response.status >= 500 else None)
                page.goto(self.live_server_url + "/")
            self.capture(admin, "login")
            self.login(admin, "reviewer", "/workspace/")
            admin.locator('a[href="/members/"]').click()
            admin.get_by_text("邀请码管理", exact=True).last.click()
            self.capture(admin, "invites")
            admin.get_by_role("button", name="生成并显示邀请码").click()
            code = admin.locator("#issued-code").input_value()
            guest.get_by_text("立即注册", exact=True).click()
            self.capture(guest, "signup-mobile")
            guest.set_viewport_size({"width": 1366, "height": 920})
            self.capture(guest, "signup")
            guest.get_by_text("返回登录", exact=True).click()
            guest.set_viewport_size({"width": 390, "height": 844})
            self.register(guest, "社团新人", "000617", "club-new", code)
            self.login(guest, "000617", "/auth/status/")
            self.capture(guest, "pending")
            guest.goto(self.live_server_url + "/items/")
            expect(guest.locator("#login-title")).to_contain_text("等待审核")
            admin.goto(self.live_server_url + "/members/registrations/")
            self.capture(admin, "queue")
            admin.locator('[name="reason"]').fill("请按名册修改姓名")
            admin.get_by_role("button", name="驳回申请").click()
            guest.reload()
            expect(guest.get_by_text("请按名册修改姓名", exact=True)).to_be_visible()
            guest.locator("#id_display_name").fill("林同学")
            guest.get_by_role("button", name="重新提交申请").click()
            admin.reload()
            expect(admin.locator(".admission-card")).to_contain_text("林同学")
            admin.get_by_role("button", name="通过申请").click()
            guest.get_by_text("刷新审核进度", exact=True).click()
            guest.wait_for_url("**/workspace/")
            guest.goto(self.live_server_url + "/sharing/")
            expect(guest.locator("h1")).to_contain_text("我的共享")
            admin.goto(self.live_server_url + "/members/invites/")
            admin.locator("#id_kind").select_option("personal")
            admin.locator("#id_bound_name").fill("陈同学")
            admin.locator("#id_bound_student_id").fill("000809")
            self.capture(admin, "personal")
            admin.get_by_role("button", name="生成并显示邀请码").click()
            private = admin.locator("#issued-code").input_value()
            nojs = browser.new_page(java_script_enabled=False)
            nojs.goto(self.live_server_url + "/")
            self.register(nojs, "陈同学", "000809", "member-new", private)
            self.login(nojs, "member-new", "/workspace/")
            admin.goto(self.live_server_url + "/members/registrations/?tab=history")
            expect(admin.locator("tbody tr")).to_have_count(3)
            expect(admin.locator("tbody tr").last).to_contain_text("社团新人")
            self.capture(admin, "history")
            browser.close()
        self.assertEqual(self.errors, [])
