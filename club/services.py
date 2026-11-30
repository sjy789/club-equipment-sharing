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
from django.db.models import Sum
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from accounts.models import User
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
    if not actor or not actor.is_active or actor.role != User.Role.MANAGER:
        raise PermissionDenied("此操作需要社团管理员权限。")


def own(actor, booking):
    if not actor.is_active or booking.owner_id != actor.pk:
        raise PermissionDenied("只能操作自己的申请。")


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


def item_pool(requirement):
    items = Item.objects.filter(category_id=requirement["category"], status="normal", bookable=True).prefetch_related("tags")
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


def available(item, start, end, exclude_booking=None):
    if item.status != "normal" or not item.bookable:
        return False
    occupied = Occupancy.objects.filter(item=item, active=True, start__lt=end, end__gt=start)
    if exclude_booking:
        occupied = occupied.exclude(plan__booking_id=exclude_booking)
    if occupied.exists():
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


def match_items(requirements, start, end, selected_ids=None, exclude_booking=None):
    slots = []
    selected = set(selected_ids) if selected_ids is not None else None
    for requirement in requirements:
        pool = [i for i in item_pool(requirement)
                if (selected is None or i.pk in selected) and available(i, start, end, exclude_booking)]
        slots.extend([pool] * requirement["quantity"])
    if selected is not None and len(selected) != len(slots):
        raise BusinessError("物品数量不符，或同一实物被重复选择。")
    return assign_slots(slots)


def search(data, exclude_booking=None, limit=8):
    r = rule()
    pools = [item_pool(req) for req in data["requirements"]]
    if any(len(pool) < req["quantity"] for req, pool in zip(data["requirements"], pools)):
        return []
    candidate_ids = {item.pk for pool in pools for item in pool}
    overdue_ids = set(Loan.objects.filter(item_id__in=candidate_ids, returned_at__isnull=True, plan__end__lte=clock()).values_list("item_id", flat=True))
    occupancy = Occupancy.objects.filter(item_id__in=candidate_ids, active=True)
    if exclude_booking:
        occupancy = occupancy.exclude(plan__booking_id=exclude_booking)
    intervals = {}
    for item_id, begin, finish in occupancy.values_list("item_id", "start", "end"):
        intervals.setdefault(item_id, []).append((begin, finish))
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
            key = start.isoformat()
            if key not in seen:
                slots = []
                for req, pool in zip(data["requirements"], pools):
                    eligible = [i for i in pool if i.pk not in overdue_ids and not any(a < end and b > start for a, b in intervals.get(i.pk, []))]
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
            "inspection_mode": item.inspection_mode,
            "accessories": list(item.accessories.values("name", "quantity"))}


def plan_items(plan):
    return [line.item for line in plan.lines.select_related("item", "item__category")]


