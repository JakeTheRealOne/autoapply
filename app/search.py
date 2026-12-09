"""Find internship postings for the target companies.

Known ATSs (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Recruitee, Oracle HCM) have public JSON job lists;
other sites are checked for embedded ATS boards first and then fall back to Gemini web search.
Everything then goes through one Gemini relevance filter.
"""
import html
import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlencode, urlparse

from . import ats as ats_mod
from . import llm

INTERN_WORDS = re.compile(
    r"\b(?:interns?|internships?|stages?|stagiair(?:e|s)?|trainees?(?:hips?)?|werkstudent(?:en|in)?|"
    r"working student|placements?|co-?op|students?)\b",
    re.IGNORECASE,
)
TIMEOUT = 20
PREFILTERED_ATS = {"apple", "amazon"}  # these fetchers already filter by exact ATS internship metadata
COMPLETE_ATS = {"greenhouse", "lever", "ashby", "recruitee", "apple"}  # full board returned: safe to expire vanished suggested rows
LAST_LIVE_URLS: dict[int, set[str]] = {}  # company_id -> all live URLs from last complete-ATS run_search

_SOFT_404 = re.compile(
    r"(page not found|404 not found|position not available|"
    r"job (?:you are looking for )?(?:is |was |has been )?(?:no longer available|closed|filled|expired|not found|removed)|"
    r"position (?:is |has been )?(?:closed|filled|no longer available)|this job is no longer available|"
    r"we couldn['’]t find the page|the page you requested cannot be found|"
    r"no longer accepting applications|posting has expired|requisition (?:is |has been )?closed)",
    re.I,
)
_DEAD_PATH = re.compile(r"/(?:404|not-?found|position-not-available|job-not-found)(?:/|$)", re.I)
_GENERIC_PATH = re.compile(
    r"^/(?:[a-z]{2}(?:-[a-z]{2})?(?:/|$))?(?:careers?|jobs?|employment|search-careers|open-positions|early-careers)?/?$",
    re.I,
)


def _http_json(url: str, body: dict | None = None):
    return json.loads(_http_text(url, body))


def _http_text(url: str, body: dict | None = None, headers: dict | None = None) -> str:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {
        "Accept": "application/json, text/html",
        # An honest app name: Workday's bot filter blocks browser-like and default Python agents.
        "User-Agent": "autoapply/0.1",
    }
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 3:
                raise
        except (TimeoutError, urllib.error.URLError):  # slow or flaky site
            if attempt == 3:
                raise
        time.sleep(2 ** attempt)  # back off 1s, 2s, 4s


def html_to_text(s: str) -> str:
    s = html.unescape(s or "")  # Greenhouse double-escapes its HTML
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s, flags=re.IGNORECASE)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def _segments(url: str) -> list[str]:
    return [p for p in urlparse(url).path.split("/") if p]


def fetch_greenhouse(url: str) -> list[dict]:
    token = _segments(url)[0]
    data = _http_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true")
    return [{"title": j["title"], "url": j["absolute_url"], "location": (j.get("location") or {}).get("name", ""),
             "description": html_to_text(j.get("content", ""))} for j in data.get("jobs", [])]


def fetch_lever(url: str) -> list[dict]:
    name = _segments(url)[0]
    data = _http_json(f"https://api.lever.co/v0/postings/{name}?mode=json")
    return [{"title": j["text"], "url": j["hostedUrl"], "location": (j.get("categories") or {}).get("location", ""),
             "description": j.get("descriptionPlain", "")} for j in data]


def fetch_ashby(url: str) -> list[dict]:
    name = _segments(url)[0]
    data = _http_json(f"https://api.ashbyhq.com/posting-api/job-board/{name}")
    return [{"title": j["title"], "url": j["jobUrl"], "location": j.get("location", ""),
             "description": j.get("descriptionPlain", "")} for j in data.get("jobs", [])]


def fetch_recruitee(url: str) -> list[dict]:
    host = urlparse(url).hostname
    data = _http_json(f"https://{host}/api/offers")
    return [{
        "title": o["title"],
        "url": o.get("careers_url") or f"https://{host}/o/{o.get('slug', '')}",
        "location": o.get("location") or ", ".join(filter(None, [o.get("city"), o.get("country")])),
        "description": html_to_text("\n".join(filter(None, [o.get("description"), o.get("requirements")]))),
    } for o in data.get("offers", [])]


