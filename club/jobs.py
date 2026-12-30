"""Transactional outbox and periodic scheduling. Safe with multiple workers."""
from datetime import timedelta
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from .trust import charge_overdue, score
from .urgent import expire_stale
from .models import Booking, Credit, Loan, Notice, Occupancy, Plan, Rule, Task
from .services import (audit, booking_notice, business, clock, close_proposal, enqueue,
                       fingerprint, parse_datetime, receivers, rule, search)


@business
def schedule():
    now = clock()
    for b in Booking.objects.select_related("current_plan", "proposed_plan").filter(status__in=["approved", "pending", "waitlisted", "needs_adjustment"]):
        if b.proposed_plan_id and b.proposed_plan.end <= now:
            close_proposal(b, "expired")
            if b.status == "pending":
                b.status = "expired"
            b.version += 1
            b.save()
            audit(None, "待审批方案过期", b)
        if b.status == "approved" and b.current_plan.end <= now and not b.loans.exists():
            Occupancy.objects.filter(plan=b.current_plan).update(active=False)
            Credit.objects.filter(plan=b.current_plan).update(active=False)
            Plan.objects.filter(pk=b.current_plan_id).update(status="expired")
            b.status = "needs_adjustment" if b.proposed_plan and b.proposed_plan.end > now else "expired"
            b.version += 1
            b.save()
            audit(None, "未领用预约过期", b)
        elif b.status in {"waitlisted", "needs_adjustment"} and all(parse_datetime(w["end"]) <= now for w in b.windows):
            b.status = "expired"
            b.version += 1
            b.save()
            audit(None, "候补时间窗口过期", b)
    expire_stale()
    for b in Booking.objects.filter(status="handover", current_plan__end__lte=now).select_related("owner"):
        for recipient in [b.owner, *receivers(b)]:
            enqueue(recipient, "交接超时，请核实实物", f"{b.number} 已到约定归还时间，尚未确认收货。请联系对方核实，物品仍保留占用。",
                    f"/bookings/{b.pk}/", f"handover-late:{b.pk}:{recipient.pk}", {"handover": b.pk})
    overdue = Booking.objects.filter(status="in_use", current_plan__end__lte=now,
        loans__returned_at=None, loans__return_requested_at=None, loans__isnull=False,
        track_trust=True, demo_key=None).select_related("current_plan", "owner").distinct()
    for b in overdue:
        charge_overdue(b, now)
    for loan in Loan.objects.filter(returned_at=None, return_requested_at=None, booking__status="in_use").select_related("plan", "booking", "borrower", "item__owner"):
        if loan.plan.end <= now:
            title, key = "物品已逾期，请尽快归还", "overdue"
        elif loan.plan.end - timedelta(minutes=rule().reminder_minutes) <= now:
            title, key = "借用即将到期", "due"
        else:
            continue
        attempt = loan.inspections.filter(phase="request").count()
        body = f"{loan.snapshot['name']}（{loan.snapshot['code']}）应于 {timezone.localtime(loan.plan.end):%m月%d日 %H:%M} 前归还。"
        if key == "overdue":
            body += f"当前信用分 {score(loan.borrower_id)} 分，请尽快线下归还。"
        booking_notice(loan.booking, title, body,
            f"{key}:{loan.pk}:{loan.plan_id}:{attempt}",
            {"loan": loan.pk, "plan": loan.plan_id})
        if key == "overdue" or loan.item.owner_id:
            for recipient in receivers(loan.booking):
                enqueue(recipient, "有逾期物品待处理" if key == "overdue" else "你出借的物品即将到期",
                    f"{loan.item.code} 尚未实际归还。", f"/bookings/{loan.booking_id}/",
                    f"admin-{key}:{loan.pk}:{recipient.pk}:{attempt}",
                    {"loan": loan.pk, "plan": loan.plan_id})
    for b in Booking.objects.filter(status__in=["waitlisted", "needs_adjustment"], proposed_plan__isnull=True):
        if b.last_offer_at and b.last_offer_at > now - timedelta(minutes=rule().waitlist_cooldown_minutes):
            continue
        data = {"requirements": b.requirements, "windows": b.windows,
                "duration_minutes": b.duration_minutes, "preference": b.preference}
        choices = search(data, exclude_booking=b.pk, limit=1)
        if choices:
            choice = choices[0]
            token = fingerprint({"start": choice["start"].isoformat(), "items": sorted(i.pk for i in choice["items"])})[:24]
            description = "、".join(f"{i.code} {i.name}" for i in choice["items"])
            description += f"；{timezone.localtime(choice['start']):%m月%d日 %H:%M} 至 {timezone.localtime(choice['end']):%m月%d日 %H:%M}。"
            booking_notice(b, "有新的可行方案", description + "请查看并确认；通知不预占物品，仍需审批。",
                f"offer:{b.pk}:{b.version}:{token}", {"booking": b.pk, "version": b.version,
                    "candidate": {"items": [i.pk for i in choice["items"]], "start": choice["start"].isoformat(), "end": choice["end"].isoformat()}})
            b.last_offer_at = now
            b.save(update_fields=["last_offer_at"])


