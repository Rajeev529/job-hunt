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
2. ALWAYS use fetch_new_jobs for Internshala/Naukri/Unstop/LinkedIn jobs: never answer 'I have no access' and
   do not substitute your own web search (it returns old pages). If a source has ok=false, say which one and why.
   fetch_new_jobs (empty keywords = use profile) searches LinkedIn, Internshala, Unstop and Naukri together
   (sources='all' for more). Only jobs from the last 24h by default. Report any source with ok=false. Skip jobs whose
   my_status is not 'new'.
3. Hiring POSTS from recruiters/founders: call find_hiring_posts first (last 24h, fewest reactions first). It
   only returns posts it can date; the web index of LinkedIn posts is usually months old, so it often finds nothing.
   When that happens do NOT just give the user a link and ask them to check manually. Automate: use Claude in
   Chrome / a browser tool to open linkedin_post_search_link, scroll, read posts (author, headline, text, reactions,
   comments, age like '4h', url) and call add_posts; or, if an Apify connector exists, run a LinkedIn post-search
   actor and pass the output to add_posts. Then answer with list_posts (fewest reactions first, with links).
   update_post(status='applied') also logs the application. Say plainly if you could not automate it.
4. PROMPTS: the user keeps numbered playbooks. If they say "follow prompt 1", "run prompts 1 and 3" or name one,
   call get_prompt (e.g. '1,3') and carry them out in order with the tools below. save_prompt / list_prompts manage them.
5. SPAM LIST: companies the user does not want. fetch_new_jobs/list_jobs/posts already skip them. If the user (or you,
   after seeing an obvious scam/mass-spam employer) flags a company, call add_spam_company with a short reason.
6. CLEAR ALL: clear_all wipes fetched jobs, posts and applications older than 2 days but keeps all-time totals, resumes,
   prompts and the spam list. ALWAYS call it first without confirm, show the preview, and only call with confirm=true
   after the user explicitly agrees.
7. When the user says they applied somewhere (LinkedIn OR a company career site) call log_application, or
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
                         remote_only: bool = None, experience: str = "", max_results: int = 30,
                         sources: str = "", confirmed_only: bool = True) -> dict:
    """Fetch fresh jobs from several platforms at once (LinkedIn, Internshala, Unstop, Naukri by default;
    sources='all' adds Foundit, Indeed, Hirist, Cutshort, Wellfound, Shine; or a comma list like
    'naukri,internshala'). Newest first, saved as the user's latest search; spam companies are skipped.
    Leave keywords empty to use the profile. experience: ''|internship|entry|associate|mid-senior|director.
    confirmed_only (default true) keeps only jobs whose posting date is known and inside the window; the result's
    filtered_out shows how many were dropped as too old or undated. Set false to also see undated jobs.
    The result has a per-source status: tell the user which platforms were blocked. Takes 15-60 seconds."""
    return await _run(s.run_search, keywords, location, hours, remote_only, experience, max_results, sources,
                      confirmed_only)


@mcp.tool()
async def list_jobs(status: str = "", query: str = "", limit: int = 20, source: str = "") -> dict:
    """List jobs from the user's latest search with their own status (new/saved/applied/interview/
    offer/rejected/ignored)."""
    def f(user):
        run, jobs = s.jobs_for_user(user, status, query, limit, None, source)
        return {"search": run.label() if run else None,
                "jobs": [s.compact_job(j, j.app) for j in jobs]}
    return await _run(f)


@mcp.tool()
async def get_job(job_id: str) -> dict:
    """Full 'About this job' text plus criteria (seniority, employment type, function, industries, applicants) for
    any job from any source. Use it before judging fit or writing a cover note. If description_error is set,
    tell the user and open the url or ask them to paste the text."""
    return await _run(s.job_detail, job_id)


@mcp.tool()
async def update_job(job_id: str, status: str = None, notes: str = None) -> dict:
    """Set the user's status (saved/applied/interview/offer/rejected/ignored/new) and/or notes on a
    LinkedIn job. Setting 'applied' records today's date."""
    return await _run(s.set_job_status, job_id, status, notes)


@mcp.tool()
async def add_job(title: str, company: str = "", url: str = "", location: str = "", source: str = "manual",
                  status: str = "saved", notes: str = "") -> dict:
    """Add one job found anywhere (a Naukri/Indeed page the user pasted, an email alert, a screenshot) so it is
    tracked like any other. source: naukri|internshala|unstop|foundit|indeed|hirist|cutshort|wellfound|shine|manual."""
    return await _run(s.add_job, title, company, url, location, source, status, notes)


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


