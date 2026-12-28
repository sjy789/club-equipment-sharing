"""End-to-end browser acceptance with isolated, fully cleaned test fixtures."""
import io
import json
import math
import os
from pathlib import Path
import secrets
import sys
from datetime import timedelta

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
# Playwright's synchronous API owns an event loop in this same testing process.
# ORM fixture assertions here are strictly sequential; the actual web server is
# a separate process. This opt-in is never set in application or deployment code.
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
import django
django.setup()

from django.utils import timezone
from PIL import Image
from playwright.sync_api import sync_playwright, expect
from accounts.models import AuthEvent, LoginThrottle, User
from accounts.services import throttle_keys
from club import services as s
from club.models import (Accessory, Audit, Booking, Category, Credit, Decision, FairBatch,
                        Fault, Inspection, Item, Loan, Notice, Occupancy, Photo, Plan,
                        PlanItem, Rule, Task, TrustEntry)

tag = secrets.token_hex(4)
password = secrets.token_urlsafe(18)
member = User.objects.create_user(f"ui-member-{tag}", password=password, display_name="验收成员")
other = User.objects.create_user(f"ui-wait-{tag}", password=password, display_name="验收候补成员")
admin = User.objects.create_user(f"ui-admin-{tag}", password=password, display_name="验收管理员", role="manager")
users = [member, other, admin]
category = Category.objects.create(name=f"自动验收物品-{tag}", code=f"ui-{tag}")
items = [Item.objects.create(code=f"UI-{tag}-{index}", name=f"验收物品{index}", category=category, location="自动验收临时区") for index in range(3)]
for item in items:
    Accessory.objects.create(item=item, name="配件", quantity=1)
items[0].substitutes.add(items[2])
output = ROOT / "artifacts"
output.mkdir(exist_ok=True)
report = {"checks": [], "page_errors": [], "http_500": []}
image = Image.new("RGB", (160, 100), "#42b4c5")
buffer = io.BytesIO()
image.save(buffer, "PNG")
upload = {"name": "actual-browser-upload.png", "mimeType": "image/png", "buffer": buffer.getvalue()}
base = "http://127.0.0.1:8000"
original_rule = s.rule()
saved_handling = (original_rule.handling_open, original_rule.handling_close)
# The test includes a real checkout and return at the execution time. Temporary
# 24h handling affects no approved terms and is restored in the finally block.
Rule.objects.filter(pk=1).update(handling_open=0, handling_close=24)
now = timezone.localtime()
start = now.replace(second=0, microsecond=0) + timedelta(minutes=30 - now.minute % 30)
end = start + timedelta(hours=26)


def check(label, value=True):
    if not value:
        raise AssertionError(label)
    report["checks"].append(label)


def stamp(point):
    return timezone.localtime(point).strftime("%Y-%m-%dT%H:%M")


def watch(page):
    page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
    page.on("response", lambda response: report["http_500"].append(response.url) if response.status >= 500 else None)


def login(browser, user, mobile=False):
    context = browser.new_context(viewport={"width": 390 if mobile else 1440, "height": 844 if mobile else 1000},
                                  reduced_motion="reduce", is_mobile=mobile, has_touch=mobile)
    page = context.new_page()
    watch(page)
    page.goto(base)
    page.locator("#username").fill(user.username)
    page.locator("#password").fill(password)
    page.get_by_role("button", name="登录工作台", exact=True).click()
    page.wait_for_url("**/workspace/")
    return context, page


def normal(page, selected, first, last, wait=False):
    page.goto(base + "/bookings/new/")
    page.locator("#id_purpose").fill("浏览器验收：跨日组合预约")
    page.locator("#id_items").select_option([str(i.pk) for i in selected])
    page.locator("#id_start").fill(stamp(first))
    page.locator("#id_end").fill(stamp(last))
    page.get_by_role("button", name="加入候补" if wait else "提交预约", exact=True).click()
    page.wait_for_url("**/bookings/*/")
    return int(page.url.rstrip("/").rsplit("/", 1)[1])


def approve(page, booking_id):
    page.goto(f"{base}/bookings/{booking_id}/")
    page.get_by_role("button", name="批准整组方案", exact=True).click()
    expect(page.get_by_text("整组方案已批准，请按约定时间办理交付。", exact=True)).to_be_visible()


