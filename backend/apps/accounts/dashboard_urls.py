from django.urls import path

from . import dashboard_views as views

urlpatterns = [
    path("overview", views.overview),
    path("settings", views.settings_view),
    path("activity", views.activity),
    path("api-keys", views.api_keys),
    path("api-keys/<uuid:id>/revoke", views.api_key_revoke),
    path("members", views.members_list),
    path("members/<int:id>/role", views.member_role),
    path("members/<int:id>/remove", views.member_remove),
    path("invites", views.invites),
    path("invites/<int:id>/revoke", views.invite_revoke),
    path("usage", views.usage),
    path("billing", views.billing),
]
