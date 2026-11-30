from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        MEMBER = "member", "社团成员"
        MANAGER = "manager", "社团管理员"

    display_name = models.CharField("姓名", max_length=50, blank=True)
    role = models.CharField("业务角色", max_length=12, choices=Role.choices, default=Role.MEMBER)
    must_change_password = models.BooleanField(default=False)

    @property
    def name(self):
        return self.display_name or self.username


class LoginThrottle(models.Model):
    scope = models.CharField(max_length=10)
    key = models.CharField(max_length=64)
    failures = models.PositiveIntegerField(default=0)
    window_started = models.DateTimeField()
    blocked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "key"], name="unique_login_throttle")]
        indexes = [models.Index(fields=["window_started"])]


class AuthEvent(models.Model):
    class Kind(models.TextChoices):
        LOGIN = "login", "登录成功"
        FAILED = "failed", "登录未通过"
        THROTTLED = "throttled", "登录尝试受限"
        LOGOUT = "logout", "退出登录"
        PASSWORD = "password", "修改密码"

    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

