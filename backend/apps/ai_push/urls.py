from django.urls import path

from . import views

urlpatterns = [
    path("ai-push", views.ai_push_collection),
    path("ai-push/<uuid:id>", views.ai_push_detail),
    path("ai-push/<uuid:id>/preview.png", views.ai_push_preview),
]
