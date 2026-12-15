from django.urls import path

from .views import connect

urlpatterns = [
    path("devices/<int:device_id>/", connect, name="connect"),
]
