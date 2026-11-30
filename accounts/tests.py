from datetime import timedelta

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import AuthEvent, LoginThrottle, User


class LoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.password = "Course-Test-Password!2026"
        cls.student = User.objects.create_user("test-student", password=cls.password, display_name="测试同学")
        cls.manager = User.objects.create_user("test-manager", password=cls.password, role=User.Role.MANAGER)
        cls.inactive = User.objects.create_user("inactive-student", password=cls.password, is_active=False)

    def post_login(self, username="test-student", password=None, **extra):
        return self.client.post(reverse("authenticate"), {
            "username": username, "password": self.password if password is None else password, **extra
        }, HTTP_ACCEPT="application/json")

    def test_login_page_and_protected_workspace(self):
        self.assertContains(self.client.get(reverse("login")), "登录工作台")
        self.assertRedirects(self.client.get(reverse("dashboard")), "/?next=/workspace/")

    def test_success_creates_real_session_and_intro_plays_once(self):
        response = self.post_login()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.student.pk))
        self.assertTrue(self.client.session.get_expire_at_browser_close())
        self.assertContains(self.client.get(response.json()["redirect"]), "data-welcome-intro")
        self.assertNotContains(self.client.get(reverse("dashboard")), "data-welcome-intro")
        self.assertEqual(AuthEvent.objects.filter(user=self.student, kind="login").count(), 1)

    def test_bad_password_never_authenticates(self):
        response = self.post_login(password="incorrect")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertNotIn("show_welcome", self.client.session)

    def test_unknown_and_disabled_accounts_have_same_error(self):
        unknown = self.post_login(username="does-not-exist")
        inactive = self.post_login(username="inactive-student")
        bad = self.post_login(password="incorrect")
        self.assertEqual(unknown.json(), inactive.json())
        self.assertEqual(unknown.json(), bad.json())

    def test_account_throttle_and_cooldown(self):
        for _ in range(settings.LOGIN_ACCOUNT_FAILURE_LIMIT):
            self.assertEqual(self.post_login(password="incorrect").status_code, 400)
        self.assertEqual(self.post_login().status_code, 429)
        LoginThrottle.objects.update(
            blocked_until=timezone.now() - timedelta(seconds=1),
            window_started=timezone.now() - timedelta(seconds=settings.LOGIN_FAILURE_WINDOW_SECONDS + 1),
        )
        self.assertEqual(self.post_login().status_code, 200)

    @override_settings(LOGIN_SOURCE_FAILURE_LIMIT=2)
    def test_source_throttle_covers_multiple_account_names(self):
        self.post_login(username="missing-a")
        self.post_login(username="missing-b")
        self.assertEqual(self.post_login().status_code, 429)

    def test_remember_choice_sets_seven_day_session(self):
        self.post_login(remember="on")
        self.assertFalse(self.client.session.get_expire_at_browser_close())
        self.assertAlmostEqual(self.client.session.get_expiry_age(), 7 * 86400, delta=3)

    def test_client_cannot_assign_role(self):
        self.post_login(role="manager", is_staff="true")
        self.student.refresh_from_db()
        self.assertEqual(self.student.role, User.Role.MEMBER)
        self.assertFalse(self.student.is_staff)

    def test_manager_role_is_rendered_from_database(self):
        self.post_login(username="test-manager")
        self.assertContains(self.client.get(reverse("dashboard")), "社团管理员")

    def test_deactivation_revokes_access(self):
        self.post_login()
        User.objects.filter(pk=self.student.pk).update(is_active=False)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)

    def test_logout_requires_post_and_invalidates_session(self):
        self.post_login()
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.assertEqual(self.client.post(reverse("logout")).status_code, 302)
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)

    def test_csrf_is_required(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.post(reverse("authenticate"), {"username": "test-student", "password": self.password})
        self.assertEqual(response.status_code, 403)

    def test_non_javascript_login_still_works(self):
        response = self.client.post(reverse("authenticate"), {"username": "test-student", "password": self.password})
        self.assertRedirects(response, reverse("dashboard"))

    def test_activity_is_private_and_escaped(self):
        AuthEvent.objects.create(user=self.manager, kind="password")
        self.student.display_name = '<script>alert("x")</script>'
        self.student.save()
        self.post_login()
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, '<script>alert("x")</script>')
        self.assertNotContains(response, "修改密码")

    def test_password_change_revokes_other_sessions(self):
        self.post_login()
        other = Client()
        other.login(username="test-student", password=self.password)
        response = self.client.post(reverse("account"), {
            "old_password": self.password,
            "new_password1": "A-new-safe-Password!2027",
            "new_password2": "A-new-safe-Password!2027",
        })
        self.assertRedirects(response, reverse("account"))
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.assertEqual(other.get(reverse("dashboard")).status_code, 302)
        self.assertFalse(self.client.login(username="test-student", password=self.password))

    def test_post_authentication_pages_are_not_cached(self):
        self.post_login()
        response = self.client.get(reverse("dashboard"))
        self.assertIn("no-store", response.headers["Cache-Control"])

