from django.urls import path

from . import collaboration as team
from . import jobs, render, signing, versions, views

urlpatterns = [
    path("projects", team.projects),
    path(
        "projects/<uuid:id>/studio/<str:platform>/history",
        views.more,
        {"section": "history"},
    ),
    path(
        "projects/<uuid:id>/studio/<str:platform>/assets",
        views.more,
        {"section": "assets"},
    ),
    path("revisions/<uuid:id>/comments/page", views.thread),
    path("projects/<uuid:id>/studio/garmin/derive", views.derive_garmin),
    path("projects/<uuid:id>/studio/<str:platform>/sync/preview", views.sync_preview),
    path("projects/<uuid:id>/studio/<str:platform>/sync", views.sync_apply),
    path("projects/<uuid:id>/studio/<str:platform>", views.studio),
    path("projects/<uuid:id>/invites", team.issue),
    path("projects/<uuid:id>/assets/<uuid:asset_id>/license", team.license_asset),
    path("projects/<uuid:id>/assets/<uuid:asset_id>/delete", team.delete_asset),
    path("invites/<uuid:id>/revoke", team.revoke),
    path("invites/accept", team.accept),
    path("preview", views.preview),
    path("themes/<str:platform>/<str:theme>", render.theme_image),
    path("drafts/<uuid:id>", versions.save),
    path("drafts/<uuid:id>/revisions", versions.commit),
    path("drafts/<uuid:id>/proposals", versions.commit, {"propose": True}),
    path("proposals/<uuid:id>/merge", versions.decide),
    path("proposals/<uuid:id>/reject", versions.decide, {"reject": True}),
    path("revisions/<uuid:id>/rollback", versions.rollback),
    path("revisions/<uuid:id>/comments", versions.comment),
    path("revisions/<uuid:id>/export", views.export),
    path("comments/<uuid:id>/resolve", versions.resolve),
    path("ai/jobs", jobs.generate),
    path("ai/jobs/<uuid:id>/upscale", jobs.upscale),
    path("ai/jobs/<uuid:id>/retry", jobs.retry),
    path("jobs/<uuid:id>", jobs.status),
    path("releases/<uuid:id>/preflight", signing.preflight),
    path("releases/<uuid:id>/snapshots", signing.snapshot),
    path("snapshots/<uuid:id>/approve", signing.approve),
]
