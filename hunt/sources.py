"""Job sources (no API keys). Each source: try the site's public listing/JSON first; if it is blocked,
fall back to a web search restricted to that site. Failures never crash a search: they are reported per source."""
import hashlib
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import scraper as li

UA = li.HEADERS["User-Agent"]
CORE = ["linkedin", "internshala", "unstop", "naukri"]
EXTRA = ["foundit", "indeed", "hirist", "cutshort", "wellfound", "shine"]
LABELS = {"linkedin": "LinkedIn", "internshala": "Internshala", "unstop": "Unstop", "naukri": "Naukri",
          "foundit": "Foundit", "indeed": "Indeed", "hirist": "Hirist", "cutshort": "Cutshort",
          "wellfound": "Wellfound", "shine": "Shine", "manual": "Added by you"}
# site -> (domain for `site:` search, regex a real job URL must match)
SITE = {
    "naukri": ("naukri.com", r"naukri\.com/job-listings-"),
    "internshala": ("internshala.com", r"internshala\.com/(internship|internships|job)/details?/"),
    "unstop": ("unstop.com", r"unstop\.com/(jobs|internships)/"),
    "foundit": ("foundit.in", r"foundit\.in/(job|seeker)/"),
    "indeed": ("in.indeed.com", r"indeed\.com/(viewjob|rc/clk|job/)"),
    "hirist": ("hirist.tech", r"hirist\.tech/j/"),
    "cutshort": ("cutshort.io", r"cutshort\.io/job/"),
    "wellfound": ("wellfound.com", r"wellfound\.com/(jobs|company/[^/]+/jobs)"),
    "shine": ("shine.com", r"shine\.com/jobs/"),
}


class SourceError(Exception):
    pass


def resolve(sources):
    s = (sources or "").strip().lower()
    if s in ("", "core", "default"):
        return list(CORE)
    if s == "all":
        return CORE + EXTRA
    out = [x.strip() for x in re.split(r"[,\s]+", s) if x.strip() in LABELS and x.strip() != "manual"]
    return out or list(CORE)


def terms(kw, limit=3):
    quoted = re.findall(r'"([^"]+)"', kw or "")
    parts = quoted or [t for t in re.split(r"\bOR\b|,", kw or "") if t.strip()]
    parts = [re.sub(r"[()]", " ", t).strip() for t in parts]
    return [t for t in dict.fromkeys(parts) if t][:limit] or ["software engineer"]


def _job(src, jid, title, company, location, url, posted):
    jid = f"{src[:2]}-{jid}"
    if len(jid) > 30:
        jid = f"{src[:2]}-{hashlib.sha1(jid.encode()).hexdigest()[:20]}"
    return {"job_id": jid, "title": (title or "").strip()[:300], "company": (company or "").strip()[:200],
            "location": (location or "").strip()[:200], "url": url, "posted_at": posted, "source": src}


def ago_to_dt(text):
    t = (text or "").lower()
    now = datetime.now(timezone.utc)
    if any(w in t for w in ("just now", "few hours", "today", "few minutes", "moment")):
        return now
    if "yesterday" in t:
        return now - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*(minute|min|hour|hr|day|week|month)", t)
    if not m:
        return None
    n, u = int(m.group(1)), m.group(2)
    mult = {"minute": 1 / 60, "min": 1 / 60, "hour": 1, "hr": 1, "day": 24, "week": 168, "month": 720}[u]
    return now - timedelta(hours=n * mult)


def _iso(v):
    if not v:
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, timezone.utc)
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None


