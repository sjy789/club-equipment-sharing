"""Negotiated replacement of conflicting club reservations under the Rule lock."""
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone

from . import services as s, trust
from .models import Booking, Item, Loan, Occupancy, Plan, UrgentRequest, UrgentConflict, UrgentEvidence


def conflicting_plans(item, start, end):
    active = Occupancy.objects.filter(item=item, active=True, start__lt=end, end__gt=start)
    pending = s.pending_lines().filter(item=item, plan__start__lt=end, plan__end__gt=start)
    ids = set(active.values_list("plan_id", flat=True)) | set(pending.values_list("plan_id", flat=True))
    return list(Plan.objects.filter(pk__in=ids).select_related("booking__owner").order_by("booking_id"))


def check_conflicts(applicant, item, start, end):
    if not applicant.approved or applicant.role != "member":
        raise s.BusinessError("申请人的学生账号不可用。")
    if item.owner_id or item.deleted_at or item.status != "normal" or not item.bookable:
        raise s.BusinessError("只有开放借用的社团物品可以申请紧急预约。")
    if Loan.objects.filter(item=item, returned_at=None, plan__end__lte=s.clock()).exists():
        raise s.BusinessError("该物品逾期未还，暂时不能安排紧急借用。")
    data = s.canonical([{"item": item.pk}], [{"start": start, "end": end}],
                       int((end - start).total_seconds() / 60))
    s.validate_time(start, end, data["windows"], data["duration_minutes"])
    plans = conflicting_plans(item, start, end)
    if not plans:
        raise s.BusinessError("该时段没有冲突，请直接普通预约。")
    for plan in plans:
        b = plan.booking
        if b.owner_id == applicant.pk:
            raise s.BusinessError("该时段包含你自己的预约，请在“我的预约”中调整。")
        if b.status in {"in_use", "handover"}:
            raise s.BusinessError("冲突物品已经交付，不能通过紧急预约撤销。")
        if b.lender_id or b.status not in {"pending", "approved"} or (b.current_plan_id and b.proposed_plan_id):
            raise s.BusinessError("原预约正在调整，请等调整完成后再申请。")
    return data, plans


def notify(ticket, recipient, title, body, event, *, link=None):
    url = link or reverse("urgent_detail", args=[ticket.pk])
    period = f"{timezone.localtime(ticket.start):%m月%d日 %H:%M} 至 {timezone.localtime(ticket.end):%m月%d日 %H:%M}"
    s.enqueue(recipient, title, f"{ticket.item.name}（{ticket.item.code}）{period}。{body}", url,
              f"urgent:{ticket.pk}:{event}:{recipient.pk}")


def notify_managers(ticket, title, body, event):
    for manager in s.managers():
        notify(ticket, manager, title, body, event)


def audit(ticket, actor, action):
    s.audit(actor, action, item=ticket.item, details={"urgent": ticket.pk, "status": ticket.status})


@s.business
def submit(actor, item_id, start, end, reason, files=()):
    s.require_student(actor)
    if not 1 <= len(reason.strip()) <= 1500:
        raise s.BusinessError("请填写紧急原因，最多 1500 字。")
    item = Item.catalog.filter(pk=item_id, owner=None).first()
    if not item:
        raise s.BusinessError("请选择社团物品。")
    data, plans = check_conflicts(actor, item, start, end)
    trust.check(actor.pk, data["requirements"])
    if UrgentRequest.objects.filter(applicant=actor, item=item, start=start, end=end,
                                    status__in=UrgentRequest.OPEN).exists():
        raise s.BusinessError("你已提交这个时段的紧急预约，请查看申请进度。")
    photos = s.prepare_photos(files)
    ticket = UrgentRequest.objects.create(applicant=actor, item=item, start=start, end=end, reason=reason.strip())
    UrgentConflict.objects.bulk_create([UrgentConflict(request=ticket, plan=p) for p in plans])
    for raw in photos:
        attachment = UrgentEvidence(request=ticket)
        attachment.image.save("evidence.jpg", ContentFile(raw))
    audit(ticket, actor, "提交紧急预约")
    notify_managers(ticket, "新的紧急预约", "请审核说明，核实后再向原预约人发起协商。", "review")
    return ticket


def close(ticket, actor, status, reason):
    negotiating = ticket.status == "negotiating"
    ticket.status, ticket.resolution = status, reason
    ticket.save(update_fields=["status", "resolution", "booking"])
    s.finish_prompts(*(f"urgent:{ticket.pk}:{stage}:" for stage in ("review", "ready", "progress")))
    s.finish_prompts(f"urgent:{ticket.pk}:ask-")
    audit(ticket, actor, "紧急预约" + ticket.get_status_display())
    if status != "approved":
        notify(ticket, ticket.applicant, "紧急预约" + ticket.get_status_display(), reason, "closed")
    if negotiating:
        for conflict in ticket.conflicts.select_related("plan__booking__owner"):
            b = conflict.plan.booking
            body = (f"你同意让出的原预约 {b.number} 已取消，不计爽约。" if status == "approved"
                    else f"本次协商已结束，未因该申请取消你的预约 {b.number}。")
            notify(ticket, b.owner, "紧急预约协商结果", body, f"result-{b.pk}",
                   link=reverse("booking_detail", args=[b.pk]))


