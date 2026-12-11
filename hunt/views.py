import datetime as dt
import io
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from mcp.server.auth.provider import construct_redirect_uri

from . import services as s
from .models import (Application, AuthToken, OAuthClient, OAuthCode, PendingAuth, Post, Prompt, Resume,
                     SearchRun, SpamCompany)

JOB_STATUSES = ["new"] + s.APP_STATUSES
_CSS_PATH = Path(__file__).parent / "assets" / "app.css"
_css_cache = None


def healthz(request):
    return JsonResponse({"ok": True})


def css(request):
    global _css_cache
    if _css_cache is None or settings.DEBUG:
        _css_cache = _CSS_PATH.read_text(encoding="utf-8")
    r = HttpResponse(_css_cache, content_type="text/css")
    r["Cache-Control"] = "no-cache" if settings.DEBUG else "public, max-age=3600"
    return r


def _back(request, default="/"):
    return redirect(request.META.get("HTTP_REFERER") or default)


def _flash(path, msg, **extra):
    return redirect(f"{path}?{urlencode({**extra, 'msg': msg})}")


# ---------- signup / OAuth consent ----------
def signup(request):
    nxt = request.POST.get("next") or request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = "/"
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.save())
        return redirect(nxt)
    return render(request, "hunt/signup.html", {"form": form, "next": nxt})


@login_required
def oauth_continue(request, pid):
    pending = get_object_or_404(PendingAuth, id=pid)
    if time.time() - pending.created_at.timestamp() > 900:
        pending.delete()
        raise Http404("Authorization request expired. Start again from Claude.")
    client = OAuthClient.objects.filter(client_id=pending.client_id).first()
    p = pending.params
    if request.method == "POST":
        pending.delete()
        if request.POST.get("decision") != "allow":
            return HttpResponseRedirect(construct_redirect_uri(
                str(p["redirect_uri"]), error="access_denied", state=p.get("state")))
        code = secrets.token_urlsafe(32)
        OAuthCode.objects.create(code=code, client_id=pending.client_id, user=request.user,
                                 params=p, expires_at=time.time() + 300)
        return HttpResponseRedirect(construct_redirect_uri(
            str(p["redirect_uri"]), code=code, state=p.get("state")))
    name = (client.info.get("client_name") if client else None) or "Claude"
    return render(request, "hunt/consent.html", {"client_name": name})


# ---------- home (landing for visitors, overview for users) ----------
def dashboard(request):
    if not request.user.is_authenticated:
        return render(request, "hunt/landing.html")
    u = request.user
    today = timezone.localdate()
    apps = Application.objects.filter(user=u)
    latest = SearchRun.objects.filter(user=u).order_by("-id").first()
    run, jobs = s.jobs_for_user(u, "", "", 6)
    life = s.lifetime(u)
    stats = {
        "applied_total": life["applied_total"], "applied_week": life["applied_this_week"],
        "interviews": life["by_status"]["interview"], "offers": life["by_status"]["offer"],
        "ignored": life["ignored_total"], "jobs_seen": life["jobs_seen"], "posts_seen": life["posts_seen"],
        "spam": life["spam_companies"], "last_cleared": life["last_cleared"],
    }
    cleanup = s.clear_all(u, 2, True, confirm=False)
    steps = [
        {"done": Resume.objects.filter(user=u).exists(), "title": "Upload your resume", "href": "/resumes/",
         "text": "Claude reads it to pick the right roles and tailor notes."},
        {"done": bool(s.profile_dict(u)["target_keywords"]), "title": "Set your job profile", "href": "/connect/",
         "text": "Target roles, location and level, so you can fetch jobs with no keywords."},
        {"done": AuthToken.objects.filter(user=u, kind="access").exists(), "title": "Connect Claude",
         "href": "/connect/", "text": "Add JobHunt as a connector, then just ask Claude."},
    ]
    return render(request, "hunt/overview.html", {
        "stats": stats, "jobs": jobs, "run": run, "recent": apps.select_related("job")[:6],
        "cleanup": cleanup, "steps": steps, "onboarding_done": all(x["done"] for x in steps),
        "first_name": u.first_name or u.username, "msg": request.GET.get("msg", "")})


# ---------- jobs ----------
@login_required
def jobs_page(request):
    run, jobs = s.jobs_for_user(request.user, request.GET.get("status", ""), request.GET.get("q", ""),
                                200, request.GET.get("run") or None, request.GET.get("src", ""))
    return render(request, "hunt/jobs.html", {
        "run": run, "jobs": jobs, "job_statuses": JOB_STATUSES,
        "recent_runs": SearchRun.objects.filter(user=request.user).order_by("-id")[:6],
        "profile": s.profile_dict(request.user), "msg": request.GET.get("msg", ""),
        "q": request.GET.get("q", ""), "status": request.GET.get("status", ""),
        "src": request.GET.get("src", ""), "core": s.srcmod.CORE, "extra": s.srcmod.EXTRA,
        "labels": s.srcmod.LABELS})


