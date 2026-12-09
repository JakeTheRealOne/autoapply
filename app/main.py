import asyncio
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from google.genai import errors as genai_errors
from playwright.sync_api import Error as PlaywrightError
from pydantic import BaseModel

from . import apply, cv, db, mail, search
from .ats import detect_ats
from .llm import score_fit, shorten_cv, suggest_companies, tailor_cv
from .search import run_search

STATIC = Path(__file__).parent / "static"
CV_PATH = db.DATA_DIR / "cv.tex"
CV_DIR = db.DATA_DIR / "cv"  # files the CV uses (icons, images), from a .zip upload
MAX_CV_BYTES = 1_000_000
MAX_ZIP_BYTES = 10_000_000

db.init()
app = FastAPI(title="AutoApply")

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    """There is no login, so refuse changes sent by another website open in your browser (CSRF): a page can post a
    form or a file to localhost without asking. Requests without these headers (curl, tests) are not from a page."""
    if request.method not in SAFE_METHODS:
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site", "")
        if (origin is not None and urlsplit(origin).netloc != request.headers.get("host", "")) or \
                fetch_site in ("cross-site", "same-site"):
            return JSONResponse({"detail": "Refused: this request came from another website."}, status_code=403)
    return await call_next(request)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# ---------- Profile ----------

@app.get("/api/profile")
def get_profile():
    with db.connect() as conn:
        data = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM profile")}
    data["has_cv"] = CV_PATH.exists()
    data["cv_files"] = len(cv.asset_files(CV_DIR))
    return data


@app.put("/api/profile")
def save_profile(data: dict[str, str]):
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO profile (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, v.strip()) for k, v in data.items()],
        )
    return {"ok": True}


@app.post("/api/cv")
async def upload_cv(file: UploadFile):
    """A .tex replaces only the text (icons from an earlier zip stay); a .zip replaces the text and its files."""
    name = (file.filename or "").lower()
    if name.endswith(".zip"):
        content = await file.read(MAX_ZIP_BYTES + 1)
        if len(content) > MAX_ZIP_BYTES:
            raise HTTPException(400, "Zip is larger than 10 MB.")
        try:
            text, assets = cv.read_zip(content)
        except ValueError as e:
            raise HTTPException(400, str(e))
        cv.save_assets(CV_DIR, assets)
        content = text.encode("utf-8")
    elif name.endswith(".tex"):
        content = await file.read(MAX_CV_BYTES + 1)
        if len(content) > MAX_CV_BYTES:
            raise HTTPException(400, "File is larger than 1 MB.")
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, "File must be UTF-8 text.")
    else:
        raise HTTPException(400, "Upload a .tex file, or a .zip with your .tex and its icons.")
    db.DATA_DIR.mkdir(exist_ok=True)
    if not CV_PATH.exists() or CV_PATH.read_bytes() != content:
        with db.connect() as conn:  # fit scores were judged against the old CV
            conn.execute("UPDATE internships SET fit_score = NULL, fit_reason = ''")
    CV_PATH.write_bytes(content)
    return {"ok": True, "files": len(cv.asset_files(CV_DIR))}


