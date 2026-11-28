"""One ASGI app: MCP (/mcp + OAuth endpoints) first, everything else -> Django."""
import os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from django.core.asgi import get_asgi_application
django_app = get_asgi_application()          # also runs django.setup()

from starlette.routing import Mount           # noqa: E402
from hunt.mcp_app import mcp                  # noqa: E402

app = mcp.streamable_http_app()
app.router.routes.append(Mount("/", app=django_app))
