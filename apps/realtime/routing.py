from django.urls import path

from apps.realtime.consumers import SessionConsumer

websocket_urlpatterns = [
    path("ws/v1/session/", SessionConsumer.as_asgi()),
]
