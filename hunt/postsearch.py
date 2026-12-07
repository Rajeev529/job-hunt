"""Find public LinkedIn *posts* without logging in to LinkedIn.
1) Brave Search API (past-day filter) finds linkedin.com/posts/... URLs  2) each public post page is read
for author / text / reactions / comments / date (schema.org JSON-LD + meta tags). No AI involved."""
import json
import re
import time
from datetime import timezone as _tz
from datetime import datetime

import requests
from bs4 import BeautifulSoup
from django.conf import settings

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0 Safari/537.36")
KEY_RE = re.compile(r"urn:li:(?:activity|ugcPost|share):(\d+)|activity-(\d+)")


class SearchError(Exception):
    pass


def build_query(keywords):
    kw = (keywords or "").strip() or '"sde" OR "software engineer" OR "intern"'
    return f"site:linkedin.com/posts hiring ({kw})"


def _clean(html):
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def brave_search(keywords, hours=24, pages=2):
    q = build_query(keywords)
    fresh = "pd" if hours <= 24 else ("pw" if hours <= 24 * 7 else "pm")
    headers = {"X-Subscription-Token": settings.BRAVE_API_KEY, "Accept": "application/json"}
    hits, seen = [], set()
    for page in range(pages):
        try:
            r = requests.get(BRAVE_URL, headers=headers, timeout=20,
                             params={"q": q, "count": 20, "offset": page, "freshness": fresh, "spellcheck": 0})
        except requests.RequestException as e:
            raise SearchError(f"Search request failed: {e}")
        if r.status_code in (401, 403, 422):
            raise SearchError("The search API rejected the key. Check BRAVE_API_KEY and the plan on Brave.")
        if r.status_code == 429:
            raise SearchError("Search API rate limit or monthly credit reached. Try again later.")
        if r.status_code >= 400:
            raise SearchError(f"Search API error {r.status_code}.")
        results = (r.json().get("web") or {}).get("results") or []
        for x in results:
            url = (x.get("url") or "").split("?")[0]
            m = KEY_RE.search(url)
            if "linkedin.com" not in url or not m:
                continue
            key = m.group(1) or m.group(2)
            if key in seen:
                continue
            seen.add(key)
            title = _clean(x.get("title"))
            hits.append({"key": key, "url": url, "title": title,
                         "author": title.split(" on LinkedIn")[0] if " on LinkedIn" in title else "",
                         "snippet": _clean(x.get("description")), "page_age": x.get("page_age") or ""})
        if not results:
            break
        time.sleep(1.1)       # free plan: 1 request / second
    return q, hits


def _ld_objects(soup):
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except Exception:
            continue
        for d in (data if isinstance(data, list) else [data]):
            if isinstance(d, dict):
                yield d


def _num(v):
    try:
        return int(float(str(v).replace(",", "")))
    except (ValueError, TypeError):
        return None


def parse_post_page(html):
    """Return dict(author,text,reactions,comments,posted_at) or None if LinkedIn showed a login wall."""
    soup = BeautifulSoup(html, "html.parser")
    out = {"author": "", "text": "", "reactions": None, "comments": 0, "posted_at": ""}
    for d in _ld_objects(soup):
        if "Posting" not in str(d.get("@type")):
            continue
        a = d.get("author")
        out["author"] = (a.get("name") if isinstance(a, dict) else a) or ""
        out["text"] = d.get("articleBody") or d.get("text") or d.get("headline") or ""
        out["posted_at"] = d.get("datePublished") or ""
        for st in d.get("interactionStatistic") or []:
            if not isinstance(st, dict):
                continue
            kind = st.get("interactionType")
            kind = kind.get("@type") if isinstance(kind, dict) else kind
            n = _num(st.get("userInteractionCount"))
            if n is None:
                continue
            if "Like" in str(kind):
                out["reactions"] = n
            elif "Comment" in str(kind):
                out["comments"] = n
        if out["comments"] == 0 and _num(d.get("commentCount")):
            out["comments"] = _num(d.get("commentCount"))
        break
    page_text = soup.get_text(" ", strip=True)
    if out["reactions"] is None:
        m = re.search(r"(\d[\d,]*)\s+(?:reactions?|likes?)\b", page_text, re.I)
        if m:
            out["reactions"] = _num(m.group(1))
    if not out["comments"]:
        m = re.search(r"(\d[\d,]*)\s+comments?\b", page_text, re.I)
        if m:
            out["comments"] = _num(m.group(1)) or 0
    if not out["text"]:
        og = soup.find("meta", attrs={"property": "og:description"})
        out["text"] = (og.get("content") if og else "") or ""
    if not out["author"]:
        t = soup.find("title")
        out["author"] = (t.get_text().split(" on LinkedIn")[0] if t and " on LinkedIn" in t.get_text() else "")
    return out if (out["text"] or out["author"]) else None


def enrich(hit):
    """Fetch the public post page; fall back to the search snippet if LinkedIn blocks us."""
    item = {"key": hit["key"], "url": hit["url"], "author": hit["author"], "headline": "",
            "text": hit["snippet"], "reactions": None, "comments": 0, "posted_at": hit["page_age"]}
    try:
        r = requests.get(hit["url"], headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=12)
        if r.status_code == 200:
            p = parse_post_page(r.text)
            if p:
                item.update({k: v for k, v in p.items() if v not in (None, "")})
                item["comments"] = p["comments"]
                item["reactions"] = p["reactions"]
    except requests.RequestException:
        pass
    return item


def ddg_search(keywords, hours=24):
    """No-key fallback: DuckDuckGo/other free engines through the `ddgs` package (past day/week/month)."""
    q = build_query(keywords)
    limit = "d" if hours <= 24 else ("w" if hours <= 24 * 7 else "m")
    try:
        from ddgs import DDGS
        rows = DDGS().text(q, region="in-en", timelimit=limit, max_results=40)
    except Exception as e:
        raise SearchError("The free search is busy or blocked right now (" + type(e).__name__ + "). "
                          "Try again in a few minutes, or let Claude search and use save_post_links.")
    hits, seen = [], set()
    for x in rows or []:
        url = (x.get("href") or x.get("url") or "").split("?")[0]
        m = KEY_RE.search(url)
        if "linkedin.com" not in url or not m:
            continue
        key = m.group(1) or m.group(2)
        if key in seen:
            continue
        seen.add(key)
        title = _clean(x.get("title"))
        hits.append({"key": key, "url": url, "title": title,
                     "author": title.split(" on LinkedIn")[0] if " on LinkedIn" in title else "",
                     "snippet": _clean(x.get("body")), "page_age": ""})
    return q, hits


def discover(keywords, hours=24):
    """Brave if a key is configured (more reliable), otherwise the free engines."""
    if settings.BRAVE_API_KEY:
        try:
            q, hits = brave_search(keywords, hours)
            if hits:
                return q, hits
        except SearchError:
            pass
    return ddg_search(keywords, hours)
