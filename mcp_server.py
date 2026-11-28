"""MCP server for Claude. Talks to the Django backend over HTTP. NO AI in here.

Local HTTP :  python mcp_server.py              -> http://localhost:8001/mcp
Local stdio:  MCP_TRANSPORT=stdio python mcp_server.py   (for Claude Desktop config)
"""
import os
import requests
from mcp.server.fastmcp import FastMCP

BACKEND_URL = os.environ.get("BACKEND_URL", "http://localhost:8000").rstrip("/")
API_KEY = os.environ.get("API_KEY", "")
H = {"X-API-Key": API_KEY} if API_KEY else {}

mcp = FastMCP("jobhunt", host="0.0.0.0", port=int(os.environ.get("PORT", 8001)))


def _call(method, path, **kw):
    r = requests.request(method, f"{BACKEND_URL}{path}", headers=H, timeout=180, **kw)
    try:
        return r.json()
    except Exception:
        return {"error": r.text[:300], "status": r.status_code}


@mcp.tool()
def fetch_new_jobs(keywords: str, location: str = "India", hours: int = 24,
                   remote_only: bool = False, experience: str = "",
                   max_results: int = 30) -> dict:
    """Scrape LinkedIn public listings posted in the last `hours` (default 24) and save new ones.
    experience: '', internship, entry, associate, mid-senior, director."""
    return _call("POST", "/api/scrape", json={
        "keywords": keywords, "location": location, "hours": hours,
        "remote_only": remote_only, "experience": experience or None,
        "max_results": max_results})


@mcp.tool()
def list_jobs(status: str = "", query: str = "", limit: int = 20) -> dict:
    """List saved jobs, newest first. status: new/saved/applied/interview/rejected/ignored."""
    return _call("GET", "/api/jobs", params={"status": status, "q": query, "limit": limit})


@mcp.tool()
def get_job(job_id: str) -> dict:
    """Get one job with its full description (for tailoring resume / cover letter)."""
    return _call("GET", f"/api/jobs/{job_id}")


@mcp.tool()
def update_job(job_id: str, status: str = "", notes: str = "") -> dict:
    """Set status and/or save notes (e.g. a tailored cover letter or resume bullets) on a job."""
    body = {}
    if status:
        body["status"] = status
    if notes:
        body["notes"] = notes
    return _call("POST", f"/api/jobs/{job_id}", json=body)


if __name__ == "__main__":
    mcp.run(transport=os.environ.get("MCP_TRANSPORT", "streamable-http"))
