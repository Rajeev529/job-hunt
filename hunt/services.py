"""All business logic. Used by BOTH the web dashboard and the MCP tools (no AI here)."""
import datetime as dt
import hashlib
import io

from django.conf import settings

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from . import scraper, sources as srcmod
from .models import Application, Job, Profile, Prompt, Resume, SearchRun, SpamCompany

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
            "source": j.source, "about": (j.description or "")[:320], "criteria": j.criteria or {},
            "posted": j.posted_at.date().isoformat() if j.posted_at else None, "url": j.url,
            "my_status": app.status if app else "new"}


# ---------------- spam / red-flag companies ----------------
_LEGAL = {"pvt", "ltd", "limited", "private", "inc", "llp", "llc", "corp", "corporation", "co", "company"}


def _flat(t):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).split())


def norm_name(n):
    toks = _flat(n).split()
    while toks and toks[-1] in _LEGAL:
        toks.pop()
    return " ".join(toks)


def spam_rules(user):
    return [(r.name_key, r) for r in SpamCompany.objects.filter(user=user)]


def spam_match(rules, *texts):
    blob = f" {_flat(' '.join(str(t or '') for t in texts))} "
    for key, r in rules:
        if key and f" {key} " in blob:
            return r
    return None


def spam_dict(r):
    return {"id": r.id, "name": r.name, "reason": r.reason, "added_by": r.added_by,
            "added": r.created_at.date().isoformat()}


def add_spam_company(user, name, reason="", added_by="user"):
    key = norm_name(name)
    if not key:
        raise UserError("Give a company name.")
    r, created = SpamCompany.objects.get_or_create(
        user=user, name_key=key, defaults={"name": name.strip(), "reason": reason, "added_by": added_by})
    if not created and reason:
        r.reason = reason
        r.save()
    return {**spam_dict(r), "already_listed": not created}


def remove_spam_company(user, name):
    key = norm_name(name)
    n, _ = SpamCompany.objects.filter(user=user, name_key=key).delete()
    if not n:
        raise UserError("That company is not in the spam list.")
    return {"removed": name}


def list_spam(user):
    return {"count": SpamCompany.objects.filter(user=user).count(),
            "companies": [spam_dict(r) for r in SpamCompany.objects.filter(user=user)]}


def drop_spam_posts(user, posts):
    rules = spam_rules(user)
    if not rules:
        return posts
    return [p for p in posts if not spam_match(rules, p.author, p.headline, p.text[:400])]


def run_search(user, keywords="", location="", hours=24, remote_only=None, experience="",
               max_results=30, sources="", confirmed_only=False):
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
    srcs = srcmod.resolve(sources)
    found, status = srcmod.fetch_all(srcs, kw, loc, int(hours), remote, exp or None, int(max_results),
                                     bool(confirmed_only))
    filtered = status.pop("_filtered_out", {})
    if not found and not any(v.get("ok") for v in status.values()):
        why = "; ".join(f"{k}: {v.get('error') or 'no results'}" for k, v in status.items())
        raise UserError(f"No source returned jobs ({why}). Try again later or add jobs with add_job.")
    rules = spam_rules(user)
    skipped = sorted({j["company"] or j["title"] for j in found if spam_match(rules, j["company"] or j["title"])})
    found = [j for j in found if not spam_match(rules, j["company"] or j["title"])]
    objs = []
    for j in found:
        obj, _ = Job.objects.get_or_create(job_id=j["job_id"], defaults=j)
        objs.append(obj)
    run = SearchRun.objects.create(user=user, keywords=kw, location=loc, hours=int(hours),
                                   experience=exp or "", remote_only=remote, sources=",".join(srcs))
    run.jobs.add(*objs)
    prefetch_details(objs)
    apps = _statuses(user, [o.job_id for o in objs])
    jobs = [compact_job(o, apps.get(o.job_id)) for o in objs]
    return {"run_id": run.id, "search": run.label(), "found": len(jobs),
            "already_tracked": sum(1 for j in jobs if j["my_status"] != "new"),
            "only_confirmed_recent": bool(confirmed_only), "filtered_out": filtered,
            "sources": status, "skipped_spam_companies": skipped, "jobs": jobs,
            "tip": "my_status other than 'new' = already saved/applied. A source with ok=false was blocked or empty; "
                   "mention it and, if the user wants that site, use add_job with a link they give you."}


