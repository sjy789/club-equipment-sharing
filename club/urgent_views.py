from datetime import timedelta

from django import forms
from django.contrib import messages
from django.db import IntegrityError
from django.db.models import Case, IntegerField, Q, When
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone

from . import availability, services as s, urgent, views
from .forms import LocalDateTime
from .models import Item, UrgentEvidence, UrgentRequest


class UrgentForm(forms.Form):
    item = forms.ModelChoiceField(label="社团物品", queryset=Item.catalog.filter(
        owner=None, status="normal", bookable=True).select_related("category"))
    start = forms.DateTimeField(label="开始时间", widget=LocalDateTime())
    end = forms.DateTimeField(label="归还时间", widget=LocalDateTime())
    reason = forms.CharField(label="紧急原因", max_length=1500, widget=forms.Textarea(
        attrs={"rows": 4, "placeholder": "请说明活动、时间要求，以及为什么需要这件物品。"}))


def visible(user):
    tickets = UrgentRequest.objects.select_related("item", "applicant").prefetch_related("conflicts")
    if user.role == "manager":
        return tickets
    return tickets.filter(Q(applicant=user) | (
        Q(conflicts__plan__booking__owner=user) & ~Q(message=""))).distinct()


@views.page
def index(request):
    tickets = visible(request.user).annotate(priority=Case(
        When(status__in=UrgentRequest.OPEN, then=0), default=1, output_field=IntegerField()
    )).order_by("priority", "-pk")
    return views.output(request, "club/urgent_list.html", "紧急预约",
        active_page="urgent" if request.user.role == "manager" else "bookings",
        page=views.paginate(request, tickets))


@views.student_page
def create(request):
    raw = request.POST.get("item") if request.method == "POST" else request.GET.get("item")
    chosen = None
    initial = {}
    periods = []
    if raw and raw.isascii() and raw.isdigit() and len(raw) <= 18:
        chosen = UrgentForm.base_fields["item"].queryset.filter(pk=raw).first()
    if chosen:
        initial["item"] = chosen
        day = max(views.calendar_day(request), timezone.localdate())
        start = views.midnight(day)
        periods = availability.busy_periods([chosen.pk], start, start + timedelta(days=7)).get(chosen.pk, [])
        now = timezone.localtime()
        earliest = now.replace(second=0, microsecond=0) + timedelta(minutes=15 - now.minute % 15)
        for a, b in periods:
            if b > max(earliest, start, a):
                first = max(earliest, start, a)
                initial.update(start=first, end=min(b, first + timedelta(hours=1)))
                break
    form = UrgentForm(request.POST if request.method == "POST" else None, initial=initial)
    if form.is_valid():
        data = form.cleaned_data
        try:
            ticket = urgent.submit(request.user, data["item"].pk, data["start"], data["end"],
                                   data["reason"], request.FILES.getlist("evidence"))
        except s.BusinessError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, "紧急预约已提交，请等待管理员审核。")
            return redirect("urgent_detail", pk=ticket.pk)
    return views.output(request, "club/urgent_form.html", "申请紧急预约", active_page="bookings",
                        form=form, chosen=chosen, periods=periods, rules=s.rule())


@views.page
def detail(request, pk):
    ticket = get_object_or_404(visible(request.user), pk=pk)
    if request.method == "POST":
        try:
            urgent.act(request.user, pk, request.POST.get("action"), request.POST.get("message", ""))
        except s.BusinessError as error:
            messages.error(request, str(error))
        except IntegrityError:
            messages.error(request, "预约状态已变化，本次操作已回滚。请核对最新时段。")
        else:
            ticket.refresh_from_db()
            if ticket.status == "expired":
                messages.error(request, ticket.resolution)
            elif ticket.status == "approved":
                messages.success(request, "紧急预约已生效，已生成正式预约。")
            else:
                messages.success(request, "已记录本次处理，相关人员将收到通知。")
        return redirect("urgent_detail", pk=pk)
    manager = request.user.role == "manager"
    rows = ticket.conflicts.select_related("plan__booking__owner").prefetch_related("plan__lines")
    if not manager:
        rows = rows.filter(plan__booking__owner=request.user)
    return views.output(request, "club/urgent_detail.html", "紧急预约详情", ticket=ticket, conflicts=rows,
        applicant=ticket.applicant_id == request.user.pk, can_reply=rows.filter(accepted_at=None).exists(),
        active_page="urgent" if manager else "bookings")


@views.page
def evidence(request, pk):
    files = UrgentEvidence.objects.all()
    if request.user.role != "manager":
        files = files.filter(request__applicant=request.user)
    value = get_object_or_404(files, pk=pk)
    try:
        return FileResponse(value.image.open("rb"), content_type="image/jpeg")
    except OSError:
        raise Http404
