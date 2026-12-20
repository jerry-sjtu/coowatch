from django.urls import path

from . import distribution

urlpatterns = [
    path("catalog", distribution.catalog_list),
    path("catalog/<slug:slug>", distribution.catalog_detail),
    path("catalog/<slug:slug>/preview.png", distribution.catalog_preview),
    path("catalog/<slug:slug>/authorize", distribution.authorize),
    path("catalog/<slug:slug>/push-payload", distribution.push_payload),
    path("entitlements", distribution.entitlements_view),
    path("builds/<uuid:id>/apk", distribution.build_apk),
]
