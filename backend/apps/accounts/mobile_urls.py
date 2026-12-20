from django.urls import path

from . import mobile_views

urlpatterns = [
    path("auth/google", mobile_views.google_auth),
    path("auth/demo", mobile_views.demo_auth),
    path("auth/logout", mobile_views.mobile_logout),
    path("me", mobile_views.mobile_me),
]
