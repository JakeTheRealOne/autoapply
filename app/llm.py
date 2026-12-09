import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types

load_dotenv()
MODEL = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"
SEARCH = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())])


def _client() -> genai.Client:
    key = os.getenv("GOOGLE_AI_KEY")
    if not key:
        raise PermissionError("GOOGLE_AI_KEY is not set in .env.")
    return genai.Client(api_key=key)


RETRIES = 3


def _generate(prompt: str, config: types.GenerateContentConfig):
    client = _client()  # keep a reference: a dropped Client closes its HTTP session mid-request
    for attempt in range(RETRIES):
        try:
            return client.models.generate_content(model=MODEL, contents=prompt, config=config)
        except errors.APIError as e:
            # Rate limits (429) and server errors pass; a bad key or request will not, so fail at once.
            if attempt == RETRIES - 1 or not (e.code == 429 or (e.code or 0) >= 500):
                raise
            time.sleep(2 * 2 ** attempt)


def _ask(prompt: str, config: types.GenerateContentConfig) -> str:
    return _generate(prompt, config).text or ""


def parse_json_list(text: str, fields: list[str]) -> list[dict]:
    """Take the JSON array out of a reply; keep `fields` as stripped strings; drop items missing fields[0]."""
    # Search grounding can't be combined with a JSON schema, so the JSON is embedded in text.
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end < start:
        raise ValueError("No JSON list in model reply.")
    items = [i for i in json.loads(text[start:end + 1]) if isinstance(i, dict)]
    rows = [{f: str(i.get(f) or "").strip() for f in fields} for i in items]
    return [r for r in rows if r[fields[0]]]


def suggest_companies(interests: str, location: str, existing: list[str]) -> list[dict]:
    prompt = (
        f"I am a student looking for a summer internship.\n"
        f"Interests: {interests}\nLocation: {location or 'anywhere'}\n"
        f"Companies already on my list (do not repeat): {', '.join(existing) or 'none'}\n\n"
        "Search the web for the 5 best and biggest companies in this field that offer internships "
        "in this location: the market leaders and most prestigious employers (largest revenue, "
        "headcount or reputation in the field), not small or local firms. Rank them best first. "
        "For each, give the URL of its job/careers search page (prefer its Workday, "
        "Greenhouse, Lever or Ashby board if it has one) and one sentence on why it is a top "
        "employer for this field.\n"
        'Reply with only a JSON array: [{"name": "...", "careers_url": "https://...", "reason": "..."}]'
    )
    return parse_json_list(_ask(prompt, SEARCH), ["name", "careers_url", "reason"])


def search_internships(company: str, careers_url: str, interests: str, location: str) -> list[dict]:
    """For career sites without a public job API: search the web with grounding, then extract structured postings.
    Two steps: asking flash-lite for JSON-only + "reply []" in one shot makes it skip Google Search."""
    search_prompt = (
        f"Search the web for currently open student internship postings at {company} "
        f"(careers site: {careers_url or 'unknown'}) matching {interests} in {location or 'anywhere'}, "
        "including summer internships and internships starting in 2027. "
        "List each specific open posting you find with its title, location, direct URL, and a short summary."
    )
    resp = _generate(search_prompt, SEARCH)
    notes = (resp.text or "").strip()
    gm = resp.candidates[0].grounding_metadata if resp.candidates else None
    chunks = [getattr(c, "web", None) for c in (getattr(gm, "grounding_chunks", None) or [])]
    allowed_uris = {w.uri for w in chunks if w and getattr(w, "uri", "")}
    sources = [f"- {w.title or ''}: {w.uri}" for w in chunks if w and getattr(w, "uri", "")]
    if not sources:  # model did not ground its reply on any web page: never return hallucinated URLs
        return []
    extract_prompt = (
        f"Extract the specific open internship postings at {company} mentioned in the search notes below.\n"
        "Rules:\n"
        "- Include ONLY real individual internship postings (not generic career homepages or blog posts).\n"
        "- For each posting's url, copy the EXACT matching URL from the Grounded Sources list below. "
        "Never invent or guess a URL.\n"
        "- If no specific open internship postings are listed, reply [].\n\n"
        f"Search notes:\n{notes[:8000]}\n\nGrounded Sources:\n" + "\n".join(sources[:30]) + "\n\n"
        'Reply with only a JSON array: [{"title": "...", "url": "https://...", '
        '"location": "...", "description": "2-3 sentence summary"}]'
    )
    config = types.GenerateContentConfig(response_mime_type="application/json", temperature=0)
    rows = parse_json_list(_ask(extract_prompt, config), ["title", "url", "location", "description"])
    return [r for r in rows if r["url"] in allowed_uris]


