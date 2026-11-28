# JobHunt – LinkedIn last-24h jobs + MCP

## Local
```
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py makemigrations jobs && python manage.py migrate
python manage.py runserver            # dashboard: http://localhost:8000
python mcp_server.py                  # MCP:       http://localhost:8001/mcp  (2nd terminal)
```
Test MCP: `npx @modelcontextprotocol/inspector` -> Streamable HTTP -> http://localhost:8001/mcp

Claude Desktop (stdio) – claude_desktop_config.json:
```
{"mcpServers":{"jobhunt":{"command":"python","args":["/FULL/PATH/mcp_server.py"],
 "env":{"MCP_TRANSPORT":"stdio","BACKEND_URL":"http://localhost:8000"}}}}
```
## Render
Push to GitHub -> Render -> New -> Blueprint -> select repo.
Then set BACKEND_URL + API_KEY on jobhunt-mcp. Claude -> Settings -> Connectors -> Add custom connector -> https://jobhunt-mcp.onrender.com/mcp
