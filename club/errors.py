from django.http import HttpResponse
from django.template.loader import get_template


def error_response(code, title, description):
    # Render without request context processors, so a database outage can also
    # produce a useful 500 page without trying to query unread notifications.
    html = get_template("club/error.html").render({"code": code, "title": title, "description": description})
    return HttpResponse(html, status=code)


def forbidden(request, exception):
    from .models import Audit
    Audit.objects.create(actor=request.user if request.user.is_authenticated else None,
        action="权限拒绝", result="拒绝", reason="无权执行此操作", details={"path": request.path[:200]})
    return error_response(403, "这个操作需要相应权限", "请使用自己的成员账号操作个人记录，管理功能由社团管理员处理。")


def missing(request, exception):
    return error_response(404, "没有找到这条记录", "记录可能不存在，或不在你可以查看的范围内。")


def failed(request):
    return error_response(500, "服务暂时遇到了一点问题", "请稍后重试。管理员可以通过服务日志检查原因。")
