from django.urls import path

from .moves import move
from .views import connect

urlpatterns = [
    path("devices/<int:device_id>/", connect, name="connect"),
    path("devices/<int:device_id>/move/", move, name="move"),
]
