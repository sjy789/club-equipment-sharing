"""Borrower history. All writes run under the same Rule lock as handover."""
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import Q

from accounts.models import User
from .models import Booking, Fault, TrustEntry
from . import services as s


def score(member_id):
    latest = TrustEntry.objects.filter(member_id=member_id).values_list("score", flat=True).first()
    return 100 if latest is None else latest


def limit(points):
    if points < 60:
        return 0
    if points < 75:
        return 1
    if points < 90:
        return 3
    return None


def eligible(points, minutes):
    if points < 60:
        return Q(pk__isnull=True)
    return ((Q(min_trust=None) | Q(min_trust__lte=points))
            & (Q(max_loan_hours=None) | Q(max_loan_hours__gte=(minutes + 59) // 60)))


def check(member_id, requirements, automatic=False):
    points = score(member_id)
    maximum = limit(points)
    if maximum == 0:
        raise s.BusinessError("信用分低于 60，暂不能新预约。可以在信用分页面查看记录或申诉。")
    if maximum and sum(r["quantity"] for r in requirements) > maximum:
        raise s.BusinessError(f"当前信用分 {points}，每单最多借用 {maximum} 件。")
    if automatic and points < 75:
        raise s.BusinessError("信用分不足 75，请单独人工审批。")
    return points


def record(member, key, change, reason, *, booking=None, actor=None, notify=True):
    if TrustEntry.objects.filter(event_key=key).exists():
        return
    before = score(member.pk)
    after = min(100, max(0, before + change))
    entry = TrustEntry.objects.create(member=member, event_key=key, before=before, score=after,
        delta=after - before, reason=reason, actor=actor, booking=booking)
    # Do not include private appeal text in the lender's booking timeline.
    s.audit(actor, "信用分记账", reason=reason, details={"entry": entry.pk, "member": member.pk,
        "booking": booking.pk if booking else None, "before": before, "after": after})
    if notify:
        s.enqueue(member, "信用分记录更新", f"{reason}，本次 {entry.delta:+d} 分，当前 {after} 分。",
                  "/trust/", f"trust:{entry.pk}")


def charge_overdue(booking, at):
    """Run under the business lock, once per order and penalty tier."""
    if not booking.track_trust or booking.demo_key or booking.has_loss:
        return
    delay = at - booking.current_plan.end
    if delay < timedelta(0):
        return
    key = f"settle:{booking.pk}"
    first = TrustEntry.objects.filter(event_key=key).first()
    severe = delay > timedelta(hours=24)
    if first and (not severe or first.reason != "逾期不超过 24 小时"):
        return
    rules = s.rule()
    if first:
        # Even if the first deduction was appealed, never bill that tier again.
        difference = max(0, rules.very_late + first.delta)
        if difference:
            record(booking.owner, f"late24:{booking.pk}", -difference,
                   "逾期超过 24 小时，补扣差额", booking=booking)
    else:
        record(booking.owner, key, -rules.very_late if severe else -rules.late,
               "逾期超过 24 小时" if severe else "逾期不超过 24 小时", booking=booking)


def settle(booking):
    if not booking.track_trust or booking.demo_key:
        return
    last = max(loan.return_requested_at or loan.returned_at for loan in booking.loans.all())
    if last > booking.current_plan.end:
        charge_overdue(booking, last)
        return
    rules = s.rule()
    if Fault.objects.filter(booking=booking, status__in=["confirmed", "repair"]).exists() or (
            booking.trust_entries.filter(event_key=f"incident:{booking.pk}").exists()):
        change, reason = 0, "归还存在异常，暂不奖励"
    else:
        change, reason = rules.reward, "按时归还"
    record(booking.owner, f"settle:{booking.pk}", change, reason, booking=booking, notify=False)


def explain(text):
    if not text.strip() or len(text) > 450:
        raise s.BusinessError("请填写 1 至 450 字说明。")
    return text.strip()


def manage(actor, member, kind, reason, *, booking_id=None, delta=0, token="", codes=""):
    s.manager(actor)
    if member.pk == actor.pk:
        raise PermissionDenied("不能调整自己的信用分。")
    reason = explain(reason)
    if kind == "manual":
        if not token or not -100 <= delta <= 100 or not delta:
            raise s.BusinessError("调整幅度应在 -100 到 100 之间且不能为零。")
        record(member, f"manual:{actor.pk}:{token}", delta, "人工调整 · " + reason, actor=actor)
        return
    booking = Booking.objects.filter(pk=booking_id, owner=member, track_trust=True, demo_key=None).first()
    if not booking:
        raise s.BusinessError("请填写该成员的新预约编号。历史订单和演示订单不计分。")
    if kind == "no_show":
        if (booking.status != "expired" or not booking.current_plan_id
                or booking.current_plan.status != "expired" or booking.loans.exists()):
            raise s.BusinessError("仅限已批准但到期未领用的订单。")
        label, key = "核实无故爽约", "absence"
    elif kind in ("loss", "damage"):
        if not booking.loans.exists() or booking.status not in ["in_use", "completed"]:
            raise s.BusinessError("仅限已确认收货的借用记录。")
        label, key = ("核实丢失" if kind == "loss" else "核实损坏"), "incident"
    else:
        raise s.BusinessError("计分类型无效。")
    existing = TrustEntry.objects.filter(event_key=f"{key}:{booking.pk}").first()
    if existing and kind != "loss":
        raise s.BusinessError("此单已登记同类事件，请勿重复扣分。")
    if kind == "loss":
        s.close_loss(actor, booking, codes)
        # A verified loss replaces any earlier automatic late penalty. Use the
        # same restoration key as appeals so neither path can refund twice.
        late_keys = [f"settle:{booking.pk}", f"late24:{booking.pk}"]
        for charge in booking.trust_entries.filter(event_key__in=late_keys, delta__lt=0):
            record(member, f"restore:{charge.pk}", -charge.delta, "已核实丢失，退回本单逾期扣分",
                   booking=booking, actor=actor)
        if existing:
            s.audit(actor, "补充丢失结案，未重复计分", reason=reason, details={"booking": booking.pk})
            return "丢失物品已结案，该单已有异常扣分，本次未重复扣分。"
    record(member, f"{key}:{booking.pk}", -getattr(s.rule(), kind), label + " · " + reason,
           booking=booking, actor=actor)
    if kind == "loss":
        return "丢失物品已结案并暂停借用，信用分已更新。"


def appeal(actor, entry, reason):
    if actor.pk != entry.member_id or entry.delta >= 0 or entry.appeal:
        raise s.BusinessError("仅可对自己的扣分记录申诉一次。")
    entry.appeal = explain(reason)
    entry.save(update_fields=["appeal"])
    s.audit(actor, "提交信用分申诉", details={"entry": entry.pk})
    for admin in User.objects.filter(is_active=True, role="manager").exclude(pk=actor.pk):
        s.enqueue(admin, "信用分申诉待处理", f"{actor.name} 提交了申诉。", "/trust/",
                  f"appeal:{entry.pk}:{admin.pk}")


def resolve(actor, entry, reason, restore):
    s.manager(actor)
    if actor.pk == entry.member_id:
        raise PermissionDenied
    if not entry.appeal or entry.reviewer_id:
        raise s.BusinessError("申诉不存在或已处理。")
    entry.reviewer = actor
    entry.decision = ("同意恢复" if restore else "维持原判") + " · " + explain(reason)
    entry.save(update_fields=["decision", "reviewer"])
    if restore:
        record(entry.member, f"restore:{entry.pk}", -entry.delta, entry.decision,
               booking=entry.booking, actor=actor)
    s.audit(actor, "处理信用分申诉", reason=entry.decision, details={"entry": entry.pk})
    s.enqueue(entry.member, "信用分申诉已处理", entry.decision, "/trust/", f"decision:{entry.pk}")