def _cv_download(stem: str, tex: str) -> Response:
    """The .tex alone, or a zip with its icons and images when the CV has any."""
    if cv.asset_files(CV_DIR):
        return Response(cv.bundle(f"{stem}.tex", tex, CV_DIR), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{stem}.zip"'})
    return Response(tex, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.tex"'})


@app.get("/api/cv")
def download_cv():
    if not CV_PATH.exists():
        raise HTTPException(404, "No CV uploaded.")
    return _cv_download("cv", CV_PATH.read_text(encoding="utf-8"))


# ---------- Companies ----------

class CompanyIn(BaseModel):
    name: str
    careers_url: str = ""
    reason: str = ""


@app.get("/api/companies")
def list_companies():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM companies ORDER BY name")]


@app.post("/api/companies")
def add_company(c: CompanyIn):
    name = c.name.strip()
    if not name:
        raise HTTPException(400, "Name is required.")
    url = c.careers_url.strip()
    try:
        with db.connect() as conn:
            cur = conn.execute(
                "INSERT INTO companies (name, careers_url, ats, reason) VALUES (?, ?, ?, ?)",
                (name, url, detect_ats(url), c.reason.strip()),
            )
            return {"id": cur.lastrowid}
    except db.sqlite3.IntegrityError:
        raise HTTPException(409, f"{name} is already in the list.")


@app.delete("/api/companies/{company_id}")
def delete_company(company_id: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))
    return {"ok": True}


class SuggestIn(BaseModel):
    interests: str
    location: str


@app.post("/api/companies/suggest")
def suggest(req: SuggestIn):
    if not req.interests.strip():
        raise HTTPException(400, "Enter your interests.")
    existing = [c["name"] for c in list_companies()]
    try:
        companies = suggest_companies(req.interests.strip(), req.location.strip(), existing)
    except PermissionError as e:
        raise HTTPException(500, f"{e} Add it and restart.")
    except (genai_errors.APIError, ValueError) as e:
        raise HTTPException(502, f"Suggestion failed: {e}")
    lower = {n.lower() for n in existing}
    return [
        {**c, "ats": detect_ats(c["careers_url"])}
        for c in companies if c["name"].lower() not in lower
    ]


# ---------- Internships ----------

STATUSES = {"suggested", "todo", "applied", "interview", "offer", "rejected", "dismissed"}


@app.post("/api/play")
def play(req: SuggestIn):
    if not req.interests.strip():
        raise HTTPException(400, "Enter your interests.")
    companies = list_companies()
    if not companies:
        raise HTTPException(400, "Add some companies first.")
    with db.connect() as conn:
        # Same format as found_at, so the UI can mark postings found in this search as new.
        started = conn.execute("SELECT datetime('now')").fetchone()[0]
    search.LAST_LIVE_URLS.clear()
    try:
        jobs, errors = run_search(companies, req.interests.strip(), req.location.strip())
    except PermissionError as e:
        raise HTTPException(500, f"{e} Add it and restart.")
    except (genai_errors.APIError, ValueError) as e:
        raise HTTPException(502, f"Search failed: {e}")
    with db.connect() as conn:
        before = conn.total_changes
        # A posting seen before (same URL, or same company + title found via another site) keeps its status.
        # shortcut: same title in two cities counts as one posting, fine until it hides a real one
        conn.executemany(
            "INSERT OR IGNORE INTO internships (company_id, company, title, url, location, description) "
            "SELECT :company_id, :company, :title, :url, :location, :description WHERE NOT EXISTS "
            "(SELECT 1 FROM internships WHERE company = :company AND lower(title) = lower(:title))",
            jobs,
        )
        new = conn.total_changes - before
        # Remove suggested postings that vanished from a company's complete live ATS feed (e.g. closed Apple/Greenhouse jobs).
        for cid, live_urls in search.LAST_LIVE_URLS.items():
            if not live_urls:
                continue
            rows = conn.execute("SELECT id, url FROM internships WHERE company_id = ? AND status = 'suggested'", (cid,)).fetchall()
            gone = [(r["id"],) for r in rows if r["url"] not in live_urls]
            if gone:
                conn.executemany("DELETE FROM internships WHERE id = ?", gone)
        found = Counter(j["company_id"] for j in jobs)
        conn.executemany(
            "UPDATE companies SET last_search_at = ?, last_found = ?, last_error = ? WHERE id = ?",
            [(started, found[c["id"]], errors.get(c["name"], ""), c["id"]) for c in companies],
        )
    return {"found": len(jobs), "new": new, "errors": errors}


@app.get("/api/internships")
def list_internships():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, company_id, company, title, url, location, description, status, found_at, "
            "cv_tex != '' AS tailored, cv_pdf IS NOT NULL AS has_pdf, fit_score, fit_reason FROM internships WHERE status != 'dismissed' ORDER BY found_at DESC, company, title")]


MAX_SCORED = 300  # shortcut: caps one click's Gemini cost; press again for the rest