def inspect(page, path, selected, returning=False, missing=False):
    page.goto(base + path)
    for item in selected:
        page.locator(f'[name="confirmed_{item.pk}"]').check()
        page.locator(f'[name="photos_{item.pk}"]').set_input_files(upload)
        if missing:
            page.locator(f'[name="quantity_{item.pk}_0"]').fill("0")
            page.locator(f'[name="condition_{item.pk}_0"]').select_option("missing")
    page.get_by_role("button", name="确认这件已实际归还" if returning else "确认整组领用", exact=True).click()
    page.wait_for_url("**/bookings/*/")


def cancel(page, booking_id):
    page.goto(f"{base}/bookings/{booking_id}/")
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="取消申请", exact=True).click()
    expect(page.get_by_text("预约已取消，占用已释放。", exact=True)).to_be_visible()


def cleanup():
    ids = [u.pk for u in users]
    with s.business_transaction():
        Rule.objects.filter(pk=1).update(handling_open=saved_handling[0], handling_close=saved_handling[1])
        bookings = Booking.objects.filter(owner_id__in=ids)
        photos = Photo.objects.filter(inspection__loan__borrower_id__in=ids)
        for photo in photos:
            resolved = Path(photo.image.path).resolve()
            from django.conf import settings
            if resolved.is_relative_to(Path(settings.MEDIA_ROOT).resolve()):
                photo.image.delete(save=False)
        photos.delete()
        TrustEntry.objects.filter(member_id__in=ids).delete()
        Inspection.objects.filter(loan__borrower_id__in=ids).delete()
        Loan.objects.filter(borrower_id__in=ids).delete()
        Fault.objects.filter(Q_reporter(ids)).delete()
        Audit.objects.filter(actor_id__in=ids).delete()
        Audit.objects.filter(booking__in=bookings).delete()
        Occupancy.objects.filter(plan__booking__in=bookings).delete()
        Credit.objects.filter(owner_id__in=ids).delete()
        Decision.objects.filter(plan__booking__in=bookings).delete()
        PlanItem.objects.filter(plan__booking__in=bookings).delete()
        bookings.update(current_plan=None, proposed_plan=None)
        Plan.objects.filter(booking__in=bookings).delete()
        bookings.delete()
        FairBatch.objects.filter(actor_id__in=ids).delete()
        # Fault impact also notified the normal demo manager; remove only events
        # whose exact test item IDs appear in their generated event key or body.
        for task in Task.objects.all():
            if task.payload.get("owner") in ids or any(item.code in task.payload.get("body", "") for item in items):
                Notice.objects.filter(event_key=task.event_key).delete()
                task.delete()
        Notice.objects.filter(owner_id__in=ids).delete()
        Item.objects.filter(pk__in=[i.pk for i in items]).delete()
        category.delete()
        AuthEvent.objects.filter(user_id__in=ids).delete()
        for user in users:
            scope, key = throttle_keys(user.username, "127.0.0.1")[0]
            LoginThrottle.objects.filter(scope=scope, key=key).delete()
            user.delete()


def Q_reporter(ids):
    from django.db.models import Q
    return Q(reporter_id__in=ids) | Q(item_id__in=[item.pk for item in items])