@login_required
@require_POST
def scrape_form(request):
    p = request.POST
    try:
        r = s.run_search(request.user, p.get("keywords", ""), p.get("location", ""),
                         int(p.get("hours") or 24), True if p.get("remote") else None,
                         p.get("experience", ""), int(p.get("max_results") or 30),
                         ",".join(request.POST.getlist("sources")), bool(request.POST.get("confirmed")))
        bad = [f"{k}" for k, v in r["sources"].items() if not v.get("ok")]
        return _flash("/jobs/", f"Found {r['found']} jobs ({r['already_tracked']} already tracked)."
                      + (f" Not available right now: {', '.join(bad)}." if bad else ""), run=r["run_id"])
    except s.UserError as e:
        return _flash("/jobs/", str(e))


@login_required
@require_POST
def job_update(request, job_id):
    try:
        s.set_job_status(request.user, job_id, request.POST.get("status"), request.POST.get("notes", ""))
    except s.UserError:
        pass
    return _back(request, "/jobs/")


# ---------- applications ----------
@login_required
def applications(request):
    g = request.GET
    qs = s.applications_qs(request.user, g.get("status", ""), "", g.get("from", ""), g.get("to", ""), g.get("q", ""))
    items = list(qs[:300])
    allq = Application.objects.filter(user=request.user)
    counts = {st: allq.filter(status=st).count() for st in s.APP_STATUSES}
    board = [(st, [a for a in items if a.status == st]) for st in
             ["saved", "applied", "interview", "offer", "rejected"]]
    return render(request, "hunt/applications.html", {
        "apps": items, "board": board, "statuses": s.APP_STATUSES, "sources": Application.SOURCE,
        "counts": counts, "today": timezone.localdate().isoformat(), "total": sum(counts.values()),
        "f": {"q": g.get("q", ""), "status": g.get("status", ""), "from": g.get("from", ""), "to": g.get("to", "")},
        "msg": g.get("msg", "")})


@login_required
@require_POST
def application_add(request):
    p = request.POST
    try:
        s.log_application(request.user, p.get("company"), p.get("role", ""), p.get("applied_on") or "today",
                          p.get("source", "career_site"), p.get("url", ""), p.get("status", "applied"),
                          p.get("notes", ""))
        return _flash("/applications/", "Application saved.")
    except s.UserError as e:
        return _flash("/applications/", str(e))


@login_required
@require_POST
def application_update(request, pk):
    p = request.POST
    try:
        s.update_application(request.user, pk, status=p.get("status"), notes=p.get("notes"),
                             role=p.get("role"), applied_on=p.get("applied_on"))
    except s.UserError:
        pass
    return _back(request, "/applications/")


@login_required
@require_POST
def application_delete(request, pk):
    s.delete_application(request.user, pk)
    return _back(request, "/applications/")


# ---------- hiring posts ----------
@login_required
def posts(request):
    g = request.GET
    qs = s.posts_qs(request.user, g.get("status", ""), bool(g.get("hiring")), g.get("max") or None,
                    g.get("hours") or None, g.get("q", ""))
    items = [(p, s.post_dict(p)) for p in s.drop_spam_posts(request.user, list(qs[:200]))]
    return render(request, "hunt/posts.html", {
        "items": items, "statuses": [x for x, _ in Post.STATUS],
        "search_url": s.post_search_url(request.user, g.get("kw", "")), "kw": g.get("kw", ""),
        "f": {"status": g.get("status", ""), "hiring": g.get("hiring", ""), "max": g.get("max", ""),
              "hours": g.get("hours", ""), "q": g.get("q", "")}, "msg": g.get("msg", "")})


@login_required
@require_POST
def posts_find(request):
    p = request.POST
    try:
        r = s.find_hiring_posts(request.user, p.get("keywords", ""), int(p.get("hours") or 24),
                                p.get("max_reactions") or None, 30)
        return _flash("/posts/", f"Found {r['count']} hiring posts from the last {p.get('hours') or 24}h.",
                      hours=p.get("hours") or 24)
    except s.UserError as e:
        return _flash("/posts/", str(e))


@login_required
@require_POST
def post_update(request, pk):
    try:
        s.set_post_status(request.user, pk, request.POST.get("status"), request.POST.get("notes", ""))
    except s.UserError:
        pass
    return _back(request, "/posts/")


@login_required
@require_POST
def post_delete(request, pk):
    Post.objects.filter(user=request.user, id=pk).delete()
    return _back(request, "/posts/")


