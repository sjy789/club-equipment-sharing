from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


class User(AbstractUser):
    class Role(models.TextChoices):
        MEMBER = "member", "社团成员"
        MANAGER = "manager", "社团管理员"

    class Membership(models.TextChoices):
        PENDING = "pending", "待审核"
        APPROVED = "approved", "已通过"
        REJECTED = "rejected", "已驳回"

    student_id = models.CharField("学号", max_length=32, unique=True, null=True, blank=True)
    # Accounts created before self-registration, or directly by a manager, are members.
    membership = models.CharField(max_length=10, choices=Membership.choices,
                                  default=Membership.APPROVED, db_index=True)
    invitation = models.ForeignKey("Invitation", on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="registrations")
    agreed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    application_version = models.PositiveIntegerField(default=0)
    display_name = models.CharField("姓名", max_length=50, blank=True)
    role = models.CharField("业务角色", max_length=12, choices=Role.choices, default=Role.MEMBER)
    must_change_password = models.BooleanField(default=False)

    @property
    def name(self):
        return self.display_name or self.username

    @property
    def approved(self):
        return self.is_active and self.membership == self.Membership.APPROVED


class Invitation(models.Model):
    class Kind(models.TextChoices):
        GROUP = "group", "招新邀请码"
        PERSONAL = "personal", "个人专属邀请码"

    digest = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    label = models.CharField(max_length=60)
    bound_student_id = models.CharField(max_length=32, blank=True)
    bound_name = models.CharField(max_length=50, blank=True)
    max_uses = models.PositiveIntegerField()
    uses = models.PositiveIntegerField(default=0)
    issuer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="issued_invitations")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(uses__lte=models.F("max_uses"), max_uses__gte=1),
                                   name="valid_invitation_quota"),
            models.CheckConstraint(condition=models.Q(kind="group") | (
                models.Q(kind="personal", max_uses=1) & ~models.Q(bound_student_id="") & ~models.Q(bound_name="")),
                name="personal_invitation_binding"),
        ]

    @property
    def status(self):
        if self.revoked_at:
            return "已停用"
        if self.uses >= self.max_uses:
            return "已用完"
        if self.expires_at <= timezone.now():
            return "已过期"
        return "可使用"

    @property
    def usable(self):
        return not self.revoked_at and self.uses < self.max_uses and self.expires_at > timezone.now()


class RegistrationReview(models.Model):
    applicant = models.ForeignKey(User, related_name="reviews", on_delete=models.PROTECT)
    reviewer = models.ForeignKey(User, related_name="registration_decisions", on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    submitted_name = models.CharField(max_length=50)
    submitted_student_id = models.CharField(max_length=32)
    approved = models.BooleanField()
    automatic = models.BooleanField(default=False)
    reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [models.UniqueConstraint(fields=["applicant", "version"], name="one_membership_decision")]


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

