from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.core.exceptions import PermissionDenied
from django.db import close_old_connections, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from club.models import Audit, Booking
from club.services import BusinessError
from . import enrollment
from .models import Invitation, RegistrationReview, User


class EnrollmentMixin:
    def setUp(self):
        self.manager = User.objects.create_user(username="reviewer", display_name="管理员", role="manager")
        self.admin = Client()
        self.admin.force_login(self.manager)
        self.invite, self.code = enrollment.issue(self.manager, self.invite_data())
        self.password = "Autumn-River!2027"

    def invite_data(self, **kwargs):
        return {"kind": "group", "days": 7, "max_uses": 100, "label": "社团招新",
                "bound_student_id": "", "bound_name": "", **kwargs}

    def data(self, **kwargs):
        return {"display_name": "张同学", "student_id": "001234", "username": "zhang",
                "password1": self.password, "password2": self.password, "invite_code": self.code,
                "email": "contact@example.edu", "agree": "on", **kwargs}

    def register(self, **kwargs):
        response = self.client.post("/auth/register/", self.data(**kwargs))
        self.assertEqual(response.status_code, 302, response.context["form"].errors if response.context else None)
        return User.objects.get(username=kwargs.get("username", "zhang"))

    def login(self, identifier="001234", password=None):
        return self.client.post("/auth/login/", {"username": identifier, "password": password or self.password},
                                HTTP_ACCEPT="application/json")

    def decide(self, user, action="approve", reason="", version=1):
        return self.admin.post("/members/registrations/", {"action": action, "id": user.pk,
            "version": version, "reason": reason})