# ---------- resumes ----------
@login_required
def resumes(request):
    return render(request, "hunt/resumes.html", {
        "resumes": Resume.objects.filter(user=request.user), "msg": request.GET.get("msg", "")})


@login_required
@require_POST
def resume_upload(request):
    f = request.FILES.get("file")
    pasted = request.POST.get("text", "").strip()
    name = request.POST.get("name", "").strip()
    try:
        if f:
            if f.size > 5 * 1024 * 1024:
                raise s.UserError("File too large (max 5 MB).")
            data = f.read()
            s.add_resume(request.user, name or f.name, s.extract_text(f.name, data), f.name,
                         f.content_type or "", data)
        elif pasted:
            s.add_resume(request.user, name or "Pasted resume", pasted)
        else:
            raise s.UserError("Choose a file or paste text.")
        return _flash("/resumes/", "Resume saved.")
    except s.UserError as e:
        return _flash("/resumes/", str(e))


@login_required
def resume_action(request, pk, action):
    r = get_object_or_404(Resume, id=pk, user=request.user)
    if action == "download":
        if not r.file_data:
            raise Http404
        return FileResponse(io.BytesIO(bytes(r.file_data)), as_attachment=True, filename=r.filename or "resume")
    if action == "view":
        return render(request, "hunt/resume_view.html", {"r": r})
    if request.method == "POST":
        s.resume_action(request.user, pk, action)
    return redirect("/resumes/")


# ---------- connect + profile ----------
@login_required
def connect(request):
    pat = AuthToken.objects.filter(user=request.user, kind="pat").first()
    return render(request, "hunt/connect.html", {
        "profile": s.profile_dict(request.user),
        "experiences": ["", "internship", "entry", "associate", "mid-senior", "director"],
        "mcp_url": f"{settings.BASE_URL}/mcp", "pat": pat.token if pat else "",
        "connected": AuthToken.objects.filter(user=request.user, kind="access").exists(),
        "msg": request.GET.get("msg", "")})


@login_required
@require_POST
def profile_save(request):
    p = request.POST
    try:
        s.update_profile(request.user, p.get("target_keywords", ""), p.get("location", ""),
                         p.get("experience", ""), bool(p.get("remote_only")), p.get("about", ""))
        return _flash("/connect/", "Profile saved.")
    except s.UserError as e:
        return _flash("/connect/", str(e))


@login_required
@require_POST
def token_make(request):
    AuthToken.objects.filter(user=request.user, kind="pat").delete()
    AuthToken.objects.create(user=request.user, kind="pat", client_id="personal",
                             token="jh_" + secrets.token_urlsafe(32))
    return redirect("/connect/")


# ---------- prompts ----------
@login_required
def prompts(request):
    s.ensure_prompts(request.user)
    last = Prompt.objects.filter(user=request.user).order_by("-number").first()
    return render(request, "hunt/prompts.html", {
        "prompts": Prompt.objects.filter(user=request.user), "next_no": (last.number if last else 0) + 1,
        "msg": request.GET.get("msg", "")})


@login_required
@require_POST
def prompt_save(request):
    p = request.POST
    try:
        s.save_prompt(request.user, p.get("title"), p.get("body"), p.get("number") or 0)
        return _flash("/prompts/", "Prompt saved.")
    except (s.UserError, ValueError) as e:
        return _flash("/prompts/", str(e))


@login_required
@require_POST
def prompt_delete(request, number):
    s.delete_prompt(request.user, number)
    return _flash("/prompts/", "Prompt deleted.")


# ---------- spam / red-flag companies ----------
@login_required
def spam(request):
    return render(request, "hunt/spam.html", {
        "items": SpamCompany.objects.filter(user=request.user), "msg": request.GET.get("msg", "")})


@login_required
@require_POST
def spam_add(request):
    try:
        names = [n.strip() for n in request.POST.get("names", "").replace(";", ",").replace("\n", ",").split(",") if n.strip()]
        if not names:
            raise s.UserError("Enter at least one company name.")
        for n in names:
            s.add_spam_company(request.user, n, request.POST.get("reason", ""))
        return _flash("/spam/", f"Added {len(names)} compan{'y' if len(names) == 1 else 'ies'} to the spam list.")
    except s.UserError as e:
        return _flash("/spam/", str(e))


@login_required
@require_POST
def spam_remove(request, pk):
    SpamCompany.objects.filter(user=request.user, id=pk).delete()
    return _flash("/spam/", "Removed from the spam list.")


# ---------- clear all ----------
@login_required
@require_POST
def cleanup(request):
    r = s.clear_all(request.user, 2, request.POST.get("keep_interviews") == "on", confirm=True)
    return _flash("/", f"Cleaned up: {r['applications_removed']} old applications, {r['fetched_jobs_removed']} fetched jobs, "
                       f"{r['posts_removed']} posts. Your totals are unchanged.")
