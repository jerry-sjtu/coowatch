from django.urls import path

from . import views

urlpatterns = [
    path("billing/products", views.products),
    path("billing/verify", views.verify),
    path("billing/rtdn", views.rtdn),
    path("billing/orders", views.orders),
]
