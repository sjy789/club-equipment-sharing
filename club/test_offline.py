from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connection, connections
from django.test import TestCase, TransactionTestCase

from . import services as s, trust
from .jobs import process_jobs
from .models import Booking, Loan, Notice, Occupancy, TrustEntry
from .tests import FixtureMixin


class OfflineClubTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.client.force_login(self.member)

    def catalog(self, day=None):
        return self.client.get("/items/", {"date": (day or self.start).date(), "q": self.item.code})

    def test_quarters_and_pending_calendar(self):
        self.assertEqual(s.rule().slot_minutes, 15)
        self.assertContains(self.catalog(), "暂无预约")
        start = self.start + timedelta(minutes=15)
        end = start + timedelta(minutes=45)
        result = self.client.post("/bookings/new/", {
            "items": [self.item.pk], "start": start.strftime("%Y-%m-%dT%H:%M"),
            "end": end.strftime("%Y-%m-%dT%H:%M"), "purpose": "社团外拍",
        })
        b = Booking.objects.get()
        self.assertRedirects(result, f"/bookings/{b.pk}/")
        self.assertEqual(b.duration_minutes, 45)
        self.client.force_login(self.other)
        catalog = self.catalog()
        self.assertContains(catalog, "部分已预约")
        self.assertContains(catalog, "10:15–11:00")
        self.assertNotContains(catalog, self.member.name)
        detail = self.client.get(f"/items/{self.item.pk}/")
        self.assertContains(detail, "10:15")
        self.assertNotContains(detail, b.purpose)
        query = {"start": start.isoformat(), "end": end.isoformat(), "available": "1"}
        self.assertNotContains(self.client.get("/items/", query), self.item.code)
        self.assertFalse(s.search(self.data(start=start, end=end)))
        with self.assertRaises(s.BusinessError):
            self.book(owner=self.other, start=start, end=end)
        adjacent = self.book(owner=self.other, start=self.start, end=start)
        self.assertEqual(adjacent.duration_minutes, 15)
        self.assertContains(self.catalog(), "10:00–11:00")
        s.reject(self.admin, b.pk, b.version, "活动取消")
        self.assertContains(self.catalog(), "10:00–10:15")
        self.assertTrue(s.available(self.item, start, end))
        s.cancel(self.other, adjacent.pk)
        self.assertContains(self.catalog(), "暂无预约")

    def test_cross_day_full_partial_and_edited_periods(self):
        midnight = self.start.replace(hour=0)
        limit = midnight + timedelta(days=1)
        b = self.book(start=midnight - timedelta(minutes=15), end=self.start)
        self.book(owner=self.other, start=self.start, end=limit)
        self.assertContains(self.catalog(), "当日已约满")
        self.assertContains(self.catalog(), "00:00–24:00")
        self.assertContains(self.catalog(limit), "暂无预约")
        self.assertContains(self.catalog(self.now), "23:45–24:00")
        s.submit(self.member, self.data([self.ball]), "更换物品", booking_id=b.pk, expected=b.version,
                 selection={"items": [self.ball.pk], "start": self.start, "end": self.end})
        self.assertContains(self.catalog(), "10:00–24:00")
        self.assertFalse(s.available(self.ball, self.start, self.end))

    def test_manager_only_offline_handoff_notices_and_idempotence(self):
        b = self.approved()
        self.now = self.start
        self.client.force_login(self.member)
        detail = f"/bookings/{b.pk}/"
        pickup = detail + "checkout/"
        self.assertEqual(self.client.post(pickup, {"version": b.version}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(pickup), detail)
        self.assertContains(self.client.get(detail), "确认借出")
        self.assertRedirects(self.client.post(pickup, {"version": b.version}), detail)
        self.client.post(pickup, {"version": b.version})
        b.refresh_from_db()
        self.assertEqual(b.status, "in_use")
        self.assertEqual(b.received_at, self.now)
        loan = b.loans.get()
        self.assertFalse(loan.inspections.exists())
        self.assertContains(self.client.get("/loans/"), "确认归还")
        self.assertContains(self.catalog(), "已借出")
        process_jobs()
        message = Notice.objects.get(owner=self.member, title="物品已借出")
        self.assertIn("相机", message.body)
        self.assertIn("12:00", message.body)
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get(detail), "确认整组收货")
        self.assertNotContains(self.client.get(detail), "申请归还这件物品")
        with self.assertRaises(s.BusinessError):
            s.request_return(self.member, loan.pk)
        returned = f"/loans/{loan.pk}/return/"
        self.assertEqual(self.client.post(returned, {"version": b.version}).status_code, 403)
        self.client.force_login(self.admin)
        self.client.post(returned, {"version": b.version - 1})
        self.assertTrue(Loan.objects.filter(returned_at=None).exists())
        for _ in range(2):
            self.assertRedirects(self.client.post(returned, {"version": b.version}), detail)
            process_jobs()
        self.assertFalse(Occupancy.objects.filter(active=True).exists())
        self.assertContains(self.catalog(), "暂无预约")
        self.assertEqual(TrustEntry.objects.count(), 1)
        message = Notice.objects.get(owner=self.member, title="归还已确认")
        self.assertIn("已按时归还", message.body)
        self.assertIn("当前信用分 100 分", message.body)

    def test_overdue_then_late_return(self):
        b = self.approved()
        self.now = self.start
        b = s.checkout(self.admin, b.pk, b.version)
        self.now = self.end + timedelta(minutes=1)
        process_jobs()
        self.client.force_login(self.member)
        self.assertContains(self.catalog(), "逾期未还")
        reminder = Notice.objects.get(owner=self.member, title__contains="尽快归还")
        self.assertIn("相机", reminder.body)
        self.assertIn("信用分 100", reminder.body)
        loan = s.return_item(self.admin, b.loans.get().pk, expected=b.version)
        process_jobs()
        reminder.refresh_from_db()
        self.assertIsNotNone(reminder.read_at)
        self.assertEqual(trust.score(self.member.pk), 95)
        msg = Notice.objects.get(event_key=f"return:{loan.pk}")
        self.assertIn("已逾期归还", msg.body)
        self.assertIn("信用分 95", msg.body)
        self.assertNotIn("尽快", msg.body)

    def test_multi_item_release_and_score(self):
        b = self.approved(items=[self.item, self.ball])
        self.now = self.start
        s.checkout(self.admin, b.pk, b.version)
        s.return_item(self.admin, b.loans.get(item=self.item).pk)
        self.assertFalse(TrustEntry.objects.exists())
        self.assertTrue(s.available(self.item, self.start, self.end))
        self.assertFalse(s.available(self.ball, self.start, self.end))
        self.now = self.end + timedelta(days=1, minutes=1)
        s.return_item(self.admin, b.loans.get(item=self.ball).pk)
        self.assertEqual(TrustEntry.objects.get().score, 90)
        self.assertEqual(Booking.objects.get().status, "completed")


class PendingConcurrencyTests(FixtureMixin, TransactionTestCase):
    def test_submissions_cannot_both_hold_the_same_item(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL row locks required")
        self.fixture()
        barrier = Barrier(2)

        def submit(user):
            try:
                barrier.wait(timeout=10)
                self.book(owner=user)
                return True
            except s.BusinessError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(submit, [self.member, self.other])), 1)
        self.assertEqual(Booking.objects.filter(status="pending").count(), 1)
