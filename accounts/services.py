"""Authentication bookkeeping; no passwords or raw session IDs are logged."""

import hashlib
import ipaddress
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import AuthEvent, LoginThrottle


def source_ip(request):
    try:
        return str(ipaddress.ip_address(request.META.get("REMOTE_ADDR", "")))
    except ValueError:
        return None


def throttle_keys(username, ip):
    return [
        ("account", hashlib.sha256(username.strip().casefold().encode()).hexdigest()),
        ("source", hashlib.sha256((ip or "unknown").encode()).hexdigest()),
    ]


def is_throttled(username, ip):
    now = timezone.now()
    return any(
        LoginThrottle.objects.filter(scope=scope, key=key, blocked_until__gt=now).exists()
        for scope, key in throttle_keys(username, ip)
    )


@transaction.atomic
def record_failure(username, ip):
    now = timezone.now()
    for scope, key in throttle_keys(username, ip):
        bucket, _ = LoginThrottle.objects.select_for_update().get_or_create(
            scope=scope, key=key, defaults={"window_started": now}
        )
        if (now - bucket.window_started).total_seconds() >= settings.LOGIN_FAILURE_WINDOW_SECONDS:
            bucket.failures = 0
            bucket.window_started = now
            bucket.blocked_until = None
        bucket.failures += 1
        limit = settings.LOGIN_ACCOUNT_FAILURE_LIMIT if scope == "account" else settings.LOGIN_SOURCE_FAILURE_LIMIT
        if bucket.failures >= limit:
            bucket.blocked_until = now + timedelta(seconds=settings.LOGIN_COOLDOWN_SECONDS)
        bucket.save()
    AuthEvent.objects.create(kind=AuthEvent.Kind.FAILED, source_ip=ip)


def record_success(user, ip):
    scope, key = throttle_keys(user.username, ip)[0]
    LoginThrottle.objects.filter(scope=scope, key=key).delete()
    AuthEvent.objects.create(user=user, kind=AuthEvent.Kind.LOGIN, source_ip=ip)