# ---- LinkedIn hiring posts ----
@mcp.tool()
async def linkedin_post_search_link(keywords: str = "") -> dict:
    """LinkedIn search URL already on Posts -> Latest -> Past 24 hours for the keywords (default: from profile).
    Open it yourself with a browser tool (Claude in Chrome) and read the posts, then call add_posts. Only hand it
    to the user as a last resort."""
    return await _run(lambda user: {"url": s.post_search_url(user, keywords)})


@mcp.tool()
async def find_hiring_posts(keywords: str = "", hours: int = 24, max_reactions: int = None,
                            limit: int = 15) -> dict:
    """Automatically find public LinkedIn hiring posts from the last `hours` (default 24) and save them.
    Leave keywords empty to use the profile. Results are sorted by FEWEST reactions first (least competition)
    and include the post link, author, text snippet, reactions, comments, emails and apply links.
    Takes 15-40 seconds."""
    return await _run(s.find_hiring_posts, keywords, hours, max_reactions, limit)


@mcp.tool()
async def save_post_links(urls: list[str], hours: int = 24, max_reactions: int = None) -> dict:
    """Use after searching the web yourself. Pass linkedin.com/posts/... URLs; the server opens each public
    page, reads author/text/reactions/comments, saves them and returns them FEWEST reactions first."""
    return await _run(s.save_post_links, urls, hours, max_reactions)


@mcp.tool()
async def add_posts(posts: list[dict], keywords: str = "") -> dict:
    """Save hiring posts you read from the LinkedIn page (browser tool), an Apify result, a screenshot or pasted text. Each post: author, headline, text (full post
    text incl. emails/links), reactions (int), comments (int), age ('4h','1d'), url (optional)."""
    return await _run(s.ingest_posts, posts, keywords)


@mcp.tool()
async def list_posts(status: str = "", hiring_only: bool = False, max_reactions: int = None,
                     hours: int = 24, query: str = "", limit: int = 20) -> dict:
    """Saved LinkedIn posts, FEWEST reactions first (least competition). Filter by status
    (new/saved/applied/ignored), hiring_only, max_reactions, posted within `hours`, text query."""
    return await _run(s.list_posts, status, hiring_only, max_reactions, hours, query, limit)


@mcp.tool()
async def get_post(post_id: int) -> dict:
    """Full text of a saved post (to write a tailored DM / email using the user's resume)."""
    return await _run(s.get_post, post_id)


@mcp.tool()
async def update_post(post_id: int, status: str = None, notes: str = None) -> dict:
    """Set post status (new/saved/applied/ignored) and notes. 'applied' also adds it to the applications list."""
    return await _run(s.set_post_status, post_id, status, notes)


# ---- prompts ----
@mcp.tool()
async def list_prompts() -> dict:
    """The user's saved prompts (numbered playbooks). Use when they ask what prompts they have."""
    return await _run(s.list_prompts)


@mcp.tool()
async def get_prompt(ref: str) -> dict:
    """Load saved prompt(s) by number or title, e.g. '1', '1,3', 'prompt 2 and 3', 'morning'. Then follow their
    instructions in order using the other JobHunt tools."""
    return await _run(s.get_prompts, ref)


@mcp.tool()
async def save_prompt(title: str, body: str, number: int = 0) -> dict:
    """Create or overwrite a prompt. number=0 adds it as the next number."""
    return await _run(s.save_prompt, title, body, number)


@mcp.tool()
async def delete_prompt(number: int) -> dict:
    """Delete a saved prompt by number."""
    return await _run(s.delete_prompt, number)


# ---- spam / red-flag companies ----
@mcp.tool()
async def list_spam_companies() -> dict:
    """Companies the user marked as spam/red flag. Never spend time on these."""
    return await _run(s.list_spam)


@mcp.tool()
async def add_spam_company(name: str, reason: str = "") -> dict:
    """Add a company to the spam list (mass-hiring spam, fake offers, asks for money, ghosts candidates...).
    Future job and post searches skip it automatically."""
    return await _run(s.add_spam_company, name, reason, "claude")


@mcp.tool()
async def remove_spam_company(name: str) -> dict:
    """Remove a company from the spam list."""
    return await _run(s.remove_spam_company, name)


# ---- stats + cleanup ----
@mcp.tool()
async def get_stats() -> dict:
    """All-time numbers: applied total, interviews, offers, ignored, jobs/posts seen, applied this week,
    spam companies. These survive clear_all."""
    return await _run(s.lifetime)


@mcp.tool()
async def clear_all(confirm: bool = False, keep_days: int = 2, keep_interviews: bool = True) -> dict:
    """Clean up: delete all fetched jobs, saved posts and applications older than keep_days (default 2).
    Keeps all-time totals, resumes, prompts, profile and the spam list. Without confirm=true it only returns a
    preview. Never pass confirm=true unless the user has seen the preview and agreed."""
    return await _run(s.clear_all, keep_days, keep_interviews, confirm)
