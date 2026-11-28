"""LinkedIn *public guest* job search (no login). Fetches only jobs from the last N hours.
Be gentle: small page counts, delays. LinkedIn may rate-limit (429) or block cloud IPs."""
import re
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
EXPERIENCE = {"internship": 1, "entry": 2, "associate": 3, "mid-senior": 4, "director": 5}
JOB_TYPE = {"full-time": "F", "part-time": "P", "contract": "C", "internship": "I"}


def _get(url, params=None, tries=3):
    for i in range(tries):
        r = requests.get(url, params=params, headers=HEADERS, timeout=20)
        if r.status_code == 429:
            time.sleep(2 * (i + 1))
            continue
        r.raise_for_status()
        return r.text
    raise RuntimeError("LinkedIn rate-limited us (429). Try again in a few minutes.")


def parse_cards(html):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for li in soup.find_all("li"):
        card = li.find("div", class_="base-search-card") or li.find("div", attrs={"data-entity-urn": True})
        if not card:
            continue
        urn = card.get("data-entity-urn", "")
        m = re.search(r"(\d+)$", urn)
        link = li.find("a", class_="base-card__full-link")
        if not m or not link:
            continue
        title = li.find(class_="base-search-card__title")
        company = li.find(class_="base-search-card__subtitle")
        loc = li.find(class_="job-search-card__location")
        t = li.find("time")
        posted = None
        if t and t.get("datetime"):
            try:
                posted = datetime.fromisoformat(t["datetime"]).replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        out.append({
            "job_id": m.group(1),
            "title": title.get_text(strip=True) if title else "",
            "company": company.get_text(strip=True) if company else "",
            "location": loc.get_text(strip=True) if loc else "",
            "url": f"https://www.linkedin.com/jobs/view/{m.group(1)}",
            "posted_at": posted,
        })
    return out


def search(keywords, location="India", hours=24, remote_only=False, experience=None,
           job_type=None, max_results=50):
    params = {
        "keywords": keywords, "location": location,
        "f_TPR": f"r{int(hours) * 3600}",  # posted within last N hours
        "sortBy": "DD",                     # most recent first
        "start": 0,
    }
    if remote_only:
        params["f_WT"] = 2
    if experience in EXPERIENCE:
        params["f_E"] = EXPERIENCE[experience]
    if job_type in JOB_TYPE:
        params["f_JT"] = JOB_TYPE[job_type]

    results, seen = [], set()
    while len(results) < max_results and params["start"] < 250:
        cards = parse_cards(_get(SEARCH_URL, params))
        new = [c for c in cards if c["job_id"] not in seen]
        if not new:
            break
        for c in new:
            seen.add(c["job_id"])
            results.append(c)
        params["start"] += len(cards)
        time.sleep(1.2)
    return results[:max_results]


def fetch_description(job_id):
    soup = BeautifulSoup(_get(DETAIL_URL.format(id=job_id)), "html.parser")
    box = soup.find("div", class_="show-more-less-html__markup") or soup.find("section", class_="description")
    return box.get_text("\n", strip=True) if box else ""
