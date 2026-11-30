"""Verify the active HTTPS share with a real browser and an isolated member."""
import json
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from accounts.models import AuthEvent, User
from playwright.sync_api import sync_playwright, expect

state = json.loads((ROOT / ".local/share/session.json").read_text(encoding="utf-8"))
if not state.get("running"):
    raise RuntimeError("No active HTTPS sharing session.")
url = state["url"]
password = secrets.token_urlsafe(18)
user = User.objects.create_user("share-check-" + secrets.token_hex(5), password=password, display_name="分享验收成员")
report = {"url": url, "checks": [], "page_errors": []}
output = ROOT / "artifacts"
output.mkdir(exist_ok=True)


def check(name, value=True):
    if not value:
        raise AssertionError(name)
    report["checks"].append(name)


try:
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 950}, reduced_motion="reduce")
        page = context.new_page()
        page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
        response = page.goto(url, wait_until="networkidle", timeout=45000)
        check("Public HTTPS login page returns 200", response.status == 200)
        expect(page.get_by_role("button", name="登录工作台", exact=True)).to_be_visible()
        page.screenshot(path=str(output / "share-login.png"), full_page=True)
        page.locator("#username").fill(user.username)
        page.locator("#password").fill(password)
        page.get_by_role("button", name="登录工作台", exact=True).click()
        page.wait_for_url("**/workspace/", timeout=30000)
        expect(page.get_by_role("heading", name="你好，分享验收成员。", exact=True)).to_be_visible()
        check("Actual password authentication and CSRF work through HTTPS")
        cookies = {cookie["name"]: cookie for cookie in context.cookies(url)}
        check("Session cookie is Secure and HttpOnly", cookies["sessionid"]["secure"] and cookies["sessionid"]["httpOnly"])
        check("CSRF cookie is Secure and HttpOnly", cookies["csrftoken"]["secure"] and cookies["csrftoken"]["httpOnly"])
        page.goto(url + "/items/", wait_until="networkidle")
        expect(page.get_by_role("heading", name="社团物品库。", exact=True)).to_be_visible()
        check("Shared application reads actual club items")
        page.screenshot(path=str(output / "share-items.png"), full_page=True)
        anonymous = browser.new_context()
        protected = anonymous.request.get(url + "/bookings/", max_redirects=0)
        check("Anonymous requests cannot read reservation records", protected.status in {301, 302} and "next=" in protected.headers.get("location", ""))
        protected_photo = anonymous.request.get(url + "/photos/1/", max_redirects=0)
        check("Anonymous requests cannot read private photos", protected_photo.status in {301, 302} and "next=" in protected_photo.headers.get("location", ""))
        anonymous.close()
        page.get_by_role("button", name="退出登录", exact=True).click()
        expect(page.locator("#username")).to_be_visible()
        check("Logout works through the public HTTPS address")
        check("No browser JavaScript errors", not report["page_errors"])
        browser.close()
    report["passed"] = True
finally:
    AuthEvent.objects.filter(user=user).delete()
    user.delete()
    (output / "share-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
