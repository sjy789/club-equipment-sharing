from django.urls import include, path
from accounts import views

handler403 = "club.errors.forbidden"
handler404 = "club.errors.missing"
handler500 = "club.errors.failed"

urlpatterns = [
    path("", include("club.urls")),
    path("", views.login_view, name="login"),
    path("auth/login/", views.login_view, name="authenticate"),
    path("auth/logout/", views.logout_view, name="logout"),
    path("workspace/", views.dashboard, name="dashboard"),
    path("workspace/account/", views.account_view, name="account"),
]

