from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from accounts.models import User
from . import services as s, trust, urgent
from .jobs import process_jobs
from .models import Booking, Notice, Occupancy, UrgentRequest
from .tests import FixtureMixin, image_file


class DeadlineTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()

    def test_deadline_then_24h_then_return_one_order(self):
        b = self.checkout(self.approved(items=[self.item, self.ball]))
        self.now = self.end - timedelta(seconds=1)
        process_jobs()
        self.assertEqual(trust.score(self.member.pk), 100)
        self.now = self.end
        for _ in range(2):
            process_jobs()
        self.assertEqual(trust.score(self.member.pk), 95)
        self.assertEqual(b.trust_entries.count(), 1)
        s.return_item(self.admin, b.loans.get(item=self.ball).pk)
        self.now += timedelta(hours=24)
        process_jobs()
        self.assertEqual(trust.score(self.member.pk), 95)
        self.now += timedelta(seconds=1)
        for _ in range(2):
            process_jobs()
        self.assertEqual(trust.score(self.member.pk), 90)
        s.return_item(self.admin, b.loans.get(item=self.item).pk)
        process_jobs()
        self.assertEqual(list(b.trust_entries.values_list("delta", flat=True)), [-5, -5])
        self.assertEqual(trust.score(self.member.pk), 90)

    def test_loss_replaces_overdue_charge(self):
        b = self.checkout(self.approved())
        self.now = self.end + timedelta(minutes=10)
        process_jobs()
        with s.business_transaction():
            trust.manage(self.admin, self.member, "loss", "确认丢失", booking_id=b.pk)
        process_jobs()
        self.assertEqual(trust.score(self.member.pk), 70)

    def test_awaiting_inspection_not_late(self):
        b = self.checkout(self.approved())
        b.loans.update(return_requested_at=self.now)
        self.now = self.end + timedelta(days=2)
        process_jobs()
        self.assertFalse(b.trust_entries.exists())

    def test_missed_worker_catches_up_but_does_not_repeat(self):
        b = self.checkout(self.approved())
        self.now = self.end + timedelta(days=2)
        process_jobs()
        process_jobs()
        s.return_item(self.admin, b.loans.get().pk)
        self.assertEqual(b.trust_entries.get().delta, -10)


class UrgentTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.third = User.objects.create_user("third", display_name="成员丙")
        self.old = self.approved()
        self.ticket = urgent.submit(self.other, self.item.pk, self.start, self.end, "紧急校庆摄影")
        self.path = f"/urgent/{self.ticket.pk}/"

    def negotiate(self):
        urgent.act(self.admin, self.ticket.pk, "negotiate", "校庆摄影，能否让出？")

    def test_authorization_consent_and_standard_loan(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.negotiate()
        process_jobs()
        notice = Notice.objects.get(owner=self.member, title="请协商是否让出预约")
        self.assertEqual(notice.url, self.path)
        self.assertIn("校庆摄影，能否让出", notice.body)
        self.assertNotContains(self.client.get(self.path), self.ticket.reason)
        with self.assertRaises(s.BusinessError):
            urgent.act(self.admin, self.ticket.pk, "approve")
        for user in (self.third, self.other, self.admin):
            with self.assertRaises(PermissionDenied):
                urgent.act(user, self.ticket.pk, "accept")
        urgent.act(self.member, self.ticket.pk, "accept")
        self.old.refresh_from_db()
        self.assertEqual(self.old.status, "approved")
        with self.assertRaises(PermissionDenied):
            urgent.act(self.other, self.ticket.pk, "approve")
        urgent.act(self.admin, self.ticket.pk, "approve")
        self.ticket.refresh_from_db()
        self.old.refresh_from_db()
        self.assertEqual(self.old.status, "cancelled")
        b = self.ticket.booking
        self.assertEqual((b.owner, b.status), (self.other, "approved"))
        self.assertEqual(Occupancy.objects.get(active=True).plan, b.current_plan)
        self.assertFalse(self.old.trust_entries.exists())
        with self.assertRaises(s.BusinessError):
            urgent.act(self.admin, self.ticket.pk, "approve")
        b = self.checkout(b)
        s.return_item(self.admin, b.loans.get().pk)
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")

    def test_no_conflict_bad_files_duplicates_unavailable_and_personal(self):
        for user, item, files in [(self.member, self.item, []), (self.other, self.second, []),
                                  (self.other, self.item, []),
                                  (self.third, self.item, [SimpleUploadedFile("x.jpg", b"fake")])]:
            with self.assertRaises(s.BusinessError):
                urgent.submit(user, item.pk, self.start, self.end, "测试", files)
        self.item.owner = self.member
        self.item.save()
        with self.assertRaises(s.BusinessError):
            urgent.submit(self.third, self.item.pk, self.start, self.end, "测试")
        self.assertEqual(UrgentRequest.objects.count(), 1)

    def test_private_evidence(self):
        t = urgent.submit(self.third, self.item.pk, self.start, self.end, "校赛", [image_file()])
        urgent.act(self.admin, t.pk, "negotiate", "校赛能否协调？")
        path = f"/urgent/evidence/{t.evidence.get().pk}/"
        for user in (self.admin, self.third):
            self.client.force_login(user)
            response = self.client.get(path)
            self.assertTrue(b"".join(response.streaming_content))
        for user in (self.member, self.other):
            self.client.force_login(user)
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_same_waitlist_converted_to_ordinary_booking(self):
        waiting = self.book(owner=self.other, wait=True)
        self.negotiate()
        urgent.act(self.member, self.ticket.pk, "accept")
        urgent.act(self.admin, self.ticket.pk, "approve")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.booking_id, waiting.pk)
        self.assertEqual(self.ticket.booking.status, "approved")

    def test_withdraw_and_time_expiry(self):
        self.negotiate()
        urgent.act(self.other, self.ticket.pk, "withdraw")
        again = urgent.submit(self.other, self.item.pk, self.start, self.end, "校庆拍摄")
        self.now = self.start + timedelta(minutes=1)
        process_jobs()
        again.refresh_from_db()
        self.assertEqual(again.status, "expired")
        self.assertEqual(Booking.objects.get().status, "approved")

    def test_refusal_keeps_original(self):
        self.negotiate()
        urgent.act(self.member, self.ticket.pk, "decline")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, "rejected")
        self.assertTrue(Occupancy.objects.get(plan=self.old.current_plan).active)
        self.assertEqual(Booking.objects.count(), 1)
        process_jobs()
        self.assertFalse(Notice.objects.filter(title="请协商是否让出预约").exists())

    def test_admin_rejects_without_contact(self):
        urgent.act(self.admin, self.ticket.pk, "reject", "非紧急事项")
        process_jobs()
        self.assertTrue(Notice.objects.filter(owner=self.other, body__contains="非紧急事项").exists())
        self.assertTrue(Occupancy.objects.get(plan=self.old.current_plan).active)

    def test_multiple_plans_require_all_consents(self):
        second = self.book(owner=self.third, start=self.end, end=self.end + timedelta(hours=1))
        t = urgent.submit(self.other, self.item.pk, self.start, self.end + timedelta(minutes=15), "活动")
        urgent.act(self.admin, t.pk, "negotiate", "申请协调")
        urgent.act(self.member, t.pk, "accept")
        with self.assertRaises(s.BusinessError):
            urgent.act(self.admin, t.pk, "approve")
        urgent.act(self.third, t.pk, "accept")
        urgent.act(self.admin, t.pk, "approve")
        second.refresh_from_db()
        self.assertEqual(second.status, "cancelled")
        self.assertEqual(Booking.objects.filter(status="cancelled").count(), 2)
        self.assertEqual(Occupancy.objects.filter(active=True).count(), 1)
        process_jobs()
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, "expired")

    def test_new_reservation_does_not_inherit_previous_consent(self):
        self.negotiate()
        urgent.act(self.member, self.ticket.pk, "accept")
        s.cancel(self.member, self.old.pk)
        new = self.approved(owner=self.third)
        urgent.act(self.admin, self.ticket.pk, "approve")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, "expired")
        self.assertEqual(Occupancy.objects.get(active=True).plan, new.current_plan)

    def test_final_approval_failure_rolls_back_everything(self):
        self.negotiate()
        urgent.act(self.member, self.ticket.pk, "accept")
        with patch("club.services.approve", side_effect=s.BusinessError("审批失败")):
            with self.assertRaises(s.BusinessError):
                urgent.act(self.admin, self.ticket.pk, "approve")
        self.assertEqual(Booking.objects.get().status, "approved")
        self.assertTrue(Occupancy.objects.get().active)
        self.ticket.refresh_from_db()
        self.assertTrue(self.ticket.ready)

    def test_collection_before_final_approval_cancels_negotiation(self):
        self.negotiate()
        urgent.act(self.member, self.ticket.pk, "accept")
        self.now = self.start - timedelta(minutes=5)
        s.checkout(self.admin, self.old.pk, self.old.version)
        urgent.act(self.admin, self.ticket.pk, "approve")
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.status, "expired")
        self.assertTrue(Occupancy.objects.get().active)
