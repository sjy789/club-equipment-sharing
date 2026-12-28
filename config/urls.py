from django.urls import include, path
from accounts import registration_views, views

handler403 = "club.errors.forbidden"
handler404 = "club.errors.missing"
handler500 = "club.errors.failed"

urlpatterns = [
    path("", include("club.urls")),
    path("", views.login_view, name="login"),
    path("auth/login/", views.login_view, name="authenticate"),
    path("auth/logout/", views.logout_view, name="logout"),
    path("auth/register/", registration_views.register, name="register"),
    path("auth/status/", registration_views.status, name="registration_status"),
    path("members/registrations/", registration_views.registrations, name="registrations"),
    path("members/invites/", registration_views.invites, name="invites"),
    path("workspace/", views.dashboard, name="dashboard"),
    path("workspace/account/", views.account_view, name="account"),
]

