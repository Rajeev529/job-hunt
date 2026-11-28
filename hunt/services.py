"""All business logic. Used by BOTH the web dashboard and the MCP tools (no AI here)."""
import datetime as dt
import io

from django.db.models import Q
from django.utils import timezone

from . import scraper
from .models import Application, Job, Profile, Resume, SearchRun

APP_STATUSES = [s for s, _ in Application.STATUS]
SOURCES = [s for s, _ in Application.SOURCE]
APPLIED_LIKE = ("applied", "interview", "offer", "rejected")


class UserError(Exception):
    """Message is safe to show to the user / Claude."""


def parse_date(v, default=None):
    if v is None or str(v).strip() == "":
        return default
    v = str(v).strip().lower()
    today = timezone.localdate()
    if v in ("today", "aaj"):
        return today
    if v in ("yesterday", "kal"):
        return today - dt.timedelta(days=1)
    try:
        return dt.date.fromisoformat(v[:10])
    except ValueError:
        raise UserError("Date must be YYYY-MM-DD, 'today' or 'yesterday'.")


# ---------------- profile ----------------
def profile_of(user):
    return Profile.objects.get_or_create(user=user)[0]


def profile_dict(user):
    p = profile_of(user)
    return {"target_keywords": p.target_keywords, "location": p.location,
            "experience": p.experience, "remote_only": p.remote_only, "about": p.about}


def update_profile(user, target_keywords=None, location=None, experience=None,
                   remote_only=None, about=None):
    p = profile_of(user)
    if target_keywords is not None:
        p.target_keywords = target_keywords.strip()
    if location is not None and location.strip():
        p.location = location.strip()
    if experience is not None:
        if experience and experience not in scraper.EXPERIENCE:
            raise UserError(f"experience must be one of {list(scraper.EXPERIENCE)} or empty")
        p.experience = experience
    if remote_only is not None:
        p.remote_only = bool(remote_only)
    if about is not None:
        p.about = about
    p.save()
    return profile_dict(user)


# ---------------- jobs ----------------
def _statuses(user, job_ids):
    rows = Application.objects.filter(user=user, job__job_id__in=job_ids).select_related("job")
    return {a.job.job_id: a for a in rows}


def compact_job(j, app=None):
    return {"job_id": j.job_id, "title": j.title, "company": j.company, "location": j.location,
            "posted": j.posted_at.date().isoformat() if j.posted_at else None, "url": j.url,
            "my_status": app.status if app else "new"}


def run_search(user, keywords="", location="", hours=24, remote_only=None, experience="",
               max_results=30):
    p = profile_of(user)
    kw = (keywords or "").strip() or p.target_keywords.strip()
    if not kw:
        raise UserError(
            "No keywords given and the user's profile has no target_keywords yet. Call "
            "get_resume, pick 2-4 target roles from it, call update_profile(target_keywords="
            "'\"role one\" OR \"role two\"', experience=...) and retry fetch_new_jobs.")
    loc = (location or "").strip() or p.location or "India"
    exp = (experience or "").strip() or p.experience
    remote = p.remote_only if remote_only is None else bool(remote_only)
    try:
        found = scraper.search(kw, loc, int(hours), remote, exp or None, None, int(max_results))
    except Exception as e:  # network / 429
        raise UserError(f"LinkedIn fetch failed: {e}")
    objs = []
    for j in found:
        obj, _ = Job.objects.get_or_create(job_id=j["job_id"], defaults=j)
        objs.append(obj)
    run = SearchRun.objects.create(user=user, keywords=kw, location=loc, hours=int(hours),
                                   experience=exp or "", remote_only=remote)
    run.jobs.add(*objs)
    apps = _statuses(user, [o.job_id for o in objs])
    jobs = [compact_job(o, apps.get(o.job_id)) for o in objs]
    return {"run_id": run.id, "search": run.label(), "found": len(jobs),
            "already_tracked": sum(1 for j in jobs if j["my_status"] != "new"),
            "jobs": jobs,
            "tip": "Jobs with my_status other than 'new' were already saved/applied by this user."}


def jobs_for_user(user, status="", query="", limit=30, run_id=None):
    run = (SearchRun.objects.filter(user=user, id=run_id).first() if run_id
           else SearchRun.objects.filter(user=user).order_by("-id").first())
    if not run:
        return run, []
    qs = run.jobs.all().order_by("-posted_at", "-id")
    if query:
        qs = qs.filter(Q(title__icontains=query) | Q(company__icontains=query) | Q(location__icontains=query))
    jobs = list(qs[:300])
    apps = _statuses(user, [j.job_id for j in jobs])
    for j in jobs:
        j.app = apps.get(j.job_id)
        j.my_status = j.app.status if j.app else "new"
    if status:
        jobs = [j for j in jobs if j.my_status == status]
    return run, jobs[: int(limit)]


def job_detail(user, job_id):
    try:
        j = Job.objects.get(job_id=job_id)
    except Job.DoesNotExist:
        raise UserError("Unknown job_id. Use a job_id returned by fetch_new_jobs/list_jobs.")
    if not j.description:
        try:
            j.description = scraper.fetch_description(j.job_id)
            j.save()
        except Exception:
            pass
    app = _statuses(user, [job_id]).get(job_id)
    d = compact_job(j, app)
    d.update(description=j.description, notes=app.notes if app else "")
    return d


