import json

import pytest
from app import db
from app.ats import detect_ats


def test_detect_ats():
    assert detect_ats("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite") == "workday"
    assert detect_ats("https://job-boards.greenhouse.io/stripe") == "greenhouse"
    assert detect_ats("https://jobs.lever.co/spotify") == "lever"
    assert detect_ats("https://jobs.ashbyhq.com/openai") == "ashby"
    assert detect_ats("https://evil-greenhouse.io.example.com") == "custom"
    assert detect_ats("") == "custom"
    assert detect_ats("https://www.amazon.jobs/") == "amazon"
    assert detect_ats("https://jobs.apple.com") == "apple"
    assert detect_ats("https://www.google.com/about/careers/applications/jobs/results") == "google"
    assert detect_ats("https://www.google.com/search?q=jobs") == "custom"


def test_api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    c = TestClient(main.app)

    names = [x["name"] for x in c.get("/api/companies").json()]
    assert {"NVIDIA", "Google", "Apple", "KBC"} <= set(names)
    assert c.post("/api/companies", json={"name": "Stripe", "careers_url": "https://jobs.lever.co/x"}).status_code == 200
    assert c.post("/api/companies", json={"name": "stripe"}).status_code == 409
    stripe = next(x for x in c.get("/api/companies").json() if x["name"] == "Stripe")
    assert stripe["ats"] == "lever"
    c.delete(f"/api/companies/{stripe['id']}")
    assert "Stripe" not in [x["name"] for x in c.get("/api/companies").json()]

    c.put("/api/profile", json={"first_name": " Ada "})
    assert c.get("/api/profile").json() == {"first_name": "Ada", "has_cv": False, "cv_files": 0}
    assert c.post("/api/cv", files={"file": ("cv.pdf", b"x")}).status_code == 400
    assert c.post("/api/cv", files={"file": ("cv.tex", b"\\documentclass{article}")}).status_code == 200
    assert c.get("/api/profile").json()["has_cv"] is True


def test_parse_json_list():
    from app.llm import parse_json_list
    text = 'Sure:\n```json\n[{"name": " Stripe ", "careers_url": "https://x", "reason": "r"}, {"name": ""}]\n```'
    assert parse_json_list(text, ["name", "careers_url", "reason"]) == [{"name": "Stripe", "careers_url": "https://x", "reason": "r"}]
    import pytest
    with pytest.raises(ValueError):
        parse_json_list("no list here", ["name"])


def test_search_helpers():
    from app.search import html_to_text, workday_base, INTERN_WORDS
    assert workday_base("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/details/x") == (
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
        "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite")
    assert html_to_text("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;&lt;ul&gt;&lt;li&gt;A&lt;/li&gt;&lt;/ul&gt;") == "Hi & bye\nA"
    assert INTERN_WORDS.search("Software Engineering Intern 2027")
    assert not INTERN_WORDS.search("Senior Staff Engineer")


def test_run_search_isolates_failures(monkeypatch):
    from app import search, llm
    monkeypatch.setitem(search.FETCHERS, "lever", lambda url: [
        {"title": "SWE Intern", "url": "https://a/1", "location": "Brussels", "description": "d"},
        {"title": "SWE Intern dup", "url": "https://a/1", "location": "Brussels", "description": "d"},
        {"title": "Senior Engineer", "url": "https://a/2", "location": "Brussels", "description": "d"}])
    def broken(url): raise TimeoutError("down")
    monkeypatch.setitem(search.FETCHERS, "ashby", broken)
    monkeypatch.setattr(llm, "filter_relevant", lambda jobs, i, l: list(range(len(jobs))))
    jobs, errors = search.run_search(
        [{"id": 1, "name": "A", "ats": "lever", "careers_url": "https://jobs.lever.co/a"},
         {"id": 2, "name": "B", "ats": "ashby", "careers_url": "https://jobs.ashbyhq.com/b"}], "SWE", "Belgium")
    assert [j["url"] for j in jobs] == ["https://a/1"] and jobs[0]["company"] == "A"
    assert "down" in errors["B"]


def test_play_and_status(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    db.init()
    job = {"company_id": 1, "company": "NVIDIA", "title": "Intern", "url": "https://x/1",
           "location": "BE", "description": "d", "_detail": "ignored"}
    monkeypatch.setattr(main, "run_search", lambda companies, i, l: ([job], {"KBC": "boom"}))
    c = TestClient(main.app)
    assert c.post("/api/play", json={"interests": "SWE", "location": ""}).json() == {
        "found": 1, "new": 1, "errors": {"KBC": "boom"}}
    stats = {x["name"]: (x["last_found"], x["last_error"], bool(x["last_search_at"]))
             for x in c.get("/api/companies").json()}
    assert stats["NVIDIA"] == (1, "", True) and stats["KBC"] == (0, "boom", True) and stats["Apple"] == (0, "", True)
    j = c.get("/api/internships").json()[0]
    assert j["status"] == "suggested"
    assert c.patch(f"/api/internships/{j['id']}", json={"status": "todo"}).status_code == 200
    assert c.patch(f"/api/internships/{j['id']}", json={"status": "bogus"}).status_code == 400
    assert c.patch("/api/internships/999", json={"status": "todo"}).status_code == 404
    # A second Play finds the same posting: it is not new and keeps its status
    assert c.post("/api/play", json={"interests": "SWE", "location": ""}).json()["new"] == 0
    # Same posting found under another URL (an aggregator): still not new
    job.update(url="https://aggregator/1", title="INTERN")
    assert c.post("/api/play", json={"interests": "SWE", "location": ""}).json()["new"] == 0
    assert c.get("/api/internships").json()[0]["status"] == "todo"
    c.patch(f"/api/internships/{j['id']}", json={"status": "dismissed"})
    assert c.get("/api/internships").json() == []


def test_tailor_cv(tmp_path, monkeypatch):
    import pytest
    from app.llm import clean_latex
    doc = "\\documentclass{article}\n\\begin{document}Hi\\end{document}"
    assert clean_latex(f"```latex\n{doc}\n```") == doc
    with pytest.raises(ValueError):
        clean_latex("Sure! Here are some tips.")

    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, description, status) VALUES "
                     "('Odoo', 'Dev Intern', 'https://x/1', 'Python', 'todo'), ('Odoo', 'Empty', 'https://x/2', '', 'todo')")
    seen = {}
    def fake(cv, title, company, location, description):
        seen.update(cv=cv, title=title); return doc
    monkeypatch.setattr(main, "tailor_cv", fake)
    monkeypatch.setattr(main.cv, "compile_pdf", lambda tex, folder: (b"%PDF-1", {"pages": 1}))
    c = TestClient(main.app)
    assert c.post("/api/internships/1/cv").status_code == 400  # no CV uploaded yet
    c.post("/api/cv", files={"file": ("cv.tex", b"\\documentclass{x}")})
    assert c.post("/api/internships/2/cv").status_code == 400  # nothing to tailor to
    assert c.post("/api/internships/999/cv").status_code == 404
    assert c.get("/api/internships/1/cv").status_code == 404
    assert c.post("/api/internships/1/cv").status_code == 200 and seen == {"cv": "\\documentclass{x}", "title": "Dev Intern"}
    r = c.get("/api/internships/1/cv")
    assert r.text == doc and "cv-Odoo-1.tex" in r.headers["content-disposition"]
    assert {j["id"]: j["tailored"] for j in c.get("/api/internships").json()} == {1: 1, 2: 0}
    assert (tmp_path / "cv.tex").read_text() == "\\documentclass{x}"  # your CV in Profile is never changed
    c.put("/api/profile", json={"first_name": "Jane Ann", "last_name": "Doe"})
    r = c.get("/api/internships/1/cv.pdf")
    assert r.content == b"%PDF-1" and 'filename="Jane_Ann_Doe_CV.pdf"' in r.headers["content-disposition"]
    assert c.get("/api/internships/2/cv.pdf").status_code == 404


def test_probe_board(monkeypatch):
    from app import search
    seen = []
    def fake(ats, jobs):
        def f(url): seen.append(url); return jobs
        return f
    monkeypatch.setitem(search.FETCHERS, "greenhouse", fake("gh", []))
    monkeypatch.setitem(search.FETCHERS, "lever", fake("lever", [{"title": "x"}]))
    assert search.probe_board("Jane Street") == ("lever", "https://jobs.lever.co/janestreet")
    assert seen[0] == "https://boards.greenhouse.io/janestreet"