FILTER_BATCH = 80  # one long list makes the model skip matches; small batches keep recall high


def filter_relevant(jobs: list[dict], interests: str, location: str) -> list[int]:
    """Return the indexes of jobs that are internships matching the interests and location."""
    starts = range(0, len(jobs), FILTER_BATCH)
    with ThreadPoolExecutor(max_workers=8) as pool:
        parts = pool.map(lambda s: [s + i for i in _filter_batch(jobs[s:s + FILTER_BATCH], interests, location)], starts)
        return sorted(i for part in parts for i in part)


def _filter_batch(jobs: list[dict], interests: str, location: str) -> list[int]:
    if not jobs:
        return []
    listing = "\n".join(f"{i}. {j['title']} | {j['company']} | {j['location']}" for i, j in enumerate(jobs))
    prompt = (
        f"A student wants a summer internship.\nInterests: {interests}\n"
        f"Location: {location or 'anywhere'}\n\n"
        "Which of these postings are internships (or student/trainee roles) that fit the interests "
        "(closely related technical roles count too) and are located inside the location: "
        "a city or region within it counts, remote within it counts, any other country does not. "
        f"Return the matching numbers.\n\n{listing}"
    )
    config = types.GenerateContentConfig(response_mime_type="application/json", response_schema=list[int])
    picked = json.loads(_ask(prompt, config) or "[]")
    return sorted({i for i in picked if isinstance(i, int) and 0 <= i < len(jobs)})


SCORE_BATCH = 15  # with descriptions, bigger batches get vague and skip postings


def score_fit(cv_text: str, jobs: list[dict]) -> dict[int, tuple[int, str]]:
    """For each job index: (0-100 fit with my CV, one-sentence reason)."""
    starts = range(0, len(jobs), SCORE_BATCH)
    with ThreadPoolExecutor(max_workers=4) as pool:
        parts = pool.map(lambda s: {s + i: v for i, v in _score_batch(cv_text, jobs[s:s + SCORE_BATCH]).items()}, starts)
        return {i: v for part in parts for i, v in part.items()}


def _score_batch(cv_text: str, jobs: list[dict]) -> dict[int, tuple[int, str]]:
    listing = "\n\n".join(f"JOB {i}: {j['title']} at {j['company']} ({j['location'] or 'location not given'})\n"
                          f"{j['description'][:1500]}" for i, j in enumerate(jobs))
    prompt = (
        "I am a student looking for an internship. Rate how well I fit each job below, from 0 to 100, "
        "judging only from my CV: do my skills, projects and studies match what the job asks, and is it a role "
        "for a student (an internship or graduate role, not one that needs years of experience)? "
        "90+: strong match, 70-89: good, 40-69: partial, under 40: poor. "
        "The reason is one short sentence naming the main match or the main gap, in English.\n\n"
        f"My CV:\n{cv_text[:8000]}\n\nJobs:\n{listing}\n\n"
        'Reply with only a JSON array: [{"index": 0, "score": 72, "reason": "..."}]'
    )
    config = types.GenerateContentConfig(response_mime_type="application/json", temperature=0)
    out = {}
    for row in json.loads(_ask(prompt, config) or "[]"):
        if not isinstance(row, dict):
            continue
        i, score = row.get("index"), row.get("score")
        if isinstance(i, int) and 0 <= i < len(jobs) and isinstance(score, (int, float)):
            out[i] = (max(0, min(100, round(score))), str(row.get("reason") or "").strip()[:200])
    return out