try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", headless=True)
        member_context, member_page = login(browser, member)
        admin_context, admin_page = login(browser, admin)
        member_page.screenshot(path=str(output / "club-member-desktop.png"), full_page=True)
        admin_page.screenshot(path=str(output / "club-admin-desktop.png"), full_page=True)
        booking_id = normal(member_page, items[:2], start, end)
        b = Booking.objects.get(pk=booking_id)
        check("Member submits a real cross-day two-item reservation", b.status == "pending" and b.proposed_plan.lines.count() == 2)
        approve(admin_page, booking_id)
        b.refresh_from_db()
        check("Administrator approves entire combination", Occupancy.objects.filter(plan=b.current_plan, active=True).count() == 2)
        inspect(admin_page, f"/bookings/{booking_id}/checkout/", items[:2])
        member_page.goto(f"{base}/bookings/{booking_id}/")
        member_page.get_by_role("button", name="确认整组收货").click()
        b.refresh_from_db()
        check("Real multipart photos and checklists produce two physical loans", b.status == "in_use" and b.loans.count() == 2)
        first, second = list(b.loans.order_by("id"))
        photo = Photo.objects.filter(inspection__loan=first).first()
        check("Related member can view private photo", member_context.request.get(f"{base}/photos/{photo.pk}/").status == 200)
        outsider_context, outsider_page = login(browser, other)
        check("Another member cannot download the private photo", outsider_context.request.get(f"{base}/photos/{photo.pk}/?download=1").status == 404)
        member_page.locator(f'form:has(input[name=loan][value="{first.pk}"]) button[value=request_return]').click()
        inspect(admin_page, f"/loans/{first.pk}/return/", [items[0]], returning=True, missing=True)
        b.refresh_from_db()
        check("Partial return leaves remaining item actually borrowed", b.status == "in_use" and b.loans.filter(returned_at__isnull=True).count() == 1)
        items[0].refresh_from_db()
        check("Missing accessory automatically enters check state", items[0].status == "check")
        member_page.reload()
        member_page.locator(f'form:has(input[name=loan][value="{second.pk}"]) button[value=request_return]').click()
        inspect(admin_page, f"/loans/{second.pk}/return/", [items[1]], returning=True)
        b.refresh_from_db()
        check("Entire booking completes only after all main items return", b.status == "completed")
        member_page.goto(f"{base}/bookings/{booking_id}/")
        member_page.screenshot(path=str(output / "club-record-photos.png"), full_page=True)
        member_page.goto(base + "/statistics/")
        check("Personal statistics are backed by the two real loans", "2" in member_page.locator('.business-stats').inner_text())
        fault = Fault.objects.filter(item=items[0]).get()
        for action, notes in [("repair", "浏览器验收：补齐附件并检查"), ("resolved", "检查完成，恢复借用")]:
            admin_page.goto(f"{base}/faults/{fault.pk}/")
            admin_page.locator('[name="action"]').select_option(action)
            admin_page.locator('[name="notes"]').fill(notes)
            admin_page.get_by_role("button", name="保存并分析预约影响", exact=True).click()
        items[0].refresh_from_db()
        check("Repair history and recovery work through actual administrator forms", items[0].status == "normal")

        member_page.goto(base + "/bookings/new/?kind=flex")
        member_page.locator("#id_purpose").fill("浏览器验收：弹性组合与故障恢复")
        member_page.locator("#id_hours").fill("2")
        member_page.locator("#id_preference").select_option("item")
        member_page.locator('[data-formset="demands"] [data-add-row]').click()
        for index, item in enumerate(items[:2]):
            member_page.locator(f"#id_demands-{index}-category").select_option(str(category.pk))
            member_page.locator(f"#id_demands-{index}-item").select_option(str(item.pk))
            member_page.locator(f"#id_demands-{index}-quantity").fill("1")
        member_page.locator("#id_demands-0-substitute").check()
        member_page.locator('[data-formset="windows"] [data-add-row]').click()
        for index in range(2):
            window_start = start + timedelta(days=3 + index)
            member_page.locator(f"#id_windows-{index}-start").fill(stamp(window_start))
            member_page.locator(f"#id_windows-{index}-end").fill(stamp(window_start + timedelta(hours=5)))
        member_page.get_by_role("button", name="搜索可行方案", exact=True).click()
        expect(member_page.locator(".choice-card").first).to_be_visible()
        check("Dynamic multi-demand and multi-window form produces real recommendations", member_page.locator('.choice-card').count() > 1)
        member_page.screenshot(path=str(output / "club-recommendations.png"), full_page=True)
        member_page.get_by_role("button", name="确认方案并提交", exact=True).first.click()
        member_page.wait_for_url("**/bookings/*/")
        flexible_id = int(member_page.url.rstrip("/").rsplit("/", 1)[1])
        approve(admin_page, flexible_id)
        flexible = Booking.objects.get(pk=flexible_id)
        original_plan = flexible.current_plan_id
        member_page.goto(f"{base}/bookings/{flexible_id}/edit/?kind=flex")
        for index in range(2):
            window_start = start + timedelta(days=6 + index)
            member_page.locator(f"#id_windows-{index}-start").fill(stamp(window_start))
            member_page.locator(f"#id_windows-{index}-end").fill(stamp(window_start + timedelta(hours=5)))
        member_page.get_by_role("button", name="搜索可行方案", exact=True).click()
        member_page.get_by_role("button", name="确认方案并提交", exact=True).first.click()
        member_page.wait_for_url(f"**/bookings/{flexible_id}/")
        check("Proposing adjustment preserves original approved occupancy", Occupancy.objects.filter(plan_id=original_plan, active=True).count() == 2)
        approve(admin_page, flexible_id)
        check("Approval atomically replaces original combination", not Occupancy.objects.filter(plan_id=original_plan, active=True).exists())
        admin_page.goto(f"{base}/faults/new/?item={items[0].pk}&booking={flexible_id}")
        admin_page.locator("#id_description").fill("浏览器验收：物品损坏，测试整组恢复")
        admin_page.get_by_role("button", name="保存提交", exact=True).click()
        admin_page.wait_for_url("**/faults/*/")
        admin_page.locator('[name="action"]').select_option("confirmed")
        admin_page.locator('[name="notes"]').fill("确认损坏，启用替代安排")
        admin_page.get_by_role("button", name="保存并分析预约影响", exact=True).click()
        flexible.refresh_from_db()
        original_queue = flexible.queue_at
        check("Confirmed damage releases all unused combination occupancy", flexible.status == "needs_adjustment" and not Occupancy.objects.filter(plan=flexible.current_plan, active=True).exists())
        member_page.goto(f"{base}/bookings/{flexible_id}/")
        expect(member_page.locator(".choice-card").first).to_be_visible()
        member_page.screenshot(path=str(output / "club-recovery.png"), full_page=True)
        member_page.get_by_role("button", name="确认方案并提交", exact=True).first.click()
        approve(admin_page, flexible_id)
        flexible.refresh_from_db()
        check("Member confirms alternate item before administrator recovery approval", flexible.status == "approved" and flexible.current_plan.lines.filter(item=items[2]).exists())
        check("System-fault recovery preserves effective queue time", flexible.queue_at == original_queue)
        waiting_id = normal(outsider_page, [items[1], items[2]], flexible.current_plan.start, flexible.current_plan.end, wait=True)
        check("Conflicting member explicitly joins waitlist", Booking.objects.get(pk=waiting_id).status == "waitlisted")
        cancel(member_page, flexible_id)
        for _ in range(25):
            if Notice.objects.filter(owner=other, event_key__startswith=f"offer:{waiting_id}:").exists():
                break
            outsider_page.wait_for_timeout(1000)
        check("Independent background worker notifies waiting member after release", Notice.objects.filter(owner=other, event_key__startswith=f"offer:{waiting_id}:").exists())
        outsider_page.goto(base + "/notices/")
        expect(outsider_page.get_by_role("heading", name="有新的可行方案", exact=True)).to_be_visible()

        for path in ["/items/", "/bookings/", "/loans/", "/faults/", "/members/", "/fairness/", "/audits/", "/statistics/", "/tasks/", "/rules/"]:
            response = admin_page.goto(base + path)
            check("Administrator page renders " + path, response.status == 200)
        admin_page.goto(base + "/items/")
        admin_page.screenshot(path=str(output / "club-library.png"), full_page=True)
        mobile_context, mobile_page = login(browser, member, mobile=True)
        for path, screenshot in [("/workspace/", "club-mobile-dashboard.png"), ("/items/", "club-mobile-items.png"), ("/bookings/new/?kind=flex", "club-mobile-reservation.png"), ("/statistics/", "club-mobile-statistics.png")]:
            mobile_page.goto(base + path)
            check("Mobile page has no horizontal overflow " + path, mobile_page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
            mobile_page.screenshot(path=str(output / screenshot), full_page=True)
        browser.close()
    check("No JavaScript exceptions across complete flows", not report["page_errors"])
    check("No HTTP 500 responses across complete flows", not report["http_500"])
    report["passed"] = True
except Exception as error:
    report["error"] = f"{type(error).__name__}: {error}"
    raise
finally:
    cleanup()
    (output / "club-browser-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
