from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from club.services import BusinessError
from club.views import admin_page, output, paginate
from . import enrollment
from .forms import ApplicationForm, InvitationForm, RegistrationForm
from .models import Invitation, RegistrationReview, User
from .services import source_ip


def number(request, name):
    value = request.POST.get(name, "")
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        raise BusinessError("表单已失效，请刷新后再试。")
    return int(value)


@sensitive_post_parameters("password1", "password2", "invite_code")
@never_cache
@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard" if request.user.approved else "registration_status")
    post = request.method == "POST"
    if post and not enrollment.allow_registration(source_ip(request)):
        return render(request, "accounts/register.html", {"form": RegistrationForm(),
            "limited": "提交次数较多，请稍后再试。"}, status=429)
    form = RegistrationForm(request.POST if post else None)
    if post and form.is_valid():
        try:
            user = enrollment.register(form.cleaned_data)
        except BusinessError as error:
            form.add_error(None, str(error))
        except IntegrityError:
            form.add_error(None, enrollment.DUPLICATE)
        else:
            messages.success(request, "注册成功，已通过专属邀请验证。请用学号或账号登录。" if user.approved
                             else "注册成功，申请已提交。请用学号或账号登录查看审核进度。")
            return redirect("login")
    return render(request, "accounts/register.html", {"form": form})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def status(request):
    user = request.user
    if user.approved:
        return redirect("dashboard")
    form = ApplicationForm(request.POST if request.method == "POST" else None,
        initial={"student_id": user.student_id, "display_name": user.display_name, "email": user.email})
    if request.method == "POST" and form.is_valid():
        try:
            enrollment.resubmit(user, number(request, "version"), form.cleaned_data)
        except BusinessError as error:
            form.add_error(None, str(error))
        except IntegrityError:
            form.add_error(None, enrollment.DUPLICATE)
        else:
            messages.success(request, "申请资料已更新，请等待社团管理员审核。")
            return redirect("registration_status")
    return render(request, "accounts/status.html", {"form": form, "decision": user.reviews.first()})


@admin_page
@require_http_methods(["GET", "POST"])
def registrations(request):
    if request.method == "POST":
        try:
            user = enrollment.review(request.user, number(request, "id"), number(request, "version"),
                                     request.POST.get("action"), request.POST.get("reason", ""))
            messages.success(request, f"{user.name} 的注册申请{user.get_membership_display()}。")
        except BusinessError as error:
            messages.error(request, str(error))
        return redirect("registrations")
    history = request.GET.get("tab") == "history"
    query = User.objects.filter(is_active=True, membership="pending", role="member").select_related("invitation").order_by("submitted_at", "id")
    if history:
        query = RegistrationReview.objects.select_related("applicant", "reviewer")
    term = request.GET.get("q", "").strip()[:150]
    if term:
        if history:
            query = query.filter(Q(applicant__username__icontains=term) | Q(submitted_name__icontains=term) |
                                 Q(submitted_student_id__icontains=term))
        else:
            query = query.filter(Q(username__icontains=term) | Q(display_name__icontains=term) |
                                 Q(student_id__icontains=term))
    return output(request, "accounts/registrations.html", "注册审核", active_page="members",
                  history=history, page=paginate(request, query))


@admin_page
@require_http_methods(["GET", "POST"])
def invites(request):
    creating = request.method == "POST" and request.POST.get("action") == "create"
    form = InvitationForm(request.POST if creating else None)
    code = issued = None
    if request.method == "POST":
        try:
            if creating:
                if form.is_valid():
                    issued, code = enrollment.issue(request.user, form.cleaned_data)
                    form = InvitationForm()
            elif request.POST.get("action") in ("revoke", "replace"):
                result = enrollment.change_invite(request.user, number(request, "id"), request.POST["action"] == "replace")
                if result:
                    issued, code = result
                else:
                    messages.success(request, "邀请码已停用。")
                    return redirect("invites")
            else:
                raise BusinessError("请选择有效操作。")
        except BusinessError as error:
            messages.error(request, str(error))
    return output(request, "accounts/invites.html", "邀请码管理", active_page="members",
                  form=form, page=paginate(request, Invitation.objects.select_related("issuer")),
                  code=code, issued=issued)
