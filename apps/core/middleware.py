from django.http import HttpResponse

ALLOWED_ORIGINS = {
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
    "http://127.0.0.1:1420",
    "http://localhost:1420",
}


class DesktopCorsMiddleware:
    """Allow the desktop webview to read version and health responses."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        origin = request.headers.get("Origin")
        allowed = origin in ALLOWED_ORIGINS and (
            request.path == "/health/" or request.path.startswith("/api/")
        )
        if request.method == "OPTIONS" and allowed:
            response = HttpResponse(status=204)
            _apply_cors(response, origin)
            return response
        response = self.get_response(request)
        if allowed:
            _apply_cors(response, origin)
        return response


def _apply_cors(response, origin: str) -> None:
    response["Access-Control-Allow-Origin"] = origin
    response["Vary"] = "Origin"
    response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Authorization, Content-Type, X-Client-Version"
    response["Cache-Control"] = "no-store"
