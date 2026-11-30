def club_context(request):
    if not request.user.is_authenticated:
        return {}
    from .models import Notice
    return {"unread_count": Notice.objects.filter(owner=request.user, read_at__isnull=True).count(),
            "is_manager": request.user.role == "manager"}
