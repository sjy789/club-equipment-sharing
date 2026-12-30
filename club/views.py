import secrets
from datetime import datetime, timedelta, time
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.files.base import ContentFile
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from accounts.models import AuthEvent, User
from accounts.enrollment import check_identity
from accounts.forms import StudentIDField
from . import availability, services as s, trust
from .models import ItemPhoto
from .forms import (CategoryForm, DemandSet, DescriptionForm, FlexibleForm, ItemForm,
                    MemberForm, ReservationForm, RuleForm, TagForm, WindowSet, SharingForm, SharingDates)
from .models import (Accessory, Audit, Booking, Category, Fault,
                     Item, Loan, Notice, Occupancy, Photo, Plan, Rule, Tag, Task, SharingWindow)


def page(function):
    return login_required(never_cache(function))


def student_page(function):
    @wraps(function)
    def wrapped(request, *args, **kwargs):
        s.require_student(request.user)
        return function(request, *args, **kwargs)
    return page(wrapped)


def admin_page(function):
    @wraps(function)
    def wrapped(request, *args, **kwargs):
        s.manager(request.user)
        return function(request, *args, **kwargs)
    return page(wrapped)


def booking_rows():
    return Booking.objects.select_related("owner", "lender", "current_plan", "proposed_plan", "custodian").prefetch_related("current_plan__lines__item", "proposed_plan__lines__item")


def incoming_requests(user):
    return Q(lender=user) & Exists(Plan.objects.filter(booking_id=OuterRef("pk")))


def scope(user, include_lending=False):
    visible = Q(owner=user)
    if user.role == "manager":
        visible = Q(lender=None) | Q(custodian=user, status__in=["handover", "in_use"])
    if include_lending and user.role == User.Role.MEMBER:
        visible |= incoming_requests(user)
    return booking_rows().filter(visible)


def loan_scope(user):
    visible = Q(borrower=user) | Q(item__owner=user)
    if user.role == "manager":
        visible = Q(item__owner=None) | Q(booking__custodian=user, booking__status__in=["handover", "in_use"])
    return Loan.objects.filter(visible)


def visible_items(user, *, detail=False):
    visible = Q(owner=None) | Q(owner=user) | Q(bookable=True, owner__is_active=True, owner__role=User.Role.MEMBER)
    if detail and user.role == User.Role.MEMBER:
        visible |= Q(pk__in=Plan.objects.filter(booking__owner=user).values("lines__item_id"))
    return Item.catalog.filter(visible).select_related("owner", "category").prefetch_related(
        "tags", "sharing_windows").annotate(starred=Exists(user.favorite_items.filter(pk=OuterRef("pk"))))


def annotate_windows(items):
    now = timezone.now()
    rules = s.rule()
    horizon = now + timedelta(days=rules.advance_days)
    for item in items:
        item.upcoming = [w for w in item.sharing_windows.all() if w.end > now]
        for w in item.upcoming:
            w.opens = w.start - timedelta(days=rules.advance_days)
            w.in_range = w.start <= horizon
        item.open_windows = [w for w in item.upcoming if w.in_range]


def output(request, template, title, **context):
    return render(request, template, {"page_title": title, **context})


def paginate(request, query, size=12):
    return Paginator(query, size).get_page(request.GET.get("page"))


def expected(request):
    try:
        return int(request.POST["version"])
    except (KeyError, ValueError):
        raise s.BusinessError("缺少有效版本，请刷新页面。")


def error_message(request, error):
    Audit.objects.create(actor=request.user, action="业务操作未完成", result="拒绝",
        reason=str(error)[:300] if isinstance(error, s.BusinessError) else "数据冲突，已整体回滚", details={"path": request.path[:200]})
    messages.error(request, str(error) if isinstance(error, s.BusinessError) else "数据已变化或存在冲突，操作已整体回滚，请刷新重试。")


@page
def dashboard(request):
    bookings = scope(request.user)
    is_manager = request.user.role == User.Role.MANAGER
    show_welcome = request.session.pop("show_welcome", False)
    counts = dict(bookings.order_by().values_list("status").annotate(total=Count("pk")))
    for status in ("pending", "approved", "in_use"):
        counts.setdefault(status, 0)
    if not is_manager:
        counts["in_use"] = bookings.filter(status="in_use").exclude(pk__in=overdue_bookings()).count()
    return output(request, "club/dashboard.html", "管理工作台" if is_manager else "我的工作台", active_page="dashboard",
        show_welcome=show_welcome, today=timezone.localtime(), counts=counts,
        assistance_count=s.assistance_queue(request.user).count() if request.user.role == "manager" else 0,
        delegated_count=bookings.filter(custodian=request.user, status__in=["handover", "in_use"]).count() if is_manager else 0,
        overdue_count=bookings.filter(pk__in=overdue_bookings()).count(),
        bookings=bookings.prefetch_related(Prefetch("loans", queryset=Loan.objects.select_related("plan")))[:6], notices=Notice.objects.filter(owner=request.user)[:4],
        fault_count=fault_scope(request.user).exclude(status="resolved").count())


def student_score(user):
    return trust.score(user.pk) if user.role == User.Role.MEMBER else None


def calendar_day(request):
    try:
        day = datetime.strptime(request.GET.get("date", ""), "%Y-%m-%d").date()
        if 1900 <= day.year <= 9998:
            return day
    except ValueError:
        pass
    return timezone.localdate()


def midnight(day):
    return timezone.make_aware(datetime.combine(day, time()))