def test_google_and_apple_page_parsing(monkeypatch):
    from app import search
    google_job = ["123", "SWE Intern, 2027", "x", [None, "<p>Do</p>"], [None, "<p>Need</p>"], "", None, "Google",
                  "en", [["Zurich, Switzerland"], ["London, UK"]], [None, "<p>About</p>"]]
    google_page = ("<script>AF_initDataCallback({key: 'ds:1', hash: '2', data:"
                   + json.dumps([[google_job], None, 1, 20]) + ", sideChannel: {}});</script>")
    apple_data = {"loaderData": {"search": {"totalRecords": 1, "searchResults": [
        {"postingTitle": "ML Internship", "positionId": "9", "transformedPostingTitle": "ml-internship",
         "locations": [{"name": "Zurich"}], "jobSummary": "s"}]}}}
    apple_page = ('window.__staticRouterHydrationData = JSON.parse('
                  + json.dumps(json.dumps(apple_data)) + ');')
    monkeypatch.setattr(search, "_http_text", lambda url, body=None: google_page if "google" in url else apple_page)
    [g] = search.fetch_google("")
    assert g["url"].endswith("/jobs/results/123-swe-intern-2027")
    assert g["location"] == "Zurich, Switzerland / London, UK"
    assert g["description"].split() == ["About", "Do", "Need"]
    [a] = search.fetch_apple("")
    assert a == {"title": "ML Internship", "url": "https://jobs.apple.com/en-us/details/9/ml-internship",
                 "location": "Zurich", "description": "s"}
    monkeypatch.setattr(search, "_http_text", lambda url, body=None: "<html>new layout</html>")
    import pytest
    with pytest.raises(ValueError):
        search.fetch_google("")


def test_migrate_flat_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    db.init()
    with db.connect() as conn:
        conn.executemany("INSERT INTO profile VALUES (?, ?)", [
            ("first_name", "Ada"), ("university", "KU Leuven"), ("degree", "MSc CS"),
            ("graduation_date", "06/2027"), ("address", "Main St 1"), ("address_line", "kept")])
    db.init()
    with db.connect() as conn:
        p = dict(conn.execute("SELECT key, value FROM profile").fetchall())
    assert p["first_name"] == "Ada" and p["address_line"] == "kept"  # newer value wins
    assert json.loads(p["education"]) == [{"school": "KU Leuven", "degree": "MSc CS", "field": "", "gpa": "",
                                           "start": "", "end": "06/2027"}]
    assert not set(db.OLD_PROFILE_KEYS) & set(p)


def test_apply_matching():
    from app.apply import pick_option, profile_values
    opts = ["Select...", "Yes, I am authorized", "No", "Not specified"]
    assert pick_option("No", opts) == 2
    assert pick_option("yes", opts) == 1
    assert pick_option("Maybe", opts) is None and pick_option("", opts) is None
    assert pick_option("Master's", ["Bachelor", "Master", "PhD"]) == 1
    values = profile_values(
        {"first_name": "Ada", "last_name": "L", "phone_code": "+32", "phone": "470", "city": "",
         "search_interests": "SWE", "education": '[{"school": "KU Leuven", "gpa": ""}]'},
        {"Are you 18 or older?": "Yes"})
    assert values == {"first_name": "Ada", "last_name": "L", "phone_code": "+32", "phone": "470",
                      "education.0.school": "KU Leuven", "full_name": "Ada L", "phone_full": "+32 470",
                      "answer: Are you 18 or older?": "Yes"}


def test_fill_page_never_sends_values_and_asks_rest(monkeypatch):
    from app import apply, llm
    fields = [
        {"id": "a", "type": "text", "label": "First name", "options": [], "required": True, "value": "", "frame": 0},
        {"id": "b", "type": "select-one", "label": "Sponsorship?", "options": ["", "Yes", "No"], "required": True, "value": "", "frame": 0},
        {"id": "c", "type": "text", "label": "Favourite colour", "options": [], "required": False, "value": "", "frame": 0},
        {"id": "d", "type": "password", "label": "Password", "options": [], "required": True, "value": "", "frame": 0},
        {"id": "e", "type": "file", "label": "Resume", "options": [], "required": True, "value": "", "frame": 0},
        {"id": "f", "type": "text", "label": "Email", "options": [], "required": True, "value": "pre@filled", "frame": 0},
        {"id": "g", "type": "text", "label": "Preferred city to work in", "options": [], "required": True, "value": "", "frame": 0},
    ]
    filled = []
    def worker(fn, *args):
        if fn is apply._extract:
            return fields
        filled.extend(args[0]); return []
    monkeypatch.setattr(apply, "_on_worker", worker)
    sent = {}
    def fake_map(fs, keys, job):
        sent.update(ids=[f["id"] for f in fs], keys=keys)
        return {"a": "first_name", "b": "needs_sponsorship", "c": "", "g": "city"}
    monkeypatch.setattr(llm, "map_fields", fake_map)
    r = apply.fill_page({"title": "T", "company": "C"}, {"first_name": "Ada", "needs_sponsorship": "No", "city": "Anderlecht"})
    assert sent == {"ids": ["a", "b", "c", "g"], "keys": ["first_name", "needs_sponsorship", "city"]}  # no values, no password/file
    assert [(f["id"], v) for f, v in filled] == [("a", "Ada"), ("b", "No")]
    assert r["filled"] == 2 and [q["id"] for q in r["questions"]] == ["g", "c"]  # home city never answers a preference
    assert r["files"] == ["Resume"] and r["passwords"] == 1


def test_answers_api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    db.init()
    seen = []
    monkeypatch.setattr(main.apply, "fill_answers", lambda items: seen.extend(items) or ["x"])
    c = TestClient(main.app)
    r = c.post("/api/apply/answers", json=[{"id": "x", "label": "Are you 18+?", "value": " Yes "},
                                           {"id": "y", "label": "Skipped", "value": ""}])
    assert r.json() == {"saved": 1, "failed": ["x"]} and seen == [("x", "Yes")]
    c.post("/api/apply/answers", json=[{"id": "x", "label": "are you 18+?", "value": "No"}])  # same question, any case
    assert [(a["question"], a["answer"]) for a in c.get("/api/answers").json()] == [("Are you 18+?", "No")]
    c.delete("/api/answers", params={"question": "Are you 18+?"})
    assert c.get("/api/answers").json() == []


def test_mail_rules():
    from app.mail import next_status, mentions
    assert next_status("todo", "received") == "applied"
    assert next_status("applied", "received") is None          # never moves backwards
    assert next_status("interview", "rejected") == "rejected"
    assert next_status("rejected", "interview") is None
    assert next_status("applied", "other") is None
    msg = lambda frm, subj="": {"from": frm, "subject": subj, "snippet": ""}
    assert mentions(msg("Careers <jobs@bnpparibasfortis.be>"), "BNP Paribas Fortis")
    assert mentions(msg("noreply@greenhouse.io", "Your application to Odoo"), "Odoo")
    assert mentions(msg("hr@kbc.be"), "KBC")
    assert not mentions(msg("news@kbcx.com"), "KBC")


def test_mail_check(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main, mail, llm
    db.init()
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, status) VALUES "
                     "('Odoo', 'Dev Intern', 'https://x/1', 'applied'), ('KBC', 'IT Intern', 'https://x/2', 'todo')")
    inbox = [
        {"id": "m2", "from": "hr@odoo.com", "subject": "Your application", "snippet": "", "at": 200},
        {"id": "m1", "from": "hr@odoo.com", "subject": "Interview invitation", "snippet": "", "at": 100},
        {"id": "m3", "from": "friend@mail.com", "subject": "Dinner?", "snippet": "", "at": 150},
    ]
    monkeypatch.setattr(mail, "_session", lambda: None)
    monkeypatch.setattr(mail, "recent_messages", lambda s, after: [m for m in inbox])
    monkeypatch.setattr(mail, "body_text", lambda s, mid: f"body of {mid}")
    sent = []
    def classify(emails, apps):
        sent.append([e["id"] for e in emails])
        return {0: (1, "interview"), 1: (1, "rejected")}  # oldest first: m1 then m2
    monkeypatch.setattr(llm, "classify_emails", classify)
    c = TestClient(main.app)
    r = c.post("/api/mail/check").json()
    assert sent == [["m1", "m2"]]  # unrelated mail never reaches Gemini
    assert r["read"] == 3 and r["matched"] == 2 and [u["status"] for u in r["updates"]] == ["interview", "rejected"]
    statuses = {j["company"]: j["status"] for j in c.get("/api/internships").json()}
    assert statuses == {"Odoo": "rejected", "KBC": "todo"}
    assert [e["outcome"] for e in c.get("/api/internships/1/mail").json()] == ["rejected", "interview"]
    # Second check: the same messages are skipped, nothing is sent again
    sent.clear()
    assert c.post("/api/mail/check").json()["matched"] == 0 and sent == []
    assert c.get("/api/mail/status").json()["checked_at"]


def test_apply_fits():
    from app.apply import fits
    text = lambda label: {"type": "text", "label": label, "options": []}
    assert fits(text("GitHub Profile URL"), "https://github.com/x")
    assert not fits(text("Do you have experience with Rust?"), "https://github.com/x")
    assert fits(text("First name"), "Ada")
    assert not fits({"type": "select-one", "label": "Sponsorship", "options": ["Yes", "No"]}, "Maybe")


