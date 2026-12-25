"""桌面功能测试默认使用实际 ASGI 路由，WSGI 只供断连对照。"""
import json
import os
from contextlib import contextmanager, nullcontext
from urllib.parse import urlsplit

from django.test import LiveServerTestCase, TransactionTestCase

TRACE_WSGI = os.environ.get("LAW_TRACE_WSGI") == "1"
DeskServerTestCase = LiveServerTestCase if TRACE_WSGI else TransactionTestCase


@contextmanager
def desk_window(test):
    with desk_session(test) as (base, page, _, _):
        yield base, page


@contextmanager
def desk_session(test):
    from tests.e2e.m3_desktop import desktop_window
    from tests.e2e.m4_desktop import local_asgi

    ready = False
    sockets = []

    def received(frame):
        nonlocal ready
        if json.loads(frame).get("type") == "ready":
            ready = True

    def observe(socket):
        if urlsplit(socket.url).path == "/ws/v1/desk/":
            sockets.append(socket)
            socket.on("framereceived", received)

    service = nullcontext(test.live_server_url) if TRACE_WSGI else local_asgi()
    # ASGI 先发出关闭帧，等 WebView 确认断开后再结束桌面测试进程。
    with desktop_window() as (page, pid, playwright):
        with service as base:
            if not TRACE_WSGI:
                page.on("websocket", observe)
            yield base, page, pid, playwright
            if not TRACE_WSGI:
                test.assertTrue(ready, "工作台未收到实时连接确认")
                print("desk_socket ASGI ready")
        for socket in sockets:
            if not socket.is_closed():
                socket.wait_for_event("close", timeout=3000)
        if sockets:
            print("desk_socket ASGI closed")
