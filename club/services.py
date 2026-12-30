"""Single business boundary for all booking, allocation and physical-loan writes.

Lock order: club Rule singleton -> booking -> ascending item IDs. The club-wide
gate is intentional: a course-sized club favors simple, correct serialization.
Database constraints additionally protect occupancy and actual possession.
"""
import hashlib
import io
import json
import math
from datetime import datetime, timedelta, time
from datetime import timezone as datetime_timezone
from functools import wraps
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from accounts.models import User
from . import trust
from .availability import busy_periods, pending_lines
from .models import (Accessory, Audit, Booking, Category, Credit, Decision, FairBatch,
                     Fault, Inspection, Item, Loan, Notice, Occupancy, Photo, Plan,
                     PlanItem, Rule, Tag, Task)


class BusinessError(ValueError):
    pass


def clock():
    return timezone.now()


def rule():
    return Rule.objects.get_or_create(pk=1)[0]


def business(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with transaction.atomic():
            rule()
            Rule.objects.select_for_update(of=('self',)).get(pk=1)
            return function(*args, **kwargs)
    return wrapped


@contextmanager
def business_transaction():
    with transaction.atomic():
        rule()
        Rule.objects.select_for_update(of=('self',)).get(pk=1)
        yield


def manager(actor):
    if not actor or not actor.approved or actor.role != User.Role.MANAGER:
        raise PermissionDenied("此操作需要社团管理员权限。")


def own(actor, booking):
    if not actor.approved or booking.owner_id != actor.pk:
        raise PermissionDenied("只能操作自己的申请。")


def can_handle(actor, lender_id):
    return bool(actor and actor.approved and
                (actor.pk == lender_id if lender_id else actor.role == User.Role.MANAGER))


def require_handler(actor, lender_id):
    if not can_handle(actor, lender_id):
        raise PermissionDenied("个人物品由物主处理，社团物品由社团管理员处理。")


def handlers(item):
    if item.owner_id:
        return [item.owner]
    return managers()


def managers():
    return User.objects.filter(role=User.Role.MANAGER, is_active=True, membership="approved")


def can_receive(actor, booking):
    """Delegation is limited to one live order. It never grants item management."""
    return bool(actor and actor.approved and actor.pk != booking.owner_id and (
        can_handle(actor, booking.lender_id) or (
            booking.lender_id and booking.custodian_id == actor.pk and
            actor.role == User.Role.MANAGER and booking.status in {"handover", "in_use"})))


def require_receiver(actor, booking):
    if not can_receive(actor, booking):
        raise PermissionDenied("请由出借方或本单受托管理员办理。")


def receivers(booking):
    if not booking.lender_id:
        return managers().exclude(pk=booking.owner_id)
    return User.objects.filter(pk__in=[booking.lender_id, booking.custodian_id],
                               is_active=True, membership="approved").exclude(pk=booking.owner_id)


def version(booking, expected):
    if expected is not None and int(expected) != booking.version:
        raise BusinessError("记录已更新，请刷新后再操作。")


def audit(actor, action, booking=None, item=None, reason="", details=None):
    Audit.objects.create(actor=actor, action=action, booking=booking, item=item,
                         reason=reason, details=details or {})


def enqueue(owner, title, body, url, key, guard=None):
    # This outbox row commits atomically with the business result. The worker
    # cannot read it until commit; a rollback also rolls back the notification.
    Task.objects.get_or_create(event_key=key, defaults={"due_at": clock(), "payload": {
        "owner": owner.pk, "title": title, "body": body, "url": url, "guard": guard,
    }})


def booking_notice(booking, title, body, key, guard=None):
    enqueue(booking.owner, title, body, f"/bookings/{booking.pk}/", key, guard)


def finish_prompts(*prefixes, exact=()):
    """Retain the message history while closing delivered and pending actions."""
    match = Q(event_key__in=exact)
    for prefix in prefixes:
        match |= Q(event_key__startswith=prefix)
    Task.objects.filter(match, done_at=None).update(done_at=clock())
    for notice in Notice.objects.filter(match).exclude(title__startswith="已处理 · "):
        notice.title = "已处理 · " + notice.title
        notice.read_at = notice.read_at or clock()
        notice.save(update_fields=["title", "read_at"])


def finish_loan_prompts(loan):
    finish_prompts(*(f"{kind}:{loan.pk}:" for kind in (
        "return-request", "decline", "due", "admin-due", "overdue", "admin-overdue", "in-use-fault")))


def finish_handover_prompts(b):
    finish_prompts(f"handover-late:{b.pk}:", f"handover-issue:{b.pk}:", exact=[f"checkout:{b.current_plan_id}"])


def finish_assistance(b):
    if b.assistance or b.custodian_id:
        finish_prompts(f"help:{b.pk}:", exact=[f"assigned-admin:{b.pk}", f"lender:{b.pk}:assistance"])
    if b.custodian_id:
        # The per-order grant ends now. Old reminders must not lead to a 404.
        Notice.objects.filter(owner_id=b.custodian_id, url=f"/bookings/{b.pk}/").update(url="/loans/?status=delegated")


def lender_notice(booking, title, body, key, guard=None):
    if booking.lender_id:
        enqueue(booking.lender, title, body, f"/bookings/{booking.pk}/", f"lender:{booking.pk}:{key}", guard)


def parse_datetime(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise BusinessError("请输入有效的日期和时间。")
    return timezone.make_aware(result) if timezone.is_naive(result) else result


def canonical(requirements, windows, duration, preference="time"):
    r = rule()
    if not requirements or len(requirements) > r.max_items:
        raise BusinessError(f"每单需要 1 至 {r.max_items} 项物品需求。")
    cleaned = []
    for value in requirements:
        quantity = int(value.get("quantity", 1))
        item_id = int(value["item"]) if value.get("item") else None
        category_id = int(value["category"]) if value.get("category") else None
        item = Item.objects.filter(pk=item_id).first() if item_id else None
        if item_id and not item:
            raise BusinessError("指定物品不存在。")
        if item:
            category_id = item.category_id
        if not Category.objects.filter(pk=category_id).exists() or not 1 <= quantity <= r.max_items:
            raise BusinessError("请选择有效类别和数量。")
        tags = sorted(set(int(x) for x in value.get("tags", [])))
        if Tag.objects.filter(pk__in=tags).count() != len(tags):
            raise BusinessError("规格标签无效。")
        models = sorted(set(str(x).strip()[:60].casefold() for x in value.get("models", []) if str(x).strip()))
        cleaned.append({"item": item_id, "category": category_id, "quantity": quantity,
                        "tags": tags, "models": models, "substitute": bool(item_id and value.get("substitute", False))})
    if sum(x["quantity"] for x in cleaned) > r.max_items:
        raise BusinessError(f"每单最多 {r.max_items} 件主物品。")
    duration = int(duration)
    if duration < r.slot_minutes or duration > r.max_days * 1440 or duration % r.slot_minutes:
        raise BusinessError(f"借用时长需为 {r.slot_minutes} 分钟的整数倍，最长 {r.max_days} 天。")
    if not windows or len(windows) > 10:
        raise BusinessError("请提供 1 至 10 个可接受时间窗口。")
    cleaned_windows = []
    for window in windows:
        start, end = parse_datetime(window["start"]), parse_datetime(window["end"])
        if end <= start or end - start < timedelta(minutes=duration):
            raise BusinessError("每个时间窗口必须能完整容纳一次连续借用。")
        if end <= clock() or start > clock() + timedelta(days=r.advance_days):
            raise BusinessError("时间窗口已失效或超出提前预约范围。")
        if end > clock() + timedelta(days=r.advance_days + r.max_days):
            raise BusinessError("时间窗口过长，请缩小日期范围。")
        cleaned_windows.append({"start": start.astimezone(datetime_timezone.utc).isoformat(), "end": end.astimezone(datetime_timezone.utc).isoformat()})
    merged = {}
    for value in cleaned:
        key = json.dumps({k: v for k, v in value.items() if k != "quantity"}, sort_keys=True)
        if key in merged:
            merged[key]["quantity"] += value["quantity"]
        else:
            merged[key] = value.copy()
    cleaned = [merged[key] for key in sorted(merged)]
    cleaned_windows = list({(w["start"], w["end"]): w for w in cleaned_windows}.values())
    cleaned_windows.sort(key=lambda x: x["start"])
    return {"requirements": cleaned, "windows": cleaned_windows,
            "duration_minutes": duration, "preference": preference if preference in {"time", "item"} else "time"}


def validate_time(start, end, windows, duration):
    r = rule()
    start, end = parse_datetime(start), parse_datetime(end)
    if start < clock() or end <= start:
        raise BusinessError("开始时间已经过去，或归还时间不晚于开始时间。")
    if int((end - start).total_seconds()) != duration * 60:
        raise BusinessError("所选时段与申请时长不一致。")
    if start > clock() + timedelta(days=r.advance_days) or duration > r.max_days * 1440:
        raise BusinessError("借用时长或提前预约范围超过当前规定。")
    for point in (start, end):
        local = timezone.localtime(point)
        if local.second or local.microsecond or (local.hour * 60 + local.minute) % r.slot_minutes:
            raise BusinessError(f"时间请对齐到 {r.slot_minutes} 分钟刻度。")
    if not any(parse_datetime(w["start"]) <= start and end <= parse_datetime(w["end"]) for w in windows):
        raise BusinessError("连续借用必须完整位于同一个可接受窗口内。")
    return start, end


def inventory(borrower_id, booking=None):
    items = Item.objects.select_related("owner").filter(
        Q(owner=None) | Q(owner__is_active=True, bookable=True)).exclude(owner_id=borrower_id)
    if booking and booking.plans.exists():
        items = items.filter(owner_id=booking.lender_id)
    return items


def item_pool(requirement, inventory_qs):
    items = inventory_qs.filter(category_id=requirement["category"], status="normal", bookable=True).prefetch_related("tags", "sharing_windows")
    preferred = requirement.get("item")
    if preferred:
        allowed = {preferred}
        if requirement["substitute"]:
            allowed.update(Item.objects.get(pk=preferred).substitutes.values_list("pk", flat=True))
        items = items.filter(pk__in=allowed)
    return sorted([item for item in items if
                   set(requirement["tags"]).issubset({tag.pk for tag in item.tags.all()})
                   and (not requirement["models"] or item.model.casefold() in {m.casefold() for m in requirement["models"]})],
                  key=lambda item: (item.pk != preferred, item.code))


def covers_period(item, start, end):
    if not item.owner_id:
        return True
    return item.owner.is_active and any(w.start <= start and w.end >= end for w in item.sharing_windows.all())


def available(item, start, end, exclude_booking=None, borrower_id=None, *, reviewing=False):
    if borrower_id and not Item.objects.filter(pk=item.pk).filter(
            trust.eligible(trust.score(borrower_id), int((end-start).total_seconds() / 60))).exists():
        return False
    if (item.status != "normal" or not item.bookable or end <= start
            or (item.owner_id and item.owner_id == borrower_id) or not covers_period(item, start, end)):
        return False
    occupied = Occupancy.objects.filter(item=item, active=True, start__lt=end, end__gt=start)
    if exclude_booking:
        occupied = occupied.exclude(plan__booking_id=exclude_booking)
    if occupied.exists():
        return False
    # Previously submitted competitors are resolved by the approval queue.
    if not reviewing and pending_lines(exclude_booking).filter(
            item=item, plan__start__lt=end, plan__end__gt=start).exists():
        return False
    # An overdue physical item has no trustworthy future release time.
    return not Loan.objects.filter(item=item, returned_at__isnull=True, plan__end__lte=clock()).exists()


def assign_slots(slots):
    """Augmenting-path bipartite matching; no factorial enumeration."""
    slots.sort(key=len)
    assigned, objects = {}, {}
    def augment(index, visited):
        for item in slots[index]:
            if item.pk in visited:
                continue
            visited.add(item.pk)
            objects[item.pk] = item
            if item.pk not in assigned or augment(assigned[item.pk], visited):
                assigned[item.pk] = index
                return True
        return False
    for index in range(len(slots)):
        if not augment(index, set()):
            return None
    return [objects[item_id] for item_id, index in sorted(assigned.items(), key=lambda pair: pair[1])]


def match_items(requirements, start, end, selected_ids=None, exclude_booking=None, *, borrower_id=None, reviewing=False):
    slots = []
    selected = set(selected_ids) if selected_ids is not None else None
    pool_items = inventory(borrower_id) if borrower_id else Item.objects.select_related("owner")
    if borrower_id:
        points = trust.check(borrower_id, requirements)
        pool_items = pool_items.filter(trust.eligible(points, int((end - start).total_seconds() / 60)))
    for requirement in requirements:
        pool = [i for i in item_pool(requirement, pool_items)
                if (selected is None or i.pk in selected) and available(i, start, end, exclude_booking, reviewing=reviewing)]
        slots.extend([pool] * requirement["quantity"])
    if selected is not None and len(selected) != len(slots):
        raise BusinessError("物品数量不符，或同一实物被重复选择。")
    result = assign_slots(slots)
    if result and len({i.owner_id for i in result}) != 1:
        raise BusinessError("每单只能选择同一出借方的物品，请将社团和不同物主的物品分开预约。")
    return result


def search(data, exclude_booking=None, limit=8, *, borrower_id=None):
    r = rule()
    booking = Booking.objects.get(pk=exclude_booking) if exclude_booking else None
    if booking:
        borrower_id = booking.owner_id
    candidates = inventory(borrower_id, booking) if borrower_id else Item.objects.select_related("owner")
    if borrower_id:
        try:
            points = trust.check(borrower_id, data["requirements"])
        except BusinessError:
            return []
        candidates = candidates.filter(trust.eligible(points, data["duration_minutes"]))
    pools = [item_pool(req, candidates) for req in data["requirements"]]
    # Each proposal has exactly one approver and one handover location per item.
    groups = []
    for lender_id in dict.fromkeys(i.owner_id for i in pools[0]):
        group = [[i for i in pool if i.owner_id == lender_id] for pool in pools]
        if all(len(pool) >= req["quantity"] for req, pool in zip(data["requirements"], group)):
            groups.append(group)
    if not groups:
        return []
    candidate_ids = {item.pk for pool in pools for item in pool}
    overdue_ids = set(Loan.objects.filter(item_id__in=candidate_ids, returned_at__isnull=True, plan__end__lte=clock()).values_list("item_id", flat=True))
    intervals = busy_periods(candidate_ids, clock(), clock() + timedelta(days=r.advance_days + r.max_days),
                             exclude_booking)
    results = []
    seen = set()
    for window in data["windows"]:
        start = max(parse_datetime(window["start"]), clock())
        local = timezone.localtime(start)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        slots = math.ceil((local - midnight).total_seconds() / (r.slot_minutes * 60))
        start = midnight + timedelta(minutes=slots * r.slot_minutes)
        ceiling = min(parse_datetime(window["end"]), clock() + timedelta(days=r.advance_days + r.max_days))
        steps = 0
        while start + timedelta(minutes=data["duration_minutes"]) <= ceiling and steps < 5000:
            if start > clock() + timedelta(days=r.advance_days):
                break
            end = start + timedelta(minutes=data["duration_minutes"])
            for group in groups:
                key = (start, group[0][0].owner_id)
                if key in seen:
                    continue
                slots = []
                for req, pool in zip(data["requirements"], group):
                    eligible = [i for i in pool if i.pk not in overdue_ids and covers_period(i, start, end)
                                and not any(a < end and b > start for a, b in intervals.get(i.pk, []))]
                    slots.extend([eligible] * req["quantity"])
                items = assign_slots(slots)
                if items:
                    preferred = {x["item"] for x in data["requirements"] if x["item"]}
                    substitutions = len(preferred - {i.pk for i in items})
                    results.append({"items": items, "start": start, "end": end,
                                    "substitutions": substitutions,
                                    "reason": ("使用符合条件的替代物品；" if substitutions else "符合指定物品及规格；") + ("采用较晚的可接受时段；" if start > min(parse_datetime(w["start"]) for w in data["windows"]) else "采用最早可接受时段；") + "整组在此连续时段可用"})
                    seen.add(key)
                    if len(results) >= 80:
                        break
            if len(results) >= 80:
                break
            start += timedelta(minutes=r.slot_minutes)
            steps += 1
        if len(results) >= 80:
            break
    results.sort(key=lambda x: ((x["substitutions"], x["start"]) if data["preference"] == "item" else (x["start"], x["substitutions"])))
    return results[:limit]


def fingerprint(data):
    substantive = {k: v for k, v in data.items() if k != "preference"}
    return hashlib.sha256(json.dumps(substantive, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def snapshot_item(item):
    return {"code": item.code, "name": item.name, "category": item.category_id,
            "category_name": item.category.name, "model": item.model,
            "inspection_mode": item.inspection_mode, "lender_id": item.owner_id,
            "provider": item.provider, "location": item.location,
            "condition": item.condition, "precautions": item.precautions,
            "min_trust": item.min_trust, "max_loan_hours": item.max_loan_hours,
            "reference_value": str(item.reference_value) if item.reference_value is not None else None,
            "accessories": list(item.accessories.values("name", "quantity"))}


def plan_items(plan):
    return [line.item for line in plan.lines.select_related("item", "item__category", "item__owner")]


def validate_plan(plan):
    b = plan.booking
    if not b.owner.is_active:
        raise BusinessError("申请成员已停用。")
    duration = int((plan.end - plan.start).total_seconds() // 60)
    validate_time(plan.start, plan.end, plan.windows, duration)
    ids = list(plan.lines.values_list("item_id", flat=True))
    matched = match_items(plan.requirements, plan.start, plan.end, ids, b.pk, borrower_id=b.owner_id, reviewing=True)
    if not matched or any(i.owner_id != b.lender_id for i in matched):
        raise BusinessError("整组物品当前无法借用，请检查共享时段、物品状态、正式占用及逾期情况。")


def week_start(point):
    day = timezone.localdate(point)
    return day - timedelta(days=day.weekday())


def credit_snapshot():
    return {f'{x["owner_id"]}:{x["category_id"]}:{x["week"].isoformat()}': x["total"]
            for x in Credit.objects.filter(active=True, plan__booking__lender=None).values("owner_id", "category_id", "week").annotate(total=Sum("minutes"))}


def credit_amount(snapshot, owner_id, category_id, point):
    return snapshot.get(f"{owner_id}:{category_id}:{week_start(point).isoformat()}", 0)


def fairness_info(plan, snapshot=None):
    snapshot = credit_snapshot() if snapshot is None else snapshot
    result = []
    for item in {i.category_id: i for i in plan_items(plan)}.values():
        point = plan.start
        while point < plan.end:
            week = week_start(point)
            result.append({"category": item.category.name, "category_id": item.category_id,
                "week": week.isoformat(), "minutes": credit_amount(snapshot, plan.booking.owner_id, item.category_id, point)})
            point = timezone.make_aware(datetime.combine(week + timedelta(days=7), time()))
    return result


def pending_plans():
    return Plan.objects.filter(status="draft", proposed_for__isnull=False, booking__lender=None,
        booking__status__in=["pending", "approved", "needs_adjustment"]).select_related("booking", "booking__owner")


def fairness_blockers(plan, snapshot=None):
    snapshot = credit_snapshot() if snapshot is None else snapshot
    ids = {i.pk: i for i in plan_items(plan)}
    blockers = []
    for other in pending_plans().exclude(pk=plan.pk).filter(start__lt=plan.end, end__gt=plan.start):
        shared = set(other.lines.values_list("item_id", flat=True)) & set(ids)
        if not shared:
            continue
        try:
            validate_plan(other)
        except BusinessError:
            continue
        point = max(plan.start, other.start)
        for category_id in {ids[i].category_id for i in shared}:
            candidate_key = (credit_amount(snapshot, plan.booking.owner_id, category_id, point), plan.booking.queue_at, plan.booking_id)
            other_key = (credit_amount(snapshot, other.booking.owner_id, category_id, point), other.booking.queue_at, other.booking_id)
            if other_key < candidate_key:
                blockers.append(other.booking.number)
                break
    return sorted(set(blockers))


def add_credits(plan):
    for item in plan_items(plan):
        point = plan.start
        while point < plan.end:
            week = week_start(point)
            boundary = timezone.make_aware(datetime.combine(week + timedelta(days=7), time()))
            end = min(boundary, plan.end)
            Credit.objects.create(plan=plan, owner=plan.booking.owner, category=item.category,
                                  week=week, minutes=int((end - point).total_seconds() // 60))
            point = end


@business
def submit(actor, data, purpose, notes="", selection=None, wait=False, booking_id=None, expected=None):
    if not actor.approved:
        raise PermissionDenied
    if not purpose.strip() or len(purpose) > 300 or len(notes) > 2000:
        raise BusinessError("请填写用途，并遵守字段长度限制。")
    data = canonical(data["requirements"], data["windows"], data["duration_minutes"], data.get("preference", "time"))
    fp = fingerprint(data)
    b = Booking.objects.select_for_update(of=('self',)).get(pk=booking_id) if booking_id else None
    if b:
        own(actor, b)
        version(b, expected)
        if b.status not in {"pending", "waitlisted", "approved", "needs_adjustment"}:
            raise BusinessError("当前状态不能修改；已领用物品请办理归还。")
        if wait and b.current_plan_id and b.current_plan.status == "approved":
            raise BusinessError("原预约仍有效，请选择可行的新方案申请调整，或取消后再加入候补。")
    points = trust.check(actor.pk, data["requirements"])
    duplicate = Booking.objects.filter(owner=actor, fingerprint=fp, status__in=["pending", "waitlisted", "approved", "handover", "in_use", "needs_adjustment"])
    if b:
        duplicate = duplicate.exclude(pk=b.pk)
    adjusting = Booking.objects.filter(owner=actor, status="approved", proposed_plan__isnull=False).select_related("current_plan")
    if b:
        adjusting = adjusting.exclude(pk=b.pk)
    if duplicate.exists() or any(plan_fingerprint(other.current_plan) == fp for other in adjusting):
        raise BusinessError("你已有相同的有效需求，请查看原申请，避免重复排队。")
    requested_ids = {req["item"] for req in data["requirements"] if req["item"]}
    if requested_ids:
        providers = list(inventory(actor.pk, b).filter(pk__in=requested_ids).values_list("owner_id", flat=True))
        if len(providers) != len(requested_ids):
            raise BusinessError("不能借用自己或已暂停共享的物品。更换出借方请另建预约。")
        if len(set(providers)) > 1:
            raise BusinessError("请按出借方分开预约，社团和不同物主的物品不能合为一单。")
        # A preferred item can be ineligible while a permitted substitute is eligible.
        checked = selection["items"] if selection and not wait else [
            req["item"] for req in data["requirements"] if not req["substitute"]]
        if Item.objects.filter(pk__in=checked).exclude(trust.eligible(points, data["duration_minutes"])).exists():
            raise BusinessError("请检查物主要求的最低信用分和最长借用时间。")
    items = None
    if selection and not wait:
        start, end = validate_time(selection["start"], selection["end"], data["windows"], data["duration_minutes"])
        selected_ids = [int(i) for i in selection["items"]]
        list(Item.objects.select_for_update(of=('self',)).filter(pk__in=selected_ids).order_by("pk"))
        items = match_items(data["requirements"], start, end, selected_ids, b.pk if b else None, borrower_id=actor.pk)
        if not items:
            raise BusinessError("所选物品在该时段不可用，请重新选择空闲时段或加入候补。")
        if b and b.plans.exists() and b.lender_id != items[0].owner_id:
            raise BusinessError("更换出借方请另建预约，原申请保持不变。")
        if not items[0].owner_id and actor.role == User.Role.MANAGER and not managers().exclude(pk=actor.pk).exists():
            raise BusinessError("管理员借用社团物品需要另一位管理员审批和交付。当前没有其他在岗管理员。")
    if not wait and items is None:
        raise BusinessError("请选择一个具体方案。")
    if b:
        previous_plan = b.proposed_plan or b.current_plan
        same_selection = items is not None and previous_plan is not None and previous_plan.start == start and previous_plan.end == end and set(previous_plan.lines.values_list("item_id", flat=True)) == {i.pk for i in items}
        if b.fingerprint == fp and same_selection and b.status in {"pending", "approved"}:
            prior = {"before_notes": b.notes, "after_notes": notes, "before_purpose": b.purpose, "after_purpose": purpose.strip()}
            b.notes, b.purpose, b.preference = notes, purpose.strip(), data["preference"]
            b.version += 1
            b.save(update_fields=["notes", "purpose", "preference", "version"])
            audit(actor, "更正申请说明", b, details=prior)
            return b
        keep_queue = b.status in {"waitlisted", "needs_adjustment"}
        if not keep_queue:
            b.queue_at = clock()
        if b.proposed_plan_id:
            Plan.objects.filter(pk=b.proposed_plan_id, status="draft").update(status="superseded")
        b.version += 1
    else:
        b = Booking(owner=actor, queue_at=clock())
    for key, value in data.items():
        setattr(b, key, value)
    b.fingerprint, b.purpose, b.notes = fp, purpose.strip(), notes
    if not b.current_plan_id or b.current_plan.status != "approved":
        b.status = "waitlisted" if wait else "pending"
    b.proposed_plan = None
    if items:
        b.lender_id = items[0].owner_id
    elif not b.pk or not b.plans.exists():
        # A private waitlist has no approver until the borrower selects a plan.
        b.lender_id = providers[0] if requested_ids else None
    b.save()
    if items:
        last_number = b.plans.order_by("-number").values_list("number", flat=True).first() or 0
        plan = Plan.objects.create(booking=b, number=last_number + 1, start=start, end=end,
            requirements=data["requirements"], windows=data["windows"],
            rule_snapshot={"version": rule().version, "max_days": rule().max_days,
                           "preference": b.preference, "purpose": b.purpose})
        for item in items:
            PlanItem.objects.create(plan=plan, item=item, snapshot=snapshot_item(item))
        b.proposed_plan = plan
        b.save(update_fields=["proposed_plan"])
    audit(actor, "提交预约调整" if b.current_plan_id else ("加入候补" if wait else "提交预约"), b)
    if items and b.lender_id:
        lender_notice(b, "个人物品有新的借用申请", f"{actor.name} 申请借用 {'、'.join(i.name for i in items)}，请查看并决定是否同意。",
                      f"request:{plan.pk}", {"proposal": plan.pk})
    if items and not b.lender_id and all(i.approval_mode == "simple" for i in items):
        try:
            with transaction.atomic():
                approve(None, b.pk, b.version, system=True)
                b.refresh_from_db()
        except BusinessError:
            pass  # Fairness/conflicts keep simplified requests in the approval queue.
    return b


@business
def approve(actor, booking_id, expected=None, reason="", override=False, snapshot=None, system=False):
    b = Booking.objects.select_for_update(of=('self',)).select_related("owner", "proposed_plan").get(pk=booking_id)
    if not system:
        require_handler(actor, b.lender_id)
    if not b.lender_id and (system and b.owner.role == User.Role.MANAGER or actor and actor.pk == b.owner_id):
        raise BusinessError("管理员本人的预约须由其他管理员审批和交付。")
    if b.lender_id and (system or override):
        raise BusinessError("个人物品必须由物主本人直接审批。")
    if not b.proposed_plan_id:
        if b.status == "approved":
            return b
        raise BusinessError("没有待审批方案。")
    version(b, expected)
    if b.status not in {"pending", "approved", "needs_adjustment"}:
        raise BusinessError("当前状态不能审批。")
    plan = b.proposed_plan
    trust.check(b.owner_id, plan.requirements, automatic=system or snapshot is not None)
    if system and any(i.approval_mode != "simple" for i in plan_items(plan)):
        raise BusinessError("完整审批物品必须由管理员处理。")
    list(Item.objects.select_for_update(of=('self',)).filter(pk__in=plan.lines.values("item_id")).order_by("pk"))
    validate_plan(plan)
    if not b.lender_id and snapshot is None:
        snapshot = credit_snapshot()
    blockers = [] if b.lender_id else fairness_blockers(plan, snapshot)
    if blockers and not override:
        raise BusinessError("公平顺序应先处理：" + "、".join(blockers))
    if override and (system or not reason.strip()):
        raise BusinessError("特殊调整公平顺序必须由管理员填写原因。")
    if b.current_plan_id:
        if b.loans.filter(returned_at__isnull=True).exists():
            raise BusinessError("原方案已领用，不能进行未领用调整。")
        Occupancy.objects.filter(plan_id=b.current_plan_id).update(active=False)
        Credit.objects.filter(plan_id=b.current_plan_id).update(active=False)
        Plan.objects.filter(pk=b.current_plan_id).update(status="superseded")
    for item in plan_items(plan):
        Occupancy.objects.create(plan=plan, item=item, start=plan.start, end=plan.end)
    plan.status = "approved"
    plan.save(update_fields=["status"])
    add_credits(plan)
    Decision.objects.create(plan=plan, actor=actor, action="auto_approve" if system else "approve", reason=reason,
        fairness={"strategy": "owner"} if b.lender_id else
        {"strategy": "category-week-v1", "metrics": fairness_info(plan, snapshot), "overridden": blockers if override else []})
    b.current_plan, b.proposed_plan, b.status = plan, None, "approved"
    b.version += 1
    b.save()
    audit(actor, "简化审批通过" if system else "审批通过", b, reason=reason, details={"plan": plan.number, "override": bool(override)})
    pickup = "、".join(f"{line.snapshot['name']}（{line.snapshot['location']}）" for line in plan.lines.all())
    booking_notice(b, "预约已批准", f"请于 {timezone.localtime(plan.start):%m月%d日 %H:%M} 线下领取{pickup}。",
                   f"approved:{plan.pk}", {"approved": plan.pk})
    return b


@business
def fair_allocate(actor):
    manager(actor)
    snapshot = credit_snapshot()
    batch = FairBatch.objects.create(actor=actor, snapshot=snapshot)
    results = []
    remaining = list(pending_plans().order_by("booking__queue_at", "booking_id"))
    while remaining:
        progressed = False
        for plan in remaining[:]:
            try:
                approve(actor, plan.booking_id, snapshot=snapshot)
                results.append({"booking": plan.booking.number, "result": "已批准"})
                remaining.remove(plan)
                progressed = True
            except BusinessError as error:
                if not str(error).startswith("公平顺序"):
                    results.append({"booking": plan.booking.number, "result": str(error)})
                    remaining.remove(plan)
                    progressed = True
        if not progressed:
            results.extend({"booking": p.booking.number, "result": "跨类别顺序相互制约；需查看各类别指标，特殊处理时填写原因"} for p in remaining)
            break
    batch.results = results
    batch.save()
    audit(actor, "执行公平分配", details={"batch": batch.pk, "results": results})
    return batch


def plan_fingerprint(plan):
    return fingerprint({"requirements": plan.requirements, "windows": plan.windows,
                        "duration_minutes": int((plan.end - plan.start).total_seconds() // 60)})


def restore_plan(booking):
    plan = booking.current_plan
    booking.requirements, booking.windows = plan.requirements, plan.windows
    booking.duration_minutes = int((plan.end - plan.start).total_seconds() // 60)
    booking.preference = plan.rule_snapshot.get("preference", booking.preference)
    booking.purpose = plan.rule_snapshot.get("purpose", booking.purpose)
    booking.fingerprint = plan_fingerprint(plan)


def close_proposal(booking, state, actor=None):
    if booking.proposed_plan_id:
        plan = booking.proposed_plan
        plan.status = state
        plan.save(update_fields=["status"])
        booking.proposed_plan = None
        if booking.current_plan_id and booking.current_plan.status == "approved":
            restore_plan(booking)
        if state != "rejected":
            audit(actor, "结束未决方案", booking, details={"plan": plan.number, "status": state})


@business
def reject(actor, booking_id, expected, reason):
    b = Booking.objects.select_for_update(of=('self',)).get(pk=booking_id)
    require_handler(actor, b.lender_id)
    version(b, expected)
    if actor.pk == b.owner_id:
        raise BusinessError("不能审批自己的预约，请取消申请或联系其他管理员。")
    if not b.proposed_plan_id or b.status not in {"pending", "approved", "needs_adjustment"} or not reason.strip():
        raise BusinessError("请选择待审批方案并填写驳回原因。")
    Decision.objects.create(plan=b.proposed_plan, actor=actor, action="reject", reason=reason)
    close_proposal(b, "rejected", actor)
    if not b.current_plan_id:
        b.status = "rejected"
    else:
        b.status = "approved" if b.current_plan.status == "approved" else "needs_adjustment"
    b.version += 1
    b.save()
    audit(actor, "驳回申请", b, reason=reason)
    booking_notice(b, "预约方案未通过", reason, f"rejected:{b.pk}:{b.version}")


@business
def cancel(actor, booking_id, expected=None):
    b = Booking.objects.select_for_update(of=('self',)).get(pk=booking_id)
    own(actor, b)
    if b.status == "cancelled":
        return b
    version(b, expected)
    if b.status not in {"pending", "waitlisted", "approved", "needs_adjustment"}:
        raise BusinessError("已领用物品请办理归还；历史记录不能取消。")
    Occupancy.objects.filter(plan__booking=b).update(active=False)
    Credit.objects.filter(plan__booking=b).update(active=False)
    b.plans.filter(status__in=["draft", "approved"]).update(status="invalid")
    b.status, b.proposed_plan = "cancelled", None
    b.version += 1
    b.save()
    audit(actor, "取消申请", b)
    if b.lender_id and b.plans.exists():
        lender_notice(b, "借用申请已取消", f"{b.number} 已由借用人取消。", "cancel")
    booking_notice(b, "申请已取消", "对应计划占用已释放，历史记录仍可查询。", f"cancel:{b.pk}:{b.version}")
    return b


@business
def update_notes(actor, booking_id, expected, notes):
    b = Booking.objects.select_for_update(of=('self',)).get(pk=booking_id)
    own(actor, b)
    version(b, expected)
    if len(notes) > 2000:
        raise BusinessError("备注不能超过 2000 字。")
    prior_notes = b.notes
    b.notes = notes
    b.version += 1
    b.save(update_fields=["notes", "version"])
    audit(actor, "更正备注", b, details={"before_notes": prior_notes, "after_notes": notes})


def handling_time():
    r = rule()
    hour = timezone.localtime(clock()).hour
    if not r.handling_open <= hour < r.handling_close:
        raise BusinessError(f"请在办理时间 {r.handling_open:02d}:00—{r.handling_close:02d}:00 内操作。")


def prepare_photos(files):
    r = rule()
    if len(files) > r.max_photos:
        raise BusinessError(f"每份记录最多 {r.max_photos} 张照片。")
    results = []
    for file in files:
        if file.size > r.photo_mb * 1024 * 1024:
            raise BusinessError(f"单张照片不能超过 {r.photo_mb} MB。")
        try:
            raw = file.read()
            with Image.open(io.BytesIO(raw)) as check:
                if check.format not in {"JPEG", "PNG"} or check.width * check.height > 20_000_000:
                    raise BusinessError("仅支持 JPEG、PNG，图像不得超过 2000 万像素。")
                check.verify()
            with Image.open(io.BytesIO(raw)) as image:
                image = image.convert("RGB")
                image.thumbnail((2560, 2560))
                buffer = io.BytesIO()
                image.save(buffer, "JPEG", quality=88)
                results.append(buffer.getvalue())
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise BusinessError("照片内容无法识别，请上传有效 JPEG 或 PNG。")
    return results


def inspect_payload(snapshot, payload, returning=False):
    if not payload.get("confirmed"):
        raise BusinessError("请逐件确认已核对主物品。")
    rows = []
    for index, expected in enumerate(snapshot["accessories"]):
        raw = payload.get("checklist", [])
        if index >= len(raw):
            raise BusinessError("请完整核对附件清单。")
        try:
            quantity = int(raw[index].get("quantity", -1))
        except (TypeError, ValueError):
            raise BusinessError("附件数量必须是有效整数。")
        condition = raw[index].get("condition", "")
        if not 0 <= quantity <= 1000 or condition not in {"good", "missing", "damaged"}:
            raise BusinessError("附件数量或状态无效。")
        if not returning and (quantity != expected["quantity"] or condition != "good"):
            raise BusinessError("借出前附件必须齐全且正常。")
        rows.append({**expected, "actual_quantity": quantity, "condition": condition})
    return rows


def save_inspection(loan, actor, phase, rows, notes, prepared):
    record = Inspection.objects.create(loan=loan, actor=actor, phase=phase, checklist=rows, notes=notes[:2000])
    for raw in prepared:
        photo = Photo(inspection=record)
        photo.image.save("photo.jpg", ContentFile(raw), save=True)
    return record


@business
def checkout(actor, booking_id, expected, checks=None):
    b = Booking.objects.select_for_update(of=('self',)).select_related("current_plan", "owner").get(pk=booking_id)
    require_handler(actor, b.lender_id)
    if actor.pk == b.owner_id:
        raise PermissionDenied("借用人不能代替出借方办理交接。")
    if b.status in {"handover", "in_use"}:
        return b
    version(b, expected)
    if b.status != "approved" or not b.current_plan or not b.owner.is_active:
        raise BusinessError("当前申请不能领用。")
    if b.lender_id:
        handling_time()
        if checks is None:
            raise BusinessError("请核对个人物品的交接清单。")
    plan = b.current_plan
    if not plan.start - timedelta(minutes=rule().pickup_early_minutes) <= clock() < plan.end:
        raise BusinessError("当前不在允许领用时段。")
    items = plan_items(plan)
    list(Item.objects.select_for_update(of=('self',)).filter(pk__in=[i.pk for i in items]).order_by("pk"))
    staged = []
    for item in items:
        if item.owner_id != b.lender_id or not covers_period(item, min(clock(), plan.start), plan.end):
            raise BusinessError("尚未进入物主公布的共享时段，或该时段已无法覆盖整次借用。")
        if item.status != "normal" or Loan.objects.filter(item=item, returned_at__isnull=True).exists():
            raise BusinessError(f"{item.code} 状态异常或尚未实际归还，整组不能领用。")
        now = clock()
        if now < plan.start and (
                Occupancy.objects.filter(item=item, active=True, start__lt=plan.start, end__gt=now).exclude(plan=plan).exists()
                or pending_lines(b.pk).filter(item=item, plan__start__lt=plan.start, plan__end__gt=now).exists()):
            raise BusinessError("提前领用会影响其他预约，请等待约定开始时间。")
        snapshot = snapshot_item(item)
        if checks is None:
            staged.append((item, snapshot, None, [], ""))
            continue
        payload = checks.get(str(item.pk), {})
        rows = inspect_payload(snapshot, payload)
        prepared = prepare_photos(payload.get("photos", []))
        if snapshot["inspection_mode"] == "full" and not prepared:
            raise BusinessError(f"{item.code} 需要至少一张借出外观照片。")
        staged.append((item, snapshot, rows, prepared, payload.get("notes", "")))
    for item, snapshot, rows, prepared, notes in staged:
        loan = Loan.objects.create(booking=b, plan=plan, item=item, borrower=b.owner, checkout_by=actor, snapshot=snapshot, checked_out_at=clock())
        if rows is not None:
            save_inspection(loan, actor, "out", rows, notes, prepared)
        if loan.checked_out_at < plan.start:
            Occupancy.objects.filter(plan=plan, item=item, active=True).update(start=loan.checked_out_at)
    if b.proposed_plan_id:
        close_proposal(b, "superseded", actor)
        booking_notice(b, "改期申请已撤回", "已按原方案办理交付，待审改期同时结束。", f"superseded:{plan.pk}")
    if b.lender_id:
        b.status = "handover"
        audit(actor, "出借方确认交付", b)
        booking_notice(b, "请确认收货", "请现场核对清单和物品，收到整组物品后确认收货。", f"checkout:{plan.pk}",
                       {"handover": b.pk, "issue": False})
    else:
        b.status, b.received_at = "in_use", clock()
        audit(actor, "管理员确认借出", b)
        names = "、".join(f"{i.name}（{i.code}）" for i in items)
        booking_notice(b, "物品已借出", f"{names}已借出，请于 {timezone.localtime(plan.end):%Y年%m月%d日 %H:%M} 前线下归还。",
                       f"checkout:{plan.pk}")
    b.version += 1
    b.save()
    return b


@business
def confirm_receipt(actor, booking_id, expected, notes="", photos=()):
    b = Booking.objects.select_for_update().get(pk=booking_id)
    own(actor, b)
    if b.status == "in_use":
        return b
    version(b, expected)
    if b.status != "handover" or not b.loans.exists():
        raise BusinessError("请等待出借方办理交付。")
    if notes or photos:
        save_inspection(b.loans.order_by("pk").first(), actor, "receipt", [], notes, prepare_photos(photos))
    b.status, b.received_at = "in_use", clock()
    finish_handover_prompts(b)
    b.handover_issue = ""
    b.version += 1
    b.save()
    audit(actor, "借用人确认整组收货", b)
    lender_notice(b, "借用人已确认收货", b.number, "received")
    return b


@business
def failed_handover(actor, booking_id, expected, reason=None):
    """Only release custody if both parties say nothing changed hands."""
    b = Booking.objects.select_for_update().get(pk=booking_id)
    version(b, expected)
    if b.status != "handover":
        raise BusinessError("当前订单不在交接中。")
    if reason is not None:
        own(actor, b)
        if b.handover_issue or not reason.strip() or len(reason) > 500:
            raise BusinessError("请填写未收货原因，不要重复提交。")
        b.handover_issue = reason.strip()
        finish_handover_prompts(b)
        audit(actor, "借用人反馈未收货", b, reason=b.handover_issue)
        for recipient in receivers(b):
            if recipient.pk != actor.pk:
                enqueue(recipient, "请核实未完成的交接", b.handover_issue,
                        f"/bookings/{b.pk}/", f"handover-issue:{b.pk}:{recipient.pk}",
                        {"handover": b.pk, "issue": True})
    else:
        require_receiver(actor, b)
        if not b.handover_issue:
            raise BusinessError("需先由借用人反馈未收货。")
        b.loans.update(returned_at=clock(), return_by=actor)
        finish_handover_prompts(b)
        finish_assistance(b)
        Occupancy.objects.filter(plan=b.current_plan).update(active=False)
        Credit.objects.filter(plan=b.current_plan).update(active=False)
        b.plans.filter(status__in=["draft", "approved"]).update(status="invalid")
        b.proposed_plan, b.status = None, "cancelled"
        audit(actor, "出借方确认未交付，撤销交接", b)
        booking_notice(b, "双方确认未交付", "本次预约已取消，未计入借用和信用分。", f"void:{b.pk}")
    b.version += 1
    b.save()
    return b


def assistance_queue(actor):
    manager(actor)
    return Booking.objects.filter(
        ~Q(assistance="") | Q(lender__is_active=False),
        status__in=["handover", "in_use"], lender__isnull=False, custodian=None,
    ).exclude(owner=actor).exclude(lender=actor)


@business
def ask_for_help(actor, booking_id, expected, reason):
    b = Booking.objects.select_for_update().get(pk=booking_id)
    own(actor, b)
    version(b, expected)
    if not b.lender_id or b.status not in {"handover", "in_use"} or b.custodian_id or b.assistance:
        raise BusinessError("仅能为交接中或借用中的个人订单申请一次协助。")
    if not 1 <= len(reason.strip()) <= 500:
        raise BusinessError("请简要说明联系物主的情况。")
    admins = list(managers().exclude(pk__in=[actor.pk, b.lender_id]))
    if not admins:
        raise BusinessError("当前没有可独立处理的管理员，请联系社团负责人安排其他管理员。")
    b.assistance = reason.strip()
    b.version += 1
    b.save(update_fields=["assistance", "version"])
    audit(actor, "申请管理员协助交接", b, reason=b.assistance)
    lender_notice(b, "借用人申请协助交接", f"{b.number} 请尽快联系借用人。", "assistance", {"help": b.pk})
    for admin in admins:
        enqueue(admin, "有交接协助申请", f"{b.number} 请核实双方情况后处理。",
                "/loans/?status=help", f"help:{b.pk}:{admin.pk}", {"help": b.pk})


def assign_custodian(actor, b, reason, *, receiver=None):
    manager(actor)
    receiver = receiver or actor
    manager(receiver)
    if not b.lender_id or receiver.pk in {b.owner_id, b.lender_id}:
        raise PermissionDenied
    if b.status not in {"handover", "in_use"} or b.custodian_id or not 1 <= len(reason.strip()) <= 500:
        raise BusinessError("请确认交接未完成且尚无人接手，并填写核实依据。")
    b.custodian = receiver
    finish_prompts(f"help:{b.pk}:", exact=[f"lender:{b.pk}:assistance"])
    b.version += 1
    b.save(update_fields=["custodian", "version"])
    audit(actor, "管理员接手本单交接", b, reason=reason.strip(), details={"custodian": receiver.pk})
    body = f"{b.number} 由 {receiver.name} 协助核对实物和验收。请联系该管理员确认交接地点。"
    booking_notice(b, "管理员已接手交接", body, f"assigned:{b.pk}", {"live": b.pk})
    lender_notice(b, "管理员已接手交接", body, "assigned")
    enqueue(receiver, "已接手交接", body, f"/bookings/{b.pk}/", f"assigned-admin:{b.pk}", {"live": b.pk})


@business
def accept_help(actor, booking_id, expected, reason):
    b = assistance_queue(actor).select_for_update().filter(pk=booking_id).first()
    if not b:
        raise BusinessError("该申请已处理或当前账号不能接手。")
    version(b, expected)
    assign_custodian(actor, b, reason)
    return b


def prepare_disable(actor, user):
    """Called under the same business lock as check-out and account deactivation."""
    manager(actor)
    live = Booking.objects.filter(status__in=["handover", "in_use"])
    if live.filter(owner=user).exists():
        raise BusinessError("该成员仍有待收货或借用中的订单。请先核实交接、归还或丢失结案，再停用账号。")
    for b in live.filter(lender=user, custodian=None):
        receiver = actor if actor.pk != b.owner_id else managers().exclude(pk=b.owner_id).first()
        if not receiver:
            raise BusinessError("你是借用人，请先安排另一位管理员接手该订单。")
        assign_custodian(actor, b, f"物主账号停用，安排 {receiver.name} 代收。", receiver=receiver)
    for b in Booking.objects.filter(Q(lender=user) | Q(owner=user),
                                    status__in=["pending", "approved", "waitlisted", "needs_adjustment"]):
        Occupancy.objects.filter(plan__booking=b).update(active=False)
        Credit.objects.filter(plan__booking=b).update(active=False)
        b.plans.filter(status__in=["draft", "approved"]).update(status="invalid")
        b.status, b.proposed_plan = "cancelled", None
        b.version += 1
        b.save()
        audit(actor, "账号停用，取消未交付预约", b)
        body = f"{b.number} 因一方账号停用已取消，未计入爽约。"
        booking_notice(b, "未交付预约已取消", body, f"disabled:{b.pk}")
        if b.lender_id and b.plans.exists():
            lender_notice(b, "未交付预约已取消", body, "disabled")


@business
def request_return(actor, loan_id, notes="", photos=(), expected=None):
    loan = Loan.objects.select_for_update(of=("self",)).select_related("booking", "item").get(pk=loan_id)
    b = loan.booking
    own(actor, b)
    if not b.lender_id:
        raise BusinessError("社团物品线下归还后由管理员确认，无需申请。")
    if loan.return_requested_at:
        return loan
    version(b, expected)
    if b.status != "in_use" or loan.returned_at:
        raise BusinessError("请先确认收货，仅可申请归还借用中的物品。")
    loan.return_requested_at = clock()
    finish_loan_prompts(loan)
    loan.save(update_fields=["return_requested_at"])
    save_inspection(loan, actor, "request", [], notes, prepare_photos(photos))
    b.version += 1
    b.save(update_fields=["version"])
    audit(actor, "借用人申请归还", b, loan.item)
    for recipient in receivers(b):
        if recipient.pk != actor.pk:
            enqueue(recipient, "请验收归还物品", loan.item.name, f"/bookings/{b.pk}/",
                    f"return-request:{loan.pk}:{b.version}:{recipient.pk}",
                    {"return": loan.pk, "requested": loan.return_requested_at.isoformat()})
    return loan


@business
def decline_return(actor, loan_id, expected, reason):
    loan = Loan.objects.select_for_update(of=("self",)).select_related("booking", "item").get(pk=loan_id)
    b = loan.booking
    require_receiver(actor, b)
    version(b, expected)
    if not loan.return_requested_at or loan.returned_at or not reason.strip() or len(reason) > 500:
        raise BusinessError("请选择待验收物品并填写退回原因。")
    loan.return_requested_at = None
    finish_loan_prompts(loan)
    loan.save(update_fields=["return_requested_at"])
    b.version += 1
    b.save(update_fields=["version"])
    audit(actor, "退回归还申请", b, loan.item, reason)
    booking_notice(b, "请重新办理归还", loan.item.name + " · " + reason, f"decline:{loan.pk}:{b.version}",
                   {"loan": loan.pk, "plan": loan.plan_id})


@business
def return_item(actor, loan_id, payload=None, expected=None):
    loan = Loan.objects.select_for_update(of=('self',)).select_related("booking", "item").get(pk=loan_id)
    require_receiver(actor, loan.booking)
    if loan.returned_at:
        return loan
    version(loan.booking, expected)
    if loan.booking.status != "in_use":
        raise BusinessError("只能归还借用中的物品。")
    if loan.booking.lender_id:
        if not loan.return_requested_at or payload is None:
            raise BusinessError("请先由借用人确认收货并发起归还。")
        handling_time()
    inspected = payload is not None
    rows, prepared = [], []
    if inspected:
        rows = inspect_payload(loan.snapshot, payload, returning=True)
        prepared = prepare_photos(payload.get("photos", []))
        if loan.snapshot["inspection_mode"] == "full" and not prepared:
            raise BusinessError("请上传至少一张归还照片。")
    else:
        payload = {}
    state = payload.get("state", "normal")
    if state not in {"normal", "check", "damaged", "repair"}:
        raise BusinessError("归还状态无效。")
    abnormal = any(x["actual_quantity"] != x["quantity"] or x["condition"] != "good" for x in rows)
    if abnormal and state == "normal":
        state = "check"
    loan.returned_at, loan.return_by = clock(), actor
    finish_loan_prompts(loan)
    loan.save(update_fields=["returned_at", "return_by"])
    if inspected:
        save_inspection(loan, actor, "in", rows, payload.get("notes", ""), prepared)
    Occupancy.objects.filter(plan=loan.plan, item=loan.item).update(active=False)
    if state != "normal":
        fault = Fault.objects.create(item=loan.item, booking=loan.booking, reporter=actor,
            description=payload.get("notes") or "归还检查发现损坏或附件缺少", status="confirmed")
        set_item_state(actor, loan.item, state, fault.description)
    b = loan.booking
    if not b.loans.filter(returned_at__isnull=True).exists():
        b.status = "completed"
        finish_assistance(b)
    b.version += 1
    b.save()
    audit(actor, "逐件归还", b, loan.item, details={"state": state})
    if b.custodian_id == actor.pk:
        lender_notice(b, "受托管理员已验收", f"{loan.item.code} 已由 {actor.name} 代收，请联系管理员取回。", f"received:{loan.pk}")
    if b.status == "completed" and not b.has_loss:
        trust.settle(b)
    late = (loan.return_requested_at or loan.returned_at) > loan.plan.end
    result = "已逾期归还" if late else "已按时归还"
    body = f"{loan.snapshot['name']}（{loan.snapshot['code']}）{result}，当前信用分 {trust.score(b.owner_id)} 分。"
    if state != "normal":
        body += "另有异常待处理，请联系出借方。"
    if b.status == "in_use":
        body += "本单还有物品未归还，全部归还后统一计分。"
    booking_notice(b, "归还已确认", body, f"return:{loan.pk}")
    return loan


def close_loss(actor, booking, codes):
    """Called by trust.manage inside the same transaction as the incident entry."""
    manager(actor)
    if booking.status != "in_use" or booking.owner_id == actor.pk:
        raise BusinessError("只能核实已收货且尚未归还的物品。")
    open_loans = list(booking.loans.filter(returned_at=None).select_related("item").order_by("item_id"))
    selected = {part.strip() for part in codes.replace("，", ",").split(",") if part.strip()}
    if not selected:
        if booking.loans.count() != 1 or not open_loans:
            raise BusinessError("多件订单请填写丢失物品的借出编号，多个编号用逗号分隔。")
        selected = {open_loans[0].snapshot["code"]}
    loans = [loan for loan in open_loans if loan.snapshot["code"] in selected]
    if len(loans) != len(selected):
        raise BusinessError("请核对借出时的物品编号，仅可登记本单尚未归还的物品。")
    for loan in loans:
        loan.returned_at, loan.return_by, loan.lost = clock(), actor, True
        finish_loan_prompts(loan)
        loan.save(update_fields=["returned_at", "return_by", "lost"])
        Occupancy.objects.filter(plan=loan.plan, item=loan.item).update(active=False)
        Fault.objects.create(item=loan.item, booking=booking, reporter=actor,
                             description="已核实丢失。找回并检查实物后，方可恢复借用。", status="confirmed")
        set_item_state(actor, loan.item, "lost", "核实物品丢失")
        audit(actor, "核实丢失，结束该件借用", booking, loan.item, details={"loan": loan.pk})
    if not booking.loans.filter(returned_at=None).exists():
        booking.status = "completed"
        finish_assistance(booking)
    booking.version += 1
    booking.save(update_fields=["status", "version"])
    body = f"{booking.number} 的 {'、'.join(sorted(selected))} 已按丢失结案，停止催还。"
    if booking.status == "in_use":
        body += "其他物品仍需逐件归还。"
    booking_notice(booking, "丢失物品已结案", body, f"loss:{booking.pk}:{booking.version}")
    lender_notice(booking, "丢失物品已结案", body, f"loss:{booking.version}")


@business
def supplement(actor, loan_id, files, notes, correction=False):
    loan = Loan.objects.select_related("booking").get(pk=loan_id)
    if not can_handle(actor, loan.item.owner_id) and loan.borrower_id != actor.pk:
        raise PermissionDenied
    if correction:
        require_handler(actor, loan.item.owner_id)
        if not notes.strip():
            raise BusinessError("更正记录必须说明原因。")
    prepared = prepare_photos(files)
    if not prepared and not notes.strip():
        raise BusinessError("请填写说明或上传照片。")
    save_inspection(loan, actor, "correction" if correction else "material", [], notes, prepared)
    audit(actor, "补充更正记录" if correction else "补充借还材料", loan.booking, loan.item, notes)


@business
def report_fault(actor, item_id, description, booking_id=None):
    if not description.strip() or len(description) > 3000:
        raise BusinessError("请填写有效的问题描述。")
    item = Item.objects.get(pk=item_id)
    if not can_handle(actor, item.owner_id):
        related = Loan.objects.filter(item_id=item_id, borrower=actor).exclude(booking__status="cancelled")
        if not booking_id:
            current = related.filter(returned_at=None).first()
            if not current:
                raise BusinessError("请选择曾借用此物品的关联预约。")
            booking_id = current.booking_id
        if not related.filter(booking_id=booking_id).exists():
            raise PermissionDenied("只能报告自己相关借用中的物品问题。")
    if booking_id and not PlanItem.objects.filter(item=item, plan__booking_id=booking_id).exists():
        raise BusinessError("关联预约与物品不匹配。")
    fault = Fault.objects.create(item_id=item_id, booking_id=booking_id, reporter=actor, description=description)
    audit(actor, "报告物品异常", fault.booking, fault.item, description)
    for admin in handlers(item):
        enqueue(admin, "有新的物品问题报告", f"{fault.item.code}：{description[:150]}", f"/faults/{fault.pk}/", f"fault-report:{fault.pk}:{admin.pk}")
    return fault


def set_item_state(actor, item, state, reason):
    previous = item.status
    item.status = state
    item.version += 1
    item.save(update_fields=["status", "version"])
    audit(actor, "物品状态变更", item=item, reason=reason, details={"before": previous, "after": state})
    if state == "normal":
        return
    affected = Booking.objects.filter(current_plan__lines__item=item, status="approved").distinct()
    for b in affected:
        Occupancy.objects.filter(plan=b.current_plan).update(active=False)
        Credit.objects.filter(plan=b.current_plan).update(active=False)
        Plan.objects.filter(pk=b.current_plan_id).update(status="invalid")
        b.status = "needs_adjustment"
        b.version += 1
        b.save()
        audit(actor, "整组方案因异常释放", b, item, reason)
        booking_notice(b, "物品异常，预约需要调整", f"{item.code} 暂不可借，整组原计划占用已释放。请查看替代方案，确认后重新审批。",
                       f"impact:{b.pk}:{b.version}", {"impact": b.pk})
    for loan in Loan.objects.filter(item=item, returned_at__isnull=True).select_related("booking"):
        booking_notice(loan.booking, "借用中的物品有异常", "请联系出借方处理，实际借出记录保持有效，需实际办理归还。", f"in-use-fault:{loan.pk}:{item.status}")
    for admin in handlers(item):
        enqueue(admin, "物品异常影响待处理", f"{item.code}：{reason}", "/faults/", f"item-impact:{item.pk}:{state}:{Audit.objects.latest('id').pk}:{admin.pk}")


@business
def handle_fault(actor, fault_id, action, notes):
    fault = Fault.objects.select_for_update(of=('self',)).select_related("item").get(pk=fault_id)
    require_handler(actor, fault.item.owner_id)
    if fault.item.status == "lost" and action != "resolved":
        raise BusinessError("物品仍登记为丢失，找回并检查后才能确认恢复。")
    if action not in {"confirmed", "repair", "resolved"} or not notes.strip():
        raise BusinessError("请选择处理方式并填写处理说明。")
    if fault.status == "resolved" and action != "resolved":
        raise BusinessError("该问题已处理完成。")
    fault.status = action
    fault.resolution += ("\n" if fault.resolution else "") + f"{timezone.localtime(clock()):%Y-%m-%d %H:%M} {actor.name}：{notes}"
    if action == "resolved":
        fault.resolved_at = clock()
        other_faults = Fault.objects.filter(item=fault.item, status__in=["confirmed", "repair"]).exclude(pk=fault.pk)
        still_unresolved = other_faults.exists()
    else:
        still_unresolved = False
    fault.save()
    if not still_unresolved:
        set_item_state(actor, fault.item, {"confirmed": "damaged", "repair": "repair", "resolved": "normal"}[action], notes)
    else:
        audit(actor, "单项维修完成，其他异常仍待处理", fault.booking, fault.item, notes)
    audit(actor, "维修恢复" if action == "resolved" else "确认异常及维修", fault.booking, fault.item, notes)
    return fault
