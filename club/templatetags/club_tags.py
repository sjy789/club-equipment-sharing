from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def page_query(context, number):
    query = context["request"].GET.copy()
    query["page"] = number
    return query.urlencode()


@register.filter
def status_label(value):
    return {"reported": "待确认", "confirmed": "已确认异常", "repair": "维修中", "resolved": "已恢复",
            "draft": "待审批方案", "approved": "已批准", "superseded": "已被替换", "invalid": "已失效", "rejected": "已驳回", "expired": "已过期",
            "out": "借出检查", "in": "归还检查", "material": "成员补充材料", "correction": "留痕更正",
            "receipt": "整组收货记录", "request": "归还申请",
            "good": "正常", "missing": "缺少", "damaged": "损坏"}.get(value, value)
