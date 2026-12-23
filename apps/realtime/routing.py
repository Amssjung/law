from django.urls import path

from apps.realtime.consumers import SessionConsumer
from apps.realtime.desk import DeskConsumer
from apps.realtime.hearing import HearingConsumer

websocket_urlpatterns = [
    path("ws/v1/desk/", DeskConsumer.as_asgi()),
    path("ws/v1/session/", SessionConsumer.as_asgi()),
    path("ws/v1/hearings/<int:hearing_id>/", HearingConsumer.as_asgi()),
]