def test_dates_follow_the_placeholder():  # Amazon rejects "06/2028" where it shows "YYYY-MM"
    from app.apply import to_mask
    assert to_mask("06/2028", "YYYY-MM") == "2028-06"
    assert to_mask("June 2028", "YYYY-MM") == "2028-06"
    assert to_mask("15/06/2028", "YYYY-MM-DD") == "2028-06-15"
    assert to_mask("06/2028", "DD/MM/YYYY") == "06/2028"  # no day to give: leave it
    assert to_mask("next summer", "YYYY-MM") == "next summer"


def _zip(files: dict) -> bytes:
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_cv_zip_reading():
    import pytest
    from app.cv import read_zip
    doc = rb"\documentclass{article}\begin{document}\includegraphics{icons/gh.pdf}\end{document}"
    text, assets = read_zip(_zip({"MyCV/main.tex": doc, "MyCV/icons/gh.pdf": b"%PDF",
                                  "MyCV/main.aux": b"x", "__MACOSX/MyCV/._main.tex": b"x"}))
    assert text == doc.decode() and assets == {"icons/gh.pdf": b"%PDF"}  # folder prefix and junk dropped
    two = {"a.tex": doc, "b.tex": doc}
    with pytest.raises(ValueError, match="Several CVs"):
        read_zip(_zip(two))
    assert set(read_zip(_zip({**two, "cv.tex": doc}))[1]) == {"a.tex", "b.tex"}  # cv.tex wins, others kept as files
    assert read_zip(_zip({"cv.tex": doc, "section.tex": rb"\section{X}"}))[1] == {"section.tex": rb"\section{X}"}
    for bad in ("../evil.pdf", "/abs.pdf", "C:evil.pdf"):
        with pytest.raises(ValueError, match="Unsafe"):
            read_zip(_zip({"main.tex": doc, bad: b"x"}))
    with pytest.raises(ValueError, match="documentclass"):
        read_zip(_zip({"notes.txt": b"hi"}))
    with pytest.raises(ValueError, match="valid"):
        read_zip(b"not a zip")


def test_cv_zip_upload_and_download(tmp_path, monkeypatch):
    import io, zipfile
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    c = TestClient(main.app)
    doc = rb"\documentclass{article}\begin{document}Hi\end{document}"
    r = c.post("/api/cv", files={"file": ("cv.zip", _zip({"main.tex": doc, "icons/gh.pdf": b"%PDF"}))})
    assert r.json() == {"ok": True, "files": 1} and c.get("/api/profile").json()["cv_files"] == 1
    assert c.post("/api/cv", files={"file": ("cv.zip", b"junk")}).status_code == 400
    # A plain .tex later keeps the icons
    assert c.post("/api/cv", files={"file": ("cv.tex", doc)}).json()["files"] == 1
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, cv_tex) VALUES ('Odoo', 'I', 'https://x/1', 'TAILORED')")
    r = c.get("/api/internships/1/cv")
    assert 'cv-Odoo-1.zip' in r.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert sorted(zf.namelist()) == ["cv-Odoo-1.tex", "icons/gh.pdf"] and zf.read("cv-Odoo-1.tex") == b"TAILORED"


def test_cv_changes_flag_invented_words():
    from app.cv import changes
    original = r"""\documentclass{article}\begin{document}
\resumeSubheading{Game developer}{2026}
\resumeItem{Maintained \textbf{2 websites} with Cloudflare}
\resumeItem{Studied 5 models to beat the baseline}
\resumeItem{Built a puzzle game}
% \resumeItem{Old commented line}
\end{document}"""
    tailored = r"""\documentclass{article}\begin{document}
\resumeItem{Built a puzzle game}
\resumeSubheading{Game developer \& Cloud Manager}{2026}
\resumeItem{Maintained \textbf{2 websites} with Cloudflare}
\end{document}"""
    ch = changes(original, tailored)
    added = [c for c in ch if c["kind"] == "added"]
    assert [(c["text"], c["new"]) for c in added] == [("Game developer Cloud Manager 2026", ["Cloud", "Manager"])]
    # Moved lines are not changes; the model study was dropped; "Game developer" was reworded, not dropped
    assert [c["text"] for c in ch if c["kind"] == "removed"] == ["Studied 5 models to beat the baseline"]
    from app.cv import moved
    assert moved(original, tailored) == ["Built a puzzle game"] and moved(original, original) == []


def test_tailor_guard(tmp_path, monkeypatch):
    from app import cv
    original = r"""\documentclass{article}\usepackage{x}\begin{document}
\resumeItem{Got \textbf{15K} downloads, \href{https://a.com}{site}}\vspace{-2pt}
\end{document}"""
    ok = original.replace(r"\usepackage{x}", r"\usepackage{y}").replace(r"\vspace{-2pt}", r"\vspace{-4pt}")
    assert cv.keep_preamble(original, ok).startswith(r"\documentclass{article}\usepackage{x}")
    assert cv.problems(original, ok) == []  # layout sizes are not facts
    bad = original.replace("15K", "25K").replace("https://a.com", "https://b.com").replace("site}", "site")
    assert cv.problems(original, bad) == ["new links https://b.com", "new numbers 25", "unbalanced braces"]

    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, description, status) VALUES "
                     "('Odoo', 'Dev Intern', 'https://x/1', 'Python', 'todo')")
    (tmp_path / "cv.tex").write_text(original, encoding="utf-8")
    replies = [bad, ok]
    monkeypatch.setattr(main, "tailor_cv", lambda *a: replies.pop(0))
    monkeypatch.setattr(main.cv, "compile_pdf", lambda tex, folder: (b"%PDF-1", {"pages": 1}))
    c = TestClient(main.app)
    assert c.post("/api/internships/1/cv").status_code == 200 and not replies  # retried once, then clean
    with db.connect() as conn:
        assert r"\usepackage{x}" in conn.execute("SELECT cv_tex FROM internships").fetchone()[0]
    replies = [bad, bad]
    r = c.post("/api/internships/1/cv")
    assert r.status_code == 502 and "new numbers 25" in r.json()["detail"]
    assert set(c.get("/api/internships/1/cv/changes").json()) == {"lines", "moved"}


def test_trims_to_one_page(monkeypatch):
    from app import cv, main
    head = "\\documentclass{article}\n\\begin{document}\n"
    full = head + "\\item Python bot\n\\item Gardening club\n\\item Chess club\n\\end{document}"
    no_chess = full.replace("\\item Chess club\n", "")
    rewritten = no_chess.replace("Gardening club", "Gardening leadership")  # a "cut" that also rewords
    trimmed = no_chess.replace("\\item Gardening club\n", "")
    assert cv.only_cuts(full, no_chess) and not cv.only_cuts(no_chess, rewritten) and not cv.only_cuts(full, full)
    assert cv.overflow_lines({"pages": 2, "used": 136.0, "goal": 700.0, "line": 13.6}) == 12

    pages = {full: 2, no_chess: 2, trimmed: 1}  # each version's page count
    monkeypatch.setattr(cv, "compile_pdf", lambda tex, folder: (tex.encode(), {"pages": pages[tex], "used": 30.0,
                                                                               "goal": 700.0, "line": 13.6}))
    replies = [no_chess, rewritten, trimmed]
    monkeypatch.setattr(main, "shorten_cv", lambda *a: replies.pop(0))
    job = {"title": "Dev", "company": "Odoo", "description": "Python"}
    tex, pdf = main._one_page(full, full, job)
    assert tex == trimmed and pdf == trimmed.encode() and not replies  # the rewording was refused, then asked again
    replies = [full] * main.MAX_CUTS  # never manages to cut anything
    with pytest.raises(ValueError, match="still 2 pages"):
        main._one_page(full, full, job)


def test_compiles_with_tectonic(tmp_path):
    from app import cv
    if not cv.tectonic():
        pytest.skip("Tectonic is not installed")
    short = "\\documentclass{article}\n\\input{glyphtounicode}\n\\pdfgentounicode=1\n\\begin{document}\nHello\n\\end{document}"
    pdf, size = cv.compile_pdf(short, tmp_path)  # pdfLaTeX-only lines are dropped, not errors
    assert pdf.startswith(b"%PDF") and size["pages"] == 1
    long = short.replace("Hello", "\\newpage ".join(["Page"] * 3))
    assert cv.compile_pdf(long, tmp_path)[1]["pages"] == 3