def _get(url, params=None, headers=None, as_json=False):
    h = {"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}
    h.update(headers or {})
    r = requests.get(url, params=params, headers=h, timeout=15)
    if r.status_code == 404 and not as_json:
        return ""
    if r.status_code in (401, 403, 406, 429) or r.status_code >= 500:
        raise SourceError(f"blocked or unavailable (HTTP {r.status_code})")
    if as_json:
        try:
            return r.json()
        except ValueError:
            raise SourceError("blocked (bot check page instead of data)")
    return r.text


# ---------------------------------------------------------------- direct sources
def _linkedin(kw, loc, hours, remote, exp, n):
    return [{**j, "source": "linkedin"} for j in li.search(kw, loc or "India", hours, remote, exp, None, n)]


def unstop(kw, loc, hours, remote, exp, n):
    """Unstop's public JSON API (/api/public/ is allowed by their robots.txt)."""
    kinds = ["internships"] if exp == "internship" else (["jobs", "internships"] if exp in (None, "", "entry") else ["jobs"])
    out = []
    for t in terms(kw):
        for kind in kinds:
            data = _get("https://unstop.com/api/public/opportunity/search-result", as_json=True,
                        params={"opportunity": kind, "per_page": min(n, 30), "oppstatus": "open",
                                "searchTerm": t, "page": 1})
            rows = (data.get("data") or {}) if isinstance(data, dict) else {}
            rows = rows.get("data") if isinstance(rows, dict) else rows
            for it in rows or []:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                org = it.get("organisation") or {}
                jd = it.get("jobDetail") or {}
                locs = jd.get("locations") or it.get("locations") or []
                locs = ", ".join(x if isinstance(x, str) else str(x.get("name") or x.get("city") or "")
                                 for x in locs) if isinstance(locs, list) else str(locs)
                path = it.get("public_url") or it.get("seo_url") or f"{kind}/{it['id']}"
                url = path if str(path).startswith("http") else urljoin("https://unstop.com/", str(path))
                posted = _iso(it.get("start_date") or it.get("created_at") or it.get("updated_at"))
                out.append(_job("unstop", it["id"], it.get("title"), org.get("name") or it.get("company"),
                                locs or ("Remote" if jd.get("remote") else ""), url, posted))
            time.sleep(0.3)
    return out[: n * 2]


DETAIL_RE = re.compile(r"/(internship|internships|job)/details?/")


def _from_slug(href):
    slug = href.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"\d{6,}$", "", slug).strip("-")
    left, _, right = slug.partition("-at-")
    nice = lambda x: " ".join(w.capitalize() for w in x.split("-") if w)
    return nice(left), nice(right)


