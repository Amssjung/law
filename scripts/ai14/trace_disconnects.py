"""只在指定的本地桌面测试中观察 Django 连接异常，不记录请求内容，不改变异常处理。"""
import os
import sys
import traceback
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

    labels = []
    for part in ("m3", "ai5", "ai6", "ai8", "ai10", "ai11"):
        os.environ[f"LAW_{part.upper()}_LIVE"] = "1"
        labels.append(f"tests.e2e.{part}_desktop")
    with patch.object(basehttp.WSGIServer, "handle_error", observe):
        call_command("test", *labels, verbosity=2, interactive=False)


if __name__ == "__main__":
    main()
