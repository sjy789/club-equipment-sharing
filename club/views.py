import secrets
from datetime import datetime, timedelta, time
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from accounts.models import AuthEvent, User
from . import services as s
from .forms import (CategoryForm, DemandSet, DescriptionForm, FlexibleForm, ItemForm,
                    MemberForm, ReservationForm, RuleForm, TagForm, WindowSet)
from .models import (Accessory, Audit, Booking, Category, Credit, FairBatch, Fault,
                     Item, Loan, Notice, Occupancy, Photo, Plan, Rule, Tag, Task)


def page(function):
    return login_required(never_cache(function))


def admin_page(function):
    @wraps(function)
    def wrapped(request, *args, **kwargs):
        s.manager(request.user)
        return function(request, *args, **kwargs)
    return page(wrapped)


def scope(user):
    query = Booking.objects.select_related("owner", "current_plan", "proposed_plan").prefetch_related("current_plan__lines__item", "proposed_plan__lines__item")
    return query if user.role == "manager" else query.filter(owner=user)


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
    active = Loan.objects.filter(returned_at__isnull=True)
    if request.user.role != "manager":
        active = active.filter(borrower=request.user)
    show_welcome = request.session.pop("show_welcome", False)
    counts = {status: bookings.filter(status=status).count() for status in ["pending", "approved", "in_use", "waitlisted", "needs_adjustment"]}
    return output(request, "club/dashboard.html", "我的工作台", active_page="dashboard",
        show_welcome=show_welcome, today=timezone.localtime(), counts=counts,
        item_count=Item.objects.filter(bookable=True, status="normal").count(),
        overdue_count=active.filter(plan__end__lt=timezone.now()).count(),
        bookings=bookings[:6], notices=Notice.objects.filter(owner=request.user)[:4],
        events=AuthEvent.objects.filter(user=request.user)[:5],
        fault_count=Fault.objects.exclude(status="resolved").count() if request.user.role == "manager" else 0)


@page
def items(request):
    query = Item.objects.select_related("category").prefetch_related("tags")
    if request.GET.get("q"):
        word = request.GET["q"][:150]
        query = query.filter(Q(name__icontains=word) | Q(code__icontains=word) | Q(model__icontains=word) | Q(brand__icontains=word))
    for key in ["category", "status"]:
        value = request.GET.get(key)
        if value:
            if key == "category" and value.isdigit():
                query = query.filter(category_id=value)
            elif key == "status":
                query = query.filter(status=value)
    if request.GET.get("tag", "").isdigit():
        query = query.filter(tags__id=request.GET["tag"])
    results = paginate(request, query.distinct())
    if request.GET.get("start") and request.GET.get("end"):
        try:
            start, end = s.parse_datetime(request.GET["start"]), s.parse_datetime(request.GET["end"])
            if end <= start:
                raise s.BusinessError("结束时间必须晚于开始时间。")
            for item in results:
                item.target_available = s.available(item, start, end)
        except s.BusinessError as error:
            messages.error(request, str(error))
    return output(request, "club/items.html", "物品库", active_page="items", page=results,
                  categories=Category.objects.all(), tags=Tag.objects.all(), statuses=Item.Status.choices)


@page
def item_detail(request, pk):
    item = get_object_or_404(Item.objects.select_related("category").prefetch_related("accessories", "tags", "substitutes"), pk=pk)
    try:
        day = datetime.strptime(request.GET.get("date", timezone.localdate().isoformat()), "%Y-%m-%d").date()
    except ValueError:
        day = timezone.localdate()
    start = timezone.make_aware(datetime.combine(day, time()))
    occupancy = Occupancy.objects.filter(item=item, active=True, end__gt=start, start__lt=start + timedelta(days=7)).order_by("start")
    return output(request, "club/item_detail.html", item.name, active_page="items", item=item,
        occupied=occupancy, day=day, physical_out=Loan.objects.filter(item=item, returned_at__isnull=True).exists())