def add_job(user, title, company="", url="", location="", source="manual", status="saved", notes=""):
    """Add a job found anywhere (Naukri page, email alert, screenshot) so it is tracked like any other."""
    title = (title or "").strip()
    if not title:
        raise UserError("title is required")
    key = hashlib.sha1(f"{url or ''}|{title}|{company}".lower().encode()).hexdigest()[:16]
    src = source if source in srcmod.LABELS else "manual"
    job, _ = Job.objects.get_or_create(job_id=f"mn-{key}", defaults={
        "title": title[:300], "company": company[:200], "location": location[:200],
        "url": url or "https://example.com", "source": src, "posted_at": timezone.now()})
    run = SearchRun.objects.filter(user=user).order_by("-id").first() or SearchRun.objects.create(
        user=user, keywords="Added manually", hours=24, sources="manual")
    run.jobs.add(job)
    return set_job_status(user, job.job_id, status if status in APP_STATUSES else "saved", notes or None)


def jobs_for_user(user, status="", query="", limit=30, run_id=None, source=""):
    run = (SearchRun.objects.filter(user=user, id=run_id).first() if run_id
           else SearchRun.objects.filter(user=user).order_by("-id").first())
    if not run:
        return run, []
    qs = run.jobs.all().order_by("-posted_at", "-id")
    if query:
        qs = qs.filter(Q(title__icontains=query) | Q(company__icontains=query) | Q(location__icontains=query))
    if source:
        qs = qs.filter(source=source)
    rules = spam_rules(user)
    jobs = [j for j in qs[:300] if not spam_match(rules, j.company)]
    apps = _statuses(user, [j.job_id for j in jobs])
    for j in jobs:
        j.app = apps.get(j.job_id)
        j.my_status = j.app.status if j.app else "new"
    if status:
        jobs = [j for j in jobs if j.my_status == status]
    return run, jobs[: int(limit)]


def _download_details(job):
    """Network only (safe in threads). Returns (details|None, error|None)."""
    try:
        if job.source == "linkedin" and job.job_id.isdigit():
            return scraper.fetch_job_details(job.job_id), None
        if job.url and "example.com" not in job.url:
            return srcmod.fetch_page_details(job.url), None
        return None, "no job page to read"
    except Exception as e:
        return None, str(e)[:200]


def prefetch_details(jobs, limit=12):
    """Fill 'About this job' for the first jobs of a search so Claude can judge fit without extra calls."""
    from concurrent.futures import ThreadPoolExecutor
    todo = [j for j in jobs if not j.description][:limit]
    if not todo:
        return
    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(_download_details, todo))
    for j, (d, _err) in zip(todo, results):
        if d:
            j.description, j.criteria = d["description"], d.get("criteria") or {}
            j.save(update_fields=["description", "criteria"])