def parse_internshala_listing(html):
    """Layout-independent: every link to a /internship|job/detail(s)/ page is one listing."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=DETAIL_RE):
        href = a["href"].split("?")[0]
        if href in seen:
            continue
        seen.add(href)
        node = best = a
        for _ in range(8):                       # widest ancestor that still holds only this one listing
            parent = node.parent
            if parent is None:
                break
            if len({x["href"].split("?")[0] for x in parent.find_all("a", href=DETAIL_RE)}) > 1:
                break
            best = node = parent
        text = best.get_text(" ", strip=True)
        slug_title, slug_company = _from_slug(href)
        title = next((x.get_text(" ", strip=True) for x in best.find_all("a", href=a["href"]) if x.get_text(strip=True)), "") \
            or slug_title
        comp = best.select_one(".company-name, .company_name, [class*=company_name], [class*=company-name]")
        company = comp.get_text(" ", strip=True) if comp else slug_company
        loc = best.select_one(".locations, [class*=location]")
        where = loc.get_text(" ", strip=True) if loc else ("Work from home" if "work from home" in text.lower() else "")
        m = re.search(r"(few (?:hours|minutes) ago|\d+\+?\s*(?:minute|hour|day|week|month)s? ago|today|yesterday|just now)", text, re.I)
        idm = re.search(r"(\d{6,})/?$", href)
        out.append(_job("internshala", idm.group(1) if idm else hashlib.sha1(href.encode()).hexdigest()[:12],
                        title, company, where, urljoin("https://internshala.com", href),
                        ago_to_dt(m.group(1)) if m else None))
    return out


def internshala(kw, loc, hours, remote, exp, n):
    kinds = ["internships"] if exp == "internship" else (["jobs", "internships"] if exp in (None, "", "entry") else ["jobs"])
    out = []
    for t in terms(kw):
        slug = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
        for kind in kinds:
            tries = ([f"https://internshala.com/internships/{slug}-internship/", f"https://internshala.com/internships/keywords-{slug}/"]
                     if kind == "internships" else
                     [f"https://internshala.com/jobs/{slug}-jobs/", f"https://internshala.com/jobs/keywords-{slug}/"])
            for url in tries:
                found = parse_internshala_listing(_get(url))
                time.sleep(0.4)
                if found:
                    out.extend(found)
                    break
    if not out:
        raise SourceError("no listings parsed (page layout changed or blocked)")
    return out[: n * 2]


def naukri(kw, loc, hours, remote, exp, n):
    out = []
    days = max(1, math.ceil(hours / 24))
    hdr = {"appid": "109", "systemid": "109", "clientid": "d3skt0p", "Accept": "application/json",
           "Referer": "https://www.naukri.com/"}
    for t in terms(kw):
        p = {"noOfResults": min(n, 40), "urlType": "search_by_keyword", "searchType": "adv", "keyword": t,
             "pageNo": 1, "jobAge": days, "src": "jobsearchDesk", "sort": "f"}
        if loc and loc.lower() != "india":
            p["location"] = loc
        data = _get("https://www.naukri.com/jobapi/v3/search", params=p, headers=hdr, as_json=True)
        for d in (data.get("jobDetails") or []) if isinstance(data, dict) else []:
            ph = {x.get("type"): x.get("label") for x in d.get("placeholders") or [] if isinstance(x, dict)}
            posted = _iso(d.get("createdDate")) or ago_to_dt(d.get("footerPlaceholderLabel"))
            url = urljoin("https://www.naukri.com", d.get("jdURL") or "")
            if d.get("jobId") and d.get("title"):
                out.append(_job("naukri", d["jobId"], d["title"], d.get("companyName"),
                                ph.get("location") or "", url, posted))
        time.sleep(0.4)
    if not out:
        raise SourceError("no jobs returned (Naukri blocks many cloud servers)")
    return out[: n * 2]


DATE_RE = re.compile(r'"datePosted"\s*:\s*"(\d{4}-\d{2}-\d{2}(?:[T ][0-9:.+Z-]+)?)"')
VALID_RE = re.compile(r'"validThrough"\s*:\s*"(\d{4}-\d{2}-\d{2})')
CLOSED_RE = re.compile(r"applications are closed|no longer accepting|this job has expired|job is no longer|position has been filled", re.I)


def enrich_job(j):
    try:
        return _enrich_job(j)
    except Exception:      # a weird page must never break the whole search
        return j


def _enrich_job(j):
    """Open the job's public page to learn the real posting date (JSON-LD datePosted / 'Posted x ago'), and
    to drop closed or expired listings. Leaves the job untouched when the site blocks us."""
    try:
        r = requests.get(j["url"], headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}, timeout=10)
    except requests.RequestException:
        return j
    if r.status_code != 200:
        return j
    html = r.text
    m = DATE_RE.search(html)
    if m:
        j["posted_at"] = _iso(m.group(1))
        j["_day"] = len(m.group(1)) == 10
    else:
        m2 = re.search(r"Posted\s+(today|yesterday|few hours ago|\d+\s+\w+\s+ago)", html, re.I)
        if m2:
            j["posted_at"] = ago_to_dt(m2.group(1))
    v = VALID_RE.search(html)
    vd = _iso(v.group(1)) if v else None
    if (vd and vd < datetime.now(timezone.utc) - timedelta(days=1)) or CLOSED_RE.search(html):
        j["_expired"] = True
    if not j["company"]:
        t = re.search(r"<title>[^<]*?\bat\s+([^<|\-–]+)", html)
        if t:
            j["company"] = t.group(1).strip()[:200]
    return j


def fetch_page_details(url):
    """Description from any job page: JSON-LD JobPosting / embedded JSON description, else meta description."""
    r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en-IN,en;q=0.9"}, timeout=12)
    if r.status_code != 200:
        raise SourceError(f"page not available (HTTP {r.status_code})")
    html = r.text
    soup = BeautifulSoup(html, "html.parser")
    desc, crit = "", {}
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            d = json.loads(tag.string or "")
        except Exception:
            continue
        for x in (d if isinstance(d, list) else [d]):
            if isinstance(x, dict) and x.get("description"):
                raw = str(x["description"])
                desc = li.html_to_text(BeautifulSoup(raw, "html.parser")) if "<" in raw else raw.replace("\\n", "\n")
                for k, label in (("employmentType", "Employment type"), ("validThrough", "Apply by"), ("datePosted", "Posted")):
                    if x.get(k):
                        crit[label] = str(x[k])
                break
        if desc:
            break
    if not desc:
        m = re.search(r'"description"\s*:\s*"((?:[^"\\]|\\.)+)"', html)
        if m:
            try:
                desc = json.loads('"' + m.group(1) + '"')
            except ValueError:
                desc = m.group(1).replace("\\n", "\n")
    if not desc:
        meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
        desc = (meta.get("content") if meta else "") or ""
    if len(desc.strip()) < 40:
        raise SourceError("no job description found on the page (login wall or blocked)")
    return {"description": desc.strip(), "criteria": crit}


DIRECT = {"linkedin": _linkedin, "unstop": unstop, "internshala": internshala, "naukri": naukri}


# ---------------------------------------------------------------- web-search fallback / extra sites
_SUFFIX = re.compile(r"\s*[|\-–—]\s*(naukri(\.com)?|internshala|unstop|foundit|indeed(\.com)?|hirist|cutshort|"
                     r"wellfound|shine(\.com)?|glassdoor|linkedin)\b.*$", re.I)


def split_title(title):
    t = _SUFFIX.sub("", (title or "").strip())
    t = re.sub(r"^\s*(job application for|hiring)\s+", "", t, flags=re.I)
    m = re.match(r"(.+?)\s+at\s+(.+?)(?:\s+in\s+(.+))?$", t, re.I)
    if m:
        return m.group(1), m.group(2), m.group(3) or ""
    parts = [x.strip() for x in re.split(r"\s+[-–|]\s+", t) if x.strip()]
    if len(parts) >= 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return t, "", ""


def site_search(src, kw, loc, hours, n):
    from ddgs import DDGS
    dom, pat = SITE[src]
    limit = "d" if hours <= 24 else ("w" if hours <= 24 * 7 else "m")
    out, seen = [], set()
    for t in terms(kw, 2):
        q = f"site:{dom} {t} jobs {loc if loc and loc.lower() != 'india' else ''}".strip()
        try:
            rows = DDGS().text(q, region="in-en", timelimit=limit, max_results=max(10, n))
        except Exception as e:
            raise SourceError(f"web search busy or blocked ({type(e).__name__})")
        for x in rows or []:
            url = (x.get("href") or "").split("?")[0]
            if not re.search(pat, url) or url in seen:
                continue
            seen.add(url)
            title, company, where = split_title(x.get("title"))
            out.append(_job(src, hashlib.sha1(url.encode()).hexdigest()[:14], title, company, where, url, None))
    return out[:n]


def fetch_source(src, kw, loc, hours, remote, exp, n):
    note = ""
    if src in DIRECT:
        try:
            jobs = DIRECT[src](kw, loc, hours, remote, exp, n)
            if jobs:
                return jobs, {"ok": True, "count": len(jobs), "via": "site"}
            note = "site returned no results"
        except SourceError as e:
            note = str(e)
        except requests.RequestException as e:
            note = f"network error ({type(e).__name__})"
        except Exception as e:  # parser/format surprise: never break the whole search
            note = f"unexpected format ({type(e).__name__})"
    if src in SITE:
        try:
            jobs = site_search(src, kw, loc, hours, n)
            return jobs, {"ok": bool(jobs), "count": len(jobs), "via": "web search",
                          "note": (note + "; used web search instead").strip("; ") if note else "",
                          "error": None if jobs else (note or "nothing found")}
        except Exception as e:
            note = f"{note}; {e}".strip("; ")
    return [], {"ok": False, "count": 0, "error": note or "nothing found"}


def fetch_all(srcs, kw, loc, hours, remote, exp, n, confirmed_only=False):
    status, jobs = {}, []
    with ThreadPoolExecutor(max_workers=min(6, len(srcs) or 1)) as ex:
        futs = {s: ex.submit(fetch_source, s, kw, loc, hours, remote, exp, n) for s in srcs}
        for s, f in futs.items():
            try:
                j, st = f.result(timeout=75)
            except Exception as e:
                j, st = [], {"ok": False, "count": 0, "error": f"timed out ({type(e).__name__})"}
            status[s] = st
            jobs.extend(j)
    need = [j for j in jobs if j["source"] != "linkedin" and not j["posted_at"]][:24]
    if need:
        with ThreadPoolExecutor(max_workers=6) as ex:
            list(ex.map(enrich_job, need))
    now = datetime.now(timezone.utc)
    seen, out, old, undated = set(), [], 0, 0
    for j in jobs:
        if j.get("_expired"):
            old += 1
            continue
        if j["source"] != "linkedin":
            if j["posted_at"]:
                buf = 24 if j.get("_day") else 12        # date-only values mean "some time that day"
                if j["posted_at"] < now - timedelta(hours=hours + buf):
                    old += 1
                    continue
            elif confirmed_only:
                undated += 1
                continue
        key = (re.sub(r"\W+", "", j["title"].lower()), re.sub(r"\W+", "", j["company"].lower())) if j["company"] else j["job_id"]
        if key in seen:
            continue
        seen.add(key)
        out.append(j)
    for j in out:
        j.pop("_day", None)
        j.pop("_expired", None)
    out.sort(key=lambda j: j["posted_at"] or datetime(1970, 1, 1, tzinfo=timezone.utc), reverse=True)
    status["_filtered_out"] = {"older_than_window_or_expired": old, "date_unknown": undated}
    return out, status