@admin_page
def item_edit(request, pk=None):
    item = get_object_or_404(Item, pk=pk) if pk else None
    initial = {"accessories_text": "\n".join(f"{a.name}|{a.quantity}" for a in item.accessories.all()), "revision": item.version} if item else {}
    form = ItemForm(request.POST or None, instance=item, initial=initial)
    if form.is_valid() and request.method == "POST":
        try:
            with s.business_transaction():
                old = Item.objects.get(pk=pk) if pk else None
                if old and form.cleaned_data.get("revision") != old.version:
                    raise s.BusinessError("物品档案或状态已变化，请刷新后再编辑。")
                changed = form.save(commit=False)
                if old:
                    changed.version = old.version + 1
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
                if (old and old.status != changed.status) or (old and old.bookable and not changed.bookable):
                    target_state = changed.status if changed.bookable else "retired"
                    changed.status = old.status
                    s.set_item_state(request.user, changed, target_state, "管理员维护物品档案")
            messages.success(request, "物品资料已保存，历史借出快照保持原样。")
            return redirect("item_detail", pk=changed.pk)
        except (s.BusinessError, IntegrityError) as error:
            form.add_error(None, str(error) if isinstance(error, s.BusinessError) else "编号或资料存在冲突。")
    return output(request, "club/form.html", "编辑物品" if item else "新增物品", active_page="items", form=form,
                  intro="每件主物品独立编号；完整检查要求借出、归还各上传至少一张照片。")


@admin_page
def categories(request):
    instance = Category.objects.filter(pk=request.GET.get("edit")).first() if request.GET.get("edit", "").isdigit() else None
    editing_tag = Tag.objects.filter(pk=request.GET.get("tag_edit")).first() if request.GET.get("tag_edit", "").isdigit() else None
    tag_action = request.POST.get("action") == "tag"
    form = CategoryForm(request.POST if request.method == "POST" and not tag_action else None, instance=instance)
    tag_form = TagForm(request.POST if tag_action else None, instance=editing_tag)
    if request.method == "POST" and tag_action and tag_form.is_valid():
        with s.business_transaction():
            value = tag_form.save()
            s.audit(request.user, "维护规格标签", details={"tag": value.pk, "name": value.name})
        return redirect("categories")
    if request.method == "POST" and not tag_action and form.is_valid():
        with s.business_transaction():
            value = form.save()
            s.audit(request.user, "维护物品类别", details={"category": value.pk, "name": value.name})
        return redirect("categories")
    return output(request, "club/categories.html", "类别与规格", form=form,
        categories=Category.objects.all(), tags=Tag.objects.all(), tag_form=tag_form, active_page="items")


def signed_choice(request, data, purpose, notes, choice=None, booking=None):
    payload = {"user": request.user.pk, "data": data, "purpose": purpose, "notes": notes,
               "booking": booking.pk if booking else None, "version": booking.version if booking else None}
    if choice:
        payload["selection"] = {"items": [i.pk for i in choice["items"]], "start": choice["start"].isoformat(), "end": choice["end"].isoformat()}
    return signing.dumps(payload, salt="club-choice", compress=True)


@page
def booking_new(request, pk=None):
    booking = get_object_or_404(scope(request.user).filter(owner=request.user), pk=pk) if pk else None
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
        initial["items"] = [request.GET["item"]]
    if flexible:
        form = FlexibleForm(request.POST or None, initial=initial)
        demands = DemandSet(request.POST or None, prefix="demands", initial=demands_initial)
        windows = WindowSet(request.POST or None, prefix="windows", initial=windows_initial)
    else:
        form = ReservationForm(request.POST or None, initial=initial)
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
                messages.success(request, "已加入候补；出现机会时会发送站内消息。")
                return redirect("booking_detail", pk=b.pk)
            if not flexible and intent == "submit":
                b = s.submit(request.user, data, cleaned["purpose"], cleaned["notes"],
                    selection={"items": [i.pk for i in cleaned["items"]], "start": cleaned["start"], "end": cleaned["end"]},
                    booking_id=pk, expected=expected(request) if booking else None)
                messages.success(request, "申请已保存，请查看审批状态。")
                return redirect("booking_detail", pk=b.pk)
            choices = s.search(data, exclude_booking=pk)
            for choice in choices:
                choice["token"] = signed_choice(request, data, cleaned["purpose"], cleaned["notes"], choice, booking)
            wait_token = signed_choice(request, data, cleaned["purpose"], cleaned["notes"], booking=booking)
            if not choices:
                form.add_error(None, "当前未找到满足规格、整组数量和连续时长的方案。可调整条件或主动加入候补。")
        except (s.BusinessError, IntegrityError) as error:
            form.add_error(None, str(error) if isinstance(error, s.BusinessError) else "相同需求已存在，或物品已被占用，请刷新。")
    return output(request, "club/booking_form.html", "调整预约" if booking else "新建预约", active_page="new",
        form=form, flexible=flexible, demands=demands, windows=windows, choices=choices, wait_token=wait_token, booking=booking, rules=s.rule())


