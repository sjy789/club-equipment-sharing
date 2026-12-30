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


# Each section opens its first page. Detail views keep their parent's active_page.
MANAGER_MENU = (
    ("dashboard", "管理工作台", "grid"),
    ("items", "物品管理", "box"),
    ("bookings", "预约管理", "check"),
    ("loans", "借还管理", "clock"),
    ("members", "成员管理", "user"),
    ("notices", "消息中心", "info"),
    ("statistics", "数据统计", "grid"),
    ("rules", "系统设置", "shield"),
)

MEMBER_MENU = (
    ("dashboard", "我的工作台", "grid"),
    ("items", "共享物品库", "box"),
    ("bookings", "我的预约", "grid"),
    ("notices", "消息中心", "info"),
    ("sharing", "我的共享", "user"),
    ("trust", "信用分", "user"),
    ("faults", "异常与维修", "info"),
    ("statistics", "使用统计", "grid"),
    ("account", "账号设置", "user"),
)

MANAGER_TABS = {
    "items": (("items", "物品列表"), ("categories", "类别与规格"), ("faults", "异常与维修")),
    "bookings": (("bookings", "预约审批"), ("urgent", "紧急预约")),
    "rules": (("rules", "业务规则"), ("audits", "操作审计"), ("tasks", "通知任务"), ("account", "账号设置")),
}


@register.simple_tag(takes_context=True)
def workspace_navigation(context):
    manager = context.get("is_manager")
    current = context.get("active_page")
    section = current
    if manager:
        for parent, tabs in MANAGER_TABS.items():
            if any(page == current for page, _ in tabs):
                section = parent
                break
    badges = {"members": context.get("pending_registrations"), "notices": context.get("unread_count"),
              "sharing": context.get("lending_pending")}
    menu = MANAGER_MENU if manager else MEMBER_MENU
    return {
        "links": [(page, label, icon, badges.get(page)) for page, label, icon in menu],
        "section": section,
        "label": next((label for page, label, _ in menu if page == section), ""),
        "tabs": MANAGER_TABS.get(section, ()) if manager else (),
        "current": current,
    }
