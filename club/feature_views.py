import secrets

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import OuterRef, Subquery
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import User
from . import services as s, trust, views
from .models import TrustEntry


def positive_id(raw):
    raw = str(raw).strip().removeprefix("CLB-")
    if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
        raise s.BusinessError("请输入有效编号。")
    return int(raw)


@views.page
def trust_page(request):
    user = request.user
    manager = user.role == User.Role.MANAGER
    if request.method == "POST":
        data = request.POST
        action, reason = data.get("action"), data.get("reason", "")
        result = None
        try:
            with s.business_transaction():
                if action in {"appeal", "restore", "uphold"}:
                    entries = TrustEntry.objects.select_for_update()
                    if action == "appeal":
                        s.require_student(user)
                        entries = entries.filter(member=user)
                    else:
                        s.manager(user)
                    entry = get_object_or_404(entries, pk=positive_id(data.get("entry")))
                    if action == "appeal":
                        trust.appeal(user, entry, reason)
                    else:
                        trust.resolve(user, entry, reason, action == "restore")
                elif action == "manage":
                    s.manager(user)
                    member = get_object_or_404(User, pk=positive_id(data.get("member")), role=User.Role.MEMBER, membership="approved")
                    kind = data.get("kind")
                    nonce = data.get("nonce", "")
                    if not nonce.isalnum() or len(nonce) != 32:
                        raise s.BusinessError("请刷新后提交。")
                    try:
                        delta = int(data.get("delta", "") or 0) if kind == "manual" else 0
                    except ValueError:
                        raise s.BusinessError("调整分值必须为整数。")
                    result = trust.manage(user, member, kind, reason, token=nonce, delta=delta, codes=data.get("codes", ""),
                        booking_id=None if kind == "manual" else positive_id(data.get("booking")))
                else:
                    raise s.BusinessError("请选择有效操作。")
            messages.success(request, result or "信用分记录已更新。")
        except s.BusinessError as error:
            messages.error(request, str(error))
        return redirect("trust")
    points = views.student_score(user)
    members = pending = None
    if manager:
        latest = TrustEntry.objects.filter(member_id=OuterRef("pk")).values("score")[:1]
        members = User.objects.filter(membership="approved", role=User.Role.MEMBER).annotate(
            points=Subquery(latest)).order_by("display_name", "username")
        pending = TrustEntry.objects.exclude(appeal="").filter(reviewer=None).select_related("member", "booking")
    return views.output(request, "club/trust.html", "成员信用管理" if manager else "信用分",
        active_page="members" if manager else "trust",
        points=points, rules=s.rule(), members=members,
        pending=pending, nonce=secrets.token_hex(16),
        page=None if manager else views.paginate(request, user.trust_entries.select_related("booking", "reviewer")))


@views.page
def gallery(request, pk, photo_id):
    item = get_object_or_404(views.visible_items(request.user, detail=True), pk=pk)
    photo = get_object_or_404(item.gallery, pk=photo_id)
    try:
        return FileResponse(photo.image.open("rb"), content_type="image/jpeg")
    except OSError:
        raise Http404


@views.student_page
@require_POST
def favorite(request, pk):
    item = get_object_or_404(views.visible_items(request.user), pk=pk)
    if item.owner_id == request.user.pk:
        raise PermissionDenied
    if request.POST.get("save") == "yes":
        item.favorites.add(request.user)
        messages.success(request, "已加入我的收藏。")
    else:
        item.favorites.remove(request.user)
        messages.success(request, "已取消收藏。")
    if request.POST.get("catalog") == "yes":
        return redirect(reverse("items") + ("?" + request.GET.urlencode() if request.GET else ""))
    return redirect("item_detail", pk=pk)
