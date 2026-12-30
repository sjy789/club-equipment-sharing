import io
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from threading import Barrier
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, close_old_connections, connection, connections, transaction
from django.core.exceptions import PermissionDenied
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import User
from . import services as s
from .jobs import process_jobs, schedule
from .models import (Accessory, Audit, Booking, Category, Credit, Decision, Fault,
                     Item, Loan, Notice, Occupancy, Photo, Plan, Rule, Tag, Task)


def image_file():
    stream = io.BytesIO()
    Image.new("RGB", (32, 32), "#19adc5").save(stream, "PNG")
    return SimpleUploadedFile("inspection.png", stream.getvalue(), content_type="image/png")


class FixtureMixin:
    def fixture(self):
        self.media = TemporaryDirectory(prefix="club-tests-")
        self.addCleanup(self.media.cleanup)
        self.media_settings = override_settings(MEDIA_ROOT=self.media.name)
        self.media_settings.enable()
        self.addCleanup(self.media_settings.disable)
        self.now = timezone.make_aware(datetime.combine(timezone.localdate(), time(10)))
        self.timer = patch("django.utils.timezone.now", side_effect=lambda: self.now)
        self.timer.start()
        self.addCleanup(self.timer.stop)
        self.member = User.objects.create_user("member-a", display_name="成员甲")
        self.other = User.objects.create_user("member-b", display_name="成员乙")
        self.admin = User.objects.create_user("club-admin", role="manager", display_name="管理员")
        self.category = Category.objects.create(name="摄影", code="camera")
        self.sports = Category.objects.create(name="运动", code="sports")
        self.item = Item.objects.create(code="CAM-T1", name="相机", category=self.category, location="社团室")
        self.second = Item.objects.create(code="CAM-T2", name="备用相机", category=self.category, location="社团室")
        self.ball = Item.objects.create(code="BALL-T1", name="篮球", category=self.sports, location="社团室", inspection_mode="simple")
        Accessory.objects.create(item=self.item, name="电池", quantity=2)
        self.rule = s.rule()
        self.start = self.now + timedelta(days=1)
        self.end = self.start + timedelta(hours=2)

    def data(self, items=None, start=None, end=None, substitute=False):
        return s.canonical([{"item": item.pk, "substitute": substitute} for item in (items or [self.item])],
            [{"start": start or self.start, "end": end or self.end}], int(((end or self.end) - (start or self.start)).total_seconds() / 60))

    def book(self, owner=None, items=None, start=None, end=None, wait=False, substitute=False):
        chosen = items or [self.item]
        data = self.data(chosen, start, end, substitute)
        return s.submit(owner or self.member, data, "社团活动", wait=wait,
            selection=None if wait else {"items": [i.pk for i in chosen], "start": start or self.start, "end": end or self.end})

    def approved(self, **kwargs):
        b = self.book(**kwargs)
        return s.approve(self.admin, b.pk, b.version)

    def payload(self, snapshot, photos=True):
        return {"confirmed": True, "checklist": [{"quantity": a["quantity"], "condition": "good"} for a in snapshot["accessories"]],
                "photos": [image_file()] if photos else [], "state": "normal"}

    def checkout(self, b):
        self.now = b.current_plan.start + timedelta(minutes=5)
        b = s.checkout(self.admin, b.pk, b.version, {str(i.pk): self.payload(s.snapshot_item(i)) for i in s.plan_items(b.current_plan)})
        self.assertEqual(b.status, "in_use")
        return b

    def legacy_competitor(self, **kwargs):
        # Earlier versions could store competing pending requests. Keep testing
        # arbitration for those rows, independently of the new submission lock.
        with patch("club.services.pending_lines", return_value=s.PlanItem.objects.none()):
            return self.book(owner=self.other, **kwargs)


class ClubBusinessTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()

    def test_cross_day_approval_and_exact_plan_minutes(self):
        end = self.start + timedelta(days=2, hours=2)
        b = self.approved(items=[self.item, self.second], end=end)
        self.assertEqual(b.status, "approved")
        self.assertEqual(Occupancy.objects.filter(plan=b.current_plan, active=True).count(), 2)
        self.assertEqual(sum(b.current_plan.credits.values_list("minutes", flat=True)), 2 * 50 * 60)

    def test_adjacent_intervals_allowed_and_overlap_rejected(self):
        first = self.approved()
        adjacent = self.approved(owner=self.other, start=self.end, end=self.end + timedelta(hours=1))
        self.assertEqual(adjacent.status, "approved")
        with self.assertRaises(s.BusinessError):
            self.book(owner=self.other, start=self.start + timedelta(minutes=30), end=self.end + timedelta(minutes=30))
        self.assertEqual(Occupancy.objects.filter(active=True).count(), 2)

    def test_invalid_and_unaligned_times_rejected(self):
        with self.assertRaises(s.BusinessError):
            self.book(start=self.now - timedelta(hours=2), end=self.now - timedelta(hours=1))
        with self.assertRaises(s.BusinessError):
            self.book(start=self.start + timedelta(minutes=1), end=self.end + timedelta(minutes=1))

    def test_duplicate_demand_keeps_one_queue_position(self):
        b = self.book()
        with self.assertRaises(s.BusinessError):
            self.book()
        self.assertEqual(Booking.objects.filter(owner=self.member).count(), 1)
        self.assertEqual(Booking.objects.get(pk=b.pk).queue_at, b.queue_at)

    def test_equivalent_timezone_and_reordered_demands_have_same_fingerprint(self):
        data = self.data(items=[self.item, self.second])
        shifted = s.canonical(list(reversed(data["requirements"])), [{"start": self.start.astimezone(__import__('datetime').timezone.utc), "end": self.end.astimezone(__import__('datetime').timezone.utc)}], 120, "item")
        self.assertEqual(s.fingerprint(data), s.fingerprint(shifted))

    def test_unchanged_booking_form_does_not_reset_queue_or_approval(self):
        b = self.approved()
        original_plan, original_queue = b.current_plan_id, b.queue_at
        self.now += timedelta(minutes=5)
        b = s.submit(self.member, self.data(), "用途说明更清楚", notes="只改说明", selection={"items": [self.item.pk], "start": self.start, "end": self.end}, booking_id=b.pk, expected=b.version)
        self.assertEqual(b.current_plan_id, original_plan)
        self.assertEqual(b.queue_at, original_queue)
        self.assertIsNone(b.proposed_plan_id)

    def test_active_original_is_not_silently_converted_to_waitlist(self):
        b = self.approved()
        original = b.current_plan_id
        with self.assertRaises(s.BusinessError):
            s.submit(self.member, self.data([self.second]), "希望改为候补", wait=True, booking_id=b.pk, expected=b.version)
        b.refresh_from_db()
        self.assertEqual(b.current_plan_id, original)
        self.assertEqual(b.status, "approved")

    def test_combo_approval_has_no_partial_occupancy(self):
        combo = self.book(items=[self.item, self.second])
        competitor = self.legacy_competitor(items=[self.second])
        s.approve(self.admin, competitor.pk, override=True, reason="测试先行批准的冲突")
        with self.assertRaises(s.BusinessError):
            s.approve(self.admin, combo.pk)
        self.assertFalse(Occupancy.objects.filter(item=self.item, active=True).exists())
        self.assertFalse(Occupancy.objects.filter(plan=combo.proposed_plan).exists())

    def test_approval_retry_is_idempotent(self):
        b = self.approved()
        s.approve(self.admin, b.pk)
        self.assertEqual(Decision.objects.filter(plan=b.current_plan).count(), 1)
        self.assertEqual(Occupancy.objects.count(), 1)

    def test_separate_short_windows_cannot_be_stitched(self):
        with self.assertRaises(s.BusinessError):
            s.canonical([{"item": self.item.pk}], [{"start": self.start, "end": self.start + timedelta(hours=1)},
                {"start": self.start + timedelta(hours=2), "end": self.start + timedelta(hours=3)}], 120)

    def test_substitutes_must_satisfy_hard_conditions(self):
        self.item.substitutes.add(self.second)
        tag = Tag.objects.create(name="必需规格")
        self.item.tags.add(tag)
        b = self.approved()
        data = self.data(substitute=True)
        data["requirements"][0]["tags"] = [tag.pk]
        self.assertEqual(s.search(data), [])
        self.second.tags.add(tag)
        choices = s.search(data)
        self.assertEqual(choices[0]["items"][0].pk, self.second.pk)

    def test_matching_assigns_distinct_actual_items(self):
        data = s.canonical([{"category": self.category.pk, "quantity": 2}],
            [{"start": self.start, "end": self.end}], 120)
        choices = s.search(data)
        self.assertEqual(len({i.pk for i in choices[0]["items"]}), 2)

    def test_category_fairness_does_not_mix_sports_with_camera(self):
        past = self.approved(items=[self.ball], start=self.start + timedelta(days=1), end=self.end + timedelta(days=1))
        candidate = self.book()
        earlier = self.legacy_competitor()
        self.assertEqual(s.fairness_info(candidate.proposed_plan)[0]["minutes"], 0)
        self.assertEqual(s.fairness_blockers(candidate.proposed_plan), [])

    def test_fairness_order_enforced_and_override_audited(self):
        first = self.book()
        self.now += timedelta(seconds=1)
        second = self.legacy_competitor()
        self.assertIn(first.number, s.fairness_blockers(second.proposed_plan))
        with self.assertRaises(s.BusinessError):
            s.approve(self.admin, second.pk)
        with self.assertRaises(s.BusinessError):
            s.approve(self.admin, second.pk, override=True)
        b = s.approve(self.admin, second.pk, override=True, reason="社团紧急活动，已线下协商")
        decision = b.current_plan.decisions.get()
        self.assertIn(first.number, decision.fairness["overridden"])
        self.assertTrue(Audit.objects.filter(reason__contains="线下协商").exists())

    def test_fair_batch_snapshot_and_deterministic_results(self):
        first = self.book()
        self.now += timedelta(seconds=1)
        self.legacy_competitor()
        batch = s.fair_allocate(self.admin)
        self.assertEqual(batch.results[0]["booking"], first.number)
        self.assertEqual(batch.results[0]["result"], "已批准")
        self.assertEqual(Occupancy.objects.filter(active=True).count(), 1)

    def test_note_edit_preserves_queue_and_stale_version_is_rejected(self):
        b = self.book()
        original_queue = b.queue_at
        s.update_notes(self.member, b.pk, b.version, "备注修正")
        b.refresh_from_db()
        self.assertEqual(b.queue_at, original_queue)
        with self.assertRaises(s.BusinessError):
            s.approve(self.admin, b.pk, b.version - 1)

    def test_successful_adjustment_replaces_entire_occupancy(self):
        b = self.approved()
        original = b.current_plan
        data = self.data(items=[self.second])
        b = s.submit(self.member, data, "调整物品", selection={"items": [self.second.pk], "start": self.start, "end": self.end}, booking_id=b.pk, expected=b.version)
        self.assertTrue(Occupancy.objects.filter(plan=original, active=True).exists())
        b = s.approve(self.admin, b.pk, b.version)
        self.assertFalse(Occupancy.objects.filter(plan=original, active=True).exists())
        self.assertEqual(b.current_plan.lines.get().item_id, self.second.pk)
        self.assertFalse(Credit.objects.filter(plan=original, active=True).exists())

    def test_failed_adjustment_preserves_valid_original(self):
        b = self.approved()
        original = b.current_plan
        b = s.submit(self.member, self.data([self.second]), "调整", selection={"items": [self.second.pk], "start": self.start, "end": self.end}, booking_id=b.pk, expected=b.version)
        competitor = self.legacy_competitor(items=[self.second])
        s.approve(self.admin, competitor.pk, override=True, reason="测试新方案冲突")
        with self.assertRaises(s.BusinessError):
            s.approve(self.admin, b.pk, b.version)
        b.refresh_from_db()
        self.assertEqual(b.current_plan_id, original.pk)
        self.assertTrue(Occupancy.objects.filter(plan=original, active=True).exists())

    def test_fault_invalidates_entire_unused_combo_and_keeps_queue(self):
        b = self.approved(items=[self.item, self.ball])
        queue = b.queue_at
        fault = s.report_fault(self.admin, self.item.pk, "确认故障", b.pk)
        s.handle_fault(self.admin, fault.pk, "confirmed", "无法使用")
        b.refresh_from_db()
        self.assertEqual(b.status, "needs_adjustment")
        self.assertEqual(b.queue_at, queue)
        self.assertFalse(Occupancy.objects.filter(plan=b.current_plan, active=True).exists())
        self.assertFalse(Credit.objects.filter(plan=b.current_plan, active=True).exists())
        self.assertEqual(Plan.objects.get(pk=b.current_plan_id).status, "invalid")

    def test_rejected_fault_adjustment_does_not_restore_invalid_plan(self):
        self.item.substitutes.add(self.second)
        b = self.approved(substitute=True)
        fault = s.report_fault(self.admin, self.item.pk, "故障", b.pk)
        s.handle_fault(self.admin, fault.pk, "confirmed", "确认")
        b.refresh_from_db()
        data = {"requirements": b.requirements, "windows": b.windows, "duration_minutes": b.duration_minutes, "preference": b.preference}
        choice = s.search(data, exclude_booking=b.pk)[0]
        b = s.submit(self.member, data, "恢复", selection={"items": [i.pk for i in choice["items"]], "start": choice["start"], "end": choice["end"]}, booking_id=b.pk, expected=b.version)
        s.reject(self.admin, b.pk, b.version, "此方案不合适")
        b.refresh_from_db()
        self.assertEqual(b.status, "needs_adjustment")
        self.assertFalse(Occupancy.objects.filter(active=True).exists())

    def test_checkout_return_partial_and_retries(self):
        b = self.approved(items=[self.item, self.second])
        b = self.checkout(b)
        s.checkout(self.admin, b.pk, b.version, {})
        self.assertEqual(b.loans.count(), 2)
        first, second = list(b.loans.order_by("id"))
        self.now += timedelta(minutes=20)
        s.return_item(self.admin, first.pk, self.payload(first.snapshot))
        s.return_item(self.admin, first.pk, {})
        b.refresh_from_db()
        self.assertEqual(b.status, "in_use")
        self.assertTrue(Loan.objects.filter(pk=second.pk, returned_at__isnull=True).exists())
        s.return_item(self.admin, second.pk, self.payload(second.snapshot))
        b.refresh_from_db()
        self.assertEqual(b.status, "completed")
        self.assertEqual(first.inspections.filter(phase="in").count(), 1)
        self.assertTrue(Credit.objects.filter(plan=b.current_plan, active=True).exists())

    def test_missing_one_checkout_confirmation_borrows_nothing(self):
        b = self.approved(items=[self.item, self.second])
        self.now = b.current_plan.start
        with self.assertRaises(s.BusinessError):
            s.checkout(self.admin, b.pk, b.version, {str(self.item.pk): self.payload(s.snapshot_item(self.item))})
        self.assertFalse(Loan.objects.exists())

    def test_old_accessory_snapshot_is_not_modified(self):
        b = self.checkout(self.approved())
        loan = b.loans.get()
        Accessory.objects.filter(item=self.item).update(quantity=99)
        self.assertEqual(loan.snapshot["accessories"][0]["quantity"], 2)
        self.now += timedelta(minutes=30)
        s.return_item(self.admin, loan.pk, self.payload(loan.snapshot))
        self.assertEqual(loan.inspections.get(phase="in").checklist[0]["quantity"], 2)

    def test_missing_accessory_enters_check_and_affects_future_bookings(self):
        first = self.approved()
        future = self.approved(owner=self.other, start=self.end, end=self.end + timedelta(hours=2))
        first = self.checkout(first)
        loan = first.loans.get()
        payload = self.payload(loan.snapshot)
        payload["checklist"][0] = {"quantity": 0, "condition": "missing"}
        s.return_item(self.admin, loan.pk, payload)
        self.item.refresh_from_db()
        future.refresh_from_db()
        self.assertEqual(self.item.status, "check")
        self.assertEqual(future.status, "needs_adjustment")

    def test_overdue_is_not_auto_returned_and_blocks_next_checkout(self):
        first = self.approved()
        next_booking = self.approved(owner=self.other, start=self.end, end=self.end + timedelta(hours=2))
        first = self.checkout(first)
        self.now = self.end + timedelta(minutes=10)
        process_jobs()
        first.refresh_from_db()
        self.assertEqual(first.status, "in_use")
        self.assertTrue(first.loans.filter(returned_at__isnull=True).exists())
        with self.assertRaises(s.BusinessError):
            s.checkout(self.admin, next_booking.pk, next_booking.version, {str(self.item.pk): self.payload(s.snapshot_item(self.item))})

    def test_member_report_does_not_change_global_state(self):
        b = self.checkout(self.approved())
        s.report_fault(self.member, self.item.pk, "发现异常", b.pk)
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "normal")
        with self.assertRaises(PermissionDenied):
            s.report_fault(self.other, self.item.pk, "越权", b.pk)

    def test_fault_while_in_use_keeps_physical_loan(self):
        b = self.checkout(self.approved())
        fault = s.report_fault(self.member, self.item.pk, "故障", b.pk)
        s.handle_fault(self.admin, fault.pk, "confirmed", "确认异常")
        b.refresh_from_db()
        self.assertEqual(b.status, "in_use")
        self.assertTrue(b.loans.filter(returned_at__isnull=True).exists())

    def test_multiple_faults_can_resolve_one_by_one_without_early_recovery(self):
        first = s.report_fault(self.admin, self.item.pk, "问题一")
        second = s.report_fault(self.admin, self.item.pk, "问题二")
        s.handle_fault(self.admin, first.pk, "confirmed", "确认一")
        s.handle_fault(self.admin, second.pk, "confirmed", "确认二")
        s.handle_fault(self.admin, first.pk, "resolved", "解决一")
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "damaged")
        s.handle_fault(self.admin, second.pk, "resolved", "解决二")
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "normal")

    def test_waitlist_release_notifies_once_and_requires_new_approval(self):
        first = self.approved()
        waiting = self.book(owner=self.other, wait=True)
        process_jobs()
        self.assertFalse(Notice.objects.filter(owner=self.other, event_key__startswith="offer:").exists())
        s.cancel(self.member, first.pk)
        process_jobs()
        process_jobs()
        self.assertEqual(Notice.objects.filter(owner=self.other, event_key__startswith="offer:").count(), 1)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, "waitlisted")
        self.assertFalse(Occupancy.objects.filter(active=True).exists())

    def test_rollback_never_sends_success_notification(self):
        b = self.book()
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                s.approve(self.admin, b.pk)
                raise RuntimeError("rollback")
        process_jobs()
        self.assertFalse(Notice.objects.filter(event_key__startswith="approved:").exists())
        self.assertFalse(Occupancy.objects.exists())

    def test_return_invalidates_queued_due_reminder(self):
        b = self.checkout(self.approved())
        process_jobs()
        loan = b.loans.get()
        self.now = self.end - timedelta(minutes=10)
        schedule()
        s.return_item(self.admin, loan.pk, self.payload(loan.snapshot))
        process_jobs()
        self.assertFalse(Notice.objects.filter(event_key__startswith="due:").exists())

    def test_invalid_photo_content_and_oversize_rejected(self):
        with self.assertRaises(s.BusinessError):
            s.prepare_photos([SimpleUploadedFile("fake.jpg", b"<script>evil</script>", content_type="image/jpeg")])
        with self.assertRaises(s.BusinessError):
            s.prepare_photos([SimpleUploadedFile("large.png", b"x" * (6 * 1024 * 1024))])

    def test_simple_items_still_use_real_approval_and_occupancy(self):
        self.ball.approval_mode = "simple"
        self.ball.save()
        b = self.book(items=[self.ball])
        self.assertEqual(b.status, "approved")
        self.assertTrue(Occupancy.objects.filter(item=self.ball, active=True).exists())
        self.assertEqual(Decision.objects.get(plan=b.current_plan).action, "auto_approve")

    def test_unused_expiry_releases_only_planned_occupancy(self):
        b = self.approved()
        self.now = self.end + timedelta(minutes=1)
        process_jobs()
        b.refresh_from_db()
        self.assertEqual(b.status, "expired")
        self.assertFalse(Occupancy.objects.filter(active=True).exists())
        self.assertFalse(Credit.objects.filter(active=True).exists())

    def test_expiring_original_does_not_discard_valid_pending_adjustment(self):
        b = self.approved()
        future_start, future_end = self.start + timedelta(days=2), self.end + timedelta(days=2)
        b = s.submit(self.member, self.data(start=future_start, end=future_end), "改期", selection={"items": [self.item.pk], "start": future_start, "end": future_end}, booking_id=b.pk, expected=b.version)
        self.now = self.end + timedelta(minutes=1)
        process_jobs()
        b.refresh_from_db()
        self.assertEqual(b.status, "needs_adjustment")
        b = s.approve(self.admin, b.pk, b.version)
        self.assertEqual(b.status, "approved")
        self.assertEqual(b.current_plan.start, future_start)


class ClubPageTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()

    def test_all_member_pages_and_admin_pages_render(self):
        b = self.approved()
        fault = s.report_fault(self.admin, self.second.pk, "待核实")
        for user in [self.member, self.admin]:
            self.client.force_login(user)
            paths = ["/workspace/", "/workspace/account/", "/items/", f"/items/{self.item.pk}/", "/bookings/", "/bookings/new/", "/bookings/new/?kind=flex", f"/bookings/{b.pk}/", "/loans/", "/notices/", "/faults/", "/faults/new/", "/statistics/"]
            if user == self.admin:
                paths += ["/items/new/", f"/items/{self.item.pk}/edit/", "/categories/", "/members/", "/rules/", "/audits/", "/tasks/", "/fairness/", f"/faults/{fault.pk}/"]
            for path in paths:
                with self.subTest(user=user.username, path=path):
                    self.assertEqual(self.client.get(path).status_code, 200)

    def test_member_cannot_access_admin_or_other_records(self):
        b = self.approved(owner=self.other)
        self.client.force_login(self.member)
        for path in ["/members/", "/rules/", "/audits/", "/tasks/", "/fairness/", "/items/new/", f"/bookings/{b.pk}/checkout/"]:
            self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.get(f"/bookings/{b.pk}/").status_code, 404)
        self.assertEqual(self.client.post(f"/bookings/{b.pk}/", {"action": "cancel", "version": b.version}).status_code, 404)

    def test_notice_and_photo_access_are_owner_checked(self):
        b = self.checkout(self.approved(owner=self.other))
        photo = Photo.objects.get(inspection__loan__booking=b)
        note = Notice.objects.create(owner=self.other, title="私密", body="私人内容", url=f"/bookings/{b.pk}/", event_key="private-test")
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(f"/photos/{photo.pk}/").status_code, 404)
        self.assertEqual(self.client.post("/notices/", {"id": note.pk}).status_code, 404)
        self.assertNotContains(self.client.get("/notices/"), "私人内容")
        self.client.force_login(self.other)
        response = self.client.get(f"/photos/{photo.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b"".join(response.streaming_content))

    def test_member_cannot_approve_by_posting_admin_action(self):
        b = self.book()
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(f"/bookings/{b.pk}/", {"action": "approve", "version": b.version}).status_code, 403)

    def test_calendar_hides_other_member_identity_and_application(self):
        b = self.approved(owner=self.other)
        self.client.force_login(self.member)
        response = self.client.get(f"/items/{self.item.pk}/")
        self.assertContains(response, "已预约")
        self.assertNotContains(response, self.other.name)
        self.assertNotContains(response, b.number)

    def test_stats_use_real_item_loans_and_clip_intersection(self):
        b = self.checkout(self.approved(items=[self.item, self.second]))
        self.now += timedelta(hours=1)
        self.client.force_login(self.member)
        response = self.client.get("/statistics/", {"start": self.now.date().isoformat(), "end": self.now.date().isoformat()})
        self.assertEqual(response.context["total_count"], 2)
        self.assertAlmostEqual(response.context["total_hours"], 2.0, places=2)
        self.assertEqual(response.context["ongoing"], 2)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/statistics/").context["total_count"], 0)

    def test_reset_forces_password_change_and_revokes_old_session(self):
        self.client.force_login(self.member)
        admin = Client()
        admin.force_login(self.admin)
        response = admin.post("/members/", {"action": "reset", "id": self.member.pk})
        self.assertEqual(response.status_code, 200)
        self.member.refresh_from_db()
        self.assertTrue(self.member.must_change_password)
        self.assertEqual(self.client.get("/bookings/").status_code, 302)

    def test_business_posts_require_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.member)
        self.assertEqual(browser.post("/bookings/new/", {}).status_code, 403)

    def test_malformed_record_ids_fail_without_server_error(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.post("/notices/", {"id": "invalid"}).status_code, 404)
        self.client.force_login(self.admin)
        response = self.client.post("/members/", {"action": "reset", "id": "invalid"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "请选择有效的成员账号")


class PostgresConcurrencyTests(FixtureMixin, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.fixture()

    def test_true_parallel_approval_uses_independent_connections(self):
        if connection.vendor != "postgresql":
            self.skipTest("Real concurrency acceptance requires PostgreSQL")
        first = self.book()
        second = self.legacy_competitor()
        barrier = Barrier(2)
        def work(booking_id):
            close_old_connections()
            try:
                actor = User.objects.get(pk=self.admin.pk)
                barrier.wait(timeout=10)
                s.approve(actor, booking_id, override=True, reason="并发测试")
                return True
            except s.BusinessError:
                return False
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(work, [first.pk, second.pk]))
        self.assertEqual(sum(results), 1)
        self.assertEqual(Occupancy.objects.filter(item=self.item, active=True).count(), 1)

    def test_database_itself_rejects_overlap_but_allows_adjacency(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL exclusion constraint")
        b = self.approved()
        other = Plan.objects.create(booking=b, number=99, start=self.start, end=self.end)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Occupancy.objects.create(plan=other, item=self.item, start=self.start, end=self.end)
        Occupancy.objects.create(plan=other, item=self.item, start=self.end, end=self.end + timedelta(hours=1))

    def test_two_workers_do_not_duplicate_notifications(self):
        if connection.vendor != "postgresql":
            self.skipTest("Independent PostgreSQL connections required")
        b = self.approved()
        barrier = Barrier(2)
        def work(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return process_jobs()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(work, [1, 2]))
        self.assertEqual(Notice.objects.filter(event_key=f"approved:{b.current_plan_id}").count(), 1)

    def test_parallel_acceptance_only_settles_once(self):
        b = self.checkout(self.approved(items=[self.ball]))
        loan = b.loans.get()
        self.now = self.end + timedelta(minutes=30)
        barrier = Barrier(2)

        def work(_):
            close_old_connections()
            try:
                actor = User.objects.get(pk=self.admin.pk)
                barrier.wait(timeout=10)
                s.return_item(actor, loan.pk, {"confirmed": True})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(work, range(2)))
        self.assertEqual(loan.inspections.filter(phase="in").count(), 1)
        self.assertEqual(b.trust_entries.get().score, 95)