def validate_plan(plan):
    b = plan.booking
    if not b.owner.is_active:
        raise BusinessError("申请成员已停用。")
    duration = int((plan.end - plan.start).total_seconds() // 60)
    validate_time(plan.start, plan.end, plan.windows, duration)
    ids = list(plan.lines.values_list("item_id", flat=True))
    if not match_items(plan.requirements, plan.start, plan.end, ids, b.pk):
        raise BusinessError("整组物品当前无法借用：物品状态、正式占用或逾期借出发生变化。")


def week_start(point):
    day = timezone.localdate(point)
    return day - timedelta(days=day.weekday())


def credit_snapshot():
    return {f'{x["owner_id"]}:{x["category_id"]}:{x["week"].isoformat()}': x["total"]
            for x in Credit.objects.filter(active=True).values("owner_id", "category_id", "week").annotate(total=Sum("minutes"))}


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
    return Plan.objects.filter(status="draft", proposed_for__isnull=False,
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
    if not actor.is_active:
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
    duplicate = Booking.objects.filter(owner=actor, fingerprint=fp, status__in=["pending", "waitlisted", "approved", "in_use", "needs_adjustment"])
    if b:
        duplicate = duplicate.exclude(pk=b.pk)
    if duplicate.exists():
        raise BusinessError("你已有相同的有效需求，请查看原申请，避免重复排队。")
    items = None
    if selection and not wait:
        start, end = validate_time(selection["start"], selection["end"], data["windows"], data["duration_minutes"])
        selected_ids = [int(i) for i in selection["items"]]
        list(Item.objects.select_for_update(of=('self',)).filter(pk__in=selected_ids).order_by("pk"))
        items = match_items(data["requirements"], start, end, selected_ids, b.pk if b else None)
        if not items:
            raise BusinessError("该方案已不可用，请重新搜索或加入候补。")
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
    if not b.current_plan_id or b.status == "needs_adjustment":
        b.status = "waitlisted" if wait else ("needs_adjustment" if b.status == "needs_adjustment" else "pending")
    b.proposed_plan = None
    b.save()
    if items:
        last_number = b.plans.order_by("-number").values_list("number", flat=True).first() or 0
        plan = Plan.objects.create(booking=b, number=last_number + 1, start=start, end=end,
            requirements=data["requirements"], windows=data["windows"],
            rule_snapshot={"version": rule().version, "max_days": rule().max_days})
        for item in items:
            PlanItem.objects.create(plan=plan, item=item, snapshot=snapshot_item(item))
        b.proposed_plan = plan
        b.save(update_fields=["proposed_plan"])
    audit(actor, "提交预约调整" if b.current_plan_id else ("加入候补" if wait else "提交预约"), b)
    if items and all(i.approval_mode == "simple" for i in items):
        try:
            with transaction.atomic():
                approve(None, b.pk, b.version, system=True)
                b.refresh_from_db()
        except BusinessError:
            pass  # Fairness/conflicts keep simplified requests in the approval queue.
    return b


@business
def approve(actor, booking_id, expected=None, reason="", override=False, snapshot=None, system=False):
    if not system:
        manager(actor)
    b = Booking.objects.select_for_update(of=('self',)).select_related("owner", "proposed_plan").get(pk=booking_id)
    if not b.proposed_plan_id:
        if b.status == "approved":
            return b
        raise BusinessError("没有待审批方案。")
    version(b, expected)
    if b.status not in {"pending", "approved", "needs_adjustment"}:
        raise BusinessError("当前状态不能审批。")
    plan = b.proposed_plan
    if system and any(i.approval_mode != "simple" for i in plan_items(plan)):
        raise BusinessError("完整审批物品必须由管理员处理。")
    list(Item.objects.select_for_update(of=('self',)).filter(pk__in=plan.lines.values("item_id")).order_by("pk"))
    validate_plan(plan)
    snapshot = credit_snapshot() if snapshot is None else snapshot
    blockers = fairness_blockers(plan, snapshot)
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
        fairness={"strategy": "category-week-v1", "metrics": fairness_info(plan, snapshot), "overridden": blockers if override else []})
    b.current_plan, b.proposed_plan, b.status = plan, None, "approved"
    b.version += 1
    b.save()
    audit(actor, "简化审批通过" if system else "审批通过", b, reason=reason, details={"plan": plan.number, "override": bool(override)})
    booking_notice(b, "预约已批准", f"{b.number} 的方案 {plan.number} 已生效，请按约定时间办理领用。", f"approved:{plan.pk}")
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


@business
def reject(actor, booking_id, expected, reason):
    manager(actor)
    b = Booking.objects.select_for_update(of=('self',)).get(pk=booking_id)
    version(b, expected)
    if not b.proposed_plan_id or not reason.strip():
        raise BusinessError("请选择待审批方案并填写驳回原因。")
    Decision.objects.create(plan=b.proposed_plan, actor=actor, action="reject", reason=reason)
    b.proposed_plan.status = "rejected"
    b.proposed_plan.save()
    b.proposed_plan = None
    if not b.current_plan_id:
        b.status = "rejected"
    elif b.status != "needs_adjustment":
        b.status = "approved"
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
def checkout(actor, booking_id, expected, checks):
    manager(actor)
    b = Booking.objects.select_for_update(of=('self',)).select_related("current_plan", "owner").get(pk=booking_id)
    if b.status == "in_use":
        return b
    version(b, expected)
    if b.status != "approved" or not b.current_plan or not b.owner.is_active:
        raise BusinessError("当前申请不能领用。")
    handling_time()
    plan = b.current_plan
    if not plan.start - timedelta(minutes=rule().pickup_early_minutes) <= clock() < plan.end:
        raise BusinessError("当前不在允许领用时段。")
    items = plan_items(plan)
    list(Item.objects.select_for_update(of=('self',)).filter(pk__in=[i.pk for i in items]).order_by("pk"))
    staged = []
    for item in items:
        if item.status != "normal" or Loan.objects.filter(item=item, returned_at__isnull=True).exists():
            raise BusinessError(f"{item.code} 状态异常或尚未实际归还，整组不能领用。")
        if Occupancy.objects.filter(item=item, active=True, start__lt=clock(), end__gt=clock()).exclude(plan=plan).exists():
            raise BusinessError("提前领用会影响当前预约，请等待约定开始时间。")
        payload = checks.get(str(item.pk), {})
        snapshot = snapshot_item(item)
        rows = inspect_payload(snapshot, payload)
        prepared = prepare_photos(payload.get("photos", []))
        if snapshot["inspection_mode"] == "full" and not prepared:
            raise BusinessError(f"{item.code} 需要至少一张借出外观照片。")
        staged.append((item, snapshot, rows, prepared, payload.get("notes", "")))
    for item, snapshot, rows, prepared, notes in staged:
        loan = Loan.objects.create(booking=b, plan=plan, item=item, borrower=b.owner, checkout_by=actor, snapshot=snapshot, checked_out_at=clock())
        save_inspection(loan, actor, "out", rows, notes, prepared)
    b.status = "in_use"
    b.version += 1
    b.save()
    audit(actor, "整组领用", b)
    booking_notice(b, "物品已领用", "借出清单和照片已保存，请按约定时间归还。", f"checkout:{plan.pk}")
    return b


@business
def return_item(actor, loan_id, payload):
    manager(actor)
    loan = Loan.objects.select_for_update(of=('self',)).select_related("booking", "item").get(pk=loan_id)
    if loan.returned_at:
        return loan
    handling_time()
    rows = inspect_payload(loan.snapshot, payload, returning=True)
    prepared = prepare_photos(payload.get("photos", []))
    if loan.snapshot["inspection_mode"] == "full" and not prepared:
        raise BusinessError("请上传至少一张归还照片。")
    state = payload.get("state", "normal")
    if state not in {"normal", "check", "damaged", "repair"}:
        raise BusinessError("归还状态无效。")
    abnormal = any(x["actual_quantity"] != x["quantity"] or x["condition"] != "good" for x in rows)
    if abnormal and state == "normal":
        state = "check"
    loan.returned_at, loan.return_by = clock(), actor
    loan.save(update_fields=["returned_at", "return_by"])
    save_inspection(loan, actor, "in", rows, payload.get("notes", ""), prepared)
    Occupancy.objects.filter(plan=loan.plan, item=loan.item).update(active=False)
    if state != "normal":
        fault = Fault.objects.create(item=loan.item, booking=loan.booking, reporter=actor,
            description=payload.get("notes") or "归还检查发现损坏或附件缺少", status="confirmed")
        set_item_state(actor, loan.item, state, fault.description)
    b = loan.booking
    if not b.loans.filter(returned_at__isnull=True).exists():
        b.status = "completed"
    b.version += 1
    b.save()
    audit(actor, "逐件归还", b, loan.item, details={"state": state})
    booking_notice(b, "归还已确认", f"{loan.item.code} 已实际归还。" + ("另有异常待处理。" if state != "normal" else ""), f"return:{loan.pk}")
    return loan


@business
def supplement(actor, loan_id, files, notes, correction=False):
    loan = Loan.objects.select_related("booking").get(pk=loan_id)
    if actor.role != "manager" and loan.borrower_id != actor.pk:
        raise PermissionDenied
    if correction:
        manager(actor)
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
    if actor.role != "manager" and not Loan.objects.filter(item_id=item_id, borrower=actor, booking_id=booking_id).exists():
        raise PermissionDenied("只能报告自己相关借用中的物品问题。")
    fault = Fault.objects.create(item_id=item_id, booking_id=booking_id, reporter=actor, description=description)
    audit(actor, "报告物品异常", fault.booking, fault.item, description)
    for admin in User.objects.filter(role="manager", is_active=True):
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
        booking_notice(b, "物品异常，预约需要调整", f"{item.code} 暂不可借，整组原计划占用已释放。请查看替代方案，确认后重新审批。", f"impact:{b.pk}:{b.version}")
    for loan in Loan.objects.filter(item=item, returned_at__isnull=True).select_related("booking"):
        booking_notice(loan.booking, "借用中的物品有异常", "请联系管理员处理；实际借出记录保持有效，需实际办理归还。", f"in-use-fault:{loan.pk}:{item.status}")
    for admin in User.objects.filter(role="manager", is_active=True):
        enqueue(admin, "物品异常影响待处理", f"{item.code}：{reason}", "/faults/", f"item-impact:{item.pk}:{state}:{Audit.objects.latest('id').pk}:{admin.pk}")


@business
def handle_fault(actor, fault_id, action, notes):
    manager(actor)
    fault = Fault.objects.select_for_update(of=('self',)).select_related("item").get(pk=fault_id)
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
