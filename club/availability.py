"""Reservation times shared by the catalog, picker and booking services."""
from collections import defaultdict
from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from .models import Loan, Occupancy, PlanItem


def pending_lines(exclude_booking=None):
    # Only the live proposal holds time. Cancellation, rejection and replacement
    # release it with the same write that changes the booking.
    lines = PlanItem.objects.filter(
        plan__status="draft", plan__booking__proposed_plan_id=F("plan_id"),
        plan__booking__status__in=["pending", "approved", "needs_adjustment"])
    return lines.exclude(plan__booking_id=exclude_booking) if exclude_booking else lines


def busy_periods(ids, start, end, exclude_booking=None):
    occupied = Occupancy.objects.filter(item_id__in=ids, active=True, start__lt=end, end__gt=start)
    if exclude_booking:
        occupied = occupied.exclude(plan__booking_id=exclude_booking)
    pending = pending_lines(exclude_booking).filter(item_id__in=ids, plan__start__lt=end, plan__end__gt=start)
    periods = defaultdict(list)
    for source, prefix in [(occupied, ""), (pending, "plan__")]:
        for pk, a, b in source.values_list("item_id", prefix + "start", prefix + "end"):
            periods[pk].append((a, b))
    return {pk: merge(rows) for pk, rows in periods.items()}


def merge(rows):
    result = []
    for a, b in sorted(rows):
        if result and result[-1][1] >= a:
            result[-1] = result[-1][0], max(result[-1][1], b)
        else:
            result.append((a, b))
    return result


def free_periods(item, start, end, busy):
    # Adjacent personal windows remain distinct. A single loan must fit in one.
    windows = [(start, end)] if not item.owner_id else [
        (max(w.start, start), min(w.end, end)) for w in item.sharing_windows.all()
        if w.start < end and w.end > start]
    for cursor, limit in windows:
        for a, b in busy:
            if a >= limit:
                break
            if cursor < a:
                yield cursor, a
            cursor = max(cursor, b)
        if cursor < limit:
            yield cursor, limit


def annotate_day(items, start, now, user, points):
    end = start + timedelta(days=1)
    ids = [i.pk for i in items]
    busy = busy_periods(ids, start, end)
    out = dict(Loan.objects.filter(item_id__in=ids, returned_at=None).values_list("item_id", "plan__end"))

    def label(point):
        return "24:00" if point == end else timezone.localtime(point).strftime("%H:%M")

    for item in items:
        periods = busy.get(item.pk, [])
        item.day_busy = [f"{label(max(a, start))}–{label(min(b, end))}" for a, b in periods]
        item.physical_out = item.pk in out
        item.overdue_out = item.physical_out and out[item.pk] <= now
        item.can_book = (points is not None and item.status == "normal" and item.bookable and item.owner_id != user.pk
                         and points >= (item.min_trust or 60) and not item.overdue_out
                         and (not item.owner_id or (item.owner.is_active and bool(item.open_windows))))
        item.day_color = "muted"
        if item.status != "normal":
            item.day_label = item.get_status_display()
        elif not item.bookable or (item.owner_id and not item.owner.is_active):
            item.day_label = "暂停预约"
        elif item.overdue_out:
            item.day_color, item.day_label = "full", "逾期未还"
        elif item.owner_id and not any(free_periods(item, start, end, [])):
            item.day_label = "当日未开放"
        elif not any(b - a >= timedelta(minutes=15) for a, b in free_periods(item, start, end, periods)):
            item.day_color, item.day_label = "full", "当日已约满"
        elif periods:
            item.day_color, item.day_label = "partial", "部分已预约"
        else:
            item.day_color, item.day_label = "free", "暂无预约"


def picker_data(items, rules, now, points, exclude_booking=None):
    """Local wall-clock minutes from midnight, independent of the browser zone."""
    midnight = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    latest = now + timedelta(days=rules.advance_days)
    limit = latest + timedelta(days=rules.max_days)
    ids = [i.pk for i in items]
    busy = busy_periods(ids, now, limit, exclude_booking)
    overdue = set(Loan.objects.filter(item_id__in=ids, returned_at=None, plan__end__lte=now)
                  .values_list("item_id", flat=True))

    def minutes(point):
        return int((point - midnight).total_seconds() // 60)

    calendar = {}
    for item in items:
        if (item.pk in overdue or not item.bookable or item.status != "normal"
                or points < (item.min_trust or 60)):
            continue
        periods = [[minutes(a), minutes(b)] for a, b in free_periods(item, now, limit, busy.get(item.pk, []))]
        calendar[item.pk] = {"owner": item.owner_id, "windows": periods,
                             "max": (item.max_loan_hours or rules.max_days * 24) * 60}
    return {"day": midnight.date().isoformat(), "first": minutes(now) + bool(now.second or now.microsecond),
            "last": minutes(latest), "max": rules.max_days * 1440, "items": calendar}