@page
@require_POST
def confirm_choice(request):
    try:
        value = signing.loads(request.POST.get("token", ""), salt="club-choice", max_age=1800)
        if value["user"] != request.user.pk:
            raise PermissionDenied
        b = s.submit(request.user, value["data"], value["purpose"], value["notes"],
            selection=value.get("selection"), wait=request.POST.get("wait") == "1",
            booking_id=value.get("booking"), expected=value.get("version"))
        messages.success(request, "需求已保存，请查看当前审批或候补状态。")
        return redirect("booking_detail", pk=b.pk)
    except signing.BadSignature:
        messages.error(request, "方案已过期或无效，请重新搜索。")
    except (s.BusinessError, IntegrityError) as error:
        error_message(request, error)
    return redirect("booking_new")


@page
def bookings(request):
    query = scope(request.user)
    if request.GET.get("status"):
        query = query.filter(status=request.GET["status"])
    if request.GET.get("q"):
        q = request.GET["q"][:100]
        query = query.filter(Q(purpose__icontains=q) | Q(owner__display_name__icontains=q) | Q(owner__username__icontains=q) | Q(current_plan__lines__item__code__icontains=q) | Q(proposed_plan__lines__item__code__icontains=q))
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
        query = query.filter(proposed_plan__status="draft")
    return output(request, "club/bookings.html", "预约管理" if request.user.role == "manager" else "我的预约",
        page=paginate(request, query.distinct()), statuses=Booking.Status.choices, active_page="bookings")


@page
def booking_detail(request, pk):
    b = get_object_or_404(scope(request.user), pk=pk)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            v = expected(request)
            if action == "approve":
                s.approve(request.user, pk, v, request.POST.get("reason", ""), request.POST.get("override") == "on")
            elif action == "reject":
                s.reject(request.user, pk, v, request.POST.get("reason", ""))
            elif action == "cancel":
                s.cancel(request.user, pk, v)
            elif action == "notes":
                s.update_notes(request.user, pk, v, request.POST.get("notes", ""))
            else:
                raise s.BusinessError("未知操作。")
            messages.success(request, "操作已完成。")
        except (s.BusinessError, IntegrityError) as error:
            error_message(request, error)
        return redirect("booking_detail", pk=pk)
    choices = []
    if b.owner_id == request.user.pk and b.status in {"waitlisted", "needs_adjustment"} and not b.proposed_plan_id:
        data = {"requirements": b.requirements, "windows": b.windows, "duration_minutes": b.duration_minutes, "preference": b.preference}
        choices = s.search(data, exclude_booking=b.pk)
        for choice in choices:
            choice["token"] = signed_choice(request, data, b.purpose, b.notes, choice, b)
    metrics = s.fairness_info(b.proposed_plan) if b.proposed_plan else []
    blockers = s.fairness_blockers(b.proposed_plan) if b.proposed_plan and request.user.role == "manager" else []
    return output(request, "club/booking_detail.html", b.number, b=b, choices=choices,
        plans=b.plans.order_by("-number").prefetch_related("lines__item", "decisions__actor"),
        loans=b.loans.select_related("item").prefetch_related("inspections__photos", "inspections__actor"),
        timeline=b.timeline.select_related("actor"), metrics=metrics, blockers=blockers, active_page="bookings")


def check_payload(request, item_id, snapshot):
    prefix = str(item_id)
    rows = [{"quantity": request.POST.get(f"quantity_{prefix}_{index}", "-1"),
             "condition": request.POST.get(f"condition_{prefix}_{index}", "")}
            for index, _ in enumerate(snapshot["accessories"])]
    return {"confirmed": request.POST.get(f"confirmed_{prefix}") == "on", "checklist": rows,
            "photos": request.FILES.getlist(f"photos_{prefix}"), "notes": request.POST.get("notes", ""),
            "state": request.POST.get("state", "normal")}


