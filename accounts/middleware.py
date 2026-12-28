from django.shortcuts import redirect
from django.urls import reverse


class PasswordResetRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            if request.path == reverse("logout"):
                return self.get_response(request)
            if request.user.must_change_password and request.path != reverse("account"):
                return redirect("account")
            if not request.user.approved and not request.user.must_change_password and request.path != reverse("registration_status"):
                return redirect("registration_status")
        return self.get_response(request)
