def club_context(request):
    if not request.user.is_authenticated or not request.user.approved:
        return {}
    from accounts.models import User
    from .models import Notice
    return {"unread_count": Notice.objects.filter(owner=request.user, read_at__isnull=True).count(),
            "pending_registrations": User.objects.filter(is_active=True, membership="pending").count()
            if request.user.role == "manager" else 0,
            "lending_pending": request.user.lending_requests.filter(proposed_plan__status="draft",
                status__in=["pending", "approved", "needs_adjustment"]).count(),
            "is_manager": request.user.role == "manager"}
