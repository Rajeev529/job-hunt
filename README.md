# JobHunt (multi-user) – Django + MCP, no AI inside

One web service: dashboard + login + OAuth + MCP at `/mcp`.

## Local
    python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python manage.py migrate
    uvicorn config.asgi:app --port 8000                   # NOT runserver (MCP needs ASGI)
Open http://localhost:8000 -> Sign up. Test MCP with a personal token:
Connect Claude page -> Generate token -> MCP Inspector (Streamable HTTP, http://localhost:8000/mcp,
header `Authorization: Bearer <token>`), or use the Inspector's OAuth flow.

## Render
Push to GitHub -> New -> Blueprint. Nothing to fill in. Then Claude -> Settings -> Connectors ->
Add custom connector -> https://<your-service>.onrender.com/mcp  (leave OAuth fields empty).
