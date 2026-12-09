# AutoApply: guide for agents

A local, single-user web app that helps one student get a summer internship: it finds postings, rates them against
the CV, tailors the LaTeX CV into a one-page PDF per posting, fills application forms in a real Chrome shown live
inside the app, and tracks replies from Gmail. README.md is the user's manual; this file is how to work on it.

## Spirit

- **The human stays in charge of anything that commits them.** The app never types passwords, never clicks the
  final Submit, never ticks consent boxes, and never invents CV content. It prepares; the user decides and sends.
  Keep it that way in every feature.
- **Honest automation.** Anything the model produced is shown with its reason or diff so a wrong answer is easy to
  spot: tailoring has "Review changes", CV-based form answers are listed with the CV line behind them. Uncertain means
  ask the user, never guess (`pick_option` refuses near-misses, unmatched dropdown searches raise).
- **Private by default.** Data lives in `data/` (git-ignored). Gemini gets the CV *without its contact header*
  (`cv.text`) and non-contact profile facts (`main.FACT_KEYS`); never names, email, phone, address or links. Field
  values from the profile are filled locally after Gemini maps labels to key *names*.
- **Only its own page may change things.** There is no login, so `main.same_origin_only` refuses POST/PUT/PATCH/DELETE
  whose `Origin` or `Sec-Fetch-Site` shows another website (CSRF). Every new endpoint gets this for free; never
  change state from a GET.
- **Small and plain.** FastAPI + SQLite + one vanilla-JS page, no build step, no framework. Prefer the smallest
  change that fully works; reuse helpers already here. Shortcuts get a `# shortcut: <limit>, <when to upgrade>` comment.
- **Calm, clear UI.** See docs/STYLEGUIDE.md (tokens, motion). The user is demanding about UI details: every busy
  state swaps the button's label ("Filling…"), nothing shifts layout, no spinner next to an icon, plurals right,
  wording says what will happen. Check states (idle, busy, error, empty) before calling UI work done.

## Run and test

```powershell
python -m uvicorn app.main:app --port 8000      # .claude/launch.json has "autoapply" for the preview pane
python -m pytest -q                              # ~30 tests, ~10 s; some drive real Chrome/Tectonic, skipped if absent
```

Needs `.env` with `GOOGLE_AI_KEY` (Gemini, model in llm.py), Google Chrome, and Tectonic (LaTeX compiler, found on
PATH or in `%LOCALAPPDATA%\Programs\tectonic`). **Run only one copy of the server**: two copies fight over the Chrome
profile in `data/browser` ("profile is already in use"). The server does not auto-reload: restart after Python edits.

## Map

| File | What |
|---|---|
| `app/main.py` | All HTTP endpoints. Tailor + one-page loop (`_one_page`), PDF download/upload to forms, apply/fill, live-view endpoints, demo posting, Gmail. |
| `app/db.py` | SQLite schema; new columns go in the `ALTER TABLE` list in `init()`. Daily backup to `data/backups/`. |
| `app/search.py` | Job feeds per ATS (Greenhouse, Lever, Ashby, Workday, Amazon, Google, Apple) + Gemini web search fallback. |
| `app/ats.py` | Detects a company's ATS from its careers URL. |
| `app/llm.py` | Every Gemini prompt: suggest companies, search, fit score, tailor, shorten to one page, map fields, answer from CV, classify emails. `_ask` retries 429/5xx. |
| `app/cv.py` | CV zip reading, safety checks on tailoring (`problems`, `keep_preamble`, `only_cuts`), diff for review, Tectonic compile + page measuring. |
| `app/apply.py` | Playwright: field extraction JS, filling (native, Select2-style, search-as-you-type, phone widgets), the off-screen Chrome and its live stream. |
| `app/mail.py` | Gmail (read-only) status updates. |
| `app/static/index.html` | The whole UI (CSS, markup, JS). |
| `app/static/demo_apply.html` | Fake "Demo Company" form at `/demo/apply` with look-alikes of hard widgets (Select2, search dropdown, "+1" phone, Amazon-style screening). Add a look-alike here when a real site breaks something, then test against it. |

## How the hard parts work

**Live view.** Chrome runs headful but parked off-screen (sites block headless). `apply._pump` keeps a CDP
screencast going; frames reach the UI over SSE (`/api/browser/stream`), and mouse/keys come back as ordered batches
(`/api/browser/input`). Playwright's sync API runs on one worker thread (`apply._worker`); everything touching the
browser must go through `_on_worker`. Native popups can't be streamed, so the app draws them itself: `<select>` menus
(`SELECT_AT_JS`), and the file chooser card, which offers the posting's tailored PDF first. "Show real window" brings
Chrome on screen for anything else (date pickers, captchas, OAuth popups).

**Filling.** `EXTRACT_JS` tags fields with `data-aa-id`, finds labels (skips placeholders like "Select an option",
takes the closest question text before the field), and finds custom dropdowns that hide the real `<select>`
(`proxy`). `fill_page`: Gemini maps labels to profile keys, then `_answer_from_cv` answers what the CV settles,
the rest become questions in the bar under the page; human answers are saved (`answers` table) for next time.
Gemini's mappings get local guards where it has been wrong: `fits` (options, links), `ADDRESS_KEYS` (home city never
answers "preferred city"), `to_mask` (dates rewritten to the field's placeholder, e.g. "YYYY-MM"). Plans and
preferences (further studies, preferred locations, start dates) are always the user's to answer.

**CV.** Tailoring writes only to `internships.cv_tex`/`cv_pdf`; `data/cv.tex` (the Profile CV) is never modified.
After tailoring, `_one_page` compiles, measures overflow via a `\message` injected at `\begin{document}`, and asks
Gemini to *delete only* (checked by `cv.only_cuts`) until it fits one page.

## Gotchas

- Bash heredocs on this machine eat backslashes (`\\input` became `\input`, `"\n"` broke). Edit code containing
  backslashes with the Edit/Write tools, not heredocs.
- The user's CV is pdfLaTeX-flavoured (Jake's resume template); Tectonic is XeTeX, so `cv.PDFTEX_ONLY` lines are
  dropped when compiling and `-Z continue-on-errors` gets past a harmless `\Cross` redefinition.
- Screenshots of the live view can lag a frame; verify with a second screenshot or with JS state.
- In the preview pane, the screenshot coordinate frame can be scaled relative to CSS pixels.
- Never submit a real application, type a password, or accept terms while testing. Use the demo posting
  (Applications → 🧪 Practice applying) for end-to-end runs.