def job_detail(user, job_id):
    try:
        j = Job.objects.get(job_id=job_id)
    except Job.DoesNotExist:
        raise UserError("Unknown job_id. Use a job_id returned by fetch_new_jobs/list_jobs.")
    err = None
    if not j.description:
        d, err = _download_details(j)
        if d:
            j.description, j.criteria = d["description"], d.get("criteria") or {}
            j.save(update_fields=["description", "criteria"])
    app = _statuses(user, [job_id]).get(job_id)
    out = compact_job(j, app)
    out.update(description=j.description, about_this_job=j.description, criteria=j.criteria,
               notes=app.notes if app else "")
    if not j.description:
        out["description_error"] = (f"Could not read the job description: {err}. Open the url, or ask the user to "
                                    f"paste the text.")
    return out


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
    rules = spam_rules(user)
    q = norm_name(company)
    sp = spam_match(rules, company) or next((r for k, r in rules if q and f" {q} " in f" {k} "), None)
    return {"today": timezone.localdate().isoformat(), "company_query": company,
            "on_spam_list": bool(sp), "spam_reason": sp.reason if sp else "",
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


# ======================= LinkedIn posts (hiring posts) =======================
import hashlib
import re
from urllib.parse import urlencode

from .models import Post

HIRING_RE = re.compile(
    r"\b(hiring|we(?:'|’)re hiring|openings?|vacanc\w+|apply|send (?:your )?(?:cv|resume)|dm me|"
    r"referrals?|looking for|walk-?in|interns?|internship)\b", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
KEY_RE = re.compile(r"urn:li:(?:activity|ugcPost|share):(\d+)|activity-(\d+)")
AGE_RE = re.compile(r"\s*(\d+)\s*(mo|yr|y|m|h|d|w)\b", re.I)
AGE_HOURS = {"m": 1 / 60, "h": 1, "d": 24, "w": 168, "mo": 720, "y": 8760, "yr": 8760}


def post_search_url(user, keywords=""):
    """LinkedIn content search, already on: Posts + Latest + Past 24 hours."""
    kw = (keywords or "").strip() or profile_of(user).target_keywords.strip() \
        or '"sde" OR "software engineer" OR "intern"'
    if "hiring" not in kw.lower():
        kw = f"hiring {kw}"
    q = {"keywords": kw, "datePosted": '"past-24h"', "sortBy": '"date_posted"',
         "origin": "FACETED_SEARCH"}
    return "https://www.linkedin.com/search/results/content/?" + urlencode(q)


def _int(v):
    try:
        return max(0, int(float(str(v).replace(",", "").strip() or 0)))
    except (ValueError, TypeError):
        return 0


def _age_hours(label):
    m = AGE_RE.match(str(label or ""))
    return int(m.group(1)) * AGE_HOURS[m.group(2).lower()] if m else None


def _posted_at(it):
    v = it.get("posted_at")
    if v:
        try:
            d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            pass
    hrs = _age_hours(it.get("age"))
    return timezone.now() - dt.timedelta(hours=hrs) if hrs is not None else None


def ingest_posts(user, items, keywords=""):
    if not isinstance(items, list) or not items:
        raise UserError("No posts found in the data. Expected a list of posts.")
    new = updated = 0
    for it in items[:300]:
        if not isinstance(it, dict):
            continue
        text = str(it.get("text") or "").strip()
        author = str(it.get("author") or "").strip()
        if len(author) % 2 == 0 and author[: len(author) // 2] == author[len(author) // 2:]:
            author = author[: len(author) // 2]
        if not (text or author):
            continue
        url = str(it.get("url") or "").strip()
        m = KEY_RE.search(url) or KEY_RE.search(str(it.get("key") or ""))
        key = (m.group(1) or m.group(2)) if m else str(it.get("key") or "").strip()
        if not key:
            key = hashlib.sha1(f"{author}|{text[:120]}".encode()).hexdigest()[:20]
        rx = it.get("reactions")
        defaults = {"url": url, "author": author[:200], "headline": str(it.get("headline") or "")[:300],
                    "text": text, "reactions": None if rx in (None, "") else _int(rx),
                    "comments": _int(it.get("comments")),
                    "emails": sorted(set(EMAIL_RE.findall(text))),
                    "links": [u for u in dict.fromkeys(URL_RE.findall(text)) if "linkedin.com" not in u][:5],
                    "is_hiring": bool(HIRING_RE.search(text)), "search_keywords": keywords[:300]}
        posted = _posted_at(it)
        obj, created = Post.objects.get_or_create(user=user, post_key=key[:64],
                                                  defaults={**defaults, "posted_at": posted})
        if created:
            new += 1
        else:  # refresh counters/text, keep the user's status + notes
            for k, v in defaults.items():
                if (k == "reactions" and v is not None) or (k != "reactions" and v):
                    setattr(obj, k, v)
            if posted and not obj.posted_at:
                obj.posted_at = posted
            obj.save()
            updated += 1
    return {"received": len(items), "new": new, "updated": updated}


def post_dict(p, full=False):
    age = None
    if p.posted_at:
        h = (timezone.now() - p.posted_at).total_seconds() / 3600
        age = f"{int(h * 60)}m ago" if h < 1 else (f"{int(h)}h ago" if h < 48 else f"{int(h // 24)}d ago")
    comp = "unknown" if p.reactions is None else ("low" if p.reactions <= 15 else ("medium" if p.reactions <= 50 else "high"))
    d = {"id": p.id, "author": p.author, "headline": p.headline, "reactions": p.reactions,
         "comments": p.comments, "competition": comp, "age": age, "is_hiring": p.is_hiring,
         "emails": p.emails, "links": p.links, "url": p.url, "status": p.status, "notes": p.notes,
         "snippet": p.text[:280]}
    if full:
        d["text"] = p.text
    return d


def posts_qs(user, status="", hiring_only=False, max_reactions=None, hours=None, query=""):
    qs = Post.objects.filter(user=user)
    if status:
        qs = qs.filter(status=status)
    if hiring_only:
        qs = qs.filter(is_hiring=True)
    if max_reactions not in (None, ""):
        qs = qs.filter(reactions__lte=_int(max_reactions))
    if hours:
        qs = qs.filter(Q(posted_at__gte=timezone.now() - dt.timedelta(hours=int(hours))) | Q(posted_at__isnull=True))
    if query:
        qs = qs.filter(Q(text__icontains=query) | Q(author__icontains=query) | Q(headline__icontains=query))
    return qs.order_by(F("reactions").asc(nulls_last=True), "-posted_at")      # least-crowded posts first


def list_posts(user, status="", hiring_only=False, max_reactions=None, hours=None, query="", limit=30):
    rows = drop_spam_posts(user, list(posts_qs(user, status, hiring_only, max_reactions, hours, query)[: int(limit) * 3]))
    posts = [post_dict(p) for p in rows[: int(limit)]]
    return {"today": timezone.localdate().isoformat(), "count": len(posts), "posts": posts,
            "tip": "Sorted by fewest reactions first = least competition. Use emails/links/url to apply."}


def get_post(user, post_id):
    p = Post.objects.filter(user=user, id=post_id).first()
    if not p:
        raise UserError("No such post for this user.")
    return post_dict(p, full=True)


def set_post_status(user, post_id, status=None, notes=None):
    p = Post.objects.filter(user=user, id=post_id).first()
    if not p:
        raise UserError("No such post for this user.")
    if status:
        if status not in [s for s, _ in Post.STATUS]:
            raise UserError("status must be new/saved/applied/ignored")
        p.status = status
    if notes is not None:
        p.notes = notes
    p.save()
    if status == "applied":   # show up in 'what did I apply to yesterday?'
        first = (p.text.strip().splitlines() or [""])[0][:90]
        log_application(user, p.author or "LinkedIn post", f"Post: {first}", "today", "linkedin",
                        p.url, "applied", p.notes)
    return post_dict(p)


def _enrich_and_rank(user, hits, kw, hours, max_reactions, limit):
    from concurrent.futures import ThreadPoolExecutor
    from . import postsearch
    keys = [h["key"] for h in hits]
    recent = timezone.now() - dt.timedelta(hours=6)
    have = set(Post.objects.filter(user=user, post_key__in=keys, reactions__isnull=False,
                                   created_at__gte=recent).values_list("post_key", flat=True))
    todo = [h for h in hits if h["key"] not in have][:15]
    with ThreadPoolExecutor(4) as ex:
        items = list(ex.map(postsearch.enrich, todo))
    if items:
        ingest_posts(user, items, kw)
    cutoff = timezone.now() - dt.timedelta(hours=hours)
    qs = Post.objects.filter(user=user, post_key__in=keys).filter(
        Q(posted_at__gte=cutoff) | Q(posted_at__isnull=True))
    if max_reactions not in (None, ""):
        qs = qs.filter(reactions__lte=_int(max_reactions))
    qs = qs.order_by(F("reactions").asc(nulls_last=True), "-posted_at")
    return [post_dict(p) for p in drop_spam_posts(user, list(qs[: int(limit) * 3]))[: int(limit)]], len(todo)


def find_hiring_posts(user, keywords="", hours=24, max_reactions=None, limit=15):
    """Discover public LinkedIn hiring posts of the last N hours via a web search (no LinkedIn login),
    read reactions/comments from each public post page, save, and return least-crowded first."""
    from . import postsearch
    hours = max(1, min(int(hours), 24 * 30))
    kw = (keywords or "").strip() or profile_of(user).target_keywords.strip()
    try:
        query, hits = postsearch.discover(kw, hours)
    except postsearch.SearchError as e:
        raise UserError(str(e))
    link = post_search_url(user, kw)
    if not hits:
        return {"search": query, "count": 0, "posts": [], "linkedin_search_link": link,
                "note": "No FRESH LinkedIn posts found: search engines index LinkedIn posts months late and LinkedIn "
                        "hides post search behind login. Do NOT just hand the user a link. Automate it: (1) if "
                        "you have Claude in Chrome / a browser tool, open linkedin_search_link, scroll, read the "
                        "posts and call add_posts; (2) else if an Apify connector exists, run a LinkedIn "
                        "post-search actor (last 24h) and pass the results to add_posts; (3) only if neither "
                        "exists, tell the user plainly and give the link."}
    posts, read = _enrich_and_rank(user, hits, kw, hours, max_reactions, limit)
    return {"search": query, "search_hits": len(hits), "read_pages": read, "count": len(posts),
            "posts": posts, "linkedin_search_link": link,
            "note": "Sorted by fewest reactions first (least competition). reactions=null means LinkedIn "
                    "hid the count. Search engines can lag a few hours behind LinkedIn."}


def save_post_links(user, urls, hours=24, max_reactions=None, limit=30):
    """Claude searched the web itself: save these LinkedIn post URLs, read each public page, rank them."""
    from . import postsearch
    hits, seen = [], set()
    for u in (urls or [])[:25]:
        u = str(u).split("?")[0].strip()
        m = postsearch.KEY_RE.search(u)
        if "linkedin.com" not in u or not m or (m.group(1) or m.group(2)) in seen:
            continue
        key = m.group(1) or m.group(2)
        seen.add(key)
        hits.append({"key": key, "url": u, "title": "", "author": "", "snippet": "", "page_age": ""})
    if not hits:
        raise UserError("No LinkedIn post URLs found. Pass links like https://www.linkedin.com/posts/..-activity-123..")
    posts, read = _enrich_and_rank(user, hits, "", max(1, int(hours)), max_reactions, limit)
    return {"count": len(posts), "read_pages": read, "posts": posts,
            "note": "Sorted by fewest reactions first. Posts older than the window are hidden."}


# ======================= prompts (user playbooks) =======================
DEFAULT_PROMPTS = [
    (1, "Morning routine",
     "1. Call get_profile. 2. fetch_new_jobs for the last 24 hours using my profile (skip spam companies and "
     "anything already tracked). 3. find_hiring_posts for the last 24 hours. 4. Show the 5 best jobs and the 3 "
     "least-crowded hiring posts, each with its link, company, and why it fits my resume. 5. Ask which ones I "
     "want to go for. Do not mark anything applied yet."),
    (2, "Apply helper",
     "For every job or post I pick: read the full description (get_job / get_post) and my resume (get_resume). "
     "Write a tailored cover note or DM/email of at most 120 words using only facts from my resume. Save it in "
     "the notes with update_job / update_post. Show it to me and wait. Only mark 'applied' after I confirm."),
    (3, "Evening wrap-up",
     "Ask me where I applied today. Log each one with log_application (career site, referral, LinkedIn). Then show "
     "today's list with list_applications and my totals with get_stats. Point out applications older than 5 days "
     "still at 'applied' and draft a short follow-up for the best two."),
]


def ensure_prompts(user):
    prof = profile_of(user)
    arch = dict(prof.archive or {})
    if not arch.get("prompts_seeded"):
        if not Prompt.objects.filter(user=user).exists():
            for n, t, b in DEFAULT_PROMPTS:
                Prompt.objects.create(user=user, number=n, title=t, body=b)
        arch["prompts_seeded"] = True
        prof.archive = arch
        prof.save(update_fields=["archive"])


def prompt_dict(p):
    return {"number": p.number, "title": p.title, "body": p.body}


def list_prompts(user):
    ensure_prompts(user)
    return {"prompts": [prompt_dict(p) for p in Prompt.objects.filter(user=user)],
            "how_to_use": "The user says e.g. 'follow prompt 1 and 3'. Call get_prompt('1,3') and execute each in order."}


def get_prompts(user, ref):
    ensure_prompts(user)
    ref = str(ref or "")
    nums = [int(n) for n in re.findall(r"\d+", ref)]
    found = []
    if nums:
        by = {p.number: p for p in Prompt.objects.filter(user=user, number__in=nums)}
        found = [by[n] for n in nums if n in by]
    elif ref.strip():
        found = list(Prompt.objects.filter(user=user, title__icontains=ref.strip())[:3])
    if not found:
        have = ", ".join(f"{p.number}={p.title}" for p in Prompt.objects.filter(user=user)) or "none yet"
        raise UserError(f"No matching prompt. Saved prompts: {have}")
    return {"prompts": [prompt_dict(p) for p in found],
            "instruction": "Follow these prompts in the given order, using the JobHunt tools. Stop and ask the user "
                           "wherever a prompt says to ask or wait."}


def save_prompt(user, title, body, number=0):
    title, body = (title or "").strip(), (body or "").strip()
    if not title or not body:
        raise UserError("title and body are required")
    ensure_prompts(user)
    number = int(number or 0)
    if not number:
        last = Prompt.objects.filter(user=user).order_by("-number").first()
        number = (last.number if last else 0) + 1
    p, _ = Prompt.objects.update_or_create(user=user, number=number, defaults={"title": title[:120], "body": body})
    return prompt_dict(p)


def delete_prompt(user, number):
    Prompt.objects.filter(user=user, number=int(number)).delete()
    return {"deleted": int(number)}


# ======================= lifetime stats + "clear all" =======================
def lifetime(user):
    arch = (profile_of(user).archive or {})
    live = {st: Application.objects.filter(user=user, status=st).count() for st in APP_STATUSES}
    by = {st: live[st] + int(arch.get(st, 0)) for st in APP_STATUSES}
    today = timezone.localdate()
    return {
        "by_status": by,
        "applied_total": sum(by[x] for x in APPLIED_LIKE),
        "ignored_total": by["ignored"],
        "applied_this_week": Application.objects.filter(
            user=user, status__in=APPLIED_LIKE, applied_on__gte=today - dt.timedelta(days=6)).count(),
        "jobs_seen": Job.objects.filter(runs__user=user).distinct().count() + int(arch.get("jobs_seen", 0)),
        "posts_seen": Post.objects.filter(user=user).count() + int(arch.get("posts_seen", 0)),
        "spam_companies": SpamCompany.objects.filter(user=user).count(),
        "last_cleared": arch.get("last_cleared"),
    }


def clear_all(user, keep_days=2, keep_interviews=True, confirm=False):
    """Wipe fetched jobs, saved posts and applications older than `keep_days`.
    NOT touched: resumes, profile, prompts, the spam list, and the lifetime totals (archived first)."""
    keep_days = max(0, int(keep_days))
    cutoff = timezone.localdate() - dt.timedelta(days=keep_days)

    def keep(a):
        d = a.applied_on or a.created_at.date()
        return d >= cutoff or (keep_interviews and a.status in ("interview", "offer"))

    apps = list(Application.objects.filter(user=user))
    old = [a for a in apps if not keep(a)]
    from collections import Counter
    by = Counter(a.status for a in old)
    jobs_n = Job.objects.filter(runs__user=user).distinct().count()
    posts_n = Post.objects.filter(user=user).count()
    summary = {"applications_removed": len(old), "applications_kept": len(apps) - len(old),
               "by_status_removed": dict(by), "fetched_jobs_removed": jobs_n, "posts_removed": posts_n,
               "kept_rule": f"applications from the last {keep_days} days" +
                            (" and every interview/offer" if keep_interviews else ""),
               "never_deleted": "resumes, profile, prompts, spam companies and the all-time totals"}
    if not confirm:
        return {"preview": True, "nothing_deleted_yet": True, **summary,
                "next": "Show this to the user. Only if they agree call clear_all again with confirm=true."}
    with transaction.atomic():
        prof = profile_of(user)
        arch = dict(prof.archive or {})
        for st, n in by.items():
            arch[st] = int(arch.get(st, 0)) + n
        arch["jobs_seen"] = int(arch.get("jobs_seen", 0)) + jobs_n
        arch["posts_seen"] = int(arch.get("posts_seen", 0)) + posts_n
        arch["last_cleared"] = timezone.now().isoformat(timespec="seconds")
        prof.archive = arch
        prof.save(update_fields=["archive"])
        Application.objects.filter(id__in=[a.id for a in old]).delete()
        Post.objects.filter(user=user).delete()
        SearchRun.objects.filter(user=user).delete()
        Job.objects.filter(runs__isnull=True, application__isnull=True).delete()
    return {"preview": False, "cleared": True, **summary, "totals_now": lifetime(user)}
