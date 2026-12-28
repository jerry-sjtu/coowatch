from django.urls import path

from . import views

urlpatterns = [
    path(
        "projects/<uuid:project_id>/agent/<str:platform>/threads",
        views.threads,
    ),
    path("agent/threads/<uuid:thread_id>", views.thread_detail),
    path("agent/threads/<uuid:thread_id>/run", views.thread_run),
    path("studio/fonts", views.font_catalog),
]
