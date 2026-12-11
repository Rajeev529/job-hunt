# JobHunt - Django + MCP (no AI inside)

One web service: landing page, dashboard, login, OAuth and the MCP server at `/mcp`.

## Run locally
    python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python manage.py migrate
    python manage.py seed_demo                               # optional: demo / demo12345 with sample data
    uvicorn config.asgi:app --port 8000                      # NOT runserver (MCP needs ASGI)
Hiring-post search works with no key (free engines via `ddgs`). Optional: `BRAVE_API_KEY` for more reliability.
Test MCP: dashboard -> Connect Claude -> Advanced -> token -> MCP Inspector (Streamable HTTP,
http://localhost:8000/mcp, header `Authorization: Bearer <token>`).

## Render
Push to GitHub -> Blueprint. Nothing to fill in.
Then Claude -> Settings -> Connectors -> Add custom connector -> https://<service>.onrender.com/mcp

## How hiring posts work (no LinkedIn login)
A web search (Brave if keyed, else free engines; past-day filter) or Claude's own web search finds public linkedin.com/posts URLs; each public post page is read for
author, text, date, reactions and comments (schema.org JSON-LD). Sorted by fewest reactions first.

## Prompts, spam list, clear all
- **Prompts** (dashboard): numbered playbooks you edit. Tell Claude "follow prompt 1 and 3".
- **Spam list**: red-flag companies, skipped in job searches and hidden from posts. Claude can add to it.
- **Clear all**: removes fetched jobs, posts and applications older than 2 days (keeps interviews/offers by default).
  All-time totals, resumes, prompts and the spam list are kept. Claude previews first and asks before deleting.

## Job sources (no API keys)
LinkedIn (public guest listings), Internshala (public listing pages), Unstop (public JSON API under /api/public/),
Naukri (public search JSON; falls back to a site-restricted web search when blocked). `sources=all` adds Foundit, Indeed,
Hirist, Cutshort, Wellfound and Shine through site-restricted web search. Each search reports per-source status, and
`add_job` lets Claude add a job from any page the user pastes. Sites change and block cloud IPs: expect some sources
to return nothing on some days.
