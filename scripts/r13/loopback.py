"""R13 专用子进程。只访问本机临时测试库，用于复现提交后、回执前服务中止。"""
import os
import socket
import sys

import django
import uvicorn


def main():
    if sys.argv[1:] not in (["drop"], ["reply"], ["worker"]):
        raise SystemExit("请选择测试模式")
    mode = sys.argv[1]
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    from django.conf import settings

    if settings.APP_ENV != "test" or settings.DATABASES["default"]["NAME"] != "law_eval":
        raise SystemExit("仅允许隔离测试配置")
    settings.DATABASES["default"]["NAME"] = "test_law_eval"
    settings.MODEL_BACKEND = "fixture"
    django.setup()
    if mode == "worker":
        from apps.practice.analysis import process_analysis
        print("processed", process_analysis(), flush=True)
        return

    from config.asgi import application

    async def serve(scope, receive, send):
        if (scope["type"] != "http" or scope["method"] != "POST"
                or not scope["path"].endswith("/analysis/")):
            raise RuntimeError("仅接受分析测试请求")

        async def receipt(message):
            if message["type"] == "http.response.start" and mode == "drop":
                # 业务事务和审计均已完成，但一个响应字节也未送给客户端。
                if message["status"] not in (200, 201):
                    raise RuntimeError("测试写入未获成功响应")
                os._exit(73)
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                server.should_exit = True

        await application(scope, receive, receipt)

    server = uvicorn.Server(uvicorn.Config(serve, log_level="error", access_log=False, lifespan="off"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        print("port", listener.getsockname()[1], flush=True)
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
