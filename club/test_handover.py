import io
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import urlsplit

from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import TestCase
from PIL import Image

from . import services as s, trust
from .jobs import schedule
from .models import Booking, Item, Loan, Occupancy, TrustEntry
from .tests import FixtureMixin, image_file

try:
    import zxingcpp
except ImportError:
    zxingcpp = None


class HandoverTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.client.force_login(self.member)

    def adjust(self, delta, key="demo"):
        with s.business_transaction():
            trust.manage(self.admin, self.member, "manual", "调整测试", delta=delta, token=key)

    def test_two_parties_and_return_rejection(self):
        b = self.approved(items=[self.ball])
        self.now = self.start
        b = s.checkout(self.admin, b.pk, b.version, {str(self.ball.pk): {"confirmed": True}})
        loan = b.loans.get()
        self.assertEqual(b.status, "handover")
        self.assertTrue(Occupancy.objects.filter(active=True).exists())
        with self.assertRaises(PermissionDenied):
            s.confirm_receipt(self.admin, b.pk, b.version)
        with self.assertRaises(s.BusinessError):
            s.request_return(self.member, loan.pk)
        with self.assertRaises(s.BusinessError):
            s.return_item(self.admin, loan.pk, {"confirmed": True})
        b = s.confirm_receipt(self.member, b.pk, b.version, "核实", [image_file()])
        self.assertEqual(b.received_at, self.now)
        self.assertEqual(loan.inspections.get(phase="receipt").photos.count(), 1)
        with self.assertRaises(s.BusinessError):
            s.return_item(self.admin, loan.pk, {"confirmed": True})
        with self.assertRaises(PermissionDenied):
            s.request_return(self.other, loan.pk)
        s.request_return(self.member, loan.pk, "送还", [image_file()])
        s.request_return(self.member, loan.pk)
        b.refresh_from_db()
        self.assertEqual(loan.inspections.filter(phase="request").count(), 1)
        with self.assertRaises(PermissionDenied):
            s.decline_return(self.member, loan.pk, b.version, "未收到")
        s.decline_return(self.admin, loan.pk, b.version, "未收到")
        with self.assertRaises(s.BusinessError):
            s.return_item(self.admin, loan.pk, {"confirmed": True})
        self.now = self.end + timedelta(minutes=5)
        s.request_return(self.member, loan.pk)
        s.return_item(self.admin, loan.pk, {"confirmed": True})
        s.return_item(self.admin, loan.pk, {})
        self.assertEqual(TrustEntry.objects.get().score, 95)
        self.assertFalse(Occupancy.objects.filter(active=True).exists())

    def test_failed_handover_does_not_release_items_until_both_agree(self):
        b = self.approved(items=[self.ball])
        self.now = self.start
        b = s.checkout(self.admin, b.pk, b.version, {str(self.ball.pk): {"confirmed": True}})
        with self.assertRaises(s.BusinessError):
            s.failed_handover(self.admin, b.pk, b.version)
        b = s.failed_handover(self.member, b.pk, b.version, "尺寸不符")
        self.assertTrue(Occupancy.objects.filter(active=True).exists())
        with self.assertRaises(PermissionDenied):
            s.failed_handover(self.member, b.pk, b.version)
        b = s.failed_handover(self.admin, b.pk, b.version)
        self.assertEqual(b.status, "cancelled")
        self.assertFalse(Occupancy.objects.filter(active=True).exists())
        self.assertFalse(Loan.objects.filter(returned_at=None).exists())
        self.assertFalse(TrustEntry.objects.exists())
        self.client.force_login(self.member)
        self.assertContains(self.client.get("/loans/"), "交接已撤销")
        self.assertEqual(self.client.get("/statistics/").context["total_count"], 0)

    def test_order_settled_once_and_waiting_for_inspection_does_not_cost_points(self):
        self.adjust(-16)
        b = self.checkout(self.approved(items=[self.item, self.second]))
        first, second = list(b.loans.all())
        s.request_return(self.member, first.pk)
        s.return_item(self.admin, first.pk, self.payload(first.snapshot))
        self.assertFalse(b.trust_entries.exists())
        self.now = self.end
        s.request_return(self.member, second.pk)
        self.now += timedelta(days=2)
        self.assertFalse(b.is_overdue)
        self.assertFalse(Loan.objects.get(pk=second.pk).is_overdue)
        s.return_item(self.admin, second.pk, self.payload(second.snapshot))
        self.assertEqual(b.trust_entries.get().delta, 1)
        self.assertEqual(trust.score(self.member.pk), 85)

    def test_over_24_hours_and_verified_incident(self):
        b = self.checkout(self.approved())
        loan = b.loans.get()
        self.now = self.end + timedelta(days=1, minutes=1)
        s.request_return(self.member, loan.pk)
        s.return_item(self.admin, loan.pk, {**self.payload(loan.snapshot), "state": "damaged"})
        self.assertEqual(trust.score(self.member.pk), 90)
        with s.business_transaction():
            trust.manage(self.admin, self.member, "damage", "损坏已核实", booking_id=b.pk)
            with self.assertRaises(s.BusinessError):
                trust.manage(self.admin, self.member, "loss", "不可重复", booking_id=b.pk)
        self.assertEqual(trust.score(self.member.pk), 75)

    def test_no_show_requires_manual_confirmation_and_appeal_restores_only_once(self):
        b = self.approved()
        self.now = self.end
        schedule()
        b.refresh_from_db()
        self.assertEqual(b.status, "expired")
        self.assertFalse(TrustEntry.objects.exists())
        self.client.force_login(self.admin)
        page = self.client.get("/trust/")
        self.assertContains(page, "管理员登记")
        data = {"action": "manage", "kind": "no_show", "member": self.member.pk,
                "booking": b.number, "reason": "核实未到场", "nonce": page.context["nonce"]}
        self.client.post("/trust/", data)
        self.client.post("/trust/", data)
        entry = TrustEntry.objects.get()
        self.assertEqual(entry.score, 97)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post("/trust/", data).status_code, 403)
        data = {"action": "appeal", "entry": entry.pk, "reason": "已提前协商"}
        self.client.post("/trust/", data)
        self.assertContains(self.client.get("/trust/"), "等待管理员处理")
        data.update(action="restore", reason="有沟通记录")
        self.assertEqual(self.client.post("/trust/", data).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/trust/"), "已提前协商")
        self.client.post("/trust/", data)
        self.client.post("/trust/", data)
        self.assertEqual(TrustEntry.objects.count(), 2)
        self.assertEqual(trust.score(self.member.pk), 100)

    def test_manual_only_and_limits_include_waitlist_and_batch(self):
        self.adjust(-26)
        self.ball.approval_mode = "simple"
        self.ball.save()
        with self.assertRaises(s.BusinessError):
            self.book(items=[self.item, self.ball], wait=True)
        b = self.book(items=[self.ball])
        self.assertEqual(b.status, "pending")
        s.fair_allocate(self.admin)
        b.refresh_from_db()
        self.assertEqual(b.status, "pending")
        self.assertEqual(s.approve(self.admin, b.pk).status, "approved")
        self.adjust(-15, "drop")
        with self.assertRaises(s.BusinessError):
            self.book()
        self.assertFalse(s.search(self.data(), borrower_id=self.member.pk))
        self.assertEqual([trust.limit(x) for x in (0, 59, 60, 74, 75, 89, 90)], [0, 0, 1, 1, 3, 3, None])

    def test_legacy_borrowing_closes_without_retroactive_points(self):
        b = self.checkout(self.approved())
        Booking.objects.filter(pk=b.pk).update(track_trust=False)
        self.now = self.end + timedelta(minutes=30)
        loan = b.loans.get()
        s.request_return(self.member, loan.pk)
        s.return_item(self.admin, loan.pk, self.payload(loan.snapshot))
        self.assertFalse(TrustEntry.objects.exists())

    def test_publication_repeat_gallery_limits_favorites_and_renewal(self):
        data = {"name": "小相机", "category": self.category.pk, "location": "大厅",
                "inspection_mode": "simple", "windows-TOTAL_FORMS": 1, "windows-INITIAL_FORMS": 1,
                "windows-0-start": self.start, "windows-0-end": self.end, "windows-0-weeks": 3,
                "max_loan_hours": 1, "min_trust": 85, "condition": "轻微磨损",
                "picture": image_file(), "gallery": [image_file(), image_file()]}
        response = self.client.post("/sharing/new/", data)
        self.assertEqual(response.status_code, 302)
        item = Item.objects.get(owner=self.member)
        self.assertEqual(item.gallery.count(), 2)
        self.assertEqual(item.sharing_windows.count(), 3)
        edit = self.client.get(f"/sharing/{item.pk}/edit/")
        self.assertEqual(edit.context["windows"].initial[0]["weeks"], 3)
        self.client.force_login(self.other)
        self.client.post(f"/items/{item.pk}/favorite/", {"save": "yes"})
        self.assertContains(self.client.get("/items/?source=favorites"), "小相机")
        path = f"/items/{item.pk}/gallery/{item.gallery.first().pk}/"
        photo = self.client.get(path)
        self.assertTrue(b"".join(photo.streaming_content))
        with self.assertRaises(s.BusinessError):
            self.book(owner=self.other, items=[item])
        short = self.start + timedelta(hours=1)
        request = self.data(items=[item], end=short)
        self.assertTrue(s.search(request, borrower_id=self.other.pk))
        b = self.book(owner=self.other, items=[item], end=short)
        with s.business_transaction():
            trust.manage(self.admin, self.other, "manual", "测试", delta=-20, token="threshold")
        self.assertFalse(s.search(request, borrower_id=self.other.pk))
        with self.assertRaises(s.BusinessError):
            s.approve(self.member, b.pk)
        item.bookable = False
        item.save()
        self.assertEqual(self.client.get("/items/?source=favorites").context["page"].paginator.count, 0)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(f"/items/{item.pk}/qr.png").status_code, 404)
        self.now += timedelta(weeks=4)
        self.client.force_login(self.member)
        self.client.post(f"/sharing/{item.pk}/toggle/", {"action": "renew", "version": item.version})
        item.refresh_from_db()
        self.assertTrue(item.bookable)
        self.assertEqual(item.sharing_windows.first().start, self.start + timedelta(weeks=4))
        self.assertEqual(item.sharing_windows.count(), 3)

    def test_repeat_overlap_invalid(self):
        data = {"name": "小相机", "category": self.category.pk, "location": "大厅",
                "inspection_mode": "simple", "windows-TOTAL_FORMS": 2, "windows-INITIAL_FORMS": 1,
                "windows-0-start": self.start, "windows-0-end": self.end, "windows-0-weeks": 3,
                "windows-1-start": self.start + timedelta(weeks=2), "windows-1-end": self.end + timedelta(weeks=2)}
        self.assertContains(self.client.post("/sharing/new/", data), "共享时段不能重叠")
        self.assertFalse(self.member.shared_items.exists())

    def decode(self, response):
        self.assertEqual(response["Content-Type"], "image/png")
        decoded = zxingcpp.read_barcode(Image.open(io.BytesIO(response.content)).convert("L"))
        self.assertIsNotNone(decoded)
        self.assertEqual(urlsplit(decoded.text).netloc, "testserver")
        return urlsplit(decoded.text).path

    @skipUnless(zxingcpp, "Install requirements-dev.txt for QR decoding")
    def test_decode_item_and_login_resume(self):
        path = f"/items/{self.item.pk}/"
        response = self.client.get(path + "qr.png?download=1")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(self.decode(response), path)
        self.client.logout()
        self.member.set_password("test-only-password")
        self.member.save()
        self.client.get(path, follow=True)
        login = self.client.post("/auth/login/", {"username": self.member.username, "password": "test-only-password"})
        self.assertEqual(login.url, path)

    @skipUnless(zxingcpp, "Install requirements-dev.txt for QR decoding")
    def test_decode_dynamic_codes_authorization_expiry_and_consumption(self):
        b = self.approved(items=[self.ball])
        self.now = self.start
        self.client.force_login(self.member)
        path = self.decode(self.client.get(f"/bookings/{b.pk}/code/0.png"))
        self.assertEqual(self.client.get(path).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(path).status_code, 200)
        with patch("django.core.signing.time.time", return_value=4102444800):
            self.assertEqual(self.client.get(path).status_code, 410)
        self.assertFalse(b.loans.exists())
        self.client.post(path, {"version": b.version, f"confirmed_{self.ball.pk}": "on"})
        self.assertEqual(self.client.get(path).status_code, 410)
        b.refresh_from_db()
        s.confirm_receipt(self.member, b.pk, b.version)
        loan = b.loans.get()
        s.request_return(self.member, loan.pk)
        b.refresh_from_db()
        self.client.force_login(self.member)
        path = self.decode(self.client.get(f"/bookings/{b.pk}/code/{loan.pk}.png"))
        self.client.force_login(self.admin)
        self.client.post(path, {"version": b.version, f"confirmed_{self.ball.pk}": "on"})
        self.assertEqual(self.client.get(path).status_code, 410)
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")

    def test_seed_data_can_be_created_twice_without_points(self):
        for _ in range(2):
            call_command("seed_club", stdout=io.StringIO())
        self.assertTrue(Booking.objects.filter(demo_key__isnull=False, status="completed").exists())
        self.assertFalse(TrustEntry.objects.exists())
