import secrets

import segno
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db.models import OuterRef, Subquery
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.models import User
from . import services as s, trust, views
from .models import Booking, TrustEntry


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
                    member = get_object_or_404(User, pk=positive_id(data.get("member")), membership="approved")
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
            messages.success(request, result or "信任分记录已更新。")
        except s.BusinessError as error:
            messages.error(request, str(error))
        return redirect("trust")
    points = trust.score(user.pk)
    members = pending = None
    if manager:
        latest = TrustEntry.objects.filter(member_id=OuterRef("pk")).values("score")[:1]
        members = User.objects.filter(membership="approved").exclude(pk=user.pk).annotate(
            points=Subquery(latest)).order_by("display_name", "username")
        pending = TrustEntry.objects.exclude(appeal="").filter(reviewer=None).select_related("member", "booking")
    return views.output(request, "club/trust.html", "信任分", active_page="trust",
        points=points, rules=s.rule(), members=members,
        pending=pending, nonce=secrets.token_hex(16),
        page=views.paginate(request, user.trust_entries.select_related("booking", "reviewer")))


@views.page
def gallery(request, pk, photo_id):
    item = get_object_or_404(views.visible_items(request.user, detail=True), pk=pk)
    photo = get_object_or_404(item.gallery, pk=photo_id)
    try:
        return FileResponse(photo.image.open("rb"), content_type="image/jpeg")
    except OSError:
        raise Http404


@views.page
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


def qr_image(request, path, filename=None):
    response = HttpResponse(content_type="image/png")
    qr = segno.make_qr(request.build_absolute_uri(path), error="m")
    qr.save(response, kind="png", scale=10, border=4)
    if filename and request.GET.get("download"):
        response["Content-Disposition"] = f'attachment; filename="{filename}.png"'
    return response


@views.page
def item_qr(request, pk):
    get_object_or_404(views.visible_items(request.user, detail=True), pk=pk)
    return qr_image(request, reverse("item_detail", args=[pk]), f"item-{pk}")


SALT = "club.handover.v1"


def outstanding(booking, loan_id):
    if loan_id:
        return booking.status == "in_use" and booking.loans.filter(
            pk=loan_id, returned_at=None, return_requested_at__isnull=False).exists()
    return booking.status == "approved"


@views.page
def handover_qr(request, pk, loan_id):
    b = get_object_or_404(Booking, pk=pk, owner=request.user)
    if not outstanding(b, loan_id):
        raise Http404
    token = signing.dumps([b.pk, b.version, loan_id], salt=SALT)
    return qr_image(request, reverse("handover_scan", args=[token]))


@views.page
def handover_scan(request, token):
    try:
        pk, version, loan_id = signing.loads(token, salt=SALT, max_age=300)
    except signing.BadSignature:
        return HttpResponse("交接码无效或已过期，请借用人刷新预约详情。", status=410)
    b = get_object_or_404(Booking, pk=pk)
    if loan_id:
        s.require_receiver(request.user, b)
    else:
        s.require_handler(request.user, b.lender_id)
    if request.user.pk == b.owner_id:
        raise PermissionDenied
    # The inspection form posts back to this same URL. The business transaction
    # rechecks the signed revision under lock, so only one handover can commit.
    if (b.version != version or not outstanding(b, loan_id) or
            (request.method == "POST" and request.POST.get("version") != str(version))):
        return HttpResponse("交接已办理或记录已变化，请刷新预约详情。", status=410)
    return views.return_item(request, loan_id) if loan_id else views.checkout(request, pk)