@app.post("/api/internships/score")
def score_internships():
    """Rate postings without a fit score against your CV."""
    if not CV_PATH.exists():
        raise HTTPException(400, "Upload your CV in Profile first.")
    with db.connect() as conn:
        jobs = [dict(r) for r in conn.execute(
            "SELECT id, title, company, location, description FROM internships "
            "WHERE fit_score IS NULL AND status != 'dismissed' ORDER BY found_at DESC LIMIT ?", (MAX_SCORED,))]
    if not jobs:
        return {"scored": 0}
    try:
        scores = score_fit(cv.text(CV_PATH.read_text(encoding="utf-8")), jobs)
    except PermissionError as e:
        raise HTTPException(500, f"{e} Add it and restart.")
    except (genai_errors.APIError, ValueError) as e:
        raise HTTPException(502, f"Scoring failed: {e}")
    with db.connect() as conn:
        conn.executemany("UPDATE internships SET fit_score = ?, fit_reason = ? WHERE id = ?",
                         [(s, r, jobs[i]["id"]) for i, (s, r) in scores.items()])
    return {"scored": len(scores)}


class StatusIn(BaseModel):
    status: str


@app.patch("/api/internships/{internship_id}")
def set_status(internship_id: int, body: StatusIn):
    if body.status not in STATUSES:
        raise HTTPException(400, f"Status must be one of {sorted(STATUSES)}.")
    with db.connect() as conn:
        if conn.execute("UPDATE internships SET status = ? WHERE id = ?", (body.status, internship_id)).rowcount == 0:
            raise HTTPException(404, "Internship not found.")
    return {"ok": True}