@page
def items(request):
    day = calendar_day(request)
    selected_period = None
    query = visible_items(request.user)
    source = request.GET.get("source")
    if source == "club":
        query = query.filter(owner=None)
    elif source == "personal":
        query = query.filter(owner__isnull=False)
    elif source == "favorites" and request.user.role == User.Role.MEMBER:
        query = query.filter(starred=True)
    if request.GET.get("q"):
        word = request.GET["q"][:150]
        query = query.filter(Q(name__icontains=word) | Q(code__icontains=word) | Q(model__icontains=word) | Q(brand__icontains=word) | Q(owner__display_name__icontains=word))
    for key in ["category", "status"]:
        value = request.GET.get(key)
        if value:
            if key == "category" and value.isdigit():
                query = query.filter(category_id=value)
            elif key == "status":
                query = query.filter(status=value)
    if request.GET.get("tag", "").isdigit():
        query = query.filter(tags__id=request.GET["tag"])
    if request.GET.get("start") or request.GET.get("end"):
        try:
            start, end = s.parse_datetime(request.GET.get("start")), s.parse_datetime(request.GET.get("end"))
            s.validate_time(start, end, [{"start": start, "end": end}], int((end - start).total_seconds() // 60))
            day = timezone.localdate(start)
            selected_period = (timezone.localtime(start), timezone.localtime(end))
            pending = availability.pending_lines().filter(item_id=OuterRef("pk"), plan__start__lt=end, plan__end__gt=start)
            # Match the same rules as available(), before pagination.
            windows = SharingWindow.objects.filter(item_id=OuterRef("pk"), start__lte=start, end__gte=end)
            occupied = Occupancy.objects.filter(item_id=OuterRef("pk"), active=True, start__lt=end, end__gt=start)
            overdue = Loan.objects.filter(item_id=OuterRef("pk"), returned_at=None, plan__end__lte=s.clock())
            eligible = Q() if request.user.role == User.Role.MANAGER else trust.eligible(
                trust.score(request.user.pk), int((end - start).total_seconds() // 60))
            query = query.annotate(target_available=(
                Q(status="normal", bookable=True) & ~Q(owner=request.user)
                & eligible
                & (Q(owner=None) | (Q(owner__is_active=True) & Exists(windows)))
                & ~Exists(occupied) & ~Exists(pending) & ~Exists(overdue)))
            if request.GET.get("available"):
                query = query.filter(target_available=True)
        except s.BusinessError as error:
            messages.error(request, str(error))
    results = paginate(request, query.distinct())
    annotate_windows(results)
    availability.annotate_day(results, midnight(day), s.clock(), request.user, student_score(request.user))
    return output(request, "club/items.html", "物品管理" if request.user.role == User.Role.MANAGER else "物品库", active_page="items", page=results, day=day,
                  today=timezone.localdate(), selected_period=selected_period,
                  categories=Category.objects.all(), tags=Tag.objects.all(), statuses=Item.Status.choices)


@page
def item_detail(request, pk):
    item = get_object_or_404(visible_items(request.user, detail=True).prefetch_related("accessories"), pk=pk)
    annotate_windows([item])
    day = calendar_day(request)
    start = midnight(day)
    occupancy = availability.busy_periods([pk], start, start + timedelta(days=7)).get(pk, [])
    points = student_score(request.user)
    availability.annotate_day([item], start, s.clock(), request.user, points)
    related = scope(request.user, include_lending=True).filter(
        current_plan__lines__item=item, status__in=["approved", "handover", "in_use"]).distinct()
    return output(request, "club/item_detail.html", item.name, active_page="items", item=item,
        related=related[:5], points=points, eligible=points is not None and points >= (item.min_trust or 60),
        occupied=occupancy, day=day, substitutes=visible_items(request.user).filter(pk__in=item.substitutes.all()),
        physical_out=item.physical_out, today=timezone.localdate())


@page
def item_cover(request, pk):
    item = get_object_or_404(visible_items(request.user, detail=True), pk=pk)
    if not item.cover:
        raise Http404
    try:
        return FileResponse(item.cover.open("rb"), content_type="image/jpeg")
    except OSError:
        raise Http404


@student_page
def sharing(request):
    tab = request.GET.get("tab", "items")
    incoming = booking_rows().filter(incoming_requests(request.user))
    pending = incoming.filter(proposed_plan__status="draft", status__in=["pending", "approved", "needs_adjustment"])
    borrowed = incoming.filter(status__in=["handover", "in_use"])
    returns = borrowed.filter(loans__return_requested_at__isnull=False, loans__returned_at=None).distinct()
    queries = {"requests": incoming, "pending": pending, "active": borrowed, "returns": returns}
    if tab in queries:
        results = paginate(request, queries[tab])
    else:
        tab = "items"
        results = paginate(request, visible_items(request.user).filter(owner=request.user).order_by("-created_at"))
        annotate_windows(results)
    return output(request, "club/sharing.html", "我的共享", active_page="sharing", tab=tab,
                  page=results, pending_count=pending.count(), active_count=borrowed.count(), return_count=returns.count())


@student_page
def sharing_edit(request, pk=None):
    item = get_object_or_404(request.user.shared_items, pk=pk) if pk else None
    rules = s.rule()
    initial = {"revision": item.version, "accessories_text": "\n".join(
        f"{a.name}|{a.quantity}" for a in item.accessories.all())} if item else {}
    existing = item.sharing_windows.filter(end__gt=s.clock()) if item else []
    post = request.POST if request.method == "POST" else None
    form = SharingForm(post, request.FILES or None, owner=request.user, instance=item, initial=initial)
    dates = SharingDates(post, existing=existing)
    if post is not None and all([form.is_valid(), dates.is_valid()]):
        interval = dates.cleaned_data.get("interval")
        try:
            picture = form.cleaned_data.get("picture")
            prepared = s.prepare_photos([picture])[0] if picture else None
            extras = s.prepare_photos(request.FILES.getlist("gallery"))
            with s.business_transaction():
                current = get_object_or_404(request.user.shared_items.select_for_update(), pk=pk) if pk else None
                changed = form.save(commit=False)
                if current:
                    if form.cleaned_data.get("revision") != current.version:
                        raise s.BusinessError("物品已更新，请刷新后再编辑。")
                    reserved = Occupancy.objects.filter(item=current, active=True, end__gt=s.clock())
                    if interval:
                        start, end = interval
                        if reserved.exclude(start__gte=start, end__lte=end).exists():
                            raise s.BusinessError("共享日期必须覆盖已批准的预约。请保留原日期，或先与借用人协商取消。")
                        pending = availability.pending_lines().filter(item=current, plan__end__gt=s.clock())
                        if pending.exclude(plan__start__gte=start, plan__end__lte=end).exists():
                            raise s.BusinessError("新日期未覆盖待审核的预约，请先处理这些申请。")
                    if reserved.exists() and set(form.changed_data) - {"revision", "picture", "remove_picture", "description"}:
                        raise s.BusinessError("已有有效预约，暂时只能调整共享日期、照片和说明。")
                    changed.version = current.version + 1
                else:
                    changed.owner = request.user
                    changed.code = "P-" + secrets.token_hex(5).upper()
                if prepared:
                    changed.cover.save("cover.jpg", ContentFile(prepared), save=False)
                elif form.cleaned_data.get("remove_picture"):
                    changed.cover = ""
                changed.save()
                changed.gallery.filter(pk__in=[p.pk for p in changed.gallery.all()
                    if str(p.pk) in post.getlist("remove_gallery")]).delete()
                if changed.gallery.count() + len(extras) > 5:
                    raise s.BusinessError("除了封面，最多保留 5 张细节照片。")
                for raw in extras:
                    photo = ItemPhoto(item=changed)
                    photo.image.save("detail.jpg", ContentFile(raw))
                form.save_m2m()
                changed.accessories.all().delete()
                Accessory.objects.bulk_create([Accessory(item=changed, **row) for row in form.cleaned_data["accessories_text"]])
                details = {"version": changed.version}
                if interval:
                    changed.sharing_windows.all().delete()
                    SharingWindow.objects.create(item=changed, start=interval[0], end=interval[1])
                    details["windows"] = [[d.isoformat() for d in interval]]
                s.audit(request.user, "编辑个人物品" if current else "发布个人物品", item=changed, details=details)
            messages.success(request, "个人共享信息已保存。" if pk else "发布成功。收到借用申请后，你可以在“我的共享”中审批。")
            return redirect("item_detail", pk=changed.pk)
        except (s.BusinessError, IntegrityError) as error:
            form.add_error(None, str(error) if isinstance(error, s.BusinessError) else "资料发生冲突，请刷新后重试。")
    def fields(*names):
        return [form[name] for name in names if name in form.fields]

    extra_fields = fields("parameters", "tags", "substitutes")
    form.fields["picture"].help_text = f"可选，支持 JPEG 或 PNG，最大 {rules.photo_mb} MB。"
    return output(request, "club/sharing_form.html", "编辑个人物品" if pk else "发布个人物品",
                  form=form, dates=dates, item=item, rules=rules, active_page="sharing",
                  basic_fields=fields("name", "category", "brand", "model", "condition", "reference_value"),
                  policy_fields=fields("max_loan_hours", "min_trust"),
                  picture_fields=fields("picture", "remove_picture"),
                  description_fields=fields("description", "precautions"),
                  handover_fields=fields("location", "inspection_mode", "accessories_text"),
                  extra_fields=extra_fields, advanced_errors=any(f.errors for f in extra_fields))


@student_page
@require_POST
def sharing_toggle(request, pk):
    try:
        with s.business_transaction():
            item = get_object_or_404(request.user.shared_items.select_for_update(), pk=pk)
            s.version(item, expected(request))
            if request.POST.get("action") == "renew":
                return redirect("sharing_edit", pk=item.pk)
            if not item.bookable and not item.sharing_windows.filter(end__gt=s.clock()).exists():
                raise s.BusinessError("请先编辑物品，填写有效共享日期后再恢复共享。")
            item.bookable = not item.bookable
            item.version += 1
            item.save(update_fields=["bookable", "version"])
            s.audit(request.user, "恢复个人共享" if item.bookable else "暂停个人共享", item=item)
        messages.success(request, "已恢复共享。" if item.bookable else "已暂停新预约。已批准和借用中的订单仍可办理交接。")
    except s.BusinessError as error:
        messages.error(request, str(error))
    return redirect("sharing")


@admin_page
def item_delete(request, pk):
    item = get_object_or_404(Item.catalog, pk=pk, owner=None)
    back = reverse("items") + ("?" + request.GET.urlencode() if request.GET else "")
    if request.method == "POST":
        if request.POST.get("confirm") != "delete":
            return redirect(back)
        try:
            s.delete_club_item(request.user, pk, expected(request))
        except s.BusinessError as error:
            messages.error(request, str(error))
            return redirect(request.get_full_path())
        messages.success(request, f"已删除“{item.name}”（{item.code}），历史记录已保留。")
        return redirect(back)
    return output(request, "club/item_delete.html", "删除物品", item=item,
                  blockers=s.removal_blockers(item).select_related("owner"), back=back, active_page="items")


@admin_page
def item_edit(request, pk=None):
    item = get_object_or_404(Item.catalog, pk=pk, owner=None) if pk else None
    initial = {"accessories_text": "\n".join(f"{a.name}|{a.quantity}" for a in item.accessories.all()), "revision": item.version} if item else {}
    form = ItemForm(request.POST or None, instance=item, initial=initial)
    if form.is_valid() and request.method == "POST":
        try:
            with s.business_transaction():
                old = get_object_or_404(Item.catalog, pk=pk, owner=None) if pk else None
                if old and form.cleaned_data.get("revision") != old.version:
                    raise s.BusinessError("物品档案或状态已变化，请刷新后再编辑。")
                changed = form.save(commit=False)
                if old:
                    changed.version = old.version + 1
                    if old.status == "lost" and changed.status != "lost":
                        raise s.BusinessError("请先在异常与维修中核实物品已找回。")
                    if old.status == "retired" and not old.bookable and changed.bookable and changed.status == "retired":
                        changed.status = "normal"
                if changed.status == "lost" and (not old or old.status != "lost"):
                    raise s.BusinessError("请从信用分页面核实丢失并结案。")
                if old and old.category_id != changed.category_id and Occupancy.objects.filter(item=old, active=True).exists():
                    raise s.BusinessError("存在有效预约时不能更改物品类别，请先处理相关预约。")
                changed.save()
                form.save_m2m()
                changed.substitutes.remove(changed)
                for name in form.cleaned_data["new_tags"].split(","):
                    if name.strip():
                        tag, _ = Tag.objects.get_or_create(name=name.strip()[:40])
                        changed.tags.add(tag)
                changed.accessories.all().delete()
                for row in form.cleaned_data["accessories_text"]:
                    Accessory.objects.create(item=changed, **row)
                s.audit(request.user, "修改物品" if old else "新增物品", item=changed,
                    details={"fields": form.changed_data})
                if old and old.status != changed.status:
                    target_state = changed.status
                    changed.status = old.status
                    s.set_item_state(request.user, changed, target_state, "管理员维护物品档案")
            messages.success(request, "物品资料已保存，历史借出快照保持原样。")
            return redirect("item_detail", pk=changed.pk)
        except (s.BusinessError, IntegrityError) as error:
            form.add_error(None, str(error) if isinstance(error, s.BusinessError) else "编号或资料存在冲突。")
    return output(request, "club/form.html", "编辑物品" if item else "新增物品", active_page="items", form=form,
                  intro="取消允许预约只暂停新申请，已批准的预约仍可领用。实物无法使用时，请修改运行状态并核对受影响的预约。")


@admin_page
def categories(request):
    instance = Category.objects.filter(pk=request.GET.get("edit")).first() if request.GET.get("edit", "").isdigit() else None
    tag_id = request.GET.get("tag_edit")
    editing_tag = None
    if tag_id is not None:
        if not tag_id.isascii() or not tag_id.isdigit() or len(tag_id) > 18:
            raise Http404
        editing_tag = Tag.objects.filter(pk=tag_id).first()
        if not editing_tag:
            messages.error(request, "该标签已被删除，请重新选择。")
            return redirect("categories")

    action = request.POST.get("action")
    delete_error = None
    if action == "delete_tag":
        if not editing_tag:
            raise Http404
        try:
            count = s.delete_tag(request.user, editing_tag.pk, request.POST.get("original_name"))
        except s.BusinessError as error:
            delete_error = str(error)
        else:
            messages.success(request, f"已删除标签“{editing_tag.name}”，保留了关联的 {count} 件物品。")
            return redirect("categories")

    saving_category = request.method == "POST" and not action
    form = CategoryForm(request.POST if saving_category else None, instance=instance)
    tag_form = TagForm(request.POST if action == "tag" else None, instance=editing_tag, auto_id="id_tag_%s")
    original_name = editing_tag.name if editing_tag else None
    if editing_tag or action == "tag":
        tag_form.fields["name"].widget.attrs["autofocus"] = True
    if action == "tag" and tag_form.is_valid():
        try:
            with s.business_transaction():
                if editing_tag and not Tag.objects.select_for_update().filter(
                        pk=editing_tag.pk, name=request.POST.get("original_name", original_name)).exists():
                    raise s.BusinessError("标签已变更或删除，请刷新后重新选择。")
                value = tag_form.save()
                s.audit(request.user, "修改规格标签" if editing_tag else "新增规格标签",
                        details={"tag": value.pk, "name": value.name, "previous": original_name})
        except IntegrityError:
            tag_form.add_error("name", "该标签名称已存在，请更换名称。")
        except s.BusinessError as error:
            messages.error(request, str(error))
            return redirect("categories")
        else:
            messages.success(request, f"已将“{original_name}”改为“{value.name}”。" if editing_tag
                             else f"已新增标签“{value.name}”。")
            return redirect("categories")
    if saving_category and form.is_valid():
        with s.business_transaction():
            value = form.save()
            s.audit(request.user, "维护物品类别", details={"category": value.pk, "name": value.name})
        return redirect("categories")
    return output(request, "club/categories.html", "类别与规格", form=form,
        categories=Category.objects.all(), tags=Tag.objects.all().order_by("pk"),
        editing_tag=editing_tag, original_name=original_name, tag_form=tag_form,
        delete_error=delete_error, active_page="categories")


def signed_choice(request, data, purpose, notes, choice=None, booking=None):
    payload = {"user": request.user.pk, "data": data, "purpose": purpose, "notes": notes,
               "booking": booking.pk if booking else None, "version": booking.version if booking else None}
    if choice:
        payload["selection"] = {"items": [i.pk for i in choice["items"]], "start": choice["start"].isoformat(), "end": choice["end"].isoformat()}
    return signing.dumps(payload, salt="club-choice", compress=True)


@student_page
def booking_new(request, pk=None):
    booking = get_object_or_404(scope(request.user).filter(owner=request.user), pk=pk) if pk else None
    inventory = s.inventory(request.user.pk, booking)
    selected_item = None
    preferred_date = calendar_day(request)
    flexible = request.GET.get("kind") == "flex"
    selected = booking.proposed_plan or booking.current_plan if booking else None
    initial = {"purpose": booking.purpose, "notes": booking.notes} if booking else {}
    demands_initial = [{"quantity": 1}]
    windows_initial = [{}]
    if booking:
        initial.update({"hours": booking.duration_minutes / 60, "preference": booking.preference})
        demands_initial = [{**value, "models": ", ".join(value.get("models", []))} for value in booking.requirements]
        windows_initial = [{"start": s.parse_datetime(w["start"]), "end": s.parse_datetime(w["end"])} for w in booking.windows]
        if selected:
            initial.update({"items": selected.lines.values_list("item_id", flat=True), "start": selected.start, "end": selected.end})
    elif request.GET.get("item", "").isdigit():
        selected_item = get_object_or_404(inventory.prefetch_related("sharing_windows"), pk=request.GET["item"])
        annotate_windows([selected_item])
        initial["items"] = [selected_item.pk]
        demands_initial = [{"item": selected_item.pk, "category": selected_item.category_id, "quantity": 1}]
        if request.GET.get("slot", "").isdigit():
            slot = next((w for w in selected_item.open_windows if str(w.pk) == request.GET["slot"]), None)
            if not slot:
                messages.warning(request, "该时段尚未开放或已失效，请重新选择。")
                return redirect("item_detail", pk=selected_item.pk)
            if slot.all_day:
                preferred_date = max(timezone.localdate(), timezone.localdate(slot.start))
            else:
                windows_initial = [{"start": slot.start, "end": slot.end}]
                if slot.start >= timezone.now():
                    initial["start"] = slot.start
                initial["end"] = (min(slot.end, slot.start + timedelta(hours=selected_item.max_loan_hours))
                                  if selected_item.max_loan_hours and slot.start >= timezone.now() else slot.end)
    rules, points = s.rule(), trust.score(request.user.pk)
    calendar = None
    if flexible:
        form = FlexibleForm(request.POST or None, initial=initial)
        demands = DemandSet(request.POST or None, prefix="demands", initial=demands_initial, form_kwargs={"inventory": inventory})
        windows = WindowSet(request.POST or None, prefix="windows", initial=windows_initial)
    else:
        inventory = inventory.filter(status="normal", bookable=True).prefetch_related("sharing_windows")
        calendar = availability.picker_data(inventory, rules, s.clock(), points, pk)
        calendar["count"] = min(rules.max_items, trust.limit(points)) if points < 90 else rules.max_items
        if not booking:
            if selected_item and selected_item.open_windows and not request.GET.get("date") and not request.GET.get("slot"):
                preferred_date = max(preferred_date, timezone.localdate(selected_item.open_windows[0].start))
            calendar["preferred"] = preferred_date.isoformat()
            if request.GET.get("start") and request.GET.get("end"):
                try:
                    initial.update(start=s.parse_datetime(request.GET["start"]), end=s.parse_datetime(request.GET["end"]))
                except s.BusinessError:
                    pass
        form = ReservationForm(request.POST or None, initial=initial, inventory=inventory)
        demands = windows = None
    choices, wait_token = [], None
    valid = form.is_valid() if request.method == "POST" else False
    if flexible and request.method == "POST":
        valid = demands.is_valid() and windows.is_valid() and valid
    if valid:
        try:
            cleaned = form.cleaned_data
            if flexible:
                reqs = [{"category": row["category"].pk, "item": row["item"].pk if row["item"] else None,
                         "quantity": row["quantity"], "tags": [t.pk for t in row["tags"]],
                         "models": row["models"].split(","), "substitute": row["substitute"]} for row in demands.cleaned_data]
                hours = cleaned["hours"] * 60
                if hours != int(hours):
                    raise s.BusinessError("借用时长需对应完整分钟。")
                raw_windows = [{"start": w["start"], "end": w["end"]} for w in windows.cleaned_data]
                data = s.canonical(reqs, raw_windows, int(hours), cleaned["preference"])
            else:
                reqs = [{"item": i.pk, "quantity": 1, "substitute": cleaned["substitute"]} for i in cleaned["items"]]
                minutes = int((cleaned["end"] - cleaned["start"]).total_seconds() // 60)
                data = s.canonical(reqs, [{"start": cleaned["start"], "end": cleaned["end"]}], minutes)
            intent = request.POST.get("intent", "search" if flexible else "submit")
            if intent == "wait":
                b = s.submit(request.user, data, cleaned["purpose"], cleaned["notes"], wait=True,
                             booking_id=pk, expected=expected(request) if booking else None)
                messages.success(request, submission_message(b))
                return redirect("booking_detail", pk=b.pk)
            if not flexible and intent == "submit":
                b = s.submit(request.user, data, cleaned["purpose"], cleaned["notes"],
                    selection={"items": [i.pk for i in cleaned["items"]], "start": cleaned["start"], "end": cleaned["end"]},
                    booking_id=pk, expected=expected(request) if booking else None)
                messages.success(request, submission_message(b))
                return redirect("booking_detail", pk=b.pk)
            trust.check(request.user.pk, data["requirements"])
            choices = s.search(data, exclude_booking=pk, borrower_id=request.user.pk)
            for choice in choices:
                choice["token"] = signed_choice(request, data, cleaned["purpose"], cleaned["notes"], choice, booking)
            wait_token = signed_choice(request, data, cleaned["purpose"], cleaned["notes"], booking=booking)
            if not choices:
                form.add_error(None, "当前未找到满足规格、整组数量和连续时长的方案。可调整条件或主动加入候补。")
        except (s.BusinessError, IntegrityError) as error:
            form.add_error(None, str(error) if isinstance(error, s.BusinessError) else "相同需求已存在，或物品已被占用，请刷新。")
    return output(request, "club/booking_form.html", "调整预约" if booking else "预约物品", active_page="bookings" if booking else "items",
        form=form, flexible=flexible, demands=demands, windows=windows, choices=choices, wait_token=wait_token,
        booking=booking, selected_item=selected_item, rules=rules, points=points, calendar=calendar)


def submission_message(b):
    if b.status == "waitlisted":
        return "已加入候补，出现可行方案时将发送站内消息。"
    if b.proposed_plan_id:
        if b.status == "approved":
            return "调整申请已提交，审批前原方案仍有效。"
        return "需求已保存，等待物主审批。" if b.lender_id else "需求已保存，等待管理员审批。"
    return f"申请已保存，当前状态为{b.get_status_display()}。"


@student_page
@require_POST
def confirm_choice(request):
    try:
        value = signing.loads(request.POST.get("token", ""), salt="club-choice", max_age=1800)
        if value["user"] != request.user.pk:
            raise PermissionDenied
        b = s.submit(request.user, value["data"], value["purpose"], value["notes"],
            selection=value.get("selection"), wait=request.POST.get("wait") == "1",
            booking_id=value.get("booking"), expected=value.get("version"))
        messages.success(request, submission_message(b))
        return redirect("booking_detail", pk=b.pk)
    except signing.BadSignature:
        messages.error(request, "方案已过期或无效，请重新搜索。")
    except (s.BusinessError, IntegrityError) as error:
        error_message(request, error)
    return redirect("booking_new")


def overdue_bookings():
    return Loan.objects.filter(booking__status="in_use", return_requested_at=None, returned_at=None,
                               plan__end__lte=s.clock()).values("booking_id")


@page
def bookings(request):
    query = scope(request.user).prefetch_related(Prefetch("loans", queryset=Loan.objects.select_related("plan")))
    status = request.GET.get("status")
    if status == "overdue":
        query = query.filter(pk__in=overdue_bookings())
    elif status == "in_use":
        query = query.filter(status=status).exclude(pk__in=overdue_bookings())
    elif status:
        query = query.filter(status=status)
    if request.GET.get("q"):
        q = request.GET["q"][:100]
        query = query.filter(Q(purpose__icontains=q) | Q(plans__lines__item__name__icontains=q) | Q(owner__display_name__icontains=q) | Q(owner__username__icontains=q) | Q(current_plan__lines__item__code__icontains=q) | Q(proposed_plan__lines__item__code__icontains=q))
    if request.GET.get("start") or request.GET.get("end"):
        try:
            low = timezone.make_aware(datetime.combine(datetime.strptime(request.GET["start"], "%Y-%m-%d").date(), time()))
            high = timezone.make_aware(datetime.combine(datetime.strptime(request.GET["end"], "%Y-%m-%d").date() + timedelta(days=1), time()))
            if high <= low:
                raise ValueError
            query = query.filter(Q(current_plan__start__lt=high, current_plan__end__gt=low) | Q(proposed_plan__start__lt=high, proposed_plan__end__gt=low))
        except (ValueError, KeyError):
            messages.error(request, "请同时填写有效的使用日期范围。")
    if request.GET.get("approvals") and request.user.role == "manager":
        query = query.filter(proposed_plan__status="draft", lender=None,
                             status__in=["pending", "approved", "needs_adjustment"]).exclude(owner=request.user)
    labels = {"approved": "待领取", "in_use": "使用中", "completed": "已归还或结案"}
    if request.user.role == User.Role.MANAGER:
        labels.update(approved="待借出", in_use="已借出")
    statuses = [(value, labels.get(value, label)) for value, label in Booking.Status.choices]
    statuses.insert(5, ("overdue", "逾期未归还"))
    return output(request, "club/bookings.html", "预约管理" if request.user.role == "manager" else "我的预约",
        page=paginate(request, query.distinct()), statuses=statuses, active_page="bookings")


@page
def booking_detail(request, pk):
    b = get_object_or_404(scope(request.user, include_lending=True), pk=pk)
    handler = s.can_handle(request.user, b.lender_id) and request.user.pk != b.owner_id
    delegated = b.custodian_id == request.user.pk
    if request.method == "POST":
        action = request.POST.get("action")
        if request.user.role == User.Role.MANAGER and action not in {"approve", "reject", "decline_return", "void_handover"}:
            raise PermissionDenied
        try:
            v = expected(request)
            if action == "approve":
                s.approve(request.user, pk, v, request.POST.get("reason", ""))
            elif action == "reject":
                s.reject(request.user, pk, v, request.POST.get("reason", ""))
            elif action == "cancel":
                s.cancel(request.user, pk, v)
            elif action == "notes":
                s.update_notes(request.user, pk, v, request.POST.get("notes", ""))
            elif action == "receipt":
                s.confirm_receipt(request.user, pk, v, request.POST.get("notes", ""), request.FILES.getlist("photos"))
            elif action == "help":
                s.ask_for_help(request.user, pk, v, request.POST.get("reason", ""))
            elif action in {"not_received", "void_handover"}:
                reason = request.POST.get("reason", "") if action == "not_received" else None
                s.failed_handover(request.user, pk, v, reason)
            elif action in {"request_return", "decline_return"}:
                raw = request.POST.get("loan", "")
                if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
                    raise Http404
                loan = get_object_or_404(b.loans, pk=int(raw))
                if action == "request_return":
                    s.request_return(request.user, loan.pk, request.POST.get("notes", ""), request.FILES.getlist("photos"), v)
                else:
                    s.decline_return(request.user, loan.pk, v, request.POST.get("reason", ""))
            else:
                raise s.BusinessError("未知操作。")
            messages.success(request, {
                "approve": "预约已批准，请按约定时间线下交接。",
                "reject": "本次方案已驳回，处理意见已发送给借用人。",
                "cancel": "预约已取消，占用已释放。", "notes": "备注已保存。",
                "receipt": "已确认收货。",
                "not_received": "已反馈未收货，等待出借方核实。", "void_handover": "双方已确认未交付，预约已取消。",
                "request_return": "归还申请已提交，等待验收。", "decline_return": "已退回申请，请借用人重新办理归还。",
                "help": "协助申请已提交，请等待管理员接手。",
            }[action])
            if delegated and action == "void_handover":
                return redirect("loans")
        except (s.BusinessError, IntegrityError) as error:
            error_message(request, error)
        return redirect("booking_detail", pk=pk)
    choices = []
    if request.user.role == User.Role.MEMBER and b.owner_id == request.user.pk and b.status in {"waitlisted", "needs_adjustment"} and not b.proposed_plan_id:
        data = {"requirements": b.requirements, "windows": b.windows, "duration_minutes": b.duration_minutes, "preference": b.preference}
        choices = s.search(data, exclude_booking=b.pk)
        for choice in choices:
            choice["token"] = signed_choice(request, data, b.purpose, b.notes, choice, b)
    pickup_at = None
    if b.status == "approved" and b.current_plan_id:
        pickup_at = b.current_plan.start - timedelta(minutes=s.rule().pickup_early_minutes)
    return output(request, "club/booking_detail.html", b.number, b=b, choices=choices, handler=handler,
        pickup_at=pickup_at, now=s.clock(), borrower_score=trust.score(b.owner_id), handoff=s.can_receive(request.user, b), delegated=delegated,
        approvable=handler and b.proposed_plan_id and b.status in {"pending", "approved", "needs_adjustment"},
        plans=b.plans.order_by("-number").prefetch_related("lines__item", "decisions__actor"),
        loans=b.loans.select_related("item").prefetch_related("inspections__photos", "inspections__actor"),
        timeline=b.timeline.select_related("actor"),
        active_page="sharing" if b.lender_id == request.user.pk else "bookings")


def check_payload(request, item_id, snapshot):
    prefix = str(item_id)
    rows = [{"quantity": request.POST.get(f"quantity_{prefix}_{index}", "-1"),
             "condition": request.POST.get(f"condition_{prefix}_{index}", "")}
            for index, _ in enumerate(snapshot["accessories"])]
    return {"confirmed": request.POST.get(f"confirmed_{prefix}") == "on", "checklist": rows,
            "photos": request.FILES.getlist(f"photos_{prefix}"), "notes": request.POST.get("notes", ""),
            "state": request.POST.get("state", "normal")}


@page
def checkout(request, pk):
    b = get_object_or_404(Booking, pk=pk)
    s.require_handler(request.user, b.lender_id)
    if request.user.pk == b.owner_id:
        raise PermissionDenied
    if not b.current_plan:
        raise Http404
    if not b.lender_id:
        if request.method == "POST":
            try:
                s.checkout(request.user, pk, expected(request))
                messages.success(request, "已确认借出，已发送归还期限。")
            except (s.BusinessError, IntegrityError) as error:
                error_message(request, error)
        return redirect("booking_detail", pk=pk)
    inspection_items = [{"item": i, "snapshot": s.snapshot_item(i)} for i in s.plan_items(b.current_plan)]
    if request.method == "POST":
        try:
            s.checkout(request.user, pk, expected(request), {str(x["item"].pk): check_payload(request, x["item"].pk, x["snapshot"]) for x in inspection_items})
            messages.success(request, "已确认交付，请借用人在预约详情中确认收货。")
            return redirect("booking_detail", pk=pk)
        except (s.BusinessError, IntegrityError, ValueError) as error:
            error_message(request, error)
    return output(request, "club/inspection.html", "整组领用检查", b=b, inspection_items=inspection_items, active_page="loans", returning=False)


@page
def return_item(request, pk):
    loan = get_object_or_404(Loan.objects.select_related("booking", "item"), pk=pk)
    s.require_receiver(request.user, loan.booking)
    if not loan.booking.lender_id:
        if request.method == "POST":
            try:
                s.return_item(request.user, pk, expected=expected(request))
                messages.success(request, f"{loan.snapshot['name']}已归还，已通知借用人。")
            except (s.BusinessError, IntegrityError) as error:
                error_message(request, error)
        return redirect("booking_detail", pk=loan.booking_id)
    if request.method == "POST":
        try:
            s.return_item(request.user, pk, check_payload(request, loan.item_id, loan.snapshot), expected(request))
            messages.success(request, "该件物品归还已确认。")
            if loan.booking.custodian_id == request.user.pk and not scope(request.user).filter(pk=loan.booking_id).exists():
                return redirect("loans")
            return redirect("booking_detail", pk=loan.booking_id)
        except (s.BusinessError, IntegrityError, ValueError) as error:
            error_message(request, error)
    return output(request, "club/inspection.html", "逐件归还检查", b=loan.booking, loan=loan,
        inspection_items=[{"item": loan.item, "snapshot": loan.snapshot}], active_page="loans", returning=True)


@page
@require_POST
def supplement(request, pk):
    loan = get_object_or_404(loan_scope(request.user), pk=pk)
    try:
        s.supplement(request.user, pk, request.FILES.getlist("photos"), request.POST.get("notes", ""), request.POST.get("correction") == "on")
        messages.success(request, "补充材料已留痕保存。")
    except s.BusinessError as error:
        messages.error(request, str(error))
    return redirect("booking_detail", pk=loan.booking_id)


@page
def photo(request, pk):
    query = Photo.objects.filter(inspection__loan__in=loan_scope(request.user))
    value = get_object_or_404(query, pk=pk)
    try:
        opened = value.image.open("rb")
    except OSError:
        raise Http404("照片文件暂不可用。")
    response = FileResponse(opened, content_type="image/jpeg",
        as_attachment=request.GET.get("download") == "1", filename=f"borrow-record-{value.pk}.jpg")
    response["Cache-Control"] = "private, no-store"
    return response


@page
def loans(request):
    if request.user.role == User.Role.MEMBER:
        status = request.GET.get("status")
        if request.method != "GET" or status in {"help", "delegated"}:
            raise PermissionDenied
        if status == "returns":
            return redirect(reverse("sharing") + "?tab=returns")
        target = {"active": "in_use", "overdue": "overdue", "returned": "completed",
                  "handover_late": "handover"}.get(status)
        return redirect(reverse("bookings") + (f"?status={target}" if target else ""))
    if request.method == "POST":
        s.manager(request.user)
        try:
            raw = request.POST.get("booking", "")
            if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
                raise s.BusinessError("请选择有效的协助申请。")
            b = s.accept_help(request.user, int(raw), expected(request), request.POST.get("reason", ""))
            messages.success(request, "已接手本单，请核对实物后办理交接。")
            return redirect("booking_detail", pk=b.pk)
        except s.BusinessError as error:
            error_message(request, error)
            return redirect(reverse("loans") + "?status=help")
    if request.GET.get("status") == "help":
        return output(request, "club/assistance.html", "交接协助", active_page="loans",
                      page=paginate(request, s.assistance_queue(request.user).select_related("owner", "lender")))
    query = loan_scope(request.user).select_related("item__owner", "booking", "borrower", "plan").order_by("-checked_out_at")
    if request.GET.get("status") == "active":
        query = query.filter(returned_at__isnull=True)
    elif request.GET.get("status") == "overdue":
        query = query.filter(booking__status="in_use", returned_at=None, return_requested_at=None, plan__end__lte=timezone.now())
    elif request.GET.get("status") == "returns":
        query = query.filter(returned_at=None, return_requested_at__isnull=False)
    elif request.GET.get("status") == "returned":
        query = query.filter(returned_at__isnull=False, lost=False).exclude(booking__status="cancelled")
    elif request.GET.get("status") == "lost":
        query = query.filter(lost=True)
    elif request.GET.get("status") == "handover_late":
        query = query.filter(booking__status="handover", plan__end__lte=s.clock())
    elif request.GET.get("status") == "delegated":
        query = query.filter(booking__custodian=request.user, returned_at=None)
    results = paginate(request, query)
    for loan in results:
        loan.can_return = (loan.booking.status == "in_use" and not loan.returned_at
                           and (not loan.booking.lender_id or loan.return_requested_at)
                           and s.can_receive(request.user, loan.booking))
    return output(request, "club/loans.html", "借还管理", page=results, active_page="loans")


def fault_scope(user):
    visible = Q(reporter=user) | Q(booking__owner=user) | Q(item__owner=user)
    if user.role == "manager":
        visible = Q(item__owner=None)
    return Fault.objects.select_related("item", "reporter", "booking").filter(visible)


@page
def faults(request):
    query = fault_scope(request.user).order_by("-created_at")
    if request.GET.get("status"):
        query = query.filter(status=request.GET["status"])
    return output(request, "club/faults.html", "异常与维修", page=paginate(request, query), active_page="faults")


@page
def fault_new(request):
    class FaultForm(DescriptionForm):
        item = forms.ModelChoiceField(label="相关物品", queryset=Item.objects.all())
        booking = forms.ModelChoiceField(label="关联预约", queryset=scope(request.user, include_lending=True),
            required=False, help_text="正在借用的物品可自动关联。报告历史借用问题时，请选择对应预约。")

        def clean(self):
            data = super().clean()
            item, booking = data.get("item"), data.get("booking")
            if item and not s.can_handle(request.user, item.owner_id):
                related = Loan.objects.filter(item=item, borrower=request.user).exclude(booking__status="cancelled")
                if booking and not related.filter(booking=booking).exists():
                    self.add_error("booking", "请选择你借用此物品时的预约。")
                elif not booking and not related.filter(returned_at=None).exists():
                    self.add_error("booking", "请为历史借用选择关联预约。")
            return data
    form = FaultForm(request.POST or None, initial={"item": request.GET.get("item"), "booking": request.GET.get("booking")})
    visible = Q(owner=request.user) | Q(loan__borrower=request.user)
    if request.user.role == "manager":
        visible |= Q(owner=None)
    form.fields["item"].queryset = Item.catalog.select_related("owner").filter(visible).distinct()
    if request.method == "POST" and form.is_valid():
        try:
            value = s.report_fault(request.user, form.cleaned_data["item"].pk, form.cleaned_data["description"],
                                   form.cleaned_data["booking"].pk if form.cleaned_data["booking"] else None)
            messages.success(request, "报告已提交，物品状态由出借方确认。")
            return redirect("fault_detail", pk=value.pk)
        except s.BusinessError as error:
            form.add_error(None, str(error))
    return output(request, "club/form.html", "报告物品问题", form=form, active_page="faults")


@page
def fault_detail(request, pk):
    fault = get_object_or_404(fault_scope(request.user), pk=pk)
    if request.method == "POST":
        try:
            s.handle_fault(request.user, pk, request.POST.get("action"), request.POST.get("notes", ""))
            messages.success(request, "处理记录已保存，相关预约已检查。")
        except s.BusinessError as error:
            messages.error(request, str(error))
        return redirect("fault_detail", pk=pk)
    affected = scope(request.user, include_lending=True).filter(current_plan__lines__item=fault.item, status="needs_adjustment").distinct()
    return output(request, "club/fault_detail.html", "异常处理详情", fault=fault, affected=affected,
                  handler=s.can_handle(request.user, fault.item.owner_id), active_page="faults")


@page
def notices(request):
    if request.method == "POST":
        query = Notice.objects.filter(owner=request.user)
        if request.POST.get("id"):
            if not request.POST["id"].isdigit():
                raise Http404
            value = get_object_or_404(query, pk=request.POST["id"])
            value.read_at = timezone.now()
            value.save(update_fields=["read_at"])
        else:
            query.filter(read_at__isnull=True).update(read_at=timezone.now())
        return redirect("notices")
    query = Notice.objects.filter(owner=request.user)
    if request.method == "GET":
        query.filter(read_at=None).update(read_at=timezone.now())
    return output(request, "club/notices.html", "消息中心", page=paginate(request, query), active_page="notices")


@admin_page
def members(request):
    form = MemberForm(request.POST if request.method == "POST" and request.POST.get("action") == "create" else None)
    temporary = None
    if request.method == "POST":
        try:
            with s.business_transaction():
                if request.POST.get("action") == "create" and form.is_valid():
                    check_identity(form.cleaned_data["username"], form.cleaned_data["student_id"])
                    temporary = secrets.token_urlsafe(12)
                    user = User.objects.create_user(**form.cleaned_data, password=temporary, role="member", must_change_password=True)
                    s.audit(request.user, "创建成员账号", details={"user": user.pk})
                    form = MemberForm()
                elif request.POST.get("action") in {"disable", "restore", "reset", "bind"}:
                    if not request.POST.get("id", "").isdigit():
                        raise s.BusinessError("请选择有效的成员账号。")
                    user = get_object_or_404(User, pk=request.POST.get("id"), role="member")
                    if request.POST["action"] == "bind":
                        if user.student_id or user.membership != User.Membership.APPROVED:
                            raise s.BusinessError("仅可为尚未绑定学号的正式成员补录学号。")
                        try:
                            student_id = StudentIDField().clean(request.POST.get("student_id"))
                        except ValidationError as error:
                            raise s.BusinessError(error.messages[0])
                        check_identity(user.username, student_id, exclude=user.pk)
                        user.student_id = student_id
                        user.save(update_fields=["student_id"])
                        s.audit(request.user, "补录成员学号", details={"user": user.pk})
                        messages.success(request, "已绑定学号，原登录账号仍然有效。")
                        return redirect("members")
                    if request.POST["action"] == "reset":
                        temporary = secrets.token_urlsafe(12)
                        user.set_password(temporary)
                        user.must_change_password = True
                    else:
                        if request.POST["action"] == "disable" and user.is_active:
                            s.prepare_disable(request.user, user)
                        user.is_active = request.POST["action"] == "restore"
                    user.save()
                    s.audit(request.user, {"disable": "停用成员账号", "restore": "恢复成员账号", "reset": "重置成员密码"}[request.POST["action"]], details={"user": user.pk})
                    if request.POST["action"] != "reset":
                        messages.success(request, "账号已恢复。" if user.is_active else "账号已停用，未交付预约已取消，已交付的出借订单由指定管理员协助交接。")
        except IntegrityError:
            temporary = None
            messages.error(request, "账号或学号已存在，请核对。")
        except s.BusinessError as error:
            error_message(request, error)
    live = ["handover", "in_use"]
    query = User.objects.filter(role="member").annotate(
        borrowed_count=Count("bookings", filter=Q(bookings__status__in=live), distinct=True),
        lent_count=Count("lending_requests", filter=Q(lending_requests__status__in=live), distinct=True),
        unused=Count("bookings", filter=Q(bookings__status__in=["approved", "pending", "needs_adjustment", "waitlisted"]), distinct=True),
        unused_lending=Count("lending_requests", filter=Q(lending_requests__status__in=["approved", "pending", "needs_adjustment", "waitlisted"]), distinct=True)
    ).order_by("username")
    if request.GET.get("q"):
        query = query.filter(Q(username__icontains=request.GET["q"]) | Q(display_name__icontains=request.GET["q"]) |
                             Q(student_id__icontains=request.GET["q"]))
    return output(request, "club/members.html", "成员管理", form=form, page=paginate(request, query),
        temporary=temporary, active_page="members")


@admin_page
def rules(request):
    form = RuleForm(request.POST or None, instance=s.rule())
    if request.method == "POST" and form.is_valid():
        with s.business_transaction():
            value = form.save(commit=False)
            value.version += 1
            value.save()
            s.audit(request.user, "修改业务规则", details={"version": value.version, "fields": form.changed_data})
        messages.success(request, "业务规则已更新，已批准方案保留原约定。")
        return redirect("rules")
    return output(request, "club/form.html", "业务规则", form=form, active_page="rules",
        intro="预约以 15 分钟为一档，可跨日。个人物品在共享日期内全天可约，社团物品由管理员在线下交接后登记。已批准预约保留原约定。")


@admin_page
def audits(request):
    query = Audit.objects.select_related("actor", "booking", "item")
    if request.GET.get("q"):
        word = request.GET["q"][:100]
        query = query.filter(Q(actor__display_name__icontains=word) | Q(actor__username__icontains=word) |
                             Q(action__icontains=word) | Q(item__code__icontains=word) | Q(reason__icontains=word))
    if request.GET.get("start"):
        try:
            query = query.filter(created_at__date__gte=datetime.strptime(request.GET["start"], "%Y-%m-%d").date())
        except ValueError:
            messages.error(request, "开始日期无效。")
    if request.GET.get("end"):
        try:
            query = query.filter(created_at__date__lte=datetime.strptime(request.GET["end"], "%Y-%m-%d").date())
        except ValueError:
            messages.error(request, "结束日期无效。")
    return output(request, "club/audits.html", "操作审计", page=paginate(request, query),
        auth_events=AuthEvent.objects.select_related("user").all()[:15], active_page="audits")


@admin_page
def tasks(request):
    if request.method == "POST":
        from .jobs import process_jobs
        if request.POST.get("retry", "").isdigit():
            Task.objects.filter(pk=request.POST["retry"], done_at__isnull=True).update(due_at=timezone.now())
        count = process_jobs()
        messages.success(request, f"本轮处理 {count} 个通知任务。后台进程会持续自动检查。")
        return redirect("tasks")
    return output(request, "club/tasks.html", "通知任务", page=paginate(request, Task.objects.order_by("-id")), active_page="tasks")


@page
def statistics(request):
    try:
        first = datetime.strptime(request.GET.get("start", (timezone.localdate() - timedelta(days=29)).isoformat()), "%Y-%m-%d").date()
        last = datetime.strptime(request.GET.get("end", timezone.localdate().isoformat()), "%Y-%m-%d").date()
        if last < first or (last - first).days > 730:
            raise ValueError
    except ValueError:
        first, last = timezone.localdate() - timedelta(days=29), timezone.localdate()
        messages.error(request, "日期范围无效，已显示最近 30 天。")
    start = timezone.make_aware(datetime.combine(first, time()))
    end = timezone.make_aware(datetime.combine(last + timedelta(days=1), time()))
    category = request.GET.get("category") if request.GET.get("category", "").isdigit() else None
    item_id = request.GET.get("item") if request.GET.get("item", "").isdigit() else None
    query = Loan.objects.select_related("item", "plan", "booking").filter(
        booking__status__in=["in_use", "completed"], checked_out_at__lt=end
    ).filter(Q(returned_at__gt=start) | Q(returned_at__isnull=True))
    planned = Plan.objects.filter(credits__active=True, start__lt=end, end__gt=start).distinct().prefetch_related("lines__item")
    if request.user.role != "manager":
        query = query.filter(borrower=request.user)
        planned = planned.filter(booking__owner=request.user)
    if category:
        query = query.filter(snapshot__category=int(category))
    if item_id:
        query = query.filter(item_id=item_id)
    rows, total_hours, total_count, ongoing, overdue, overdue_hours = {}, 0, 0, 0, 0, 0
    for loan in query:
        stop = min(loan.returned_at or timezone.now(), end)
        received = loan.booking.received_at or loan.checked_out_at
        if received >= end:
            continue
        hours = max(0, (stop - max(received, start)).total_seconds() / 3600)
        count = int(start <= received < end)
        total_hours += hours
        total_count += count
        ongoing += int(not loan.returned_at)
        effective = min(stop, loan.return_requested_at or stop)
        late_hours = max(0, (effective - max(loan.plan.end, start)).total_seconds() / 3600)
        overdue += int(late_hours > 0)
        overdue_hours += late_hours
        row = rows.setdefault(loan.item_id, {"name": loan.snapshot["name"], "code": loan.snapshot["code"], "hours": 0, "count": 0})
        row["hours"] += hours
        row["count"] += count
    plan_hours = 0
    for plan in planned:
        for line in plan.lines.all():
            if category and line.snapshot.get("category") != int(category):
                continue
            if item_id and line.item_id != int(item_id):
                continue
            plan_hours += max(0, (min(plan.end, end) - max(plan.start, start)).total_seconds() / 3600)
    ordered = sorted(rows.values(), key=lambda row: (-row["count"], -row["hours"], row["code"]))
    maximum = max([row["hours"] for row in ordered] or [1]) or 1
    for row in ordered:
        row["percent"] = round(row["hours"] / maximum * 100)
    booking_query = Booking.objects.filter(created_at__gte=start, created_at__lt=end)
    if request.user.role != "manager":
        booking_query = booking_query.filter(owner=request.user)
    if category:
        booking_query = booking_query.filter(plans__lines__snapshot__category=int(category)).distinct()
    if item_id:
        booking_query = booking_query.filter(plans__lines__item_id=item_id).distinct()
    distribution = [{"name": label, "count": booking_query.filter(status=status).count()} for status, label in Booking.Status.choices]
    faults_query = Fault.objects.filter(created_at__gte=start, created_at__lt=end).exclude(status="reported")
    if request.user.role != "manager":
        faults_query = faults_query.filter(Q(reporter=request.user) | Q(booking__owner=request.user)).distinct()
    if category:
        faults_query = faults_query.filter(item__category_id=category)
    if item_id:
        faults_query = faults_query.filter(item_id=item_id)
    return output(request, "club/statistics.html", "数据统计" if request.user.role == User.Role.MANAGER else "使用统计", active_page="statistics", first=first, last=last,
        categories=Category.objects.all(), items=visible_items(request.user, detail=True), rows=ordered,
        total_hours=total_hours, total_count=total_count, plan_hours=plan_hours, ongoing=ongoing, overdue=overdue,
        overdue_hours=overdue_hours, adjustment_count=Audit.objects.filter(booking__in=booking_query, action="提交预约调整", created_at__gte=start, created_at__lt=end).count(),
        fault_count=faults_query.count(), distribution=distribution, application_count=booking_query.count())


def health(request):
    Rule.objects.exists()
    return HttpResponse("ok", content_type="text/plain")