def clean_latex(text: str) -> str:
    """Strip a Markdown code fence around the reply; refuse replies that are not a whole LaTeX document."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0].strip()
    if r"\documentclass" not in text or r"\end{document}" not in text:
        raise ValueError("Model did not return a complete LaTeX document.")
    return text


def tailor_cv(cv_tex: str, title: str, company: str, location: str, description: str, comment: str = "") -> str:
    """Rewrite the LaTeX CV to fit one posting, without adding anything that is not in the CV."""
    note = comment.strip()[:1000]
    prompt = (
        f"Tailor my CV for this internship.\n\nPosting: {title} at {company} ({location or 'location not given'})\n"
        f"Description:\n{description[:12000]}\n\n"
        "Rules:\n"
        "- Keep the same LaTeX preamble, document class, packages, custom commands and layout, so it still compiles.\n"
        "- Never invent experience, skills, tools, numbers, dates or results that are not in my CV. Every claim in "
        "the result must already be stated in my CV.\n"
        "- Copy job titles, company and school names, degree names, project names, dates, numbers and links "
        "exactly as written.\n"
        "- Skills and technology lists: only reorder or remove items; never add an item, a category or a qualifier "
        "(do not turn 'TCP/IP' into 'networking fundamentals', or add 'Security' because a course mentions it).\n"
        "- Bullets: you may reorder, shorten, drop, or reword them with the posting's vocabulary, but a reworded "
        "bullet must say the same thing, not more (no added goals, scope, tools, audiences or business impact).\n"
        "- Keep education and work experience entries in their original date order (newest first). You may reorder "
        "sections, projects, bullets within an entry and skills so the most relevant come first, and drop the "
        "least relevant details.\n"
        "- It must fit on one page: drop the least relevant details rather than lengthen anything. Keep the CV's "
        "language.\n"
        + (f"- My specific request for this version (follow this while obeying every rule above; never invent content): {note}\n" if note else "")
        + "Reply with only the complete LaTeX document, no explanation.\n\n"
        f"My CV:\n{cv_tex}"
    )
    # Low temperature: rewording should stay close to the original, not get creative.
    return clean_latex(_ask(prompt, types.GenerateContentConfig(temperature=0.2)))


def shorten_cv(cv_tex: str, title: str, company: str, description: str, lines: int, comment: str = "") -> str:
    """Delete the content least relevant to the posting until about `lines` printed lines are gone."""
    note = comment.strip()[:1000]
    prompt = (
        f"This LaTeX CV, tailored for {title} at {company}, is about {lines} printed lines longer than one page. "
        f"Delete about {lines} lines of the content least relevant to this posting, so it fits on one page.\n\n"
        f"Posting description:\n{description[:6000]}\n\n"
        "What to delete, least relevant first: whole projects or experience entries unrelated to the posting, "
        "bullets that add little, course lists, skill items the posting doesn't need, minor sections. A deleted "
        "entry goes with all its lines; delete empty sections. A long bullet that wraps counts as 2 lines.\n"
        "Rules: only delete. Do not reword, reorder, add or merge anything. Do not change the preamble, layout, "
        "spacing or font sizes. Keep the header with name and contact details, and every degree in education.\n"
        + (f"Also respect this request (do not delete what it asks to keep): {note}\n" if note else "")
        + "Reply with only the complete LaTeX document, no explanation.\n\n"
        f"CV:\n{cv_tex}"
    )
    return clean_latex(_ask(prompt, types.GenerateContentConfig(temperature=0)))


def answer_from_cv(fields: list[dict], known: str, job: dict, context: str, today: str) -> dict[str, tuple[str, str]]:
    """Answers to form questions that my CV and facts settle: {field id: (answer, why)}. Unknown ones are left out."""
    listing = "\n".join(
        f"{f['id']} | {f['type']} | " + (f"[{f['section']}] " if f.get("section") else "") + f"{f['label']}"
        + (f" | format: {f['format']}" if f.get("format") else "")
        + (f" | options: {' / '.join(o for o in f['options'][:60] if o)}" if f.get("options") else "")
        for f in fields)
    prompt = (
        f"I am applying for {job['title']} at {job['company']}. Today is {today}. Answer the form questions below "
        "that my CV, profile facts, and saved answers clearly settle, so I don't have to.\n\n"
        f"My CV and facts (memory):\n{known[:12000]}\n\n"
        + (f"Already chosen on this form:\n{context}\n\n" if context else "")
        + "Rules:\n"
        "- Answer ONLY from what is written in memory above. If it is not clearly settled, leave it out: I will answer it.\n"
        "- For text, number, or date inputs: first detect the expected format from the label, `format`, placeholder, "
        "hint, pattern, or min/max (e.g. '3' instead of '3 months' for a numeric months field; '2027' for a year field; "
        "'YYYY-MM', 'MM/YYYY', 'YYYY-MM-DD', or 'June 2027' as requested). Produce the answer in that exact format. "
        "If converting to the required scale/format would require guessing (e.g. converting a /20 GPA to a 4.0 scale "
        "when no 4.0 GPA is stated), leave it out.\n"
        "- For select, dropdown, or radio inputs with `options`: read all listed options and determine if one of them "
        "is clearly settled by memory (matching meaning even when wording differs, e.g. 'Master of Science (MSc)' for "
        "a Master's degree, or 'EU/EEA Citizen' for Belgian citizenship). Output the EXACT option text verbatim. "
        "If none clearly fits, leave it out.\n"
        "- Experience questions ('Do you have experience with X, Y and/or Z?'): Yes when my CV shows at least one "
        "of them, and only then. Am I a student: compare my education dates with today.\n"
        "- A field that says what to write when it doesn't apply (e.g. 'type NA'): give that when it clearly "
        "doesn't apply to me.\n"
        "- Leave out my plans and choices unless a fact above states them: future studies, preferred locations or "
        "teams, start dates, availability, how long I can stay. The job's own location is not my preference.\n"
        "- Leave out motivation, opinion and essay questions, salary, and anything about disability, health, "
        "ethnicity, gender or other personal characteristics.\n"
        "- why: brief quote of the memory fact/CV line that settles it (plus the format/option choice if adapted).\n\n"
        f"Questions (id | type | label | format | options):\n{listing}\n\n"
        'Reply with only a JSON array: [{"id": "...", "answer": "...", "why": "..."}]'
    )
    rows = parse_json_list(_ask(prompt, types.GenerateContentConfig(response_mime_type="application/json",
                                                                     temperature=0)), ["id", "answer", "why"])
    return {r["id"]: (str(r["answer"]).strip(), str(r["why"]).strip()) for r in rows if str(r["answer"]).strip()}


def map_fields(fields: list[dict], keys: list[str], job: dict) -> dict[str, str]:
    """For each form field id, the data key that answers it. Only labels and key names are sent, never values."""
    listing = "\n".join(
        f"{f['id']} | {f['type']} | " + (f"[{f['section']}] " if f.get("section") else "") + f"{f['label']}"
        + (f" | format: {f['format']}" if f.get("format") else "")
        + (f" | options: {', '.join(o for o in f['options'][:60] if o)}" if f.get("options") else "")
        for f in fields)
    prompt = (
        f"I am filling in a job application form for {job['title']} at {job['company']}.\n"
        "For each form field, pick the one data key whose value answers it, from this list:\n"
        + "\n".join(keys) + "\n\n"
        "Rules: only pick a key that clearly answers the field. A full name field uses full_name; a phone field "
        "without a separate country code field uses phone_full. education.N and experience.N are my list entries "
        "(0 is the first); use *_month and *_year keys for separate month/year fields. Mapped profile values are "
        "automatically reformatted locally to match the field's format (so map 'GitHub username' to github, "
        "'Internship duration (months)' to duration, 'Expected graduation year' to education.0.end_year or education.0.end). "
        "city, region, country, postal_code and address_line are where I live: use them only for my address, never for where I'd like to "
        "work (preferred city or location for the job, relocation choices); those use preferred_locations or an empty key. "
        "Keys starting with 'answer:' are my earlier answers to that question: use them for "
        "the same or an equivalent question. A key fits only if the field asks for exactly that information: "
        "questions about motivation, opinions, experience with something, or other yes/no questions (except work "
        "authorization, sponsorship and relocation) get an empty key. If no key clearly fits (or a dropdown's options "
        "need reasoning from my CV/facts rather than a literal profile value), use an empty key.\n\n"
        f"Fields (id | type | label | format | options):\n{listing}\n\n"
        'Reply with only a JSON array: [{"id": "...", "key": "..."}]'
    )
    allowed = set(keys)
    config = types.GenerateContentConfig(response_mime_type="application/json")
    rows = parse_json_list(_ask(prompt, config), ["id", "key"])
    return {r["id"]: r["key"] for r in rows if r["key"] in allowed}


OUTCOMES = {"received", "interview", "offer", "rejected", "other"}


def classify_emails(emails: list[dict], apps: list[dict]) -> dict[int, tuple[int | None, str]]:
    """For each email index: (id of the application it is about, or None; outcome)."""
    applications = "\n".join(f"{a['id']} | {a['company']} | {a['title']}" for a in apps)
    listing = "\n\n".join(
        f"EMAIL {i}\nFrom: {m['from']}\nSubject: {m['subject']}\n{m.get('body') or m['snippet']}"
        for i, m in enumerate(emails))
    prompt = (
        "These are my internship applications (id | company | title):\n" + applications + "\n\n"
        "For each email below, say which application it is about (its id, or null if none) and the outcome:\n"
        "- received: confirms my application was received or is being reviewed\n"
        "- interview: invites me to an interview, assessment, coding test or other next step\n"
        "- offer: offers me the position\n"
        "- rejected: says they will not move forward with me\n"
        "- other: anything else (job alerts, newsletters, marketing, recommended jobs, unrelated mail)\n"
        "If the email names the company but not the role, pick the application at that company that fits best.\n\n"
        + listing + "\n\n"
        'Reply with only a JSON array: [{"index": 0, "id": 12, "outcome": "rejected"}]'
    )
    config = types.GenerateContentConfig(response_mime_type="application/json")
    ids = {a["id"] for a in apps}
    out = {}
    for row in json.loads(_ask(prompt, config) or "[]"):
        if not isinstance(row, dict) or not isinstance(row.get("index"), int):
            continue
        app_id = row.get("id") if row.get("id") in ids else None
        outcome = row.get("outcome") if row.get("outcome") in OUTCOMES else "other"
        out[row["index"]] = (app_id, outcome)
    return out
