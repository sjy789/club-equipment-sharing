"""Transactional outbox and periodic scheduling. Safe with multiple workers."""
from datetime import timedelta
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from .models import Booking, Credit, Loan, Notice, Occupancy, Plan, Rule, Task
from .services import (audit, booking_notice, business, clock, fingerprint, rule,
                       parse_datetime, search)


@business
def schedule():
    now = clock()
    for b in Booking.objects.select_related("current_plan", "proposed_plan").filter(status__in=["approved", "pending", "waitlisted", "needs_adjustment"]):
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
        elif b.status == "pending" and b.proposed_plan and b.proposed_plan.end <= now:
            b.status = "expired"
            b.version += 1
            b.save()
            audit(None, "待审批申请过期", b)
    for loan in Loan.objects.filter(returned_at__isnull=True).select_related("plan", "booking", "borrower"):
        if loan.plan.end <= now:
            title, key = "物品已逾期，请尽快归还", "overdue"
        elif loan.plan.end - timedelta(minutes=rule().reminder_minutes) <= now:
            title, key = "借用即将到期", "due"
        else:
            continue
        booking_notice(loan.booking, title, f"{loan.item.code} 的约定归还时间为 {timezone.localtime(loan.plan.end):%m月%d日 %H:%M}。",
            f"{key}:{loan.pk}:{loan.plan_id}", {"loan": loan.pk, "plan": loan.plan_id})
        if key == "overdue":
            from accounts.models import User
            from .services import enqueue
            for admin in User.objects.filter(role="manager", is_active=True):
                enqueue(admin, "有逾期物品待处理", f"{loan.item.code} 尚未实际归还。", f"/bookings/{loan.booking_id}/",
                    f"admin-overdue:{loan.pk}:{admin.pk}", {"loan": loan.pk, "plan": loan.plan_id})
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
                valid = True
                if "loan" in guard:
                    valid = Loan.objects.filter(pk=guard["loan"], plan_id=guard["plan"], returned_at__isnull=True,
                        booking__current_plan_id=guard["plan"], booking__status="in_use").exists()
                if "booking" in guard:
                    valid = Booking.objects.filter(pk=guard["booking"], version=guard["version"],
                        status__in=["waitlisted", "needs_adjustment"]).exists()
                    if valid and guard.get("candidate"):
                        from .services import match_items
                        b = Booking.objects.get(pk=guard["booking"])
                        candidate = guard["candidate"]
                        begin, finish = parse_datetime(candidate["start"]), parse_datetime(candidate["end"])
                        valid = begin >= clock() and bool(match_items(b.requirements, begin, finish, candidate["items"], b.pk))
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
