"""Run actual Edge checks against the local server; no downloaded browser needed."""
import json
import base64
import os
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()

from accounts.models import AuthEvent, LoginThrottle, User
from accounts.services import throttle_keys
from playwright.sync_api import sync_playwright, expect

output = ROOT / "artifacts"
output.mkdir(exist_ok=True)
username = "ui-check-" + secrets.token_hex(5)
password = secrets.token_urlsafe(18)
user = User.objects.create_user(username, password=password, display_name="体验同学")
report = {"checks": [], "console_errors": [], "page_errors": [], "bad_responses": []}
base = "http://127.0.0.1:8000"


def check(label, condition=True):
    if not condition:
        raise AssertionError(label)
    report["checks"].append(label)


def watch(page):
    page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
    page.on("console", lambda message: report["console_errors"].append(message.text) if message.type == "error" and "400" not in message.text else None)
    page.on("response", lambda response: report["bad_responses"].append({"url": response.url, "status": response.status}) if response.status >= 400 and response.status != 400 else None)


def authenticate(page):
    page.locator("#username").fill(username)
    page.locator("#password").fill(password)
    page.get_by_role("button", name="登录工作台", exact=True).click()
    page.wait_for_url("**/workspace/")


def no_overflow(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            headless=True,
            args=["--no-first-run", "--disable-background-networking", "--disable-features=msEdgeSidebarV2"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page = context.new_page()
        watch(page)
        page.goto(base, wait_until="networkidle")
        page.screenshot(path=str(output / "login-desktop.png"), full_page=True)
        check("Desktop login renders without horizontal overflow", no_overflow(page))
        page.locator("#username").fill(username)
        page.locator("#password").fill("incorrect-password")
        page.get_by_role("button", name="登录工作台", exact=True).click()
        expect(page.locator("#login-error")).to_be_visible()
        check("Incorrect password stays on login and never starts animation", not page.locator("[data-welcome-intro]").count() and page.url == base + "/")
        authenticate(page)
        expect(page.locator("[data-welcome-intro]")).to_be_visible()
        page.evaluate("""() => {
          window.welcomeValues = [];
          const number = document.querySelector('[data-welcome-percent]');
          new MutationObserver(() => window.welcomeValues.push(Number(number.textContent)))
            .observe(number, {childList:true, subtree:true, characterData:true});
        }""")
        page.wait_for_function("Number(document.querySelector('[data-welcome-percent]')?.textContent) >= 35")
        page.screenshot(path=str(output / "welcome-fill.png"))
        check("WELCOME is partially filled before reaching 100%", page.locator("[data-welcome-fill]").evaluate("el => el.style.clipPath !== 'inset(0% 0px 0px)'"))
        page.wait_for_function("document.querySelector('[data-welcome-percent]')?.textContent === '100'")
        page.screenshot(path=str(output / "welcome-100.png"))
        page.wait_for_selector(".welcome-intro.is-revealing")
        page.wait_for_timeout(120)
        capture = context.new_cdp_session(page)
        frame = capture.send("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        (output / "grid-transition.png").write_bytes(base64.b64decode(frame["data"]))
        capture.detach()
        check("Real grid cells cover and reveal the workspace", page.locator(".transition-tile").count() > 50)
        page.wait_for_selector("[data-welcome-intro]", state="detached")
        values = page.evaluate("window.welcomeValues")
        check("Animated counter increases monotonically to 100", bool(values) and values == sorted(values) and values[-1] == 100)
        expect(page.get_by_role("heading", name="你好，体验同学。")).to_be_visible()
        check("Animation restores interactive workspace", not page.locator("[data-workspace-shell]").evaluate("el => el.inert"))
        page.screenshot(path=str(output / "dashboard-desktop.png"), full_page=True)
        check("Desktop workspace has no horizontal overflow", no_overflow(page))
        page.reload(wait_until="networkidle")
        check("Refreshing the workspace does not replay animation", page.locator("[data-welcome-intro]").count() == 0)
        page.get_by_role("link", name="账号设置", exact=True).click()
        expect(page.locator("#id_old_password")).to_be_visible()
        check("Account settings and password form are accessible")
        page.get_by_role("button", name="退出登录", exact=True).click()
        expect(page.locator("#username")).to_be_visible()
        page.goto(base + "/workspace/")
        expect(page.locator("#username")).to_be_visible()
        check("Logout revokes access to the protected workspace")
        context.close()

        reduced = browser.new_context(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
        reduced_page = reduced.new_page()
        watch(reduced_page)
        reduced_page.goto(base)
        authenticate(reduced_page)
        expect(reduced_page.locator("[data-welcome-intro]")).to_have_count(0)
        check("Reduced motion goes directly to the workspace")
        reduced_page.get_by_role("button", name="退出登录", exact=True).click()
        reduced.close()

        mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=1)
        mobile_page = mobile.new_page()
        watch(mobile_page)
        mobile_page.goto(base, wait_until="networkidle")
        mobile_page.screenshot(path=str(output / "login-mobile.png"), full_page=True)
        check("Mobile login has no horizontal overflow", no_overflow(mobile_page))
        authenticate(mobile_page)
        mobile_page.keyboard.press("Escape")
        expect(mobile_page.locator("[data-welcome-intro]")).to_have_count(0)
        check("Escape skips the animation immediately")
        mobile_page.screenshot(path=str(output / "dashboard-mobile.png"), full_page=True)
        check("Mobile workspace has no horizontal overflow", no_overflow(mobile_page))
        mobile_page.get_by_role("button", name="打开导航", exact=True).click()
        expect(mobile_page.locator("#sidebar")).to_have_class("sidebar is-open")
        check("Mobile navigation opens")
        mobile_page.get_by_role("link", name="账号设置", exact=True).click()
        expect(mobile_page.locator("#id_old_password")).to_be_visible()
        check("Mobile navigation reaches account settings")
        check("Mobile account settings has no horizontal overflow", no_overflow(mobile_page))
        mobile_page.get_by_role("button", name="打开导航", exact=True).click()
        mobile_page.get_by_role("button", name="退出登录", exact=True).click()
        mobile.close()

        no_js = browser.new_context(java_script_enabled=False, viewport={"width": 1280, "height": 800})
        plain = no_js.new_page()
        plain.goto(base)
        authenticate(plain)
        expect(plain.get_by_role("heading", name="你好，体验同学。")).to_be_visible()
        check("Standard form login works with JavaScript disabled")
        check("No-JavaScript workspace is interactive", plain.locator("[data-workspace-shell]").get_attribute("inert") is None)
        no_js.close()
        browser.close()
    check("No browser JavaScript exceptions", not report["page_errors"])
    check("No unexpected failed HTTP responses", not report["bad_responses"])
    check("No unexpected console errors", not report["console_errors"])
    report["passed"] = True
finally:
    AuthEvent.objects.filter(user=user).delete()
    scope, key = throttle_keys(username, "127.0.0.1")[0]
    LoginThrottle.objects.filter(scope=scope, key=key).delete()
    user.delete()
    (output / "browser-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