def set_job_status(user, job_id, status=None, notes=None):
    try:
        job = Job.objects.get(job_id=job_id)
    except Job.DoesNotExist:
        raise UserError("Unknown job_id.")
    if status == "new":
        Application.objects.filter(user=user, job=job).delete()
        return {"job_id": job_id, "my_status": "new"}
    if status and status not in APP_STATUSES:
        raise UserError(f"status must be one of {APP_STATUSES + ['new']}")
    app, _ = Application.objects.get_or_create(
        user=user, job=job,
        defaults={"company": job.company, "role": job.title, "source": "linkedin",
                  "url": job.url, "status": status or "saved"})
    if status:
        app.status = status
        if status in APPLIED_LIKE and not app.applied_on:
            app.applied_on = timezone.localdate()
    if notes is not None:
        app.notes = notes
    app.save()
    return app.to_dict()


# ---------------- applications (incl. career-site ones) ----------------
def log_application(user, company, role="", applied_on="today", source="career_site",
                    url="", status="applied", notes=""):
    company = (company or "").strip()
    if not company:
        raise UserError("company is required")
    if status not in APP_STATUSES:
        raise UserError(f"status must be one of {APP_STATUSES}")
    if source not in SOURCES:
        raise UserError(f"source must be one of {SOURCES}")
    day = parse_date(applied_on, timezone.localdate())
    dup = Application.objects.filter(user=user, company__iexact=company, role__iexact=role.strip(),
                                     applied_on=day).first()
    if dup:
        dup.status, dup.notes, dup.url = status, notes or dup.notes, url or dup.url
        dup.save()
        return {**dup.to_dict(), "duplicate_updated": True}
    app = Application.objects.create(user=user, company=company, role=role.strip(), source=source,
                                     url=url, status=status, notes=notes,
                                     applied_on=day if status in APPLIED_LIKE else None)
    return app.to_dict()


def update_application(user, application_id, **f):
    try:
        app = Application.objects.get(user=user, id=application_id)
    except Application.DoesNotExist:
        raise UserError("No such application for this user.")
    for k in ("company", "role", "url", "notes", "source"):
        if f.get(k) not in (None, ""):
            setattr(app, k, f[k])
    if f.get("status"):
        if f["status"] not in APP_STATUSES:
            raise UserError(f"status must be one of {APP_STATUSES}")
        app.status = f["status"]
        if app.status in APPLIED_LIKE and not app.applied_on:
            app.applied_on = timezone.localdate()
    if f.get("applied_on"):
        app.applied_on = parse_date(f["applied_on"])
    app.save()
    return app.to_dict()


def delete_application(user, application_id):
    Application.objects.filter(user=user, id=application_id).delete()
    return {"deleted": application_id}


def applications_qs(user, status="", company="", applied_from="", applied_to="", query=""):
    qs = Application.objects.filter(user=user).select_related("job")
    if status:
        qs = qs.filter(status=status)
    if company:
        qs = qs.filter(company__icontains=company)
    if query:
        qs = qs.filter(Q(company__icontains=query) | Q(role__icontains=query) | Q(notes__icontains=query))
    if applied_from:
        qs = qs.filter(applied_on__gte=parse_date(applied_from))
    if applied_to:
        qs = qs.filter(applied_on__lte=parse_date(applied_to))
    return qs


def list_applications(user, status="", company="", applied_from="", applied_to="", limit=50):
    qs = applications_qs(user, status, company, applied_from, applied_to)
    items = [a.to_dict() for a in qs[: int(limit)]]
    return {"today": timezone.localdate().isoformat(), "count": len(items), "applications": items}


def check_company(user, company):
    matches = list(applications_qs(user, company=company)[:25])
    return {"today": timezone.localdate().isoformat(), "company_query": company,
            "applied_before": any(a.status in APPLIED_LIKE for a in matches),
            "matches": [a.to_dict() for a in matches]}


# ---------------- resumes ----------------
def extract_text(filename, data):
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader
        return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages).strip()
    if name.endswith(".docx"):
        import docx
        return "\n".join(p.text for p in docx.Document(io.BytesIO(data)).paragraphs).strip()
    if name.endswith((".txt", ".md")):
        return data.decode("utf-8", "ignore").strip()
    raise UserError("Upload a PDF, DOCX or TXT resume.")


def _make_primary(user, resume):
    Resume.objects.filter(user=user).update(is_primary=False)
    resume.is_primary = True
    resume.save(update_fields=["is_primary"])


def add_resume(user, name, text, filename="", content_type="", file_data=None, make_primary=True):
    if not text.strip():
        raise UserError("Could not read any text from this resume (scanned image PDF?). Paste the text instead.")
    first = not Resume.objects.filter(user=user).exists()
    r = Resume.objects.create(user=user, name=name or filename or "Resume", filename=filename,
                              content_type=content_type, file_data=file_data, text=text)
    if make_primary or first:
        _make_primary(user, r)
    return resume_dict(r)


def resume_dict(r, with_text=False):
    d = {"id": r.id, "name": r.name, "filename": r.filename, "primary": r.is_primary,
         "chars": len(r.text), "added": r.created_at.date().isoformat()}
    if with_text:
        d["text"] = r.text
    return d


def list_resumes(user):
    return {"resumes": [resume_dict(r) for r in Resume.objects.filter(user=user)]}


def get_resume(user, resume_id=0):
    qs = Resume.objects.filter(user=user)
    r = qs.filter(id=resume_id).first() if resume_id else (qs.filter(is_primary=True).first() or qs.first())
    if not r:
        raise UserError("No resume saved yet. Ask the user to upload one on the dashboard (Resumes) "
                        "or paste the text and call add_resume.")
    return resume_dict(r, with_text=True)


def resume_action(user, pk, action):
    r = Resume.objects.filter(user=user, id=pk).first()
    if not r:
        return
    if action == "primary":
        _make_primary(user, r)
    elif action == "delete":
        was = r.is_primary
        r.delete()
        if was:
            nxt = Resume.objects.filter(user=user).first()
            if nxt:
                _make_primary(user, nxt)
