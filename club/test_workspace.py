from datetime import timedelta

from django.test import TestCase

from . import services as s
from .models import Audit, Booking, Notice, Tag
from .tests import FixtureMixin


class WorkspaceTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.client.force_login(self.member)

    def test_student_history_includes_individual_returns_and_overdue_filter(self):
        b = self.approved(items=[self.item, self.ball])
        self.now = self.start
        b = s.checkout(self.admin, b.pk, b.version)
        s.return_item(self.admin, b.loans.get(item=self.ball).pk)
        self.client.force_login(self.member)
        self.assertRedirects(self.client.get("/loans/"), "/bookings/")
        page = self.client.get("/bookings/?status=in_use")
        for text in ("我的预约", self.item.code, self.ball.code, "已归还", "使用中", "应还"):
            self.assertContains(page, text)
        for text in ("新建预约", "借还记录", 'href="/loans/"'):
            self.assertNotContains(page, text)
        self.now = self.end + timedelta(minutes=1)
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get("/bookings/?status=in_use"), b.number)
        page = self.client.get("/bookings/?status=overdue")
        self.assertContains(page, b.number)
        self.assertContains(page, "逾期未归还</span>")
        s.return_item(self.admin, b.loans.get(item=self.item).pk)
        self.assertNotContains(self.client.get("/bookings/?status=overdue"), b.number)
        page = self.client.get("/bookings/?status=completed")
        self.assertContains(page, b.number)
        self.assertContains(page, "已归还</span>", count=2)

    def test_opening_inbox_reads_all_pages_for_current_account_only(self):
        for i in range(14):
            Notice.objects.create(owner=self.member, title="提醒", body="借用进度", event_key=f"mine-{i}")
        Notice.objects.create(owner=self.other, title="提醒", body="其他成员", event_key="other")
        self.assertEqual(self.client.get("/workspace/").context["unread_count"], 14)
        page = self.client.get("/notices/")
        self.assertEqual(page.context["unread_count"], 0)
        self.assertTrue(page.context["page"].has_next())
        self.assertFalse(Notice.objects.filter(owner=self.member, read_at=None).exists())
        self.assertTrue(Notice.objects.filter(owner=self.other, read_at=None).exists())
        Notice.objects.create(owner=self.member, title="新提醒", body="归还", event_key="new")
        self.assertEqual(self.client.get("/workspace/").context["unread_count"], 1)

    def test_management_only(self):
        b = self.book()
        self.client.force_login(self.admin)
        for url in ("/workspace/", "/items/", f"/items/{self.item.pk}/", "/bookings/", "/loans/"):
            with self.subTest(url=url):
                page = self.client.get(url)
                for label in ("我的预约", "我的共享", "新建预约", "我的信用分", "收藏物品",
                              'href="/bookings/new/', 'href="/sharing/', 'href="/trust/'):
                    self.assertNotContains(page, label)
                self.assertContains(page, "借还管理")
        for url in ("/bookings/new/", f"/bookings/{b.pk}/edit/", "/sharing/", "/sharing/new/"):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url).status_code, 403)
        for url in ("/bookings/confirm/", f"/items/{self.item.pk}/favorite/"):
            self.assertEqual(self.client.post(url).status_code, 403)
        self.assertContains(self.client.get("/members/"), "成员信用管理")
        page = self.client.get("/trust/")
        self.assertNotContains(page, "我的信用分")
        self.assertContains(page, "管理员登记")


class TagManagementTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.client.force_login(self.admin)
        self.tag = Tag.objects.create(name="便携")
        self.item.tags.add(self.tag)
        self.path = f"/categories/?tag_edit={self.tag.pk}"
        self.delete = {"action": "delete_tag", "original_name": self.tag.name}

    def test_rename_and_remove_keep_items_and_bookings(self):
        booking = self.approved()
        page = self.client.get(self.path)
        self.assertContains(page, "编辑标签「便携」")
        self.assertContains(page, "已关联 1 件物品")
        response = self.client.post(self.path, {"action": "tag", "name": "轻便", "original_name": "便携"})
        self.assertRedirects(response, "/categories/")
        self.assertEqual(self.item.tags.get().name, "轻便")
        self.assertContains(self.client.post(self.path, self.delete), "标签已变更")
        self.delete["original_name"] = "轻便"
        self.assertRedirects(self.client.post(self.path, self.delete), "/categories/")
        self.assertFalse(Tag.objects.filter(pk=self.tag.pk).exists())
        self.item.refresh_from_db()
        self.assertFalse(self.item.tags.exists())
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, "approved")
        self.assertTrue(Audit.objects.filter(action="删除规格标签", actor=self.admin).exists())
        self.client.post(self.path, {"action": "tag", "name": "失效编辑"})
        self.assertFalse(Tag.objects.filter(name="失效编辑").exists())

    def test_duplicate_invalid_and_member_edits(self):
        self.client.post("/categories/", {"action": "tag", "name": "户外"})
        self.assertContains(self.client.post(self.path, {"action": "tag", "name": "户外"}), "名称已存在")
        self.assertEqual(self.client.post("/categories/", self.delete).status_code, 404)
        self.client.force_login(self.member)
        for payload in (self.delete, {"action": "tag", "name": "新名称"}):
            self.assertEqual(self.client.post(self.path, payload).status_code, 403)
        self.assertEqual(self.item.tags.get().name, "便携")

    def test_required_tag_is_protected_until_request_ends(self):
        data = self.data()
        data["requirements"][0]["tags"] = [self.tag.pk]
        booking = s.submit(self.member, data, "拍摄", wait=True)
        self.assertContains(self.client.post(self.path, self.delete), "暂时不能删除")
        self.assertTrue(self.item.tags.filter(pk=self.tag.pk).exists())
        s.cancel(self.member, booking.pk, booking.version)
        self.assertRedirects(self.client.post(self.path, self.delete), "/categories/")
        self.assertFalse(self.item.tags.exists())


class ClubItemRemovalTests(FixtureMixin, TestCase):
    def setUp(self):
        self.fixture()
        self.client.force_login(self.admin)
        self.url = f"/items/{self.item.pk}/delete/"
        self.confirm_delete = {"version": self.item.version, "confirm": "delete"}

    def test_manager_only_and_explicit_confirmation(self):
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get("/items/"), "删除物品")
        self.assertEqual(self.client.post(self.url, self.confirm_delete).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), "确认删除")
        self.assertRedirects(self.client.post(self.url, {}), "/items/")
        self.client.post(self.url, {**self.confirm_delete, "version": 999})
        self.item.refresh_from_db()
        self.assertIsNone(self.item.deleted_at)
        self.item.owner = self.member
        self.item.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, self.confirm_delete).status_code, 404)

    def test_removed_items_do_not_reappear_and_history_is_preserved(self):
        b = self.checkout(self.approved())
        s.return_item(self.admin, b.loans.get().pk)
        self.client.force_login(self.admin)
        self.item.favorites.add(self.member)
        self.item.substitutes.add(self.second)
        self.item.refresh_from_db()
        self.assertRedirects(self.client.post(self.url, {**self.confirm_delete, "version": self.item.version}), "/items/")
        self.assertTrue(Audit.objects.filter(action="删除社团物品", item=self.item).exists())
        self.assertFalse(self.member.favorite_items.filter(pk=self.item.pk).exists())
        self.assertFalse(self.second.substitutes.filter(pk=self.item.pk).exists())
        self.assertEqual(self.client.get(f"/items/{self.item.pk}/edit/").status_code, 404)
        self.assertEqual(self.client.post(self.url, self.confirm_delete).status_code, 404)
        for user in (self.admin, self.member):
            self.client.force_login(user)
            self.assertNotContains(self.client.get("/items/"), self.item.code)
            self.assertEqual(self.client.get(f"/items/{self.item.pk}/").status_code, 404)
            history = self.client.get(f"/bookings/{b.pk}/")
            self.assertContains(history, self.item.code)
            self.assertContains(history, "已删除")
            self.assertNotContains(history, f'href="/items/{self.item.pk}/"')
        self.assertFalse(s.inventory(self.member.pk).filter(pk=self.item.pk).exists())
        with self.assertRaises(s.BusinessError):
            self.data()

    def test_new_booking_between_confirmation_and_submission_blocks_deletion(self):
        self.assertContains(self.client.get(self.url), "确认删除")
        b = self.book()
        self.assertRedirects(self.client.post(self.url, self.confirm_delete), self.url)
        self.assertContains(self.client.get(self.url), b.number)
        b = s.approve(self.admin, b.pk)
        self.assertNotContains(self.client.get(self.url), "确认删除")
        self.checkout(b)
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.post(self.url, self.confirm_delete), self.url)
        self.item.refresh_from_db()
        self.assertIsNone(self.item.deleted_at)

    def test_waitlisted_item_protected_and_empty_assistance_explained(self):
        b = self.book(wait=True)
        self.assertContains(self.client.get(self.url), b.number)
        self.assertNotContains(self.client.get(self.url), "确认删除")
        self.assertContains(self.client.get("/loans/?status=help"), "联系不上物主")
