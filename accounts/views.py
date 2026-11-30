from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .models import AuthEvent
from .services import is_throttled, record_failure, record_success, source_ip


def wants_json(request):
    return "application/json" in request.headers.get("Accept", "")


@never_cache
@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        if request.method == "POST" and wants_json(request):
            return JsonResponse({"redirect": "/workspace/"})
        return redirect("dashboard")
    if request.method == "GET":
        return render(request, "accounts/login.html")

    username = request.POST.get("username", "").strip()
    password = request.POST.get("password", "")
    error = "账号或密码不正确，或账户暂时无法登录。"
    status = 400
    ip = source_ip(request)
    if not username or not password:
        error = "请输入账号和密码。"
    elif len(username) > 150 or len(password) > 4096:
        pass
    elif is_throttled(username, ip):
        error = "尝试次数较多，请稍后再试。"
        status = 429
        AuthEvent.objects.create(kind=AuthEvent.Kind.THROTTLED, source_ip=ip)
    else:
        user = authenticate(request, username=username, password=password)
        if user is not None and user.is_active:
            login(request, user)
            request.session.set_expiry(7 * 86400 if request.POST.get("remember") == "on" else 0)
            request.session["show_welcome"] = True
            record_success(user, ip)
            if wants_json(request):
                return JsonResponse({"redirect": "/workspace/"})
            return redirect("dashboard")
        record_failure(username, ip)

    if wants_json(request):
        return JsonResponse({"error": error}, status=status)
    return render(request, "accounts/login.html", {"error": error, "username": username}, status=status)


@login_required
@never_cache
def dashboard(request):
    from club.views import dashboard as club_dashboard
    return club_dashboard(request)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def account_view(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        if user.must_change_password:
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
        update_session_auth_hash(request, user)
        AuthEvent.objects.create(user=user, kind=AuthEvent.Kind.PASSWORD, source_ip=source_ip(request))
        messages.success(request, "密码已更新，其他设备上的旧会话将失效。")
        return redirect("account")
    return render(request, "workspace/account.html", {"form": form, "active_page": "account"})


@login_required
@require_POST
def logout_view(request):
    AuthEvent.objects.create(user=request.user, kind=AuthEvent.Kind.LOGOUT, source_ip=source_ip(request))
    logout(request)
    return redirect("login")