class RegistrationTests(EnrollmentMixin, TestCase):
    def test_group_registration_private_until_review_and_role_cannot_be_injected(self):
        self.assertContains(self.client.get("/"), "立即注册")
        self.assertContains(self.client.get("/auth/register/"), "社团邀请码")
        user = self.register(role="manager", is_staff=True, membership="approved", is_superuser=True)
        self.assertEqual((user.role, user.membership), ("member", "pending"))
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertTrue(user.check_password(self.password))
        self.assertIsNotNone(user.agreed_at)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.login().json()["redirect"], "/auth/status/")
        self.assertContains(self.client.get("/auth/status/"), "等待审核")
        for path in ["/", "/workspace/", "/workspace/account/", "/items/", "/bookings/new/", "/sharing/",
                     "/loans/", "/members/", "/statistics/", "/members/invites/", "/members/registrations/"]:
            for method in (self.client.get, self.client.post):
                self.assertRedirects(method(path), "/auth/status/", fetch_redirect_response=False)
        self.assertFalse(Booking.objects.exists())
        self.assertContains(self.admin.get("/members/registrations/"), "张同学")
        self.decide(user)
        self.assertRedirects(self.client.get("/auth/status/"), "/workspace/")
        self.assertEqual(self.client.get("/items/").status_code, 200)
        self.assertEqual(self.client.get("/members/invites/").status_code, 403)
        self.assertEqual(self.client.post("/members/registrations/", {"id": user.pk}).status_code, 403)
        self.assertContains(self.admin.get("/members/registrations/?tab=history"), "已通过")
        self.assertTrue(Audit.objects.filter(action="注册审核通过", actor=self.manager).exists())

    def test_reject_edit_resubmit_does_not_spend_another_invite_or_accept_stale_review(self):
        user = self.register()
        self.decide(user, "reject")
        self.assertFalse(RegistrationReview.objects.exists())
        self.decide(user, "reject", "请核对姓名")
        self.assertEqual(self.login("zhang").json()["redirect"], "/auth/status/")
        self.assertContains(self.client.get("/auth/status/"), "请核对姓名")
        self.client.post("/auth/status/", {"display_name": "张三", "student_id": "x09876",
            "version": 1, "username": "hidden", "role": "manager", "membership": "approved"})
        self.decide(user, version=1)
        user.refresh_from_db()
        self.assertEqual((user.membership, user.username, user.student_id, user.role), ("pending", "zhang", "X09876", "member"))
        self.client.post("/auth/logout/")
        self.assertEqual(self.login("001234").status_code, 400)
        self.assertEqual(self.login("x09876").json()["redirect"], "/auth/status/")
        self.decide(user, version=2)
        self.decide(user, action="reject", reason="重复操作", version=2)
        self.assertEqual(user.reviews.count(), 2)
        history = self.admin.get("/members/registrations/?tab=history&q=001234")
        self.assertContains(history, "张同学 · 001234")
        self.assertNotContains(history, "张三 · X09876")
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.uses, 1)
        self.assertEqual(self.client.get("/sharing/").status_code, 200)

    def test_personal_code_requires_both_fields_single_use_and_never_shows_in_list(self):
        params = self.invite_data(kind="personal", bound_name="张同学", bound_student_id="001234", max_uses=90)
        response = self.admin.post("/members/invites/", {"action": "create", **params})
        invite, code = response.context["issued"], response.context["code"]
        self.assertEqual(invite.max_uses, 1)
        self.assertContains(response, code)
        self.assertNotContains(self.admin.get("/members/invites/"), code)
        self.assertNotIn(code, str(list(Audit.objects.values())))
        for wrong in ({"student_id": "002345"}, {"display_name": "其他人"}):
            self.assertContains(self.client.post("/auth/register/", self.data(invite_code=code, **wrong)), "邀请码无法使用")
        user = self.register(invite_code=code.lower())
        self.assertTrue(user.approved)
        self.assertTrue(user.reviews.get().automatic)
        self.assertEqual(self.login().json()["redirect"], "/workspace/")
        self.client.post("/auth/logout/")
        self.assertContains(self.client.post("/auth/register/", self.data(invite_code=code)), "邀请码无法使用")
        invite.refresh_from_db()
        self.assertEqual(invite.uses, 1)

    def test_invalid_invite_password_email_and_agreement(self):
        for invalid in [{"invite_code": "bad"}, {"password1": "short", "password2": "short"}, {"agree": ""},
                        {"password2": "different"}, {"email": "invalid"}, {"student_id": "bad id"}]:
            response = self.client.post("/auth/register/", self.data(**invalid))
            self.assertTrue(response.context["form"].errors)
            self.assertNotIn(self.password, response.content.decode())
            self.assertNotIn(self.code, response.content.decode())
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.uses, 0)
        self.assertFalse(User.objects.filter(role="member").exists())

    def test_revoke_replace_expiry_and_quota(self):
        self.invite.max_uses = 2
        self.invite.save()
        self.register()
        result = self.admin.post("/members/invites/", {"action": "replace", "id": self.invite.pk})
        new, code = result.context["issued"], result.context["code"]
        self.assertEqual(new.max_uses, 1)
        self.assertContains(self.client.post("/auth/register/", self.data()), "邀请码无法使用")
        self.register(username="member-2", student_id="002", invite_code=code)
        self.assertContains(self.client.post("/auth/register/", self.data(invite_code=code)), "邀请码无法使用")
        other, raw = enrollment.issue(self.manager, self.invite_data())
        other.expires_at = timezone.now() - timedelta(seconds=10)
        other.save()
        self.assertContains(self.client.post("/auth/register/", self.data(invite_code=raw)), "邀请码无法使用")
        extra, text = enrollment.issue(self.manager, self.invite_data())
        self.admin.post("/members/invites/", {"action": "revoke", "id": extra.pk})
        self.assertContains(self.client.post("/auth/register/", self.data(invite_code=text)), "邀请码无法使用")

    def test_block_cross_field_collisions_and_disabled_user(self):
        old = User.objects.create_user("legacy", student_id="X789", is_active=False)
        for bad in [{"username": "legacy"}, {"username": "x789"}, {"student_id": "LeGaCy"}, {"student_id": "x789"}]:
            self.assertContains(self.client.post("/auth/register/", self.data(**bad)), "无法注册")
        self.admin.post("/members/", {"action": "create", "username": "X789", "display_name": "冲突"})
        self.assertFalse(User.objects.filter(username="X789").exists())
        with self.assertRaises(PermissionDenied):
            enrollment.issue(old, self.invite_data())

    def test_old_members_manual_creation_and_binding(self):
        old = User.objects.create_user("old", password=self.password)
        self.assertEqual(self.login("old").json()["redirect"], "/workspace/")
        self.client.logout()
        self.admin.post("/members/", {"action": "bind", "id": old.pk, "student_id": "S0234"})
        self.assertEqual(self.login("s0234").json()["redirect"], "/workspace/")
        self.assertContains(self.client.get("/workspace/account/"), "S0234")
        self.assertContains(self.admin.get("/members/?q=S0234"), "old")
        self.admin.post("/members/", {"action": "create", "username": "manual", "display_name": "新成员"})
        self.assertTrue(User.objects.get(username="manual").approved)
        self.assertTrue(User.objects.get(username="manual").must_change_password)

    @override_settings(LOGIN_ACCOUNT_FAILURE_LIMIT=2)
    def test_login_aliases_share_throttle(self):
        self.register()
        self.assertEqual(self.login("zhang", "bad").status_code, 400)
        self.assertEqual(self.login("001234", "bad").status_code, 400)
        self.assertEqual(self.login("zhang").status_code, 429)

    @override_settings(REGISTRATION_ATTEMPT_LIMIT=2)
    def test_rate_limit_and_csrf(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post("/auth/register/", self.data()).status_code, 403)
        for _ in range(2):
            self.client.post("/auth/register/", self.data(invite_code="incorrect"))
        self.assertEqual(self.client.post("/auth/register/", self.data()).status_code, 429)
        self.assertEqual(self.client.post("/auth/register/", self.data(), REMOTE_ADDR="192.0.2.10").status_code, 302)

    def test_disable_restore_and_temporary_password_do_not_skip_review(self):
        user = self.register()
        self.admin.post("/members/", {"id": user.pk, "action": "disable"})
        self.assertEqual(self.login().status_code, 400)
        self.admin.post("/members/", {"id": user.pk, "action": "restore"})
        temp = self.admin.post("/members/", {"id": user.pk, "action": "reset"}).context["temporary"]
        self.login(password=temp)
        self.assertRedirects(self.client.get("/sharing/"), "/workspace/account/")
        self.assertNotContains(self.client.get("/workspace/account/"), "共享物品库")
        response = self.client.post("/workspace/account/", {"old_password": temp,
            "new_password1": self.password, "new_password2": self.password})
        self.assertRedirects(response, "/auth/status/")
        self.assertRedirects(self.client.get("/items/"), "/auth/status/")


class InvitationConcurrencyTests(EnrollmentMixin, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_last_group_slot_is_consumed_once(self):
        self.invite.max_uses = 1
        self.invite.save()
        gate = Barrier(2)

        def apply(index):
            close_old_connections()
            try:
                gate.wait(timeout=10)
                enrollment.register(self.data(username=f"user-{index}", student_id=f"ID{index}"))
                return True
            except BusinessError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(apply, range(2))), 1)
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.uses, 1)
        self.assertEqual(self.invite.registrations.count(), 1)
