"""MCP tools. Every tool runs as the logged-in user that owns the OAuth token."""
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.fastmcp import FastMCP

from . import services as s
from .oauth import SCOPES, JobHuntProvider

INSTRUCTIONS = """JobHunt tracks one person's job search. Everything is per user.
Typical flow:
1. get_profile (also returns today's date). If target_keywords is empty, call get_resume, choose 2-4
   target roles and call update_profile so future searches work without typing keywords.
2. fetch_new_jobs (empty keywords = use profile). Only jobs from the last 24h by default. Skip jobs whose
   my_status is not 'new'.
3. When the user says they applied somewhere (LinkedIn OR a company career site) call log_application, or
   update_job for a LinkedIn job_id. Use list_applications / check_company to answer 'what did I apply to
   yesterday?' and 'did I already apply to X?'. Convert relative dates using the 'today' value returned.
"""

provider = JobHuntProvider()
mcp = FastMCP(
    "JobHunt", instructions=INSTRUCTIONS, host="0.0.0.0",
    stateless_http=True, json_response=True,
    auth_server_provider=provider,
    auth=AuthSettings(
        issuer_url=settings.BASE_URL, resource_server_url=f"{settings.BASE_URL}/mcp",
        client_registration_options=ClientRegistrationOptions(
            enabled=True, default_scopes=SCOPES)),
)


async def _run(fn, *a, **kw):
    tok = get_access_token()
    if not tok or not tok.subject:
        return {"error": "Not authenticated. Reconnect the JobHunt connector."}
    uid = int(tok.subject)

    def call():
        user = get_user_model().objects.get(id=uid)
        try:
            return fn(user, *a, **kw)
        except s.UserError as e:
            return {"error": str(e)}
    return await sync_to_async(call)()


# ---- profile & resume ----
@mcp.tool()
async def get_profile() -> dict:
    """Get the user's job-search profile (target_keywords, location, level, remote) plus today's date
    and whether a resume exists. Call this first."""
    def f(user):
        from django.utils import timezone
        return {"today": timezone.localdate().isoformat(), "profile": s.profile_dict(user),
                "resumes": s.list_resumes(user)["resumes"]}
    return await _run(f)


@mcp.tool()
async def update_profile(target_keywords: str = None, location: str = None, experience: str = None,
                         remote_only: bool = None, about: str = None) -> dict:
    """Save what the user is looking for. target_keywords is a LinkedIn boolean string, e.g.
    '"python developer" OR "backend engineer"'. experience: internship|entry|associate|mid-senior|director."""
    return await _run(s.update_profile, target_keywords, location, experience, remote_only, about)


@mcp.tool()
async def list_resumes() -> dict:
    """List the user's saved resumes (id, name, primary)."""
    return await _run(s.list_resumes)


@mcp.tool()
async def get_resume(resume_id: int = 0) -> dict:
    """Get the full text of a resume (default: the primary one). Use it to pick keywords, tailor
    cover notes or answer questions about the user's background."""
    return await _run(s.get_resume, resume_id)


@mcp.tool()
async def add_resume(name: str, text: str, make_primary: bool = True) -> dict:
    """Save a resume from plain text (use when the user pastes or attaches a resume in chat)."""
    return await _run(s.add_resume, name, text, "", "", None, make_primary)


# ---- LinkedIn jobs ----
@mcp.tool()
async def fetch_new_jobs(keywords: str = "", location: str = "", hours: int = 24,
                         remote_only: bool = None, experience: str = "", max_results: int = 30) -> dict:
    """Fetch fresh LinkedIn jobs (default: posted in the last 24h), newest first, and save them as the
    user's latest search. Leave keywords empty to use the profile's target_keywords.
    experience: ''|internship|entry|associate|mid-senior|director. Takes 10-40 seconds."""
    return await _run(s.run_search, keywords, location, hours, remote_only, experience, max_results)


@mcp.tool()
async def list_jobs(status: str = "", query: str = "", limit: int = 20) -> dict:
    """List jobs from the user's latest search with their own status (new/saved/applied/interview/
    offer/rejected/ignored)."""
    def f(user):
        run, jobs = s.jobs_for_user(user, status, query, limit)
        return {"search": run.label() if run else None,
                "jobs": [s.compact_job(j, j.app) for j in jobs]}
    return await _run(f)


@mcp.tool()
async def get_job(job_id: str) -> dict:
    """Full description of one LinkedIn job (for tailoring a resume / cover note)."""
    return await _run(s.job_detail, job_id)


@mcp.tool()
async def update_job(job_id: str, status: str = None, notes: str = None) -> dict:
    """Set the user's status (saved/applied/interview/offer/rejected/ignored/new) and/or notes on a
    LinkedIn job. Setting 'applied' records today's date."""
    return await _run(s.set_job_status, job_id, status, notes)


# ---- application tracker (LinkedIn + career sites + referrals) ----
@mcp.tool()
async def log_application(company: str, role: str = "", applied_on: str = "today",
                          source: str = "career_site", url: str = "", status: str = "applied",
                          notes: str = "") -> dict:
    """Record a job the user applied to anywhere, e.g. on a company career site.
    applied_on: YYYY-MM-DD | today | yesterday. source: linkedin|career_site|referral|other."""
    return await _run(s.log_application, company, role, applied_on, source, url, status, notes)


@mcp.tool()
async def list_applications(status: str = "", company: str = "", applied_from: str = "",
                            applied_to: str = "", limit: int = 50) -> dict:
    """List the user's tracked applications, newest first. Filter by status, company substring and an
    applied date range (YYYY-MM-DD|today|yesterday). For 'what did I apply to yesterday' pass the same
    date as applied_from and applied_to."""
    return await _run(s.list_applications, status, company, applied_from, applied_to, limit)


@mcp.tool()
async def check_company(company: str) -> dict:
    """Has the user already applied to this company? Returns applied_before and all matching records."""
    return await _run(s.check_company, company)


@mcp.tool()
async def update_application(application_id: int, status: str = None, notes: str = None,
                             role: str = None, applied_on: str = None) -> dict:
    """Change status/notes/role/date of a tracked application (e.g. status='interview')."""
    return await _run(s.update_application, application_id, status=status, notes=notes,
                      role=role, applied_on=applied_on)
