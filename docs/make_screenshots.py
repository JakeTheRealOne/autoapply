"""Seed a throwaway data folder with a fictional student and take README screenshots.

    python docs/make_screenshots.py            # writes docs/screenshots/*.png

Uses its own data folder (never your data/), Google Chrome via Playwright, and Tectonic for the tailored PDF.
The apply screenshot runs "Fill this page" on the built-in demo form, which makes two small Gemini calls.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".screenshot-data"
OUT = ROOT / "docs" / "screenshots"
PORT = 8765
URL = f"http://127.0.0.1:{PORT}"

shutil.rmtree(DATA, ignore_errors=True)
os.environ["AUTOAPPLY_DATA_DIR"] = str(DATA)
sys.path.insert(0, str(ROOT))
from app import cv, db  # noqa: E402  (after AUTOAPPLY_DATA_DIR is set)

SAMPLE = (ROOT / "examples" / "sample_cv.tex").read_text(encoding="utf-8")

PROFILE = {
    "first_name": "Alex", "last_name": "Morgan", "email": "alex.morgan@example.com", "phone_code": "+1",
    "phone": "555 010 0199", "how_heard": "Company website", "address_line": "12 Maple Street",
    "postal_code": "62701", "city": "Springfield", "region": "IL", "country": "United States",
    "citizenship": "American", "work_authorized": "Yes", "needs_sponsorship": "No",
    "earliest_start": "2027-06-01", "latest_end": "2027-09-01", "duration": "3 months", "relocate": "Yes",
    "preferred_locations": "New York, San Francisco, Remote",
    "github": "https://github.com/alexmorgan-example", "linkedin": "https://linkedin.com/in/alexmorgan-example",
    "skills": "Python, TypeScript, JavaScript, C++, SQL, FastAPI, React, Docker, Git",
    "languages": "English (native), Spanish (fluent)",
    "search_interests": "Software engineering, machine learning", "search_location": "United States",
    "education": json.dumps([{"school": "Example State University", "degree": "Bachelor's", "field": "Computer Science",
                              "gpa": "3.8/4.0", "start": "09/2024", "end": "05/2028"}]),
    "experience": json.dumps([
        {"company": "Campus Bike Share", "title": "Software Developer (part-time)", "location": "Springfield",
         "start": "06/2025", "end": "08/2025", "description": "REST API in FastAPI and PostgreSQL, React dashboard."},
        {"company": "Example State University", "title": "Teaching Assistant, Data Structures",
         "location": "Springfield", "start": "09/2025", "end": "Present", "description": "Weekly labs, Python graders."}]),
}

COMPANIES = [  # name, careers url, last found, last error
    ("Stripe", "https://job-boards.greenhouse.io/stripe", 4, None),
    ("Spotify", "https://jobs.lever.co/spotify", 2, None),
    ("OpenAI", "https://jobs.ashbyhq.com/openai", 1, None),
    ("NVIDIA", "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite", 3, None),
    ("Google", "https://www.google.com/about/careers/applications/jobs/results", 2, None),
    ("Apple", "https://jobs.apple.com", 0, None),
    ("Datadog", "https://job-boards.greenhouse.io/datadog", 2, None),
    ("Figma", "https://job-boards.greenhouse.io/figma", 1, None),
    ("Acme Robotics", "https://careers.acme-robotics.example", 0, "careers page did not load (timeout)"),
]

DESC = ("You'll join a small team for 12 weeks and ship real features to production. You will design, build and test "
        "services, take part in code review and present your project at the end of the summer.\n\n"
        "What we look for: students pursuing a degree in computer science or a related field, graduating in 2027 or "
        "2028; experience with at least one of Python, Go, Java or TypeScript; familiarity with Git and testing; "
        "curiosity and clear communication. Nice to have: experience with distributed systems, databases or ML.")

# company, title, location, status, fit, reason, minutes ago
POSTINGS = [
    ("Stripe", "Software Engineering Intern, Summer 2027", "New York, NY", "suggested", 91,
     "Strong match: FastAPI/PostgreSQL API work and CI experience map to backend payments work; Python and TypeScript "
     "both listed.", 5),
    ("Datadog", "Software Engineer Intern - Backend", "New York, NY", "suggested", 86,
     "Backend REST API and dashboard experience fit; teaching graders shows testing discipline. Go is not on the CV.", 6),
    ("OpenAI", "Research Engineer Intern, Applied ML", "San Francisco, CA", "suggested", 78,
     "Transit delay model shows hands-on ML with scikit-learn; no deep learning or PyTorch on the CV yet.", 7),
    ("Spotify", "Data Engineering Intern", "New York, NY", "suggested", 74,
     "pandas and SQL experience fit the pipelines work; no Spark or Scala.", 8),
    ("NVIDIA", "Systems Software Intern - Summer 2027", "Santa Clara, CA", "suggested", 69,
     "C++ raytracer with multithreading is relevant; little low-level or GPU experience otherwise.", 9),
    ("Google", "Software Engineering Intern, BS, Summer 2027", "Mountain View, CA", "suggested", 88,
     "BS in Computer Science graduating 2028 matches; varied projects across backend, web and ML.", 10),
    ("Figma", "Product Engineering Intern", "San Francisco, CA", "suggested", 81,
     "React dashboard and real-time StudyBuddy app fit collaborative product work in TypeScript.", 11),
    ("Spotify", "Backend Engineer Intern - Personalization", "Remote (US)", "suggested", 72,
     "API and ML project experience fit; Java is listed but not used in any project.", 12),
    ("Datadog", "Frontend Software Engineer Intern", "Boston, MA", "suggested", 63,
     "Some React experience; most of the CV is backend and data work.", 13),
    ("NVIDIA", "Deep Learning Compiler Intern", "Santa Clara, CA", "suggested", 41,
     "Asks for compiler and CUDA experience the CV does not show.", 14),
    ("Stripe", "Software Engineering Intern - Infrastructure", "Seattle, WA", "todo", 84,
     "CI pipelines and Docker fit infrastructure work; Linux listed.", 60),
    ("Google", "Student Researcher, Machine Learning", "New York, NY", "applied", 76,
     "ML project and strong academics; research experience is limited.", 2000),
    ("Stripe", "Software Engineer Intern, Payments API", "San Francisco, CA", "interview", 92,
     "REST API design and PostgreSQL are central to the role and to the CV.", 4000),
    ("Spotify", "Software Engineer Intern, Web Platform", "Stockholm, Sweden", "offer", 83,
     "Full-stack TypeScript and React experience fit the web platform team.", 9000),
    ("NVIDIA", "Software Engineering Intern - Autonomous Vehicles", "Santa Clara, CA", "rejected", 58,
     "C++ is a fit; the role asks for robotics and ROS experience.", 12000),
    ("OpenAI", "Software Engineer Intern, Developer Platform", "San Francisco, CA", "todo", 85,
     "API and developer tooling experience fit; Python and TypeScript.", 90),
]

# The tailored copy for the Payments API posting: bullets reworded toward the posting, one project dropped.
TAILORED = (SAMPLE
            .replace(r"\resumeItem{Built a REST API in FastAPI and PostgreSQL to track 300 bikes across 12 stations}",
                     r"\resumeItem{Designed and built a REST API in FastAPI and PostgreSQL that tracks 300 bikes across 12 stations}")
            .replace(r"\resumeItem{Set up GitHub Actions CI with unit tests, catching regressions before each release}",
                     r"\resumeItem{Set up GitHub Actions CI with unit tests, so every API change was tested before release}")
            .replace("      \\resumeProjectHeading\n          {\\textbf{Raytracer} $|$ \\emph{C++}}{2024}\n"
                     "          \\resumeItemListStart\n            \\resumeItem{A multithreaded raytracer with reflections, "
                     "soft shadows and a BVH for fast scenes}\n          \\resumeItemListEnd\n", ""))
assert TAILORED != SAMPLE and "Raytracer" not in TAILORED, "tailored CV edits did not apply"


def seed() -> None:
    db.init()
    (DATA / "cv.tex").write_text(SAMPLE, encoding="utf-8")
    with db.connect() as conn:
        conn.execute("DELETE FROM companies")
        conn.executemany("INSERT INTO profile (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                         PROFILE.items())
        for name, url, found, err in COMPANIES:
            conn.execute("INSERT INTO companies (name, careers_url, ats, last_search_at, last_found, last_error) "
                         "VALUES (?, ?, ?, datetime('now', '-4 minutes'), ?, ?)",
                         (name, url, db.detect_ats(url), found, err))
        ids = {r[1]: r[0] for r in conn.execute("SELECT id, name FROM companies")}
        for i, (company, title, loc, status, fit, reason, ago) in enumerate(POSTINGS):
            conn.execute("INSERT INTO internships (company_id, company, title, url, location, description, status, "
                         "found_at, fit_score, fit_reason) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now', ?), ?, ?)",
                         (ids[company], company, title, f"https://example.com/jobs/{i + 1}", loc, DESC, status,
                          f"-{ago} minutes", fit, reason))
        pdf, _ = cv.compile_pdf(TAILORED, DATA / "cv")
        conn.execute("UPDATE internships SET cv_tex = ?, cv_pdf = ? WHERE title = 'Software Engineer Intern, Payments API'",
                     (TAILORED, pdf))
        conn.executemany("INSERT INTO answers (question, answer) VALUES (?, ?)", [
            ("Are you legally authorized to work in the United States?", "Yes"),
            ("When can you start?", "June 2027"),
            ("Have you previously worked for this company?", "No"),
        ])
        app_id = conn.execute("SELECT id FROM internships WHERE status = 'interview'").fetchone()[0]
        conn.execute("INSERT INTO mail_events (message_id, internship_id, outcome, sender, subject, received_at, "
                     "new_status) VALUES ('m1', ?, 'interview', 'Stripe Recruiting <recruiting@stripe.example>', "
                     "'Next steps: technical interview', datetime('now', '-1 day'), 'interview')", (app_id,))


def wait_up() -> None:
    for _ in range(100):
        try:
            urllib.request.urlopen(URL + "/api/profile", timeout=1)
            return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("server did not start")


def shoot(page, name: str) -> None:
    page.wait_for_timeout(500)
    page.screenshot(path=str(OUT / f"{name}.png"))
    print("saved", name)


def main() -> None:
    seed()
    OUT.mkdir(parents=True, exist_ok=True)
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", PORT)) == 0:
            raise SystemExit(f"Port {PORT} is busy.")
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], cwd=ROOT,
                              env={**os.environ, "AUTOAPPLY_DATA_DIR": str(DATA)})
    try:
        wait_up()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            for theme in ("light", "dark"):
                ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2,
                                          color_scheme=theme)
                page = ctx.new_page()
                page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
                page.goto(URL)
                page.select_option("#f-sort", "fit")
                page.locator(".row").nth(0).click()
                shoot(page, f"review-{theme}")
                if theme == "dark":
                    continue
                page.click('[data-tab="applications"]')
                page.locator(".row", has_text="Payments API").click()
                page.wait_for_selector("details.changes")
                page.evaluate("document.querySelector('details.changes').open = true")
                shoot(page, "applications")
                page.click('[data-tab="profile"]')
                shoot(page, "profile")
                ctx.close()
            apply_shot(browser)
            browser.close()
    finally:
        server.terminate()
        server.wait(10)


def apply_shot(browser) -> None:
    """The demo posting open in the live view, after Fill this page."""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2, color_scheme="light")
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('theme', 'light')")
    page.goto(URL)
    page.click('[data-tab="applications"]')
    page.click("#demo-btn")
    page.locator(".row", has_text="Demo Company").click()
    page.get_by_role("button", name="Apply here").first.click()
    page.wait_for_selector("#b-img[src^='data:']", timeout=60000)
    page.wait_for_timeout(2500)
    page.get_by_role("button", name="Fill this page").first.click()
    page.wait_for_function("!document.querySelector('#b-dock [aria-busy=\"true\"]')", timeout=120000)
    page.wait_for_timeout(3000)
    shoot(page, "apply")
    try:
        page.click("#b-close")
    finally:
        ctx.close()


if __name__ == "__main__":
    main()