def fetch_smartrecruiters(url: str) -> list[dict]:
    segs = _segments(url)
    # Handles careers.smartrecruiters.com/<Company> and api.smartrecruiters.com/v1/companies/<Company>/postings
    company = segs[2] if len(segs) >= 3 and segs[0] == "v1" and segs[1] == "companies" else segs[0]
    seen, jobs = set(), []
    for query in ("internship", "intern"):
        for offset in range(0, 300, 100):  # shortcut: first 300 per query, raise if a huge tenant misses jobs
            page = _http_json(
                f"https://api.smartrecruiters.com/v1/companies/{company}/postings?q={query}&limit=100&offset={offset}"
            )
            posts = page.get("content", [])
            for p in posts:
                pid = p.get("id")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                loc = p.get("location") or {}
                location = ", ".join(filter(None, [loc.get("city"), loc.get("region"), loc.get("country")]))
                jobs.append({
                    "title": p["name"],
                    "url": f"https://jobs.smartrecruiters.com/{company}/{pid}",
                    "location": location,
                    "description": "",
                    "_detail": f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{pid}",
                    "_detail_kind": "smartrecruiters",
                })
            if len(posts) < 100:
                break
    return jobs


def fetch_oracle(url: str) -> list[dict]:
    parsed = urlparse(url)
    host = parsed.hostname
    segs = _segments(url)
    site = next((segs[i + 1] for i, s in enumerate(segs[:-1]) if s.lower() == "sites"), "CX_1001")
    seen, jobs = set(), []
    for kw in ("internship", "intern"):
        for offset in range(0, 200, 25):  # shortcut: first 200 per keyword; Oracle HCM caps pages around 25-100
            api = (
                f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
                f"?onlyData=true&expand=requisitionList.secondaryLocations"
                f"&finder=findReqs;siteNumber={site},keyword={kw},limit=25,offset={offset}"
            )
            data = _http_json(api)
            items = data.get("items") or []
            reqs = items[0].get("requisitionList", []) if items else []
            for r in reqs:
                rid = r.get("Id")
                if not rid or rid in seen:
                    continue
                seen.add(rid)
                locs = [r.get("PrimaryLocation", "")] + [
                    x.get("Name", "") for x in (r.get("secondaryLocations") or []) if isinstance(x, dict)
                ]
                jobs.append({
                    "title": r.get("Title", ""),
                    "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}",
                    "location": " / ".join(filter(None, locs)),
                    "description": html_to_text(r.get("ShortDescriptionStr") or ""),
                })
            if len(reqs) < 25:
                break
    return jobs


def workday_base(url: str) -> tuple[str, str]:
    """https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite -> (site root, cxs API root)."""
    host = urlparse(url).hostname
    site = next(s for s in _segments(url) if not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", s))
    return f"https://{host}/{site}", f"https://{host}/wday/cxs/{host.split('.')[0]}/{site}"


def fetch_workday(url: str) -> list[dict]:
    site_root, api = workday_base(url)
    seen, jobs = set(), []
    # Query "internship" first (skips the "internal"/"international" flood), then "intern" for titles without "internship".
    for term in ("internship", "intern"):
        for offset in range(0, 400, 20):  # shortcut: first 400 hits per query, raise if a huge tenant misses jobs
            if offset:
                time.sleep(0.3)  # Workday returns 429 on rapid paging
            page = _http_json(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term})
            posts = page.get("jobPostings", [])
            for p in posts:
                path = p.get("externalPath", "")
                if not path or path in seen:
                    continue
                seen.add(path)
                jobs.append({
                    "title": p["title"], "url": site_root + path, "location": p.get("locationsText", ""),
                    "description": "", "_detail": api + path, "_detail_kind": "workday",
                })
            if len(posts) < 20:
                break
    return jobs


def workday_description(detail_url: str) -> str:
    return html_to_text(_http_json(detail_url).get("jobPostingInfo", {}).get("jobDescription", ""))


def smartrecruiters_description(detail_url: str) -> str:
    sections = (_http_json(detail_url).get("jobAd") or {}).get("sections") or {}
    parts = [s.get("text", "") for s in sections.values() if isinstance(s, dict) and s.get("text")]
    return html_to_text("\n".join(parts))


def _is_generic_url(url: str, careers_url: str = "") -> bool:
    """True when `url` is just a generic careers homepage rather than an individual job posting."""
    p = urlparse(url)
    if careers_url:
        c = urlparse(careers_url)
        if (p.hostname or "").lower().removeprefix("www.") == (c.hostname or "").lower().removeprefix("www."):
            if p.path.rstrip("/") == c.path.rstrip("/") and not p.query and not p.fragment:
                return True
    return not p.query and not p.fragment and bool(_GENERIC_PATH.fullmatch(p.path or "/"))


