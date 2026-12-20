from django.urls import path

from apps.realtime.consumers import SessionConsumer
from apps.realtime.hearing import HearingConsumer

websocket_urlpatterns = [
    path("ws/v1/session/", SessionConsumer.as_asgi()),
    path("ws/v1/hearings/<int:hearing_id>/", HearingConsumer.as_asgi()),
]