def test_fit_scores(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    assert len(list((tmp_path / "backups").glob("autoapply-*.db"))) == 1
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, status) VALUES "
                     "('A', 'Intern', 'https://x/1', 'suggested'), ('B', 'Gone', 'https://x/2', 'dismissed')")
    seen = []
    def fake(cv_text, jobs):
        seen.append((cv_text, [j["title"] for j in jobs])); return {0: (81, "Python matches")}
    monkeypatch.setattr(main, "score_fit", fake)
    c = TestClient(main.app)
    assert c.post("/api/internships/score").status_code == 400  # no CV yet
    cv_tex = b"\\documentclass{x}\\begin{document}\nKotlin dev, me@example.com\n\\end{document}"
    c.post("/api/cv", files={"file": ("cv.tex", cv_tex)})
    assert c.post("/api/internships/score").json() == {"scored": 1}
    assert seen == [("Kotlin dev,", ["Intern"])]  # dismissed skipped, email not sent
    job = c.get("/api/internships").json()[0]
    assert (job["fit_score"], job["fit_reason"]) == (81, "Python matches")
    assert c.post("/api/internships/score").json() == {"scored": 0}  # nothing left to score
    c.post("/api/cv", files={"file": ("cv.tex", cv_tex)})  # same CV: scores stay
    assert c.get("/api/internships").json()[0]["fit_score"] == 81
    c.post("/api/cv", files={"file": ("cv.tex", cv_tex + b" ")})  # new CV: rescore
    assert c.get("/api/internships").json()[0]["fit_score"] is None


def test_llm_retries_only_temporary_errors(monkeypatch):
    import pytest
    from google.genai import errors
    from app import llm
    calls = []
    class Models:
        def generate_content(self, **kw):
            calls.append(1)
            if len(calls) == 1:
                raise errors.APIError(429, {"error": {"message": "slow down"}})
            if len(calls) == 2:
                return type("R", (), {"text": "ok"})()
            raise errors.APIError(400, {"error": {"message": "bad request"}})
    monkeypatch.setattr(llm, "_client", lambda: type("C", (), {"models": Models()})())
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    assert llm._ask("hi", None) == "ok" and len(calls) == 2
    with pytest.raises(errors.APIError):
        llm._ask("hi", None)
    assert len(calls) == 3  # a bad request is not retried


def test_demo_posting(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    db.init()
    c = TestClient(main.app)
    first = c.post("/api/demo").json()["id"]
    c.patch(f"/api/internships/{first}", json={"status": "applied"})
    assert c.post("/api/demo").json()["id"] == first  # practising again reuses it and puts it back to To do
    [job] = c.get("/api/internships").json()
    assert job["status"] == "todo" and job["url"] == "http://testserver/demo/apply"
    form = c.get("/demo/apply").text
    assert 'action="/demo/submitted"' in form and 'type="password"' in form and 'type="file"' in form
    assert "nothing was sent" in c.post("/demo/submitted", data={"first": "Ada"}).text


class _FakePage:
    """Records what the live view asks Playwright to do."""
    def __init__(self, select_at=None):
        self.log, self.select_at = [], select_at
        page = self
        class Mouse:
            def move(self, x, y): page.log.append(("move", x, y))
            def down(self, button, click_count): page.log.append(("down", button, click_count))
            def up(self, button, click_count): page.log.append(("up", button, click_count))
            def wheel(self, dx, dy): page.log.append(("wheel", dx, dy))
        class Keyboard:
            def type(self, text): page.log.append(("type", text))
            def down(self, key):
                if key == "Unidentified": raise ValueError("unknown key")
                page.log.append(("keydown", key))
            def up(self, key): page.log.append(("keyup", key))
            def insert_text(self, text): page.log.append(("insert", text))
        self.mouse, self.keyboard = Mouse(), Keyboard()
    def evaluate(self, js, arg):
        return self.select_at


def test_live_view_input(monkeypatch):
    from app import apply
    page = _FakePage()
    monkeypatch.setitem(apply._stream, "page", page)
    apply._input([
        {"kind": "mouse", "type": "down", "x": 10, "y": 20, "button": "left", "count": 2},
        {"kind": "mouse", "type": "up", "x": 10, "y": 20, "button": "left", "count": 2},
        {"kind": "wheel", "x": 5, "y": 5, "dx": 0, "dy": 120},
        {"kind": "key", "type": "down", "key": "é", "text": "é"},   # any layout: typed as text
        {"kind": "key", "type": "down", "key": "Control"}, {"kind": "key", "type": "down", "key": "a"},
        {"kind": "key", "type": "up", "key": "a"}, {"kind": "key", "type": "up", "key": "Control"},
        {"kind": "key", "type": "down", "key": "Unidentified"},     # unknown: skipped, the rest still runs
        {"kind": "text", "text": "pasted"},
    ])
    assert page.log == [("move", 10.0, 20.0), ("down", "left", 2), ("move", 10.0, 20.0), ("up", "left", 2),
                        ("move", 5.0, 5.0), ("wheel", 0.0, 120.0), ("type", "é"),
                        ("keydown", "Control"), ("keydown", "a"), ("keyup", "a"), ("keyup", "Control"),
                        ("insert", "pasted")]
    # A click on a dropdown returns its options for the app to draw, and Chrome never gets that click.
    page = _FakePage(select_at={"options": ["Bachelor's", "Master's"], "selected": 0})
    monkeypatch.setitem(apply._stream, "page", page)
    out = apply._input([{"kind": "mouse", "type": "down", "x": 1, "y": 2}, {"kind": "mouse", "type": "up", "x": 1, "y": 2}])
    assert out == {"select": {"options": ["Bachelor's", "Master's"], "selected": 0}}
    assert page.log == [("move", 1.0, 2.0), ("move", 1.0, 2.0)]


def test_live_view_api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    db.init()
    calls = []
    for name in ("stream_start", "stream_stop", "stream_choose", "stream_files", "stream_window", "stream_navigate"):
        monkeypatch.setattr(main.apply, name, lambda *a, n=name: calls.append((n, *a)))
    monkeypatch.setattr(main.apply, "stream_input", lambda events: calls.append(("input", len(events))) or {})
    c = TestClient(main.app)
    assert c.post("/api/browser/start", json={"width": 900, "height": 700}).status_code == 200
    assert c.post("/api/browser/input", json=[{"kind": "mouse", "type": "move", "x": 1, "y": 1}] * 300).json() == {}
    assert c.post("/api/browser/nav", json={"action": "javascript:alert(1)"}).status_code == 400
    c.post("/api/browser/nav", json={"action": "back"})
    c.post("/api/browser/select", json={"index": None})
    c.post("/api/browser/files", files=[("files", ("cv.pdf", b"%PDF-1.4", "application/pdf"))])
    c.post("/api/browser/files")  # cancelled: no files
    c.post("/api/browser/window", json={"show": True})
    c.post("/api/browser/stop")
    assert calls == [("stream_start", 900, 700), ("input", 200), ("stream_navigate", "back"), ("stream_choose", None),
                     ("stream_files", [{"name": "cv.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4"}]),
                     ("stream_files", []), ("stream_window", True), ("stream_stop",)]
    # The posting's tailored PDF goes straight to the page's upload button.
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, status, cv_pdf) VALUES "
                     "('Odoo', 'Dev', 'https://x/1', 'todo', ?), ('Odoo', 'Ops', 'https://x/2', 'todo', NULL)", (b"%PDF-t",))
    c.put("/api/profile", json={"first_name": "Jane", "last_name": "Doe"})
    calls.clear()
    assert c.post("/api/browser/files/cv/1").status_code == 200
    assert calls == [("stream_files", [{"name": "Jane_Doe_CV.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-t"}])]
    assert c.post("/api/browser/files/cv/2").status_code == 404  # not tailored yet


def test_answers_from_cv(monkeypatch):
    from app import apply
    student = {"id": "a", "type": "select-one", "label": "Are you currently a student?", "options": ["Yes", "No"], "required": True}
    other = {"id": "b", "type": "text", "label": "If you selected Other, give details (type NA if not)", "options": [], "required": True}
    consent = {"id": "c", "type": "checkbox", "label": "I agree to the terms", "options": [], "required": True}
    why = {"id": "d", "type": "textarea", "label": "Why us?", "options": [], "required": True}
    course = {"id": "e", "type": "select-one", "label": "Degree course", "options": ["CS", "Other"], "value": "CS", "required": False}
    seen = {}
    def fake(fields, known, job, context, today):
        seen.update(ids=[f["id"] for f in fields], context=context)
        return {"a": ("Yes", "Master's until 06/2028"), "b": ("NA", "picked CS"), "d": ("", ""), "c": ("Yes", "")}
    monkeypatch.setattr(apply.llm, "answer_from_cv", fake)
    plan = []
    still, answered = apply._answer_from_cv([student, other, consent, why], plan, [course], "CV text", {"title": "x"})
    assert seen == {"ids": ["a", "b", "d"], "context": "Degree course: CS"}  # consent checkboxes are never sent
    assert plan == [(student, "Yes"), (other, "NA")] and still == [consent, why]
    assert answered[0] == {"id": "a", "label": "Are you currently a student?", "answer": "Yes", "why": "Master's until 06/2028"}
    # An answer that is not one of the options is dropped: the question stays yours.
    monkeypatch.setattr(apply.llm, "answer_from_cv", lambda *a: {"a": ("Maybe", "")})
    assert apply._answer_from_cv([student], [], [], "CV", {}) == ([student], [])
    assert apply._answer_from_cv([student], [], [], "", {}) == ([student], [])  # nothing known: no call