def real_url(url: str, careers_url: str = "") -> str:
    """Follow Gemini search links, verify the page is live (not 404/soft-404/homepage), and return the final URL or ''."""
    if not url.startswith(("http://", "https://")):
        return ""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            final = r.geturl()
            body = r.read(65_536).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410) or "grounding-api-redirect" in (e.url or ""):
            return ""
        # 403/429/503 often mean bot protection on a real page: keep the resolved URL unless it's generic or dead-pathed.
        final = e.url
        if not final or _DEAD_PATH.search(urlparse(final).path) or _is_generic_url(final, careers_url):
            return ""
        return final
    except OSError:
        return ""
    if "grounding-api-redirect" in final or _DEAD_PATH.search(urlparse(final).path) or _is_generic_url(final, careers_url):
        return ""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", body, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    if _SOFT_404.search(text):
        return ""
    return final


def fetch_amazon(url: str) -> list[dict]:
    jobs = []
    for offset in range(0, 600, 100):  # shortcut: first 600 "intern" hits only (about 500 worldwide in 2026)
        page = _http_json(f"https://www.amazon.jobs/en/search.json?base_query=intern&result_limit=100&offset={offset}")
        posts = page.get("jobs", [])
        jobs += [{"title": p["title"], "url": "https://www.amazon.jobs" + p["job_path"],
                  "location": p.get("normalized_location") or p.get("location", ""),
                  "description": html_to_text("\n".join(filter(None, [
                      p.get("description"), p.get("basic_qualifications"), p.get("preferred_qualifications")])))}
                 for p in posts if p.get("is_intern") or INTERN_WORDS.search(p["title"])]
        if len(posts) < 100:
            break
    return jobs


def _embedded(page: str, pattern: str) -> str:
    m = re.search(pattern, page, re.S)
    if not m:
        raise ValueError("Job data not found in page; the site layout may have changed.")
    return m.group(1)


