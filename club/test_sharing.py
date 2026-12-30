from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.test import TestCase

from accounts.models import User
from . import services as s
from .jobs import process_jobs
from .models import Booking, Item, Notice, Occupancy, Photo, SharingWindow
from .tests import FixtureMixin, image_file


class PersonalSharingTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.third = User.objects.create_user("visitor", display_name="第三方")
        self.camera = Item.objects.create(owner=self.other, name="个人微单", code="P-1",
            category=self.category, location="活动中心", approval_mode="simple", inspection_mode="simple")
        self.window = SharingWindow.objects.create(item=self.camera, start=self.start, end=self.end)
        self.client.force_login(self.other)

    def listing(self, **extra):
        return {"name": "个人微单", "category": self.category.pk, "location": "活动中心",
                "inspection_mode": "simple", "start_date": self.start.date(), "end_date": self.end.date(),
                "revision": self.camera.version, **extra}

    def test_publish_edit_picture_and_source_filters(self):
        self.assertContains(self.client.get("/sharing/new/"), "共享日期")
        response = self.client.post("/sharing/new/", self.listing(name="便携相机", owner=self.admin.pk,
            approval_mode="simple", picture=image_file(), accessories_text="充电线|1",
            end_date=(self.end + timedelta(days=1)).date()))
        item = Item.objects.get(name="便携相机")
        self.assertRedirects(response, f"/items/{item.pk}/")
        self.assertEqual((item.owner, item.approval_mode, item.sharing_windows.count()), (self.other, "full", 1))
        window = item.sharing_windows.get()
        self.assertEqual(window.start, self.start.replace(hour=0))
        self.assertEqual(window.end, self.start.replace(hour=0) + timedelta(days=2))
        self.assertTrue(item.code.startswith("P-"))
        self.assertEqual(item.accessories.get().name, "充电线")
        self.assertContains(self.client.get("/sharing/"), "便携相机")
        self.assertContains(self.client.get(f"/sharing/{item.pk}/edit/"), "充电线|1")
        self.client.force_login(self.member)
        self.assertContains(self.client.get("/items/?source=personal"), "便携相机")
        self.assertNotContains(self.client.get("/items/?source=club"), "便携相机")
        self.assertContains(self.client.get(f"/items/{item.pk}/"), "选择借用时间")
        response = self.client.get(f"/items/{item.pk}/cover/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b"".join(response.streaming_content))
        self.client.logout()
        self.assertEqual(self.client.get(f"/items/{item.pk}/cover/").status_code, 302)

    def test_invalid_dates_or_invalid_photos_not_saved(self):
        for data in ({"end_date": self.now.date()}, {"end_date": ""}, {"start_date": ""},
                     {"start_date": self.now.date(), "end_date": "9999-12-31"}):
            response = self.client.post("/sharing/new/", self.listing(**data))
            self.assertTrue(response.context["dates"].errors)
        file = image_file()
        file.file.write(b"bad data")
        file.seek(0)
        response = self.client.post("/sharing/new/", self.listing(picture=file))
        self.assertTrue(response.context["form"].errors)
        self.assertEqual(self.other.shared_items.count(), 1)

    def test_legacy_slots_preserved_until_dates_chosen(self):
        second = SharingWindow.objects.create(item=self.camera, start=self.start + timedelta(days=7),
                                              end=self.end + timedelta(days=7))
        path = f"/sharing/{self.camera.pk}/edit/"
        self.assertTrue(self.client.get(path).context["dates"].legacy)
        response = self.client.post(path, self.listing(description="更新说明", start_date="", end_date=""))
        self.assertEqual(response.status_code, 302)
        self.assertCountEqual(self.camera.sharing_windows.all(), [self.window, second])
        self.camera.refresh_from_db()
        self.assertEqual(self.client.post(path, self.listing()).status_code, 302)
        window = self.camera.sharing_windows.get()
        self.assertEqual(window.end - window.start, timedelta(days=1))
        for hour, minute in [(0, 0), (23, 45)]:
            start = self.start.replace(hour=hour, minute=minute)
            self.book(items=[self.camera], start=start, end=start + timedelta(minutes=15))
        with self.assertRaises(s.BusinessError):
            self.book(items=[self.camera], start=window.end, end=window.end + timedelta(minutes=15))

    def test_lender_only_edit_and_toggle(self):
        for actor in [self.member, self.admin]:
            self.client.force_login(actor)
            for action in ("edit", "toggle"):
                response = self.client.post(f"/sharing/{self.camera.pk}/{action}/", self.listing())
                self.assertEqual(response.status_code, 403 if actor == self.admin else 404)
        self.assertEqual(self.client.get(f"/items/{self.camera.pk}/edit/").status_code, 404)
        self.client.force_login(self.other)
        path = f"/sharing/{self.camera.pk}/edit/"
        self.assertEqual(self.client.post(path, self.listing(name="新名称")).status_code, 302)
        self.assertContains(self.client.post(path, self.listing(name="旧版本")), "已更新")
        self.camera.refresh_from_db()
        self.assertEqual(self.camera.name, "新名称")

    def test_no_self_borrow_or_mixed_providers(self):
        for wait in [True, False]:
            with self.assertRaises(s.BusinessError):
                self.book(owner=self.other, items=[self.camera], wait=wait)
            with self.assertRaises(s.BusinessError):
                self.book(items=[self.camera, self.item], wait=wait)
        self.assertEqual(s.search(self.data([self.camera]), borrower_id=self.other.pk), [])
        self.assertNotContains(self.client.get("/bookings/new/"), "P-1")
        self.assertFalse(Booking.objects.exists())

    def test_window_enforced_on_search_submit_and_approval(self):
        before = self.start - timedelta(hours=1)
        after = self.end + timedelta(hours=1)
        data = s.canonical([{"item": self.camera.pk}], [{"start": before, "end": after}], 120)
        choices = s.search(data, borrower_id=self.member.pk)
        self.assertEqual([c["start"] for c in choices], [self.start])
        with self.assertRaises(s.BusinessError):
            self.book(items=[self.camera], start=before)
        b = self.book(items=[self.camera])
        self.window.start += timedelta(minutes=30)
        self.window.save()
        with self.assertRaises(s.BusinessError):
            s.approve(self.other, b.pk)
        self.assertFalse(Occupancy.objects.exists())

    def test_availability_filter_matches_ownership_windows_and_occupancy(self):
        query = {"start": self.start.isoformat(), "end": self.end.isoformat(), "available": "1"}
        self.assertNotContains(self.client.get("/items/", query), self.camera.name)
        self.client.force_login(self.member)
        self.assertContains(self.client.get("/items/", query), self.camera.name)
        self.assertContains(self.client.get("/items/", query), self.item.code)
        outside = {**query, "end": (self.end + timedelta(minutes=30)).isoformat()}
        self.assertNotContains(self.client.get("/items/", outside), self.camera.name)
        s.approve(self.other, self.book(items=[self.camera]).pk)
        self.assertNotContains(self.client.get("/items/", query), self.camera.name)

    def test_multi_item_recommendation_respects_lender_and_partial_returns(self):
        second = Item.objects.create(owner=self.other, code="P-2", name="备用微单",
                                     category=self.category, location="活动中心", inspection_mode="simple")
        SharingWindow.objects.create(item=second, start=self.start, end=self.end)
        data = s.canonical([{"category": self.category.pk, "quantity": 2}], [{"start": self.start, "end": self.end}], 120)
        choices = s.search(data, borrower_id=self.member.pk)
        self.assertEqual({c["items"][0].owner_id for c in choices}, {None, self.other.pk})
        self.assertTrue(all(len({i.owner_id for i in c["items"]}) == 1 for c in choices))
        b = s.approve(self.other, self.book(items=[self.camera, second]).pk)
        self.now = self.start
        checks = {str(i.pk): {"confirmed": True} for i in [self.camera, second]}
        b = s.checkout(self.other, b.pk, b.version, checks)
        b = s.confirm_receipt(self.member, b.pk, b.version)
        s.request_return(self.member, b.loans.get(item=self.camera).pk)
        s.return_item(self.other, b.loans.get(item=self.camera).pk, {"confirmed": True})
        b.refresh_from_db()
        self.assertEqual(b.status, "in_use")
        s.request_return(self.member, b.loans.get(item=second).pk)
        s.return_item(self.other, b.loans.get(item=second).pk, {"confirmed": True})
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")

    def test_lender_only_approval_and_notice(self):
        b = self.book(items=[self.camera])
        self.assertEqual((b.status, b.lender), ("pending", self.other))
        for actor in [self.admin, self.member, self.third]:
            with self.assertRaises(PermissionDenied):
                s.approve(actor, b.pk)
            with self.assertRaises(PermissionDenied):
                s.reject(actor, b.pk, b.version, "不通过")
        with self.assertRaises(s.BusinessError):
            s.approve(None, b.pk, system=True)
        process_jobs()
        self.assertTrue(Notice.objects.filter(owner=self.other, title__contains="借用申请").exists())
        self.assertContains(self.client.get("/sharing/?tab=pending"), b.number)
        path = f"/bookings/{b.pk}/"
        self.assertContains(self.client.get(path), "批准整组方案")
        self.assertEqual(self.client.post(path, {"version": b.version, "action": "reject", "reason": "临时有事"}).status_code, 302)
        b.refresh_from_db()
        self.assertEqual(b.status, "rejected")
        for user in (self.third, self.admin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_personal_booking_cannot_change_provider_or_override_approval(self):
        b = self.book(items=[self.camera])
        with self.assertRaises(s.BusinessError):
            s.submit(self.member, self.data([self.item]), "调整", booking_id=b.pk,
                     selection={"items": [self.item.pk], "start": self.start, "end": self.end})
        s.approve(self.other, b.pk)
        second = self.book(owner=self.third, items=[self.camera], wait=True)
        self.assertEqual(second.status, "waitlisted")

    def test_confirmed_commitment_survives_pause_and_blocks_window_reduction(self):
        b = s.approve(self.other, self.book(items=[self.camera]).pk)
        edit = f"/sharing/{self.camera.pk}/edit/"
        response = self.client.post(edit, self.listing(start_date=self.now.date(), end_date=self.now.date()))
        self.assertContains(response, "必须覆盖已批准")
        response = self.client.post(edit, self.listing(end_date=(self.end + timedelta(days=1)).date()))
        self.assertEqual(response.status_code, 302)
        self.camera.refresh_from_db()
        self.client.post(f"/sharing/{self.camera.pk}/toggle/", {"version": self.camera.version})
        self.client.force_login(self.third)
        self.assertEqual(self.client.get(f"/items/{self.camera.pk}/").status_code, 404)
        self.assertNotContains(self.client.get("/items/"), "个人微单")
        self.assertFalse(s.search(self.data([self.camera]), borrower_id=self.third.pk))
        self.now = self.start - timedelta(minutes=31)
        checks = {str(self.camera.pk): {"confirmed": True}}
        with self.assertRaises(s.BusinessError):
            s.checkout(self.other, b.pk, b.version, checks)
        self.now = self.start
        b = s.checkout(self.other, b.pk, b.version, checks)
        self.assertEqual(b.status, "handover")
        self.assertEqual(s.confirm_receipt(self.member, b.pk, b.version).status, "in_use")

    def test_loan_photos_return_overdue_and_repair_follow_item_owner(self):
        b = s.approve(self.other, self.book(items=[self.camera]).pk)
        self.now = self.start
        checks = {str(self.camera.pk): {"confirmed": True, "photos": [image_file()]}}
        with self.assertRaises(PermissionDenied):
            s.checkout(self.admin, b.pk, b.version, checks)
        b = s.checkout(self.other, b.pk, b.version, checks)
        b = s.confirm_receipt(self.member, b.pk, b.version)
        loan = b.loans.get()
        photo = Photo.objects.get()
        self.now = self.end + timedelta(minutes=5)
        process_jobs()
        self.assertTrue(Notice.objects.filter(owner=self.other, title__contains="逾期").exists())
        self.assertFalse(Notice.objects.filter(owner=self.admin, title__contains="逾期").exists())
        for actor in (self.member, self.third, self.admin):
            with self.assertRaises(PermissionDenied):
                s.return_item(actor, loan.pk, {"confirmed": True})
            self.client.force_login(actor)
            response = self.client.get(f"/photos/{photo.pk}/")
            self.assertEqual(response.status_code, 200 if actor == self.member else 404)
            if response.streaming:
                self.assertTrue(b"".join(response.streaming_content))
        self.client.force_login(self.other)
        s.request_return(self.member, loan.pk)
        b.refresh_from_db()
        self.assertContains(self.client.get("/sharing/?tab=returns"), "办理归还")
        response = self.client.get(f"/photos/{photo.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b"".join(response.streaming_content))
        self.client.post(f"/loans/{loan.pk}/return/", {f"confirmed_{self.camera.pk}": "on", "state": "damaged", "version": b.version})
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")
        fault = self.camera.faults.get()
        self.assertContains(self.client.get(f"/faults/{fault.pk}/"), "出借方处理")
        with self.assertRaises(PermissionDenied):
            s.handle_fault(self.admin, fault.pk, "resolved", "完成")
        s.handle_fault(self.other, fault.pk, "resolved", "已修复")
        self.camera.refresh_from_db()
        self.assertEqual(self.camera.status, "normal")

    def test_waitlist_checks_windows_and_disabled_owner(self):
        self.window.delete()
        b = self.book(items=[self.camera], wait=True)
        for user in (self.admin, self.other):
            self.client.force_login(user)
            self.assertEqual(self.client.get(f"/bookings/{b.pk}/").status_code, 404)
        process_jobs()
        self.assertFalse(Notice.objects.filter(owner=self.member).exists())
        SharingWindow.objects.create(item=self.camera, start=self.start, end=self.end)
        self.other.is_active = False
        self.other.save()
        process_jobs()
        self.assertFalse(Notice.objects.filter(owner=self.member).exists())
        self.other.is_active = True
        self.other.save()
        process_jobs()
        self.assertTrue(Notice.objects.filter(owner=self.member, event_key__startswith=f"offer:{b.pk}:").exists())
        b = s.submit(self.member, self.data([self.camera]), "确认候补", booking_id=b.pk, expected=b.version,
                     selection={"items": [self.camera.pk], "start": self.start, "end": self.end})
        self.assertEqual(b.lender_id, self.other.pk)
        self.assertContains(self.client.get("/sharing/?tab=pending"), b.number)
        s.cancel(self.member, b.pk)
        process_jobs()
        self.assertFalse(Notice.objects.filter(owner=self.other, title__contains="新的借用申请").exists())
        self.assertTrue(Notice.objects.filter(owner=self.other, title__contains="已取消").exists())