@admin_page
def checkout(request, pk):
    b = get_object_or_404(scope(request.user), pk=pk)
    if not b.current_plan:
        raise Http404
    inspection_items = [{"item": i, "snapshot": s.snapshot_item(i)} for i in s.plan_items(b.current_plan)]
    if request.method == "POST":
        try:
            s.checkout(request.user, pk, expected(request), {str(x["item"].pk): check_payload(request, x["item"].pk, x["snapshot"]) for x in inspection_items})
            messages.success(request, "整组领用已确认。")
            return redirect("booking_detail", pk=pk)
        except (s.BusinessError, IntegrityError, ValueError) as error:
            error_message(request, error)
    return output(request, "club/inspection.html", "整组领用检查", b=b, inspection_items=inspection_items, active_page="loans", returning=False)


@admin_page
def return_item(request, pk):
    loan = get_object_or_404(Loan.objects.select_related("booking", "item"), pk=pk)
    if request.method == "POST":
        try:
            s.return_item(request.user, pk, check_payload(request, loan.item_id, loan.snapshot))
            messages.success(request, "该件物品归还已确认。")
            return redirect("booking_detail", pk=loan.booking_id)
        except (s.BusinessError, IntegrityError, ValueError) as error:
            error_message(request, error)
    return output(request, "club/inspection.html", "逐件归还检查", b=loan.booking, loan=loan,
        inspection_items=[{"item": loan.item, "snapshot": loan.snapshot}], active_page="loans", returning=True)


@page
@require_POST
def supplement(request, pk):
    loan = get_object_or_404(Loan if request.user.role == "manager" else Loan.objects.filter(borrower=request.user), pk=pk)
    try:
        s.supplement(request.user, pk, request.FILES.getlist("photos"), request.POST.get("notes", ""), request.POST.get("correction") == "on")
        messages.success(request, "补充材料已留痕保存。")
    except s.BusinessError as error:
        messages.error(request, str(error))
    return redirect("booking_detail", pk=loan.booking_id)


@page
def photo(request, pk):
    query = Photo.objects.select_related("inspection__loan")
    if request.user.role != "manager":
        query = query.filter(inspection__loan__borrower=request.user)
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
    query = Loan.objects.select_related("item", "booking", "borrower", "plan").order_by("-checked_out_at")
    if request.user.role != "manager":
        query = query.filter(borrower=request.user)
    if request.GET.get("status") == "active":
        query = query.filter(returned_at__isnull=True)
    elif request.GET.get("status") == "overdue":
        query = query.filter(returned_at__isnull=True, plan__end__lt=timezone.now())
    elif request.GET.get("status") == "returned":
        query = query.filter(returned_at__isnull=False)
    return output(request, "club/loans.html", "借还记录", page=paginate(request, query), active_page="loans")


@admin_page
def fairness(request):
    if request.method == "POST":
        batch = s.fair_allocate(request.user)
        messages.success(request, f"已完成第 {batch.pk} 批公平分配，结果见下方。")
        return redirect("fairness")
    plans = list(s.pending_plans().order_by("booking__queue_at"))
    for plan in plans:
        plan.metrics = s.fairness_info(plan)
        plan.blockers = s.fairness_blockers(plan)
    return output(request, "club/fairness.html", "公平分配", plans=plans,
        batches=FairBatch.objects.select_related("actor").order_by("-id")[:5], active_page="fairness")


@page
def faults(request):
    query = Fault.objects.select_related("item", "reporter", "booking").order_by("-created_at")
    if request.user.role != "manager":
        query = query.filter(Q(reporter=request.user) | Q(booking__owner=request.user)).distinct()
    if request.GET.get("status"):
        query = query.filter(status=request.GET["status"])
    return output(request, "club/faults.html", "异常与维修", page=paginate(request, query), active_page="faults")


@page
def fault_new(request):
    class FaultForm(DescriptionForm):
        item = forms.ModelChoiceField(label="相关物品", queryset=Item.objects.all())
        booking = forms.ModelChoiceField(label="关联预约", queryset=scope(request.user), required=False)
    form = FaultForm(request.POST or None, initial={"item": request.GET.get("item"), "booking": request.GET.get("booking")})
    if request.user.role != "manager":
        form.fields["item"].queryset = Item.objects.filter(loan__borrower=request.user).distinct()
    if request.method == "POST" and form.is_valid():
        try:
            value = s.report_fault(request.user, form.cleaned_data["item"].pk, form.cleaned_data["description"],
                                   form.cleaned_data["booking"].pk if form.cleaned_data["booking"] else None)
            messages.success(request, "问题报告已提交，物品状态由管理员确认。")
            return redirect("fault_detail", pk=value.pk)
        except s.BusinessError as error:
            form.add_error(None, str(error))
    return output(request, "club/form.html", "报告物品问题", form=form, active_page="faults")


