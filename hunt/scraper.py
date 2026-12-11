"""LinkedIn *public guest* job search (no login, no AI). Fetches only jobs from the last N hours."""
import json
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
        m = re.search(r"(\d+)$", card.get("data-entity-urn", ""))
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
    params = {"keywords": keywords, "location": location,
              "f_TPR": f"r{int(hours) * 3600}", "sortBy": "DD", "start": 0}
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


def html_to_text(node):
    """Keep paragraph / bullet structure instead of one long blob."""
    for br in node.find_all("br"):
        br.replace_with("\n")
    for li in node.find_all("li"):
        li.insert_before("\n- ")
    for t in node.find_all(["p", "ul", "ol", "div", "h1", "h2", "h3", "h4", "strong"]):
        t.insert_before("\n")
        t.insert_after("\n")
    text = node.get_text("")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"\s*(Show more|Show less)\s*$", "", text.strip(), flags=re.I)
    return text.strip()


def fetch_job_details(job_id):
    """'About this job' + criteria (seniority, type, function, industries) for a LinkedIn job.
    Tries the guest API first, then the public job page (HTML or JSON-LD)."""
    last = None
    for url in (DETAIL_URL.format(id=job_id), f"https://www.linkedin.com/jobs/view/{job_id}"):
        try:
            html = _get(url)
        except Exception as e:      # 429 / network
            last = e
            continue
        soup = BeautifulSoup(html, "html.parser")
        box = (soup.select_one("div.show-more-less-html__markup") or soup.select_one("div.description__text")
               or soup.select_one("section.description") or soup.select_one("div.decorated-job-posting__details"))
        desc = html_to_text(box) if box else ""
        if not desc:
            for tag in soup.find_all("script", type="application/ld+json"):
                try:
                    d = json.loads(tag.string or "")
                except Exception:
                    continue
                for x in (d if isinstance(d, list) else [d]):
                    if isinstance(x, dict) and x.get("@type") == "JobPosting" and x.get("description"):
                        desc = html_to_text(BeautifulSoup(x["description"], "html.parser"))
        criteria = {}
        for li in soup.select("li.description__job-criteria-item"):
            h, v = li.find("h3"), li.find("span")
            if h and v:
                criteria[h.get_text(strip=True)] = v.get_text(strip=True)
        app = soup.select_one(".num-applicants__caption, .num-applicants__figure")
        if app:
            criteria["Applicants"] = app.get_text(" ", strip=True)
        if desc:
            return {"description": desc, "criteria": criteria}
    raise RuntimeError(f"LinkedIn did not return the job description ({last or 'empty page'})")


def fetch_description(job_id):
    return fetch_job_details(job_id)["description"]
