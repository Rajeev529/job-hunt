import secrets
import time
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from mcp.server.auth.provider import construct_redirect_uri

from . import services as s
from .models import Application, AuthToken, OAuthClient, OAuthCode, PendingAuth, Resume

JOB_STATUSES = ["new"] + s.APP_STATUSES


def healthz(request):
    return JsonResponse({"ok": True})


def _back(request, default="/"):
    return redirect(request.META.get("HTTP_REFERER") or default)


def _flash(path, msg):
    return redirect(f"{path}?{urlencode({'msg': msg})}")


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


# ---------- jobs dashboard ----------
@login_required
def dashboard(request):
    run, jobs = s.jobs_for_user(request.user, request.GET.get("status", ""),
                                request.GET.get("q", ""), 200, request.GET.get("run") or None)
    from .models import SearchRun
    return render(request, "hunt/dashboard.html", {
        "run": run, "jobs": jobs, "job_statuses": JOB_STATUSES,
        "recent_runs": SearchRun.objects.filter(user=request.user).order_by("-id")[:8],
        "profile": s.profile_dict(request.user), "msg": request.GET.get("msg", ""),
        "q": request.GET.get("q", ""), "status": request.GET.get("status", "")})


@login_required
@require_POST
def scrape_form(request):
    p = request.POST
    try:
        r = s.run_search(request.user, p.get("keywords", ""), p.get("location", ""),
                         int(p.get("hours") or 24), True if p.get("remote") else None,
                         p.get("experience", ""), int(p.get("max_results") or 50))
        msg = f"Found {r['found']} jobs ({r['already_tracked']} already tracked by you)."
        return redirect("/?" + urlencode({"run": r["run_id"], "msg": msg}))
    except s.UserError as e:
        return _flash("/", str(e))


@login_required
@require_POST
def job_update(request, job_id):
    try:
        s.set_job_status(request.user, job_id, request.POST.get("status"), request.POST.get("notes", ""))
    except s.UserError:
        pass
    return _back(request)


# ---------- applications ----------
@login_required
def applications(request):
    g = request.GET
    qs = s.applications_qs(request.user, g.get("status", ""), "", g.get("from", ""), g.get("to", ""), g.get("q", ""))
    allq = Application.objects.filter(user=request.user)
    counts = {st: allq.filter(status=st).count() for st in s.APP_STATUSES}
    return render(request, "hunt/applications.html", {
        "apps": qs[:300], "statuses": s.APP_STATUSES, "sources": Application.SOURCE,
        "counts": counts, "today": timezone.localdate().isoformat(),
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
        return _flash("/applications/", "Saved.")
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
        import io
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
        "profile": s.profile_dict(request.user), "experiences": ["", "internship", "entry", "associate", "mid-senior", "director"],
        "mcp_url": f"{settings.BASE_URL}/mcp", "pat": pat.token if pat else "", "msg": request.GET.get("msg", "")})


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