def validate_current(ticket):
    if ticket.start < s.clock():
        close(ticket, None, "expired", "已过申请的开始时间。")
        return None
    try:
        data, plans = check_conflicts(ticket.applicant, ticket.item, ticket.start, ticket.end)
        if {p.pk for p in plans} != set(ticket.conflicts.values_list("plan_id", flat=True)):
            raise s.BusinessError("冲突已变化。")
    except s.BusinessError:
        close(ticket, None, "expired", "预约或物品状态已变化，请重新查看物品时间表。")
        return None
    return data


def expire_stale():
    # Invoked by the scheduler under the same lock as submit/checkout/approval.
    for ticket in UrgentRequest.objects.filter(status__in=UrgentRequest.OPEN).select_related("item", "applicant"):
        validate_current(ticket)


@s.business
def act(actor, pk, action, message=""):
    ticket = UrgentRequest.objects.select_for_update(of=("self",)).select_related("applicant", "item").get(pk=pk)
    if action in {"negotiate", "approve", "reject"}:
        s.manager(actor)
    elif action == "withdraw":
        s.require_student(actor)
        if actor.pk != ticket.applicant_id:
            raise PermissionDenied
    elif action in {"accept", "decline"}:
        s.require_student(actor)
        mine = ticket.conflicts.filter(plan__booking__owner=actor, accepted_at=None)
        if ticket.status != "negotiating" or not mine.exists():
            raise PermissionDenied
    else:
        raise PermissionDenied
    if not ticket.is_open:
        raise s.BusinessError("该申请已处理，请勿重复操作。")
    message = message.strip()
    if len(message) > 500:
        raise s.BusinessError("请将说明控制在 500 字以内。")
    if action == "reject":
        close(ticket, actor, "rejected", message or "管理员未批准本次紧急借用。")
        return
    if action == "withdraw":
        close(ticket, actor, "withdrawn", "申请人已撤回。")
        return
    data = validate_current(ticket)
    if not data:
        return
    if action == "negotiate":
        if ticket.status != "review" or not message:
            raise s.BusinessError("请填写发给原预约人的说明。")
        ticket.message, ticket.status = message, "negotiating"
        ticket.save(update_fields=["status", "message"])
        s.finish_prompts(f"urgent:{pk}:review:")
        for conflict in ticket.conflicts.select_related("plan__booking__owner"):
            b = conflict.plan.booking
            notify(ticket, b.owner, "请协商是否让出预约",
                   f"涉及你的预约 {b.number}。{message} 请进入详情选择是否让出，不同意不会影响原预约。", f"ask-{b.pk}")
        notify(ticket, ticket.applicant, "紧急预约协商中", "管理员已联系原预约人，请等待结果。", "progress")
        audit(ticket, actor, "发起紧急预约协商")
    elif action == "decline":
        close(ticket, actor, "rejected", "原预约人未同意让出，协商结束。")
        notify_managers(ticket, "紧急预约协商未通过", "原预约人未同意让出，原预约保留。", "declined")
    elif action == "accept":
        for c in mine.select_related("plan"):
            s.finish_prompts(f"urgent:{pk}:ask-{c.plan.booking_id}:")
        mine.update(accepted_at=s.clock())
        audit(ticket, actor, "同意让出原预约")
        if ticket.ready:
            notify_managers(ticket, "紧急预约待最终批准", "所有原预约人已同意，让出将在批准时生效。", "ready")
    else:
        if not ticket.ready:
            raise s.BusinessError("须先发起协商，且所有原预约人都同意后才能批准。")
        # Reusing normal submission and approval keeps every eligibility and
        # inventory check. Any failure rolls back the releases and notices too.
        for conflict in ticket.conflicts.select_related("plan__booking"):
            b = conflict.plan.booking
            s.release_uncollected(b)
            s.audit(actor, "协商同意让出，原预约已取消", booking=b, item=ticket.item,
                    details={"urgent": pk, "consent": conflict.accepted_at.isoformat()})
        waiting = Booking.objects.filter(owner=ticket.applicant, status="waitlisted",
                                         fingerprint=s.fingerprint(data)).first()
        new = s.submit(ticket.applicant, data, "紧急借用 · " + ticket.item.name,
                       booking_id=waiting.pk if waiting else None, expected=waiting.version if waiting else None,
                       selection={"items": [ticket.item_id], "start": ticket.start, "end": ticket.end},
                       auto_approve=False)
        ticket.booking = s.approve(actor, new.pk, new.version, "紧急预约协商通过")
        close(ticket, actor, "approved", "已生成正式预约。")