@page
def fault_detail(request, pk):
    query = Fault.objects.select_related("item", "booking", "reporter")
    if request.user.role != "manager":
        query = query.filter(Q(reporter=request.user) | Q(booking__owner=request.user))
    fault = get_object_or_404(query, pk=pk)
    if request.method == "POST":
        try:
            s.handle_fault(request.user, pk, request.POST.get("action"), request.POST.get("notes", ""))
            messages.success(request, "处理记录已保存，相关预约已检查。")
        except s.BusinessError as error:
            messages.error(request, str(error))
        return redirect("fault_detail", pk=pk)
    affected = scope(request.user).filter(current_plan__lines__item=fault.item, status="needs_adjustment").distinct()
    return output(request, "club/fault_detail.html", "异常处理详情", fault=fault, affected=affected, active_page="faults")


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
    if request.GET.get("unread"):
        query = query.filter(read_at__isnull=True)
    return output(request, "club/notices.html", "消息中心", page=paginate(request, query), active_page="notices")


@admin_page
def members(request):
    form = MemberForm(request.POST if request.method == "POST" and request.POST.get("action") == "create" else None)
    temporary = None
    if request.method == "POST":
        try:
            with s.business_transaction():
                if request.POST.get("action") == "create" and form.is_valid():
                    temporary = secrets.token_urlsafe(12)
                    user = User.objects.create_user(**form.cleaned_data, password=temporary, role="member", must_change_password=True)
                    s.audit(request.user, "创建成员账号", details={"user": user.pk})
                    form = MemberForm()
                elif request.POST.get("action") in {"disable", "restore", "reset"}:
                    if not request.POST.get("id", "").isdigit():
                        raise s.BusinessError("请选择有效的成员账号。")
                    user = get_object_or_404(User, pk=request.POST.get("id"), role="member")
                    if request.POST["action"] == "reset":
                        temporary = secrets.token_urlsafe(12)
                        user.set_password(temporary)
                        user.must_change_password = True
                    else:
                        user.is_active = request.POST["action"] == "restore"
                    user.save()
                    s.audit(request.user, {"disable": "停用成员账号", "restore": "恢复成员账号", "reset": "重置成员密码"}[request.POST["action"]], details={"user": user.pk})
        except IntegrityError:
            form.add_error("username", "此账号已存在。")
        except s.BusinessError as error:
            error_message(request, error)
    query = User.objects.filter(role="member").order_by("username")
    if request.GET.get("q"):
        query = query.filter(Q(username__icontains=request.GET["q"]) | Q(display_name__icontains=request.GET["q"]))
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
        intro="借用时段支持跨日；以下办理时间只限制实际领用、归还。新规则不追溯取消已批准预约。公平指标按上海时区自然周、类别分别计算。")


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
    query = Loan.objects.select_related("item", "plan").filter(checked_out_at__lt=end).filter(Q(returned_at__gt=start) | Q(returned_at__isnull=True))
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
        hours = max(0, (stop - max(loan.checked_out_at, start)).total_seconds() / 3600)
        count = int(start <= loan.checked_out_at < end)
        total_hours += hours
        total_count += count
        ongoing += int(not loan.returned_at)
        late_hours = max(0, (stop - max(loan.plan.end, start)).total_seconds() / 3600)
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
    booking_query = scope(request.user).filter(created_at__gte=start, created_at__lt=end)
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
    return output(request, "club/statistics.html", "使用统计", active_page="statistics", first=first, last=last,
        categories=Category.objects.all(), items=Item.objects.all(), rows=ordered,
        total_hours=total_hours, total_count=total_count, plan_hours=plan_hours, ongoing=ongoing, overdue=overdue,
        overdue_hours=overdue_hours, adjustment_count=Audit.objects.filter(booking__in=booking_query, action="提交预约调整", created_at__gte=start, created_at__lt=end).count(),
        fault_count=faults_query.count(), distribution=distribution, application_count=booking_query.count())


def health(request):
    Rule.objects.exists()
    return HttpResponse("ok", content_type="text/plain")
