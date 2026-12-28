"""Regression tests for exceptional custody and reservation transitions."""
from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TestCase

from accounts.models import User
from . import services as s, trust
from .jobs import process_jobs
from .models import Fault, Item, Notice, Occupancy, Photo, SharingWindow
from .tests import FixtureMixin, image_file


class ExceptionalFlows(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.client.force_login(self.admin)

    def personal(self, code="P-CAM", hours=None):
        item = Item.objects.create(code=code, owner=self.other, name="相机", category=self.category,
                                   location="社团室", inspection_mode="simple", max_loan_hours=hours)
        SharingWindow.objects.create(item=item, start=self.start, end=self.end)
        return item

    def deliver(self, received=True):
        item = self.personal()
        b = s.approve(self.other, self.book(items=[item]).pk)
        self.now = self.start
        # Simulated next-day handover starts a fresh login session.
        self.client.force_login(self.admin)
        b = s.checkout(self.other, b.pk, b.version, {str(item.pk): {"confirmed": True, "photos": [image_file()]}})
        return s.confirm_receipt(self.member, b.pk, b.version) if received else b

    def test_disable_lender_assigns_only_one_order_and_revokes_access_at_completion(self):
        b = self.deliver()
        url = f"/bookings/{b.pk}/"
        photo = f"/photos/{Photo.objects.get().pk}/"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(photo).status_code, 404)
        self.client.post("/members/", {"id": self.other.pk, "action": "disable"})
        b.refresh_from_db()
        self.assertEqual(b.custodian, self.admin)
        self.assertFalse(b.lender.is_active)
        self.assertContains(self.client.get(url), "已接手本单")
        self.assertEqual(self.client.get(photo).status_code, 200)
        self.assertEqual(self.client.get(url + "checkout/").status_code, 403)
        loan = b.loans.get()
        s.request_return(self.member, loan.pk)
        b.refresh_from_db()
        process_jobs()
        self.assertTrue(Notice.objects.filter(owner=self.admin, title="请验收归还物品").exists())
        result = self.client.post(f"/loans/{loan.pk}/return/",
                                  {"version": b.version, f"confirmed_{loan.item_id}": "on"})
        self.assertRedirects(result, "/loans/")
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(photo).status_code, 404)
        self.assertTrue(b.timeline.filter(action="管理员接手本单交接").exists())

    def test_unreachable_owner_borrower_requests_mediated_return(self):
        b = self.deliver()
        url = f"/bookings/{b.pk}/"
        self.client.force_login(self.member)
        self.client.post(url, {"action": "help", "version": b.version, "reason": "多次联系无回复"})
        self.assertEqual(self.client.get("/loans/?status=help").status_code, 403)
        b.refresh_from_db()
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/loans/?status=help"), "多次联系无回复")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertRedirects(self.client.post("/loans/", {"booking": b.pk, "version": b.version,
                                                        "reason": "现场核对，社团室代收"}), url)
        with self.assertRaises(s.BusinessError):
            s.accept_help(self.admin, b.pk, b.version, "重复")
        loan = b.loans.get()
        with self.assertRaises(s.BusinessError):
            s.return_item(self.admin, loan.pk, {"confirmed": True})
        s.request_return(self.member, loan.pk)
        s.return_item(self.admin, loan.pk, {"confirmed": True})
        process_jobs()
        self.assertFalse(Notice.objects.filter(title="有交接协助申请").exists())
        self.assertTrue(Notice.objects.filter(owner=self.other, title="受托管理员已验收").exists())

    def test_undelivered_order_releases_after_both_confirmations_only(self):
        b = self.deliver(received=False)
        self.client.post("/members/", {"id": self.other.pk, "action": "disable"})
        b.refresh_from_db()
        with self.assertRaises(s.BusinessError):
            s.failed_handover(self.admin, b.pk, b.version)
        self.assertTrue(Occupancy.objects.filter(active=True).exists())
        b = s.failed_handover(self.member, b.pk, b.version, "未收到")
        b = s.failed_handover(self.admin, b.pk, b.version)
        self.assertEqual(b.status, "cancelled")
        self.assertFalse(Occupancy.objects.filter(active=True).exists())
        self.assertFalse(b.trust_entries.exists())

    def test_disable_releases_unused_reservation_but_protects_open_borrower(self):
        b = s.approve(self.other, self.book(items=[self.personal()]).pk)
        self.client.post("/members/", {"id": self.other.pk, "action": "disable"})
        b.refresh_from_db()
        self.assertEqual(b.status, "cancelled")
        self.assertFalse(Occupancy.objects.filter(active=True).exists())
        self.checkout(self.approved(items=[self.ball]))
        self.client.force_login(self.admin)
        result = self.client.post("/members/", {"id": self.member.pk, "action": "disable"})
        self.assertContains(result, "先核实交接")
        self.member.refresh_from_db()
        self.assertTrue(self.member.is_active)

    def test_partial_loss_does_not_close_other_loans_or_settle_twice(self):
        b = self.checkout(self.approved(items=[self.item, self.ball]))
        self.client.force_login(self.admin)
        data = {"member": self.member.pk, "booking": b.number, "kind": "loss", "reason": "核实记录",
                "nonce": self.client.get("/trust/").context["nonce"], "action": "manage"}
        for code in ["", "UNKNOWN", self.item.code + ",UNKNOWN"]:
            self.client.post("/trust/", {**data, "codes": code})
            self.assertFalse(b.trust_entries.exists())
            self.assertEqual(b.loans.filter(returned_at=None).count(), 2)
        for _ in range(2):
            self.client.post("/trust/", {**data, "codes": self.item.code})
        b.refresh_from_db()
        self.assertEqual(b.status, "in_use")
        self.assertTrue(b.loans.get(item=self.item).lost)
        self.assertEqual(Occupancy.objects.filter(active=True).get().item, self.ball)
        self.assertEqual(Item.objects.get(pk=self.item.pk).status, "lost")
        self.assertContains(self.client.get("/loans/?status=lost"), "丢失已结案")
        self.assertNotContains(self.client.get("/loans/?status=returned"), self.item.code)
        loan = b.loans.get(item=self.ball)
        s.request_return(self.member, loan.pk)
        s.return_item(self.admin, loan.pk, {"confirmed": True})
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")
        self.assertEqual(b.trust_entries.get().delta, -30)
        s.handle_fault(self.admin, Fault.objects.get(item=self.item).pk, "resolved", "已找回并检查")
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "normal")

    def test_no_self_approval_including_batch_and_simple(self):
        with self.assertRaises(s.BusinessError):
            self.book(owner=self.admin, items=[self.ball])
        second = User.objects.create_user("manager-b", role="manager")
        self.ball.approval_mode = "simple"
        self.ball.save()
        b = self.book(owner=self.admin, items=[self.ball])
        self.assertEqual(b.status, "pending")
        self.assertNotContains(self.client.get(f"/bookings/{b.pk}/"), "批准整组方案")
        with self.assertRaises(s.BusinessError):
            s.approve(self.admin, b.pk)
        with self.assertRaises(s.BusinessError):
            s.reject(self.admin, b.pk, b.version, "拒绝")
        s.fair_allocate(self.admin)
        b.refresh_from_db()
        self.assertEqual(b.status, "pending")
        self.assertEqual(s.approve(second, b.pk).status, "approved")

    def test_handover_timeout_is_idempotent_and_distinct_from_overdue(self):
        b = self.deliver(received=False)
        self.now = self.end + timedelta(days=1)
        process_jobs()
        process_jobs()
        self.assertEqual(Notice.objects.filter(event_key__startswith="handover-late:").count(), 2)
        self.assertFalse(Notice.objects.filter(title="请确认收货").exists())
        self.assertTrue(Occupancy.objects.filter(active=True).exists())
        self.assertFalse(b.is_overdue)
        self.assertFalse(b.trust_entries.exists())
        self.client.force_login(self.other)
        self.assertContains(self.client.get("/loans/?status=handover_late"), "交接超时")

    def test_old_return_request_is_not_delivered_after_resubmission(self):
        b = self.checkout(self.approved(items=[self.ball]))
        loan = b.loans.get()
        s.request_return(self.member, loan.pk)
        b.refresh_from_db()
        s.decline_return(self.admin, loan.pk, b.version, "实物未到")
        self.now += timedelta(minutes=1)
        s.request_return(self.member, loan.pk)
        process_jobs()
        self.assertEqual(Notice.objects.filter(title="请验收归还物品").count(), 1)
        self.assertFalse(Notice.objects.filter(title__in=["请重新办理归还", "请确认收货"]).exists())

    def test_delivered_prompt_is_closed_when_user_finishes(self):
        b = self.deliver(received=False)
        process_jobs()
        prompt = Notice.objects.get(title="请确认收货")
        s.confirm_receipt(self.member, b.pk, b.version)
        prompt.refresh_from_db()
        self.assertTrue(prompt.read_at)
        self.assertIn("已处理", prompt.title)

    def test_pause_and_resume_do_not_clear_damage(self):
        url = f"/items/{self.ball.pk}/edit/"
        for enabled in (False, True, False, True):
            record = {"code": self.ball.code, "name": self.ball.name, "location": self.ball.location,
                      "category": self.sports.pk, "status": self.ball.status, "inspection_mode": "simple",
                      "approval_mode": "full", "revision": self.ball.version}
            if enabled:
                record["bookable"] = "on"
            self.assertEqual(self.client.post(url, record).status_code, 302)
            self.ball.refresh_from_db()
            self.assertEqual(s.available(self.ball, self.start, self.end), enabled and self.ball.status == "normal")
            if enabled and self.ball.status == "normal":
                s.set_item_state(self.admin, self.ball, "damaged", "破损")
        self.assertEqual(self.ball.status, "damaged")

    def test_fault_waitlist_returns_to_review_with_original_queue_time(self):
        b = self.approved(items=[self.ball])
        first = b.queue_at
        f = s.report_fault(self.admin, self.ball.pk, "故障", b.pk)
        s.handle_fault(self.admin, f.pk, "confirmed", "维修")
        self.now += timedelta(minutes=30)
        b = s.submit(self.member, self.data([self.ball]), "候补", wait=True, booking_id=b.pk)
        s.handle_fault(self.admin, f.pk, "resolved", "已修复")
        b = s.submit(self.member, self.data([self.ball]), "候补", booking_id=b.pk,
                     selection={"items": [self.ball.pk], "start": self.start, "end": self.end})
        self.assertEqual((b.status, b.queue_at), ("pending", first))
        s.approve(self.admin, b.pk)
        self.assertEqual(Occupancy.objects.filter(active=True).count(), 1)

    def test_edit_rejection_and_original_pickup_restore_plan(self):
        b = self.approved(items=[self.ball])
        original = b.fingerprint
        start, end = self.start + timedelta(days=1), self.end + timedelta(days=1, hours=1)
        for decision in ("reject", "pickup"):
            b = s.submit(self.member, self.data([self.ball], start, end), "调整", booking_id=b.pk,
                         selection={"items": [self.ball.pk], "start": start, "end": end})
            if decision == "reject":
                s.reject(self.admin, b.pk, b.version, "使用原方案")
            else:
                self.checkout(b)
            b.refresh_from_db()
            self.assertEqual((b.duration_minutes, b.fingerprint, b.purpose), (120, original, "社团活动"))
            self.assertIsNone(b.proposed_plan_id)
            self.assertFalse(b.plans.filter(status="draft").exists())

    def test_substitute_follows_selected_limits_and_respects_horizon(self):
        short, long = self.personal(hours=1), self.personal("P-LONG", hours=3)
        short.substitutes.add(long)
        data = self.data([short], substitute=True)
        b = s.submit(self.member, data, "拍摄", selection={"items": [long.pk], "start": self.start, "end": self.end})
        self.assertEqual(s.approve(self.other, b.pk).current_plan.lines.get().item, long)
        future = SharingWindow.objects.create(item=long, start=self.start + timedelta(weeks=12),
                                              end=self.end + timedelta(weeks=12))
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get(f"/items/{long.pk}/"), f"slot={future.pk}")

    def test_fault_form_links_current_loan_and_validates_prior_loan(self):
        b = self.checkout(self.approved(items=[self.ball]))
        self.client.force_login(self.member)
        data = {"item": self.ball.pk, "description": "破损"}
        self.assertEqual(self.client.post("/faults/new/", data).status_code, 302)
        self.assertEqual(Fault.objects.get().booking, b)
        loan = b.loans.get()
        s.request_return(self.member, loan.pk)
        s.return_item(self.admin, loan.pk, {"confirmed": True})
        result = self.client.post("/faults/new/", data)
        self.assertContains(result, "请为历史借用选择关联预约")
        self.assertContains(result, b.number)
        self.assertNotContains(result, "Booking object")

    def test_legacy_orders_reconciled_once_without_new_custody_or_score(self):
        repair = import_module("club.migrations.0008_exception_handling").reconcile_orders
        pending = self.book(items=[self.ball])
        pending.status = "waitlisted"
        pending.save()
        b = self.approved()
        b.duration_minutes = 180
        b.save()
        for _ in range(2):
            repair(apps, SimpleNamespace(connection=connection))
        pending.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(pending.status, "pending")
        self.assertEqual(b.duration_minutes, 120)
        self.assertEqual(b.timeline.filter(action="修复历史预约状态").count(), 1)
        self.assertFalse(b.loans.exists())
        self.assertFalse(b.trust_entries.exists())
