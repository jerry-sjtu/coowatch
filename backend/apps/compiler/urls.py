from django.urls import path

from . import views

urlpatterns = [
    path("compiler/devices", views.devices),
    path("compiler/recompile-catalog", views.recompile_catalog),
    path("projects/<uuid:id>/builds", views.project_builds),
    path("builds/<uuid:id>", views.detail),
    path("builds/<uuid:id>/download", views.download),
]