def _internship(conn, internship_id: int):
    row = conn.execute("SELECT * FROM internships WHERE id = ?", (internship_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Internship not found.")
    return row


class TailorIn(BaseModel):
    comment: str = ""


@app.post("/api/internships/{internship_id}/cv")
def tailor(internship_id: int, body: TailorIn | None = None):
    with db.connect() as conn:
        j = _internship(conn, internship_id)
    if not CV_PATH.exists():
        raise HTTPException(400, "Upload your CV in Profile first.")
    if not j["description"].strip():
        raise HTTPException(400, "This posting has no description to tailor the CV to.")
    original = CV_PATH.read_text(encoding="utf-8")
    comment = (body.comment if body else "").strip()[:1000]
    extra = {"comment": comment} if comment else {}
    try:
        for _ in range(2):  # the model is not deterministic: one retry usually gives a clean result
            tex = cv.keep_preamble(original, tailor_cv(original, j["title"], j["company"], j["location"], j["description"], **extra))
            if not (issues := cv.problems(original, tex)):
                break
        else:
            raise ValueError(f"the result had {'; '.join(issues)}, which are not in your CV. Press Tailor again")
        tex, pdf = _one_page(original, tex, j, comment)
    except PermissionError as e:
        raise HTTPException(500, f"{e} Add it and restart.")
    except RuntimeError as e:  # no LaTeX compiler
        raise HTTPException(500, str(e))
    except (genai_errors.APIError, ValueError) as e:
        raise HTTPException(502, f"Tailoring failed: {e}")
    with db.connect() as conn:  # only this posting's copy: your CV in Profile is never changed
        conn.execute("UPDATE internships SET cv_tex = ?, cv_pdf = ? WHERE id = ?", (tex, pdf, internship_id))
    return {"ok": True}


MAX_CUTS = 4


def _one_page(original: str, tex: str, j, comment: str = "") -> tuple[str, bytes]:
    """Compile; while it runs past one page, have the least relevant content deleted (only deleted) and retry."""
    extra = {"comment": comment} if comment else {}
    for _ in range(MAX_CUTS):
        pdf, size = cv.compile_pdf(tex, CV_DIR)
        if size["pages"] <= 1:
            return tex, pdf
        shorter = cv.keep_preamble(original, shorten_cv(tex, j["title"], j["company"], j["description"],
                                                        cv.overflow_lines(size), **extra))
        if cv.only_cuts(tex, shorter) and not cv.problems(original, shorter):
            tex = shorter  # otherwise it rewrote instead of deleting: ask again from the same version
    pdf, size = cv.compile_pdf(tex, CV_DIR)
    if size["pages"] > 1:
        raise ValueError(f"it is still {size['pages']} pages after {MAX_CUTS} rounds of cuts. Press Tailor again")
    return tex, pdf


@app.get("/api/internships/{internship_id}/cv")
def download_tailored(internship_id: int):
    with db.connect() as conn:
        j = _internship(conn, internship_id)
    if not j["cv_tex"]:
        raise HTTPException(404, "No tailored CV yet.")
    name = "".join(ch for ch in j["company"] if ch.isalnum()) or "company"
    return _cv_download(f"cv-{name}-{internship_id}", j["cv_tex"])


@app.get("/api/internships/{internship_id}/cv.pdf")
def download_tailored_pdf(internship_id: int):
    name, pdf = _tailored_pdf(internship_id)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _tailored_pdf(internship_id: int) -> tuple[str, bytes]:
    with db.connect() as conn:
        j = _internship(conn, internship_id)
        names = dict(conn.execute("SELECT key, value FROM profile WHERE key IN ('first_name', 'last_name')").fetchall())
    if not j["cv_pdf"]:
        raise HTTPException(404, "No tailored PDF yet: press Tailor.")
    # Recruiters see the file name: "Jane_Doe_CV.pdf", not an internal id.
    words = f"{names.get('first_name', '')} {names.get('last_name', '')}".split()
    who = "_".join(w for w in ("".join(ch for ch in w if ch.isalnum()) for w in words) if w)
    return f"{who + '_' if who else ''}CV.pdf", j["cv_pdf"]


@app.get("/api/internships/{internship_id}/cv/changes")
def tailored_changes(internship_id: int):
    """What tailoring changed compared with your current CV, so you can catch anything it made up."""
    with db.connect() as conn:
        j = _internship(conn, internship_id)
    if not j["cv_tex"] or not CV_PATH.exists():
        raise HTTPException(404, "No tailored CV yet.")
    original = CV_PATH.read_text(encoding="utf-8")
    return {"lines": cv.changes(original, j["cv_tex"]), "moved": cv.moved(original, j["cv_tex"])}


# ---------- Applying (you log in and submit; the app fills) ----------

def _form_values() -> dict[str, str]:
    with db.connect() as conn:
        profile = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM profile")}
        answers = {r["question"]: r["answer"] for r in conn.execute("SELECT question, answer FROM answers")}
    return apply.profile_values(profile, answers)


# Profile facts that can settle screening questions. Never names, email, phone, address or links.
FACT_KEYS = ("work_authorized", "needs_sponsorship", "authorization_notes", "citizenship", "country", "languages",
             "skills", "certifications", "earliest_start", "latest_end", "duration", "relocate", "preferred_locations",
             "how_heard")
_PII_ANSWER = re.compile(r"(@|https?://|\+?\d[\d\s()-]{6,})", re.I)
_PII_QUESTION = re.compile(r"\b(name|email|phone|mobile|tel|address|street|postal|zip|linkedin|github|website|url|password)\b", re.I)


def _known_facts() -> str:
    """Your CV (without its contact header), non-contact profile facts, and non-PII saved answers."""
    with db.connect() as conn:
        profile = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM profile")}
        answers = [(r["question"], r["answer"]) for r in conn.execute("SELECT question, answer FROM answers ORDER BY question")]
    facts = [f"{k.replace('_', ' ')}: {profile[k]}" for k in FACT_KEYS if (profile.get(k) or "").strip()]
    for name in ("education", "experience"):
        try:
            facts += [f"{name}: " + ", ".join(f"{k} {v}" for k, v in e.items() if v)
                      for e in json.loads(profile.get(name) or "[]")]
        except ValueError:
            pass
    safe_answers = [f"saved answer ({q}): {a}" for q, a in answers
                    if a.strip() and not _PII_QUESTION.search(q) and not _PII_ANSWER.search(a)]
    facts += safe_answers
    resume = cv.text(CV_PATH.read_text(encoding="utf-8")) if CV_PATH.exists() else ""
    return "\n".join(facts) + (f"\n\nCV:\n{resume}" if resume else "")


@app.post("/api/apply/{internship_id}/open")
def apply_open(internship_id: int):
    with db.connect() as conn:
        j = _internship(conn, internship_id)
    try:
        apply.open_url(j["url"])
    except PlaywrightError as e:
        if "Executable doesn't exist" in e.message:
            raise HTTPException(502, "Could not open Chrome: it is not installed. Install Google Chrome, or run "
                                     "\"python -m playwright install chromium\", then try again.")
        raise HTTPException(502, f"Could not open Chrome: {e.message.splitlines()[0]}")
    return {"ok": True}


@app.post("/api/apply/{internship_id}/fill")
def apply_fill(internship_id: int):
    with db.connect() as conn:
        j = dict(_internship(conn, internship_id))
    try:
        return apply.fill_page(j, _form_values(), _known_facts())
    except PermissionError as e:
        raise HTTPException(500, f"{e} Add it and restart.")
    except (genai_errors.APIError, ValueError) as e:
        raise HTTPException(502, f"Could not match the form to your profile: {e}")
    except PlaywrightError as e:
        raise HTTPException(409, f"Browser problem: {e.message.splitlines()[0]}")


@app.get("/api/apply/snapshot")
def apply_snapshot():
    """Sanitized JSON snapshot of the open form's fields/options (no personal values) for debugging broken sites."""
    snap = _browser(apply.form_snapshot)
    return Response(
        json.dumps(snap, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="form-snapshot.json"'},
    )


# ---------- Live view of the Chrome tab (see apply.py) ----------

MAX_UPLOAD_BYTES = 20_000_000



class ViewIn(BaseModel):
    width: int
    height: int


@app.post("/api/browser/start")
def browser_start(size: ViewIn):
    """Stream the application tab at the size of the app's view; called again when the view is resized."""
    try:
        apply.stream_start(size.width, size.height)
    except PlaywrightError as e:
        raise HTTPException(409, f"Browser problem: {e.message.splitlines()[0]}")
    return {"ok": True}


@app.post("/api/browser/stop")
def browser_stop():
    apply.stream_stop()
    return {"ok": True}


_stream_clients = 0


@app.get("/api/browser/stream")
async def browser_stream(request: Request):
    """Server-sent events: a new message whenever the picture, the address or a file request changes."""
    async def events():
        global _stream_clients
        _stream_clients += 1
        seen = None
        try:
            while not await request.is_disconnected():
                snap = apply.stream_snapshot()
                if snap["version"] != seen:
                    seen = snap["version"]
                    yield f"data: {json.dumps(snap)}\n\n"
                await asyncio.sleep(0.03)
        finally:
            _stream_clients = max(0, _stream_clients - 1)
            if _stream_clients == 0:
                apply.stream_stop()
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def _browser(fn, *args):
    try:
        return fn(*args)
    except PlaywrightError as e:
        raise HTTPException(409, f"Browser problem: {e.message.splitlines()[0]}")


@app.post("/api/browser/input")
def browser_input(events: list[dict]):
    """Your clicks, scrolls and keys, in order. Returns a dropdown's options when a click opened one."""
    return _browser(apply.stream_input, events[:200])


class ChoiceIn(BaseModel):
    index: int | None


@app.post("/api/browser/select")
def browser_select(choice: ChoiceIn):
    _browser(apply.stream_choose, choice.index)
    return {"ok": True}


@app.post("/api/browser/files")
async def browser_files(files: list[UploadFile] | None = None):  # none: you cancelled
    """Files for the page's upload button, sent as data (nothing is saved on disk)."""
    payloads = []
    for f in files or []:
        data = await f.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(400, f"{f.filename} is larger than 20 MB.")
        payloads.append({"name": f.filename or "file", "mimeType": f.content_type or "application/octet-stream",
                         "buffer": data})
    _browser(apply.stream_files, payloads)
    return {"ok": True}


@app.post("/api/browser/files/cv/{internship_id}")
def browser_tailored_cv(internship_id: int):
    """Answer the page's upload button with this posting's tailored PDF."""
    name, pdf = _tailored_pdf(internship_id)
    _browser(apply.stream_files, [{"name": name, "mimeType": "application/pdf", "buffer": pdf}])
    return {"ok": True}


class WindowIn(BaseModel):
    show: bool


@app.post("/api/browser/window")
def browser_window(body: WindowIn):
    _browser(apply.stream_window, body.show)
    return {"ok": True}


class NavIn(BaseModel):
    action: str


@app.post("/api/browser/nav")
def browser_nav(body: NavIn):
    if body.action not in ("back", "forward", "reload"):
        raise HTTPException(400, "Action must be back, forward or reload.")
    _browser(apply.stream_navigate, body.action)
    return {"ok": True}


class AnswerIn(BaseModel):
    id: str
    label: str
    value: str


@app.post("/api/apply/answers")
def apply_answers(items: list[AnswerIn]):
    """Save your answers for next time, then fill them into the open form. Checkboxes (consent) are never saved."""
    given = [a for a in items if a.value.strip()]
    to_save = [a for a in given if a.label.strip() and apply.field_type(a.id) != "checkbox"]
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO answers (question, answer) VALUES (?, ?) ON CONFLICT(question) "
            "DO UPDATE SET answer = excluded.answer, updated_at = datetime('now')",
            [(a.label.strip(), a.value.strip()) for a in to_save],
        )
    try:
        failed = apply.fill_answers([(a.id, a.value.strip()) for a in given])
    except PlaywrightError as e:
        raise HTTPException(409, f"Saved, but could not fill the form: {e.message.splitlines()[0]}")
    return {"saved": len(to_save), "failed": failed}


# ---------- Demo: a fake company with a local form, to practise the Apply flow ----------

DEMO_DESCRIPTION = (
    "This is a practice posting from AutoApply. Demo Company does not exist.\n\n"
    "Use it to try the whole Apply flow on a real form: Apply here, Fill this page, answer the questions the app "
    "could not fill, then press Submit on the form. Nothing you enter leaves your computer.\n\n"
    "The role: a summer internship in a small team building web services in Python and JavaScript. You will write "
    "and test code, review pull requests and ship a feature to users. We look for students in computer science or "
    "a related field who like building things, know Git, and have worked on a team project."
)


@app.post("/api/demo")
def add_demo(request: Request):
    """Add the demo posting to Applications (or put it back to To do), pointing at this app's own practice form."""
    url = str(request.base_url).rstrip("/") + "/demo/apply"
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, location, description, status) "
                     "VALUES ('Demo Company (practice)', 'Software Engineering Intern (Summer 2027)', ?, "
                     "'Brussels, Belgium', ?, 'todo') ON CONFLICT(url) DO UPDATE SET status = 'todo'",
                     (url, DEMO_DESCRIPTION))
        return {"id": conn.execute("SELECT id FROM internships WHERE url = ?", (url,)).fetchone()[0]}


