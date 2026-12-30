from django.urls import path

from . import urgent_views as views

urlpatterns = [
    path("", views.index, name="urgent"),
    path("new/", views.create, name="urgent_new"),
    path("<int:pk>/", views.detail, name="urgent_detail"),
    path("evidence/<int:pk>/", views.evidence, name="urgent_evidence"),
]
