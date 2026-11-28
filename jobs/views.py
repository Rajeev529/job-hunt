import json
from django.conf import settings
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.csrf import csrf_exempt

from . import scraper
from urllib.parse import urlencode
from .models import Job, SearchRun


# ---------- helpers ----------
def _check_key(request):
    return (not settings.API_KEY) or request.headers.get("X-API-Key") == settings.API_KEY


def _body(request):
    try:
        return json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return {}


def run_scrape(keywords, location="India", hours=24, remote_only=False,
               experience=None, job_type=None, max_results=50):
    found = scraper.search(keywords, location, hours, remote_only, experience, job_type, max_results)
    created, objs = 0, []
    for j in found:
        obj, was_new = Job.objects.get_or_create(
            job_id=j["job_id"], defaults={**j, "search_keywords": keywords}
        )
        created += was_new
        objs.append(obj)
    run = SearchRun.objects.create(
        keywords=keywords, location=location, hours=hours,
        experience=experience or "", remote_only=remote_only)
    run.jobs.add(*objs)
    return {"found": len(found), "new_saved": created, "run_id": run.id}


def _filtered(params):
    qs = Job.objects.all()
    if params.get("run") and params["run"] != "all":
        qs = qs.filter(runs__id=params["run"])
    if params.get("status"):
        qs = qs.filter(status=params["status"])
    if params.get("q"):
        q = params["q"]
        qs = qs.filter(Q(title__icontains=q) | Q(company__icontains=q) | Q(location__icontains=q))
    return qs


# ---------- dashboard (human UI) ----------
def dashboard(request):
    run_param = request.GET.get("run")
    latest = SearchRun.objects.order_by("-id").first()
    if run_param is None and latest:
        run_param = str(latest.id)          # default: show the latest search only
    run = None
    if run_param and run_param != "all":
        run = SearchRun.objects.filter(id=run_param).first()
    params = {"run": run_param, "status": request.GET.get("status"), "q": request.GET.get("q")}
    jobs = _filtered(params).order_by("-posted_at", "-created_at")[:200]
    return render(request, "jobs/dashboard.html", {
        "jobs": jobs, "statuses": Job.STATUS, "run": run, "run_param": run_param or "all",
        "recent_runs": SearchRun.objects.order_by("-id")[:8],
        "q": request.GET.get("q", ""), "status": request.GET.get("status", ""),
        "msg": request.GET.get("msg", ""),
    })


def scrape_form(request):
    if request.method != "POST":
        return redirect("dashboard")
    p = request.POST
    try:
        r = run_scrape(
            p.get("keywords", "").strip() or "software engineer",
            p.get("location", "India").strip() or "India",
            int(p.get("hours") or 24), p.get("remote") == "on",
            p.get("experience") or None, None, int(p.get("max_results") or 50),
        )
        msg = f"Found {r['found']} jobs for this search ({r['new_saved']} new, rest already saved)."
        return redirect("/?" + urlencode({"run": r["run_id"], "msg": msg}))
    except Exception as e:
        return redirect("/?" + urlencode({"run": "all", "msg": f"Scrape failed: {e}"}))


def update_form(request, job_id):
    if request.method == "POST":
        job = Job.objects.get(job_id=job_id)
        job.status = request.POST.get("status", job.status)
        job.notes = request.POST.get("notes", job.notes)
        job.save()
    return redirect(request.META.get("HTTP_REFERER", "/"))


def healthz(request):
    return JsonResponse({"ok": True})


# ---------- JSON API (used by MCP) ----------
@csrf_exempt
def api_scrape(request):
    if not _check_key(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    b = _body(request)
    try:
        r = run_scrape(
            b.get("keywords", "software engineer"), b.get("location", "India"),
            int(b.get("hours", 24)), bool(b.get("remote_only", False)),
            b.get("experience"), b.get("job_type"), int(b.get("max_results", 30)),
        )
        return JsonResponse(r)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=502)


def api_jobs(request):
    if not _check_key(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    limit = min(int(request.GET.get("limit", 30)), 100)
    return JsonResponse({"jobs": [j.to_dict() for j in _filtered(request.GET)[:limit]]})


@csrf_exempt
def api_job_detail(request, job_id):
    if not _check_key(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    try:
        job = Job.objects.get(job_id=job_id)
    except Job.DoesNotExist:
        return JsonResponse({"error": "not found"}, status=404)
    if request.method in ("POST", "PATCH"):
        b = _body(request)
        if b.get("status") in dict(Job.STATUS):
            job.status = b["status"]
        if "notes" in b:
            job.notes = b["notes"]
        job.save()
    if not job.description:  # fetch full JD lazily, cache it
        try:
            job.description = scraper.fetch_description(job.job_id)
            job.save()
        except Exception:
            pass
    return JsonResponse(job.to_dict(with_description=True))
