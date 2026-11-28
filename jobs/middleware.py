import base64
from django.conf import settings
from django.http import HttpResponse


class BasicAuthMiddleware:
    """Protects the dashboard with a password when APP_PASSWORD is set.
    /api/* is protected separately by API_KEY, /healthz is open."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        pw = settings.APP_PASSWORD
        if pw and not request.path.startswith(("/api/", "/healthz", "/static/")):
            header = request.META.get("HTTP_AUTHORIZATION", "")
            ok = False
            if header.startswith("Basic "):
                try:
                    _, _, given = base64.b64decode(header[6:]).decode().partition(":")
                    ok = given == pw
                except Exception:
                    ok = False
            if not ok:
                r = HttpResponse("Login required", status=401)
                r["WWW-Authenticate"] = 'Basic realm="JobHunt"'
                return r
        return self.get_response(request)
