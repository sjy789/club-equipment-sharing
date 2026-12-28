"""Registration, invitation quota and review decisions share the club write lock."""
import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from club import services as club
from .models import Invitation, LoginThrottle, RegistrationReview, User


INVALID_CODE = "邀请码无法使用，请核对邀请码和个人信息，或联系社团管理员。"
DUPLICATE = "该账号或学号无法注册，请核对信息。已有账号请直接登录，或联系管理员。"


@transaction.atomic
def allow_registration(ip):
    # Count attempts in a separate transaction so a rejected form still counts.
    now = timezone.now()
    key = hashlib.sha256((ip or "unknown").encode()).hexdigest()
    bucket, _ = LoginThrottle.objects.select_for_update().get_or_create(
        scope="register", key=key, defaults={"window_started": now})
    if now - bucket.window_started >= timedelta(seconds=settings.REGISTRATION_WINDOW_SECONDS):
        bucket.window_started, bucket.failures = now, 0
    if bucket.failures >= settings.REGISTRATION_ATTEMPT_LIMIT:
        return False
    bucket.failures += 1
    bucket.save(update_fields=["window_started", "failures"])
    return True


def check_identity(username, student_id, exclude=None):
    # A login name must be unambiguous across BOTH fields, even on disabled users.
    taken = Q(username__iexact=username) | Q(student_id=username.upper())
    if student_id:
        taken |= Q(username__iexact=student_id) | Q(student_id=student_id)
    users = User.objects.filter(taken)
    if exclude:
        users = users.exclude(pk=exclude)
    if users.exists():
        raise club.BusinessError(DUPLICATE)


def digest(code):
    return hashlib.sha256(code.replace("-", "").strip().upper().encode()).hexdigest()


@club.business
def issue(actor, data):
    club.manager(actor)
    personal = data["kind"] == Invitation.Kind.PERSONAL
    if personal:
        if not data["bound_student_id"] or not data["bound_name"]:
            raise club.BusinessError("个人专属码需要绑定姓名和学号。")
        check_identity(data["bound_student_id"], data["bound_student_id"])
    raw = secrets.token_hex(12).upper()
    invite = Invitation.objects.create(
        kind=data["kind"], issuer=actor, label=data["label"] or Invitation.Kind(data["kind"]).label,
        bound_student_id=data["bound_student_id"] if personal else "",
        bound_name=data["bound_name"] if personal else "",
        max_uses=1 if personal else data["max_uses"], digest=digest(raw),
        expires_at=timezone.now() + timedelta(days=data["days"]))
    club.audit(actor, "生成邀请码", details={"invitation": invite.pk, "kind": invite.kind, "max_uses": invite.max_uses})
    return invite, "-".join(raw[i:i+4] for i in range(0, len(raw), 4))


@club.business
def change_invite(actor, pk, replace=False):
    club.manager(actor)
    old = Invitation.objects.select_for_update().filter(pk=pk).first()
    if not old or old.revoked_at or old.uses >= old.max_uses:
        raise club.BusinessError("该邀请码已失效，请刷新列表。")
    old.revoked_at = timezone.now()
    old.save(update_fields=["revoked_at"])
    club.audit(actor, "换发邀请码" if replace else "停用邀请码", details={"invitation": pk})
    if replace:
        return issue(actor, {"label": old.label, "kind": old.kind, "days": 7,
                             "max_uses": old.max_uses - old.uses, "bound_name": old.bound_name,
                             "bound_student_id": old.bound_student_id})


@club.business
def register(data):
    invite = Invitation.objects.select_for_update().filter(digest=digest(data["invite_code"])).first()
    if not invite or not invite.usable:
        raise club.BusinessError(INVALID_CODE)
    personal = invite.kind == Invitation.Kind.PERSONAL
    if personal and (data["student_id"] != invite.bound_student_id or data["display_name"] != invite.bound_name):
        raise club.BusinessError(INVALID_CODE)
    check_identity(data["username"], data["student_id"])
    now = timezone.now()
    user = User.objects.create_user(
        username=data["username"], password=data["password1"], student_id=data["student_id"],
        display_name=data["display_name"], email=data["email"], role=User.Role.MEMBER,
        membership=User.Membership.APPROVED if personal else User.Membership.PENDING,
        agreed_at=now, submitted_at=now, application_version=1, invitation=invite)
    invite.uses += 1
    invite.save(update_fields=["uses"])
    club.audit(user, "自主注册", details={"invitation": invite.pk, "kind": invite.kind})
    if personal:
        RegistrationReview.objects.create(applicant=user, reviewer=invite.issuer, version=1,
                                          submitted_name=user.display_name, submitted_student_id=user.student_id,
                                          approved=True, automatic=True, reason="专属码信息匹配，自动通过")
        club.audit(invite.issuer, "专属码免审通过", details={"user": user.pk, "invitation": invite.pk})
    return user


def current_application(pk, version):
    user = User.objects.select_for_update().filter(pk=pk, role=User.Role.MEMBER, is_active=True,
        invitation__isnull=False, application_version=version).first()
    if not user or user.approved:
        raise club.BusinessError("申请已变更或已处理，请刷新后再试。")
    return user


@club.business
def resubmit(actor, version, data):
    user = current_application(actor.pk, version)
    check_identity(user.username, data["student_id"], exclude=user.pk)
    user.display_name, user.student_id, user.email = data["display_name"], data["student_id"], data["email"]
    user.membership = User.Membership.PENDING
    user.submitted_at = timezone.now()
    user.application_version += 1
    user.save(update_fields=["display_name", "student_id", "email", "membership", "submitted_at", "application_version"])
    club.audit(user, "更新注册申请", details={"version": user.application_version})


@club.business
def review(actor, pk, version, action, reason):
    club.manager(actor)
    user = current_application(pk, version)
    if user.membership != User.Membership.PENDING or action not in ("approve", "reject"):
        raise club.BusinessError("只能处理待审核申请。")
    approved = action == "approve"
    reason = reason.strip()
    if not approved and not reason:
        raise club.BusinessError("驳回申请时请填写原因，方便申请人修改。")
    if len(reason) > 300:
        raise club.BusinessError("审核意见不能超过 300 字。")
    user.membership = User.Membership.APPROVED if approved else User.Membership.REJECTED
    user.save(update_fields=["membership"])
    RegistrationReview.objects.create(applicant=user, reviewer=actor, version=version, approved=approved, reason=reason,
                                      submitted_name=user.display_name, submitted_student_id=user.student_id)
    club.audit(actor, "注册审核通过" if approved else "驳回注册申请", details={"user": user.pk, "version": version})
    return user