def fetch_google(url: str) -> list[dict]:
    # shortcut: reads Google's unofficial page data (positional arrays); fix the indexes if Google changes layout
    qs = parse_qs(urlparse(url).query)
    base_params: dict[str, str] = {}
    if qs.get("target_level"):
        base_params["target_level"] = qs["target_level"][0]
    if qs.get("q"):
        base_params["q"] = qs["q"][0]
        if "target_level" not in base_params and "intern" not in base_params["q"].lower():
            base_params["q"] += " intern"
    else:
        base_params["q"] = "intern"
    jobs = []
    for page_no in range(1, 11):
        params = urlencode({**base_params, "page": page_no})
        page = _http_text(f"https://www.google.com/about/careers/applications/jobs/results?{params}")
        data = json.loads(_embedded(page, r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel"))
        posts = data[0] or []
        for p in posts:
            slug = re.sub(r"[^a-z0-9]+", "-", p[1].lower()).strip("-")
            jobs.append({
                "title": p[1], "url": f"https://www.google.com/about/careers/applications/jobs/results/{p[0]}-{slug}",
                "location": " / ".join(loc[0] for loc in (p[9] or [])),
                "description": html_to_text("\n".join(x[1] for x in (p[10], p[3], p[4]) if x and x[1]))})
        if len(posts) < 20:
            break
    return jobs


def fetch_apple(url: str) -> list[dict]:
    jobs = []
    for page_no in range(1, 16):
        # Apple's keyword search matches everything; its "Internships" team filter is exact.
        page = _http_text(f"https://jobs.apple.com/en-us/search?team=internships-STDNT-INTRN&page={page_no}")
        raw = _embedded(page, r'window\.__staticRouterHydrationData = JSON\.parse\("(.*?)"\);')
        data = json.loads(json.loads(f'"{raw}"'))["loaderData"]["search"]
        posts = data.get("searchResults") or []
        jobs += [{"title": p["postingTitle"],
                  "url": f"https://jobs.apple.com/en-us/details/{p['positionId']}/{p.get('transformedPostingTitle', '')}",
                  "location": ", ".join(loc.get("name", "") for loc in p.get("locations") or []),
                  "description": p.get("jobSummary", "")}
                 for p in posts]
        if not posts or len(jobs) >= data.get("totalRecords", 0):
            break
    return jobs


FETCHERS = {
    "greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby, "workday": fetch_workday,
    "recruitee": fetch_recruitee, "smartrecruiters": fetch_smartrecruiters, "oracle": fetch_oracle,
    "amazon": fetch_amazon, "google": fetch_google, "apple": fetch_apple,
}

# Patterns for finding an ATS board linked/embedded in a company's custom careers page.
_EMBEDDED_ATS = [
    ("greenhouse", re.compile(r"https?://(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/([a-zA-Z0-9_-]+)", re.I)),
    ("greenhouse_embed", re.compile(r"greenhouse\.io/embed/job_board\?for=([a-zA-Z0-9_-]+)", re.I)),
    ("lever", re.compile(r"https?://jobs(?:\.eu)?\.lever\.co/([a-zA-Z0-9_-]+)", re.I)),
    ("ashby", re.compile(r"https?://(?:jobs|app)\.ashbyhq\.com/([a-zA-Z0-9_.-]+)", re.I)),
    ("workday", re.compile(r"https?://[a-zA-Z0-9-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[a-zA-Z0-9_-]+", re.I)),
    ("smartrecruiters", re.compile(r"https?://(?:careers|jobs)\.smartrecruiters\.com/([a-zA-Z0-9_-]+)", re.I)),
    ("recruitee", re.compile(r"https?://[a-zA-Z0-9-]+\.recruitee\.com", re.I)),
    ("oracle", re.compile(r"https?://[a-zA-Z0-9-]+\.fa\.[^/\"'\s]+\.oraclecloud\.com/hcmUI/CandidateExperience/[a-zA-Z-]+/sites/[a-zA-Z0-9_-]+", re.I)),
]
_GH_SKIP = {"embed", "talent_community", "jobs"}
_SUFFIXES = re.compile(r"\b(?:ai|technologies|technology|trading|group|bank|markets|capital|labs|inc|ltd|corp|co)\b", re.I)


def _board_name_matches(company: str, board_name: str) -> bool:
    """True when a probed board's official name belongs to `company` (blocks 'Wise' -> 'Wise Worksite Field Sales')."""
    a = re.sub(r"[^a-z0-9]+", " ", (company or "").lower()).split()
    b = re.sub(r"[^a-z0-9]+", " ", (board_name or "").lower()).split()
    if not a or not b:
        return True
    return a == b or (b[:len(a)] == a and len(b) <= len(a) + 1) or a[:len(b)] == b


def _slugs_for(name: str) -> list[str]:
    """Candidate ATS board slugs for a company name: full slug, suffix-stripped slug, and dot-joined for '*.ai'."""
    full = re.sub(r"[^a-z0-9]", "", name.lower())
    out = [full] if full else []
    stripped = re.sub(r"[^a-z0-9]", "", _SUFFIXES.sub("", name).lower())
    if len(stripped) >= 3 and stripped not in out:
        out.append(stripped)
    if re.search(r"\bai$", name.strip(), re.I):
        dotted = re.sub(r"[^a-z0-9]+", ".", name.strip().lower()).strip(".")
        if dotted and dotted not in out:
            out.append(dotted)
    return out


def _probe_greenhouse_ok(company: str, slug: str) -> bool:
    """Verify a guessed Greenhouse board belongs to `company` via its board metadata."""
    try:
        meta = _http_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
        return _board_name_matches(company, meta.get("name", ""))
    except (OSError, ValueError, KeyError):
        return True  # metadata unavailable: don't block if jobs endpoint already responded


def discover_embedded_ats(careers_url: str) -> tuple[str, str] | None:
    """Inspect a custom careers page for a linked or embedded ATS board."""
    if not careers_url or not careers_url.startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(careers_url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        })
        with urllib.request.urlopen(req, timeout=10) as r:
            hay = r.geturl() + "\n" + r.read(250_000).decode("utf-8", errors="replace")
    except Exception:
        return None
    for kind, pat in _EMBEDDED_ATS:
        for m in pat.finditer(hay):
            if kind in ("greenhouse", "greenhouse_embed"):
                tok = m.group(1)
                if tok.lower() in _GH_SKIP:
                    continue
                return "greenhouse", f"https://boards.greenhouse.io/{tok}"
            if kind == "recruitee" and "careers-analytics.recruitee.com" in m.group(0).lower():
                continue
            return kind, m.group(0)
    return None


def _probe_smartrecruiters(company: str, slug: str) -> tuple[str, str, list[dict]] | None:
    try:
        meta = _http_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
        posts = meta.get("content") or []
        if not posts:
            return None
        co = posts[0].get("company") or {}
        if not _board_name_matches(company, co.get("name", "")):
            return None
        ident = co.get("identifier") or slug
        url = f"https://careers.smartrecruiters.com/{ident}"
        return "smartrecruiters", url, FETCHERS["smartrecruiters"](url)
    except (OSError, ValueError, KeyError):
        return None


def _probe_board_with_jobs(name: str) -> tuple[str, str, list[dict]] | None:
    """Try public boards under the company's name; returns (ats, url, jobs) so callers never double-fetch."""
    for slug in _slugs_for(name):
        for ats_name, url in (("greenhouse", f"https://boards.greenhouse.io/{slug}"),
                              ("lever", f"https://jobs.lever.co/{slug}"),
                              ("ashby", f"https://jobs.ashbyhq.com/{slug}")):
            try:
                jobs = FETCHERS[ats_name](url)
                if not jobs:  # an empty board is as good as none
                    continue
                if ats_name == "greenhouse" and FETCHERS["greenhouse"] is fetch_greenhouse:
                    if not _probe_greenhouse_ok(name, slug):
                        continue
                return ats_name, url, jobs
            except (OSError, ValueError, KeyError):
                pass
        if FETCHERS.get("smartrecruiters") is fetch_smartrecruiters and FETCHERS.get("greenhouse") is fetch_greenhouse:
            if hit := _probe_smartrecruiters(name, slug):
                return hit
    return None


def probe_board(name: str) -> tuple[str, str] | None:
    """Many companies host a public board under their own name even when their careers URL hides it."""
    hit = _probe_board_with_jobs(name)
    return (hit[0], hit[1]) if hit else None


def _company_jobs(company: dict, interests: str, location: str,
                  live_out: dict[int, set[str]] | None = None) -> list[dict]:
    ats_name = company["ats"]
    fetch = FETCHERS.get(ats_name)
    fetched_jobs: list[dict] | None = None
    if not fetch:
        embedded = discover_embedded_ats(company.get("careers_url", ""))
        if embedded:
            ats_name, url = embedded
            fetch = FETCHERS.get(ats_name)
            try:
                fetched_jobs = fetch(url) if fetch else None
            except (OSError, ValueError, KeyError):
                fetched_jobs = None
                fetch = None
        if not fetch:
            hit = _probe_board_with_jobs(company["name"])
            if hit:
                ats_name, _, fetched_jobs = hit
                fetch = FETCHERS[ats_name]
    if fetch:
        raw = fetched_jobs if fetched_jobs is not None else fetch(company["careers_url"])
        if live_out is not None and ats_name in COMPLETE_ATS and raw:
            live_out[company["id"]] = {j["url"] for j in raw if j.get("url")}
        jobs = raw if ats_name in PREFILTERED_ATS else [j for j in raw if INTERN_WORDS.search(j["title"])]
    else:
        jobs = llm.search_internships(company["name"], company["careers_url"], interests, location)
        with ThreadPoolExecutor(max_workers=8) as pool:
            urls = list(pool.map(lambda u: real_url(u, company.get("careers_url", "")), [j["url"] for j in jobs]))
        jobs = [{**j, "url": u} for j, u in zip(jobs, urls) if u]
    return [{**j, "company_id": company["id"], "company": company["name"]} for j in jobs]


def run_search(companies: list[dict], interests: str, location: str) -> tuple[list[dict], dict[str, str]]:
    """Return (relevant jobs, {company name: error}) across all companies."""
    jobs, errors, live = [], {}, {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {c["name"]: pool.submit(_company_jobs, c, interests, location, live) for c in companies}
        for name, f in futures.items():
            try:
                jobs += f.result()
            except Exception as e:  # one broken career site must not stop the others
                errors[name] = f"{type(e).__name__}: {e}"
    LAST_LIVE_URLS.clear()
    LAST_LIVE_URLS.update(live)
    # Deduplicate by URL, preferring the more specific company name (e.g. "Google DeepMind" over "Google").
    by_url: dict[str, dict] = {}
    for j in jobs:
        prev = by_url.get(j["url"])
        if prev is None or len(j["company"]) > len(prev["company"]):
            by_url[j["url"]] = j
    jobs = list(by_url.values())
    keep = [jobs[i] for i in llm.filter_relevant(jobs, interests, location)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for j, desc in zip(keep, pool.map(lambda j: _safe_description(j), keep)):
            j["description"] = desc
    return keep, errors


def _safe_description(job: dict) -> str:
    if job.get("description") or not job.get("_detail"):
        return job.get("description", "")
    try:
        if job.get("_detail_kind") == "smartrecruiters":
            return smartrecruiters_description(job["_detail"])
        return workday_description(job["_detail"])
    except Exception:
        return ""  # description is nice to have; the posting link still works
