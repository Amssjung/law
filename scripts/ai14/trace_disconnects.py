"""只在指定的本地桌面测试中观察 Django 连接异常，不记录请求内容，不改变异常处理。"""
import os
import sys
import traceback
from itertools import count
from pathlib import Path
from unittest.mock import patch


def main():
    sys.path.insert(0, str(Path.cwd()))
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    import django

    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    from django.core.servers import basehttp

    if settings.APP_ENV != "test":
        raise RuntimeError("仅供隔离测试")
    original = basehttp.WSGIServer.handle_error
    handle = basehttp.WSGIRequestHandler.handle_one_request

    sequence = count(1)
    start_response = basehttp.ServerHandler.start_response

    def trace_response(handler, status, headers, exc_info=None):
        # 只在测试服务标记写回执，不记录请求行、账号、正文或原始头。
        request = handler.request_handler
        request._last_probe = None
        request._last_status = status.split()[0]
        request._last_method = handler.environ.get("REQUEST_METHOD")
        path = handler.environ.get("PATH_INFO", "")
        request._last_endpoint = {"/ws/v1/desk/": "desk_socket", "/ws/v1/session/": "session_socket",
                                  "/favicon.ico": "favicon"}.get(path, "other")
        observed = ("analysis", "memory") if sys.argv[1:] == ["--review"] else ("document",)
        for endpoint in observed:
            if path.endswith(f"/{endpoint}/"):
                request._last_endpoint = endpoint
        if handler.environ.get("HTTP_UPGRADE", "").lower() == "websocket":
            print("websocket_upgrade", request._last_endpoint, request._last_status, flush=True)
        if request._last_method == "POST" and request._last_endpoint in observed:
            probe = str(next(sequence))
            request._last_probe = probe
            headers = [*headers, ("X-Law-Probe", probe)]
            print(f"server_{request._last_endpoint}_receipt", probe, status.split()[0], flush=True)
        return start_response(handler, status, headers, exc_info)

    def count_requests(handler):
        # 同一 handler 在同一连接上循环读取请求。只记录成功返回过几次，不输出请求行。
        try:
            result = handle(handler)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            print("prior_handler_returns", getattr(handler, "_prior_returns", 0),
                  "last_write_probe", getattr(handler, "_last_probe", None),
                  "last_response", getattr(handler, "_last_method", None),
                  getattr(handler, "_last_endpoint", None), getattr(handler, "_last_status", None), flush=True)
            raise
        handler._prior_returns = getattr(handler, "_prior_returns", 0) + 1
        return result

    def observe(server, request, client_address):
        if basehttp.is_broken_pipe_error():
            exc = sys.exception()
            frames = traceback.extract_tb(exc.__traceback__)
            phase = "unknown"
            if any(f.name == "handle_one_request" and "self.rfile.readline(" in (f.line or "") for f in frames):
                phase = "reading_request_line"
            elif any(f.name in {"_write", "sendall", "finish_response"} for f in frames):
                phase = "writing_response"
            print("disconnect", type(exc).__name__, "phase", phase, "winerror", getattr(exc, "winerror", None),
                  "stack", "/".join(f.name for f in frames), flush=True)
        return original(server, request, client_address)

    os.environ["LAW_TRACE_WSGI"] = "1"
    labels = []
    parts = ("m3", "ai5", "ai6", "ai8", "ai10", "ai11")
    if sys.argv[1:] == ["--review"]:
        parts = ("ai9",)
    elif sys.argv[1:] in (["--document"], ["--ocr-document"]):
        parts = ("ai3", "ai11") if sys.argv[1] == "--ocr-document" else ("ai11",)
        os.environ["LAW_AI11_TRACE"] = "1"
    elif sys.argv[1:]:
        raise SystemExit("仅支持 --review、--document、--ocr-document 或不带参数")
    for part in parts:
        os.environ[f"LAW_{part.upper()}_LIVE"] = "1"
        labels.append(f"tests.e2e.{part}_desktop")
    with (patch.object(basehttp.WSGIServer, "handle_error", observe),
          patch.object(basehttp.ServerHandler, "start_response", trace_response),
          patch.object(basehttp.WSGIRequestHandler, "handle_one_request", count_requests)):
        call_command("test", *labels, verbosity=2, interactive=False)


if __name__ == "__main__":
    main()