def test_fills_custom_widgets():
    """Select2-style dropdowns, a dropdown that searches as you type, and a phone field preset to "+1"."""
    from pathlib import Path
    from app import apply
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    html = (Path(apply.__file__).parent / "static" / "demo_apply.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except Exception:
            pytest.skip("Chrome is not installed")
        page = browser.new_page()
        page.set_content(html)
        fields = {f["label"]: f for f in page.evaluate(apply.EXTRACT_JS)}
        country, school, phone = fields["Country"], fields["School name"], fields["Phone number"]
        assert (country["type"], country["proxy"], country["options"][0]) == ("select-one", True, "Belgium")
        assert (school["type"], school["required"]) == ("search-select", True)
        assert phone["value"] == ""  # "+1 " is the widget's preset, not a number
        # "Select an option" is a placeholder; the question is the closest text before the dropdown.
        assert "Are you currently a student?" in fields
        assert fields["Are you currently a student?"]["options"] == ["Yes", "No"]
        assert any(label.startswith("Do you have experience with Cloud platforms") for label in fields)
        assert not any("Select an option" in label for label in fields)
        assert any(label.startswith("If you selected 'Other'") for label in fields)
        assert fields["Have you shipped a project used by real users?"]["options"] == ["Yes", "No"]  # radios at opacity 0
        page_fill = lambda f, v: apply._fill_one(page.main_frame, f, v)
        page_fill(fields["Expected graduation date"], "June 2028")
        assert page.input_value("[name=grad]") == "2028-06"  # as its placeholder asks
        page_fill(country, "Belgium")
        page_fill(school, "Ghent University")
        page_fill(phone, "+32 483 12 34 56")
        assert page.eval_on_selector("#country", "e => e.value") == "Belgium"
        assert page.inner_text("#country + .ss-box") == "Belgium"  # the widget shows it too
        assert page.eval_on_selector("#school", "e => e.value") == "Ghent University"
        assert page.input_value("#phone") == "+32 483 12 34 56" and page.inner_text("#flag") == "🇧🇪"
        with pytest.raises(ValueError):  # not in the list: asked, never a wrong pick
            page_fill(school, "Hogwarts")
        browser.close()


def test_checkboxes_never_auto_filled_or_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import apply, llm, main
    db.init()
    consent = {"id": "cb1", "type": "checkbox", "label": "I agree to data storage", "options": [], "required": True, "value": "", "frame": 0}
    text = {"id": "t1", "type": "text", "label": "First name", "options": [], "required": True, "value": "", "frame": 0}
    filled, mapped_ids = [], []
    monkeypatch.setattr(apply, "_on_worker", lambda fn, *a: [consent, text] if fn is apply._extract else (filled.extend(a[0]) or []))
    monkeypatch.setattr(llm, "map_fields", lambda fs, keys, job: mapped_ids.extend(f["id"] for f in fs) or {"cb1": "answer: I agree to data storage", "t1": "first_name"})
    r = apply.fill_page({"title": "T", "company": "C"}, {"first_name": "Ada", "answer: I agree to data storage": "Yes"})
    assert mapped_ids == ["t1"]  # consent checkbox is never sent to map_fields
    assert [(f["id"], v) for f, v in filled] == [("t1", "Ada")]
    assert [q["id"] for q in r["questions"]] == ["cb1"]

    # Answering a checkbox fills it on the current page, but never saves it to the answers table.
    monkeypatch.setitem(apply._state, "fields", {"cb1": consent, "t1": text})
    filled_answers = []
    monkeypatch.setattr(main.apply, "fill_answers", lambda items: filled_answers.extend(items) or [])
    c = TestClient(main.app)
    res = c.post("/api/apply/answers", json=[
        {"id": "cb1", "label": "I agree to data storage", "value": "Yes"},
        {"id": "t1", "label": "Why us?", "value": "Great team"},
    ])
    assert res.json() == {"saved": 1, "failed": []}
    assert filled_answers == [("cb1", "Yes"), ("t1", "Great team")]
    assert [a["question"] for a in c.get("/api/answers").json()] == ["Why us?"]


def test_stream_stops_when_sse_disconnects(monkeypatch):
    import asyncio
    from app import apply, main
    stopped = []
    monkeypatch.setattr(apply, "stream_stop", lambda: stopped.append(1))
    monkeypatch.setattr(main, "_stream_clients", 0)
    monkeypatch.setitem(apply._stream, "file", {"multiple": False})
    assert apply.stream_snapshot()["file"] == {"multiple": False}

    class FakeRequest:
        def __init__(self):
            self.calls = 0
        async def is_disconnected(self):
            self.calls += 1
            return self.calls > 1

    async def consume():
        resp = await main.browser_stream(FakeRequest())
        chunks = [chunk async for chunk in resp.body_iterator]
        return chunks

    chunks = asyncio.run(consume())
    assert len(chunks) == 1 and stopped == [1] and main._stream_clients == 0


def test_ui_live_view_and_changes_fixes():
    """Live view keys don't trigger global shortcuts, applyStep('open') resets stale questions, and changesBox escapes safely."""
    from pathlib import Path
    from app import apply
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    html = (Path(apply.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except Exception:
            pytest.skip("Chrome is not installed")
        page = browser.new_page()
        page.route("**/api/**", lambda route: route.fulfill(status=200, content_type="application/json", body="[]" if route.request.url.endswith(("/companies", "/internships", "/answers")) else "{}"))
        page.set_content(html)
        # 1. changesBox safely highlights "mark" without corrupting HTML, and highlights "G++"
        out = page.evaluate("""() => {
            cvChanges[99] = { lines: [{ kind: "added", text: "Built a mark tool in G++ and <Rust>", new: ["Built", "mark", "G++", "Rust"] }], moved: [] };
            return changesBox({ id: 99 });
        }""")
        assert "<mark>mark</mark>" in out and "<mark>G++</mark>" in out and "<mark>Built</mark>" in out
        assert "&lt;<mark>Rust</mark>&gt;" in out and "<<mark>" not in out and "<!--<mark" not in out
        # 2. Pressing 'x' while browsing does not call act(..., 'dismissed')
        dismissed = page.evaluate("""() => {
            let called = false;
            act = () => { called = true; };
            postings = [{ id: 1, title: "Intern", company: "Co", status: "todo", found_at: "2026-01-01 00:00:00", url: "http://x/demo/apply" }];
            state.mode = "applications"; state.selected = 1; state.browsing = 1;
            $("#work").hidden = false; $("#browse").hidden = false;
            $("#b-screen").focus();
            $("#b-screen").dispatchEvent(new KeyboardEvent("keydown", { key: "x", bubbles: true, cancelable: true }));
            return called;
        }""")
        assert dismissed is False
        # 3. applyStep(newId, 'open') clears prior posting's questions, answered, and dock.open
        leaked = page.evaluate("""() => {
            Object.assign(applyState, { id: 1, open: true, questions: [{ id: "q1" }], answered: [{ id: "a1" }] });
            dock.open = true;
            api = () => new Promise(() => {});
            applyStep(2, "open");
            return { q: applyState.questions.length, a: applyState.answered.length, dock: dock.open };
        }""")
        assert leaked == {"q": 0, "a": 0, "dock": False}
        browser.close()


def test_new_ats_and_intern_word_boundaries():
    from app.search import INTERN_WORDS, _board_name_matches, _slugs_for
    assert detect_ats("https://ibanfirst.recruitee.com/") == "recruitee"
    assert detect_ats("https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001") == "oracle"
    assert detect_ats("https://docs.oraclecloud.com/en/") == "custom"
    # Word boundaries stop "Internal" / "International" / "Backstage" false positives
    assert not INTERN_WORDS.search("Internal Audit Manager")
    assert not INTERN_WORDS.search("Director, International Tax Planning")
    assert not INTERN_WORDS.search("Backstage Platform Engineer")
    assert INTERN_WORDS.search("Summer Trading Internship")
    assert INTERN_WORDS.search("Working student (m/w/d)")
    assert INTERN_WORDS.search("Stage Data Science")
    # Board name verification stops slug collisions like Wise -> Wise Worksite Field Sales
    assert not _board_name_matches("Wise", "Wise Worksite Field Sales")
    assert _board_name_matches("Wise", "Wise")
    assert _board_name_matches("IMC Trading", "IMC")
    assert _board_name_matches("Palantir Technologies", "Palantir")
    assert _board_name_matches("Jump Trading", "Jump Trading, LLC")
    # Candidate slugs include stripped suffix and dot-joined .ai
    assert "mistral.ai" in _slugs_for("Mistral AI")
    assert "palantir" in _slugs_for("Palantir Technologies")
    assert "imc" in _slugs_for("IMC Trading")


def test_new_fetchers_and_google_dedup(monkeypatch):
    from app import llm, search

    # Recruitee
    monkeypatch.setattr(search, "_http_json", lambda url, body=None: {
        "offers": [{"title": "AI Intern", "careers_url": "https://careers.co/o/ai", "location": "Paris",
                    "description": "<p>Build</p>", "requirements": "<p>Python</p>"}]})
    [rec] = search.fetch_recruitee("https://co.recruitee.com/")
    assert rec == {"title": "AI Intern", "url": "https://careers.co/o/ai", "location": "Paris", "description": "Build\n\nPython"}

    # SmartRecruiters + description
    def fake_sr(url, body=None):
        if "/postings/42" in url:
            return {"jobAd": {"sections": {"jobDescription": {"text": "<p>ML work</p>"}}}}
        return {"content": [{"id": "42", "name": "ML Intern", "location": {"city": "London", "country": "gb"}}]}
    monkeypatch.setattr(search, "_http_json", fake_sr)
    sr_jobs = search.fetch_smartrecruiters("https://careers.smartrecruiters.com/Wise")
    assert len(sr_jobs) == 1 and sr_jobs[0]["url"] == "https://jobs.smartrecruiters.com/Wise/42"
    assert search._safe_description(sr_jobs[0]) == "ML work"

    # Oracle HCM Cloud
    monkeypatch.setattr(search, "_http_json", lambda url, body=None: {
        "items": [{"requisitionList": [{"Id": "99", "Title": "AI Summer Intern", "PrimaryLocation": "London, UK",
                                        "secondaryLocations": [{"Name": "Paris, FR"}], "ShortDescriptionStr": "Desc"}]}]})
    [ora] = search.fetch_oracle("https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001")
    assert ora["url"].endswith("/sites/CX_1001/job/99") and "London, UK / Paris, FR" == ora["location"]

    # Workday queries "internship" and "intern" and deduplicates
    wd_terms = []
    def fake_wd(url, body=None):
        wd_terms.append(body["searchText"])
        return {"jobPostings": [{"title": f"{body['searchText']} role", "externalPath": "/job/1", "locationsText": "EU"}]}
    monkeypatch.setattr(search, "_http_json", fake_wd)
    wd_jobs = search.fetch_workday("https://acme.wd3.myworkdayjobs.com/Careers")
    assert wd_terms == ["internship", "intern"] and len(wd_jobs) == 1

    # Google respects ?target_level and ?q params
    seen_urls = []
    def fake_google_http(url, body=None):
        seen_urls.append(url)
        return ("<script>AF_initDataCallback({key: 'ds:1', hash: '1', data:"
                + json.dumps([[], None, 0, 20]) + ", sideChannel: {}});</script>")
    monkeypatch.setattr(search, "_http_text", fake_google_http)
    search.fetch_google("https://www.google.com/about/careers/applications/jobs/results/?target_level=INTERN&q=DeepMind")
    assert "target_level=INTERN" in seen_urls[0] and "q=DeepMind" in seen_urls[0]

    # Dedup keeps Google's own jobs while giving shared DeepMind URLs to Google DeepMind; Apple skips INTERN_WORDS
    monkeypatch.setitem(search.FETCHERS, "google", lambda url: (
        [{"title": "DeepMind Intern", "url": "https://g/dm", "location": "London", "description": ""}]
        if "DeepMind" in url else
        [{"title": "DeepMind Intern", "url": "https://g/dm", "location": "London", "description": ""},
         {"title": "SWE Intern", "url": "https://g/swe", "location": "Zurich", "description": ""}]
    ))
    monkeypatch.setitem(search.FETCHERS, "apple", lambda url: [
        {"title": "Formal Verification Framework", "url": "https://a/1", "location": "Munich", "description": ""}])
    monkeypatch.setattr(llm, "filter_relevant", lambda jobs, i, l: list(range(len(jobs))))
    found, errs = search.run_search([
        {"id": 1, "name": "Google", "ats": "google", "careers_url": "https://www.google.com/about/careers/applications/jobs/results"},
        {"id": 2, "name": "Google DeepMind", "ats": "google", "careers_url": "https://www.google.com/about/careers/applications/jobs/results/?target_level=INTERN&q=DeepMind"},
        {"id": 3, "name": "Apple", "ats": "apple", "careers_url": "https://jobs.apple.com"},
    ], "ai", "Europe")
    assert errs == {}
    by_url = {j["url"]: j["company"] for j in found}
    assert by_url == {"https://g/dm": "Google DeepMind", "https://g/swe": "Google", "https://a/1": "Apple"}


def test_grounded_search_internships(monkeypatch):
    from app import llm

    class Chunk:
        def __init__(self, title, uri):
            self.web = type("W", (), {"title": title, "uri": uri})()

    def make_resp(text, chunks):
        gm = type("GM", (), {"grounding_chunks": chunks})()
        cand = type("C", (), {"grounding_metadata": gm})()
        return type("R", (), {"text": text, "candidates": [cand]})()

    # Ungrounded reply (0 chunks): refuses to return hallucinated URLs
    monkeypatch.setattr(llm, "_generate", lambda prompt, cfg: make_resp("Fake posting https://fake/1", []))
    assert llm.search_internships("Meta", "https://metacareers.com", "ai", "Europe") == []

    # Grounded reply: runs step 2 extraction and parses JSON
    calls = []
    def fake_gen(prompt, cfg):
        calls.append(prompt)
        if len(calls) == 1:
            return make_resp("Found ML Intern in Paris", [Chunk("Meta AI Intern", "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc")])
        return make_resp('[{"title": "ML Intern", "url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc", "location": "Paris", "description": "AI"}]', [])
    monkeypatch.setattr(llm, "_generate", fake_gen)
    jobs = llm.search_internships("Meta", "https://metacareers.com", "ai", "Europe")
    assert len(calls) == 2 and len(jobs) == 1 and jobs[0]["title"] == "ML Intern"


def test_tailor_comment_api_and_prompts(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import llm, main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    doc = "\\documentclass{article}\n\\begin{document}\n\\item Python\n\\item Chess\n\\end{document}"
    short = "\\documentclass{article}\n\\begin{document}\n\\item Python\n\\end{document}"
    (tmp_path / "cv.tex").write_text(doc, encoding="utf-8")
    with db.connect() as conn:
        conn.execute("INSERT INTO internships (company, title, url, description, status) VALUES "
                     "('Odoo', 'AI Intern', 'https://x/1', 'Python ML', 'todo')")

    # Prompts include the comment only when provided
    prompts = []
    monkeypatch.setattr(llm, "_ask", lambda p, cfg: prompts.append(p) or doc)
    llm.tailor_cv(doc, "AI Intern", "Odoo", "BE", "ML")
    llm.tailor_cv(doc, "AI Intern", "Odoo", "BE", "ML", comment="keep education first")
    llm.shorten_cv(doc, "AI Intern", "Odoo", "ML", 3, comment="keep education first")
    assert "keep education first" not in prompts[0]
    assert "keep education first" in prompts[1] and "keep education first" in prompts[2]

    # Endpoint forwards comment to tailor_cv and shorten_cv
    seen = {}
    def fake_tailor(cv_tex, title, company, location, description, comment=""):
        seen["tailor"] = comment; return doc
    def fake_shorten(cv_tex, title, company, description, lines, comment=""):
        seen["shorten"] = comment; return short
    monkeypatch.setattr(main, "tailor_cv", fake_tailor)
    monkeypatch.setattr(main, "shorten_cv", fake_shorten)
    monkeypatch.setattr(main.cv, "compile_pdf", lambda tex, folder: (
        b"%PDF-1", {"pages": 1 if tex == short else 2, "used": 20.0, "goal": 700.0, "line": 12.0}))
    c = TestClient(main.app)
    r = c.post("/api/internships/1/cv", json={"comment": "  keep the education section first  "})
    assert r.status_code == 200 and seen == {"tailor": "keep the education section first", "shorten": "keep the education section first"}


def test_ui_tailor_again_comment():
    from pathlib import Path
    from app import apply
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    html = (Path(apply.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except Exception:
            pytest.skip("Chrome is not installed")
        page = browser.new_page()
        page.route("**/api/**", lambda route: route.fulfill(status=200, content_type="application/json", body="[]" if route.request.url.endswith(("/companies", "/internships", "/answers")) else "{}"))
        page.set_content(html)
        state_check = page.evaluate("""async () => {
            postings = [
                { id: 1, title: "AI Intern", company: "Odoo", status: "todo", found_at: "2026-01-01 00:00:00", url: "https://x/1", tailored: 0, has_pdf: 0, description: "ML" },
                { id: 2, title: "ML Intern", company: "Mistral", status: "todo", found_at: "2026-01-01 00:00:00", url: "https://x/2", tailored: 1, has_pdf: 1, description: "AI" },
            ];
            cvChanges[2] = { lines: [], moved: [] }; mailEvents[1] = []; mailEvents[2] = [];
            state.mode = "applications";
            select(1);
            const untailoredHasInput = !!$("#tailor-comment");
            select(2);
            const tailoredHasInput = !!$("#tailor-comment");
            // Type a comment and simulate an error -> draft must be preserved
            $("#tailor-comment").value = "keep education first";
            $("#tailor-comment").dispatchEvent(new Event("input", { bubbles: true }));
            let sentBody = null, busyState = null;
            api = async (path, opts) => {
                if (path === "/api/internships/2/cv") {
                    sentBody = JSON.parse(opts.body);
                    busyState = { disabled: $("#tailor-comment").disabled, btn: $("#tailor-form button").textContent, busy: $("#tailor-form button").getAttribute("aria-busy"), status: $("#tailor-status").textContent };
                    throw new Error("temporary fail");
                }
                return postings;
            };
            await tailorCv(2);
            const afterError = { val: $("#tailor-comment").value, err: $("#tailor-status").textContent, isErr: $("#tailor-status").classList.contains("error") };
            // Retry and succeed -> draft clears
            api = async (path, opts) => path === "/api/internships/2/cv" ? { ok: true } : postings;
            await tailorCv(2);
            const afterOk = { val: $("#tailor-comment").value, btn: $("#tailor-form button").textContent };
            return { untailoredHasInput, tailoredHasInput, sentBody, busyState, afterError, afterOk };
        }""")
        assert state_check["untailoredHasInput"] is False
        assert state_check["tailoredHasInput"] is True
        assert state_check["sentBody"] == {"comment": "keep education first"}
        assert state_check["busyState"] == {
            "disabled": True, "btn": "Tailoring…", "busy": "true",
            "status": "About a minute: it tailors, compiles, then trims to one page.",
        }
        assert state_check["afterError"] == {"val": "keep education first", "err": "temporary fail", "isErr": True}
        assert state_check["afterOk"] == {"val": "", "btn": "Tailor again"}
        browser.close()


def test_real_url_rejects_404_soft404_and_homepages(monkeypatch):
    import urllib.error, urllib.request
    from app import search

    class Resp:
        def __init__(self, url, body=""):
            self._url, self._body = url, body.encode("utf-8")
        def geturl(self): return self._url
        def read(self, n=-1): return self._body[:n] if n >= 0 else self._body
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_open(req, timeout=20):
        u = req.full_url
        if "gone404" in u:
            raise urllib.error.HTTPError("https://asml.com/jobs/44299", 404, "Not Found", {}, None)
        if "soft404" in u:
            return Resp("https://jobs.apple.com/en-us/details/1/ml", "<html><body><h1>Page not found</h1></body></html>")
        if "redirect-home" in u:
            return Resp("https://www.imc.com/eu", "<html><body>Home EU</body></html>")
        if "botwall" in u:
            raise urllib.error.HTTPError("https://revolut.com/careers/position/ml-intern-123", 403, "Forbidden", {}, None)
        if "careers-same" in u:
            return Resp("https://www.asml.com/en/careers", "<html><body>Careers</body></html>")
        return Resp("https://jobs.sap.com/en/jobs/12345/ai-intern/", "<html><body><h1>AI Intern</h1></body></html>")

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    assert search.real_url("https://vertex/grounding-api-redirect/gone404") == ""
    assert search.real_url("https://asml.com/gone404") == ""
    assert search.real_url("https://jobs.apple.com/soft404") == ""
    assert search.real_url("https://careers.imc.com/redirect-home") == ""
    assert search.real_url("https://asml.com/careers-same", "https://www.asml.com/en/careers") == ""
    assert search.real_url("https://vertex/grounding-api-redirect/botwall") == "https://revolut.com/careers/position/ml-intern-123"
    assert search.real_url("https://vertex/grounding-api-redirect/ok") == "https://jobs.sap.com/en/jobs/12345/ai-intern/"


def test_grounded_search_drops_invented_urls(monkeypatch):
    from app import llm

    class Chunk:
        def __init__(self, title, uri):
            self.web = type("W", (), {"title": title, "uri": uri})()

    def make_resp(text, chunks):
        gm = type("GM", (), {"grounding_chunks": chunks})()
        cand = type("C", (), {"grounding_metadata": gm})()
        return type("R", (), {"text": text, "candidates": [cand]})()

    calls = []
    def fake_gen(prompt, cfg):
        calls.append(1)
        if len(calls) == 1:
            return make_resp("Found two roles", [Chunk("Real", "https://vertex/grounding-api-redirect/real")])
        return make_resp(json.dumps([
            {"title": "Real Intern", "url": "https://vertex/grounding-api-redirect/real", "location": "EU", "description": "d"},
            {"title": "Invented Intern", "url": "https://asml.com/en/careers/find-your-job/99999-fake", "location": "EU", "description": "d"},
        ]), [])

    monkeypatch.setattr(llm, "_generate", fake_gen)
    jobs = llm.search_internships("ASML", "https://asml.com/en/careers", "ai", "Europe")
    assert [j["title"] for j in jobs] == ["Real Intern"]


def test_play_prunes_expired_suggested_postings(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import llm, main, search
    db.init()
    with db.connect() as conn:
        apple_id = conn.execute("SELECT id FROM companies WHERE name = 'Apple'").fetchone()[0]
        conn.executemany(
            "INSERT INTO internships (company_id, company, title, url, status) VALUES (?, 'Apple', ?, ?, ?)",
            [
                (apple_id, "Still Open", "https://jobs.apple.com/en-us/details/1/open", "suggested"),
                (apple_id, "Expired Suggested", "https://jobs.apple.com/en-us/details/2/closed", "suggested"),
                (apple_id, "Expired But Saved Todo", "https://jobs.apple.com/en-us/details/3/closed-todo", "todo"),
            ],
        )
    monkeypatch.setitem(search.FETCHERS, "apple", lambda url: [
        {"title": "Still Open", "url": "https://jobs.apple.com/en-us/details/1/open", "location": "London", "description": "d"}])
    # Keep only Apple in companies so test doesn't hit network for other seeded companies
    with db.connect() as conn:
        conn.execute("DELETE FROM companies WHERE id != ?", (apple_id,))
    monkeypatch.setattr(llm, "filter_relevant", lambda jobs, i, l: list(range(len(jobs))))
    c = TestClient(main.app)
    assert c.post("/api/play", json={"interests": "ai", "location": "Europe"}).status_code == 200
    remaining = {j["title"]: j["status"] for j in c.get("/api/internships").json()}
    assert remaining == {"Still Open": "suggested", "Expired But Saved Todo": "todo"}


def test_smart_format_detection_and_adaptation():
    from app.apply import detect_format, fits, format_value, pick_option, shortlist_options

    # Text format detection & local adaptation
    f_dur = {"type": "number", "label": "Internship duration", "placeholder": "e.g. 3", "hint": "Enter number of months", "min": "1", "max": "12"}
    assert "number (1..12)" in detect_format(f_dur) and "Enter number of months" in detect_format(f_dur)
    assert format_value("3 months", f_dur) == "3" and fits(f_dur, "3")
    assert not fits(f_dur, "3 months") and not fits(f_dur, "24")

    f_year = {"type": "text", "label": "Expected graduation year", "placeholder": "YYYY", "pattern": r"\d{4}"}
    assert "4-digit year YYYY" in detect_format(f_year)
    assert format_value("06/2028", f_year) == "2028" and fits(f_year, "2028")
    assert not fits(f_year, "06/2028")

    f_month = {"type": "month", "label": "Preferred start month", "mask": "YYYY-MM"}
    assert format_value("2027-07-01", f_month) == "2027-07" and fits(f_month, "2027-07")
    assert not fits(f_month, "July 2027")

    f_mname = {"type": "text", "label": "Graduation", "placeholder": "e.g. June 2027"}
    assert format_value("06/2028", f_mname) == "June 2028"

    f_gh = {"type": "text", "label": "GitHub username", "placeholder": "username", "hint": "Without https://github.com/"}
    assert "username only" in detect_format(f_gh)
    assert format_value("https://github.com/ada-lovelace/", f_gh) == "ada-lovelace"

    # GPA scale safety: 3.85/4.0 into max=4 extracts 3.85; 17/20 into max=4 is NOT falsely stripped to 17!
    f_gpa4 = {"type": "number", "label": "GPA", "max": "4"}
    assert format_value("3.85 / 4.0", f_gpa4) == "3.85" and fits(f_gpa4, "3.85")
    assert not fits(f_gpa4, format_value("17/20", f_gpa4))

    # Enhanced pick_option: possessive 's, synonyms, anti-negation, longest match
    assert pick_option("Master's", ["Bachelor of Science (BSc)", "Master of Science (MSc)", "Doctorate (PhD)"]) == 1
    assert pick_option("Belgium", ["Non-Belgium", "Belgium", "France"]) == 1
    assert pick_option("06", ["January", "May", "June", "July"]) == 2
    assert pick_option("Computer Science", ["Science", "Computer Science", "Arts"]) == 1

    # Shortlisting keeps relevant options from a 200-option list
    big = [f"Country {i}" for i in range(180)] + ["Belgium", "Netherlands", "United Kingdom"]
    sl = shortlist_options(big, "country: Belgium\npreferred locations: Netherlands", limit=30)
    assert len(sl) <= 30 and "Belgium" in sl and "Netherlands" in sl


def test_known_facts_includes_non_pii_saved_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    db.init()
    with db.connect() as conn:
        conn.executemany("INSERT INTO answers (question, answer) VALUES (?, ?)", [
            ("Do you have a driver's license?", "Yes, full B license"),
            ("Personal email address", "secret@example.com"),
            ("Backup phone", "+32 470 99 88 77"),
            ("Portfolio", "https://secret.example.com"),
        ])
    known = main._known_facts()
    assert "Yes, full B license" in known
    assert "secret@example.com" not in known and "470 99 88 77" not in known and "https://secret.example.com" not in known


def test_smart_widgets_and_formats_in_chrome():
    """Verify new demo_apply.html widgets: Workday button dropdown, ARIA radios, non-empty select placeholder, formatted text inputs."""
    from pathlib import Path
    from app import apply
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    html = (Path(apply.__file__).parent / "static" / "demo_apply.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except Exception:
            pytest.skip("Chrome is not installed")
        page = browser.new_page()
        page.set_content(html)
        fields = {f["label"]: f for f in page.evaluate(apply.EXTRACT_JS)}

        # 1. Non-empty <select> placeholder ("Select an option" without value="") is detected as empty
        deg_full = fields["Highest degree earned"]
        assert deg_full["value"] == "" and deg_full["options"][0] == "Bachelor of Science (BSc)"
        apply._fill_one(page.main_frame, deg_full, "Master's")
        assert page.eval_on_selector("[name=degree_full]", "e => e.value") == "Master of Science (MSc)"

        # 2. Workday-style <button aria-haspopup="listbox"> custom dropdown (no <select>)
        wd = fields["Work authorization status"]
        assert wd["type"] == "custom-select" and wd["value"] == "" and "EU/EEA Citizen" in wd["options"]
        apply._fill_one(page.main_frame, wd, "EU/EEA Citizen")
        assert page.inner_text("#wd-auth") == "EU/EEA Citizen"

        # 3. ARIA role="radio" group
        reloc = fields["Willing to relocate?"]
        assert reloc["type"] == "aria-radio" and reloc["options"] == ["Yes", "No"]
        apply._fill_one(page.main_frame, reloc, "Yes")
        assert page.get_attribute('[role="radio"]:has-text("Yes")', "aria-checked") == "true"

        # 4. Formatted text/number/month/username inputs
        apply._fill_one(page.main_frame, fields["GitHub username"], "https://github.com/ada/")
        assert page.input_value("#gh-user") == "ada"
        apply._fill_one(page.main_frame, fields["Expected graduation year"], "06/2028")
        assert page.input_value("[name=grad_year]") == "2028"
        apply._fill_one(page.main_frame, fields["Internship duration"], "3 months")
        assert page.input_value("#dur") == "3"
        apply._fill_one(page.main_frame, fields["Preferred start month"], "2027-07-01")
        assert page.input_value("[name=start_month]") == "2027-07"
        browser.close()


def test_reliability_upgrades_in_chrome(monkeypatch):
    """Tests #1–#7: blur verification, portal dropdown peeking, multi-pass cascade, section headings, multi-select tags, failure reasons, and sanitized snapshot."""
    from pathlib import Path
    from fastapi.testclient import TestClient
    from app import apply, llm, main
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    html = (Path(apply.__file__).parent / "static" / "demo_apply.html").read_text(encoding="utf-8")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except Exception:
            pytest.skip("Chrome is not installed")
        page = browser.new_page()
        page.set_content(html)
        monkeypatch.setitem(apply._state, "page", page)
        monkeypatch.setattr(apply, "_on_worker", lambda fn, *a: fn(*a))

        # 1. Section headings & multi-select tag detection
        fields = apply._extract()
        by_lbl = {f["label"]: f for f in fields}
        assert by_lbl["School name"]["section"] == "Education"
        assert by_lbl["Work authorization status"]["section"] == "Eligibility"
        assert by_lbl["Technical skills (multi-select)"]["multi"] is True
        assert by_lbl["Primary working language"]["options"] == []  # portal not mounted yet

        # 2. Portal-mounted custom dropdown peeking discovers live options without leaving menu open
        apply._peek_custom_options(fields)
        assert by_lbl["Primary working language"]["options"] == ["English", "French", "Dutch", "German"]
        assert page.locator("body > ul[role=listbox]").count() == 0

        # 3. Multi-select tag combobox adds each tag individually
        apply._fill_one(page.main_frame, by_lbl["Technical skills (multi-select)"], "Python, SQL, AWS")
        assert page.locator("#skills-chips .tag").all_inner_texts() == ["Python", "SQL", "AWS"]

        # 4. Post-fill blur verification catches silent React/Workday wipe on blur
        page.evaluate("""() => {
          const el = document.querySelector('[name=field]');
          el.addEventListener('blur', () => { el.value = ''; }, { once: true });
        }""")
        with pytest.raises(ValueError, match="cleared after blur"):
            apply._fill_one(page.main_frame, by_lbl["Field of study"], "Computer Science")
        assert "cleared its value after blur" in apply._failure_reason(ValueError("value cleared after blur"))
        assert "overlay or cookie banner" in apply._failure_reason(RuntimeError("div intercepts pointer events"))

        # 5. Multi-pass cascading fill: Country="Belgium" populates Region -> Pass 2 fills "Brussels"
        monkeypatch.setattr(llm, "map_fields", lambda fs, keys, job: {
            f["id"]: ("country" if f["label"] == "Country" else "region" if f["label"] == "Region / Province" else "")
            for f in fs
        })
        monkeypatch.setattr(llm, "answer_from_cv", lambda *a: {})
        res = apply.fill_page({"title": "T", "company": "C"}, {"country": "Belgium", "region": "Brussels"}, "")
        assert page.eval_on_selector("#country", "e => e.value") == "Belgium"
        assert page.eval_on_selector("#region", "e => e.value") == "Brussels"
        assert res["filled"] >= 2

        # 6. Sanitized form snapshot exposes structure with ZERO personal values
        page.fill("[name=first]", "SecretName")
        snap = apply.form_snapshot()
        assert "SecretName" not in json.dumps(snap)
        first_f = next(f for f in snap["fields"] if f["label"] == "First name")
        assert first_f["has_value"] is True and first_f["section"] == "Your details"
        monkeypatch.setattr(main.apply, "form_snapshot", lambda: snap)
        c = TestClient(main.app)
        snap_resp = c.get("/api/apply/snapshot")
        assert snap_resp.status_code == 200 and 'filename="form-snapshot.json"' in snap_resp.headers["content-disposition"]
        assert snap_resp.json() == snap
        browser.close()


def test_refuses_requests_from_other_websites(tmp_path, monkeypatch):
    """A page on another site can post a form or a file to localhost; only the app's own page may change things."""
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "CV_PATH", tmp_path / "cv.tex")
    monkeypatch.setattr(main, "CV_DIR", tmp_path / "cv")
    db.init()
    c = TestClient(main.app, base_url="http://localhost:8000")
    cv_file = {"file": ("cv.tex", b"\\documentclass{article}", "text/plain")}

    for headers in ({"Origin": "https://evil.example"}, {"Origin": "http://localhost:3000"}, {"Origin": "null"},
                    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        r = c.post("/api/cv", files=cv_file, headers=headers)
        assert r.status_code == 403, headers
        assert c.post("/api/internships/score", headers=headers).status_code == 403
    assert not (tmp_path / "cv.tex").exists()

    # Reading is still allowed (another site cannot see the answer anyway), and so is the app's own page.
    assert c.get("/api/companies", headers={"Origin": "https://evil.example"}).status_code == 200
    own = {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin"}
    assert c.post("/api/cv", files=cv_file, headers=own).status_code == 200
    assert c.post("/api/cv", files=cv_file).status_code == 200  # no browser headers: curl, scripts