def handover_task_current(guard, owner_id):
    if "handover" in guard:
        b = Booking.objects.filter(pk=guard["handover"], status="handover").select_related("current_plan").first()
        if not b or ("issue" in guard and bool(b.handover_issue) != guard["issue"]):
            return False
        if guard.get("issue") is False and b.handover_late:
            return False
    if "return" in guard:
        loan = Loan.objects.filter(pk=guard["return"], booking__status="in_use", returned_at=None,
                                   return_requested_at=guard["requested"]).select_related("booking").first()
        if not loan or not any(user.pk == owner_id for user in receivers(loan.booking)):
            return False
    if "help" in guard or "live" in guard:
        live = Booking.objects.filter(pk=guard.get("help") or guard.get("live"), status__in=["in_use", "handover"])
        if "help" in guard:
            live = live.filter(custodian=None).exclude(assistance="")
        return live.exists()
    if "approved" in guard:
        return Booking.objects.filter(current_plan_id=guard["approved"], status="approved").exists()
    if "impact" in guard:
        return Booking.objects.filter(pk=guard["impact"], status="needs_adjustment", proposed_plan=None).exists()
    return True


def process_jobs(limit=100):
    schedule()
    handled = 0
    for task_id in list(Task.objects.filter(done_at__isnull=True, due_at__lte=clock()).order_by("id").values_list("id", flat=True)[:limit]):
        try:
            with transaction.atomic():
                # Global business gate makes the lock order identical to services.
                Rule.objects.select_for_update().get(pk=1)
                task = Task.objects.select_for_update().get(pk=task_id)
                if task.done_at:
                    continue
                data = task.payload
                guard = data.get("guard") or {}
                valid = handover_task_current(guard, data["owner"])
                if "proposal" in guard:
                    valid = Booking.objects.filter(lender_id=data["owner"], proposed_plan_id=guard["proposal"],
                        proposed_plan__status="draft", status__in=["pending", "approved", "needs_adjustment"]).exists()
                if "loan" in guard:
                    valid = Loan.objects.filter(pk=guard["loan"], plan_id=guard["plan"], returned_at__isnull=True,
                        booking__current_plan_id=guard["plan"], booking__status="in_use", return_requested_at=None).exists()
                    if valid and task.event_key.startswith(("due:", "admin-due:")):
                        valid = Plan.objects.filter(pk=guard["plan"], end__gt=clock()).exists()
                if "booking" in guard:
                    valid = Booking.objects.filter(pk=guard["booking"], version=guard["version"],
                        status__in=["waitlisted", "needs_adjustment"]).exists()
                    if valid and guard.get("candidate"):
                        from .services import BusinessError, match_items
                        b = Booking.objects.get(pk=guard["booking"])
                        candidate = guard["candidate"]
                        begin, finish = parse_datetime(candidate["start"]), parse_datetime(candidate["end"])
                        try:
                            valid = begin >= clock() and bool(match_items(b.requirements, begin, finish, candidate["items"], b.pk, borrower_id=b.owner_id))
                        except BusinessError:
                            # A changed trust limit can invalidate a queued offer.
                            valid = False
                if valid:
                    Notice.objects.get_or_create(event_key=task.event_key, defaults={
                        "owner_id": data["owner"], "title": data["title"], "body": data["body"], "url": data["url"],
                    })
                task.done_at = clock()
                task.attempts += 1
                task.error = ""
                task.save()
                handled += 1
        except Exception as error:
            # Failed transaction has rolled back. Record failure independently.
            Task.objects.filter(pk=task_id, done_at__isnull=True).update(attempts=F("attempts") + 1,
                error=f"{type(error).__name__}: {str(error)[:400]}", due_at=clock() + timedelta(minutes=2))
    return handled