@app.get("/demo/apply")
def demo_form():
    return FileResponse(STATIC / "demo_apply.html")


@app.post("/demo/submitted")
def demo_submitted():
    # The form body is never read or stored: the demo only shows that the submit went through.
    return HTMLResponse("""<!doctype html><meta charset="utf-8"><title>Application received · Demo Company</title>
<body style="font: 15px/1.6 system-ui, sans-serif; max-width: 560px; margin: 80px auto; padding: 0 20px; color: #1d2330">
<h1 style="font-size: 22px">Application received (practice)</h1>
<p>This was Demo Company's fake form, so nothing was sent anywhere and nothing was stored.</p>
<p>In a real application, this is where you would get a confirmation. Go back to AutoApply and press
<b>I submitted it</b> to move the posting to Applied.</p></body>""")


@app.get("/api/answers")
def list_answers():
    with db.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT question, answer FROM answers ORDER BY question")]


@app.delete("/api/answers")
def delete_answer(question: str):
    with db.connect() as conn:
        conn.execute("DELETE FROM answers WHERE question = ?", (question,))
    return {"ok": True}


# ---------- Gmail ----------

@app.get("/api/mail/status")
def mail_status():
    with db.connect() as conn:
        row = conn.execute("SELECT value FROM profile WHERE key = 'mail_checked_at'").fetchone()
    return {**mail.status(), "checked_at": int(row[0]) if row else None}


@app.post("/api/mail/connect")
def mail_connect():
    try:
        mail.connect()
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # consent closed, timed out or refused: nothing saved, try again
        raise HTTPException(502, f"Gmail was not connected: {e}")
    return {"ok": True}


@app.post("/api/mail/check")
def mail_check():
    from google.auth.exceptions import RefreshError
    from requests import RequestException
    try:
        return mail.check()
    except RefreshError:
        mail.TOKEN.unlink(missing_ok=True)
        raise HTTPException(401, "Gmail access expired or was revoked. Connect Gmail again.")
    except PermissionError as e:
        raise HTTPException(400, str(e))
    except RequestException as e:
        raise HTTPException(502, f"Could not read Gmail: {e}")
    except (genai_errors.APIError, ValueError) as e:
        raise HTTPException(502, f"Could not classify the emails: {e}")


@app.get("/api/internships/{internship_id}/mail")
def internship_mail(internship_id: int):
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT outcome, sender, subject, received_at, new_status FROM mail_events "
            "WHERE internship_id = ? ORDER BY received_at DESC", (internship_id,))]
