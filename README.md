<div align="center">

<h1>AutoApply</h1>

<p><strong>A local-first web app that finds internships, tailors your LaTeX CV to one page, fills application forms live in Chrome, and tracks replies from Gmail.</strong></p>

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0d6e5a?style=flat-square" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Playwright-2EAD33?style=flat-square&logo=playwright&logoColor=white" alt="Playwright">
  <img src="https://img.shields.io/badge/Gemini-4285F4?style=flat-square&logo=googlegemini&logoColor=white" alt="Google Gemini">
  <img src="https://img.shields.io/badge/Local--First-SQLite-0d6e5a?style=flat-square&logo=sqlite&logoColor=white" alt="Local-First SQLite">
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Ready">
</p>

<p>
  <a href="#why-autoapply">Features</a> &middot;
  <a href="#screenshots">Screenshots</a> &middot;
  <a href="#quick-start">Quick Start</a> &middot;
  <a href="#how-it-works">How It Works</a> &middot;
  <a href="#privacy--safety">Privacy &amp; Safety</a> &middot;
  <a href="#gmail-updates-optional">Gmail Updates</a> &middot;
  <a href="#development">Development</a>
</p>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/review-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/screenshots/review-light.png">
  <img alt="AutoApply — Review internship postings sorted by CV fit score" src="docs/screenshots/review-light.png" width="100%">
</picture>

<sub>Adapts automatically to your system light or dark theme &mdash; keyboard-driven triage with <kbd>j</kbd> <kbd>k</kbd> <kbd>t</kbd> <kbd>x</kbd> <kbd>u</kbd> <kbd>o</kbd> <kbd>/</kbd>.</sub>

</div>

---

## Why AutoApply?

Applying to dozens of internships is repetitive, yet blind "1-click auto-apply" bots hallucinate CV claims, botch dropdowns, and submit applications you never reviewed.

AutoApply keeps **you in charge of every commitment** while automating the tedious work around it:

- **Finds postings across major ATS feeds** &mdash; Direct readers for **Greenhouse**, **Lever**, **Ashby**, **Workday**, **SmartRecruiters**, **Recruitee**, **Oracle Cloud**, **Amazon**, **Apple**, and **Google**, plus a Gemini web-search fallback for custom career pages.
- **Scores CV fit (0&ndash;100)** &mdash; Rates every posting against your CV with a short explanation so you review the best matches first.
- **Tailors your LaTeX CV to one page** &mdash; Creates a per-posting copy (never touching your master CV), compiles it to PDF with [Tectonic](https://tectonic-typesetting.github.io), trims overflow by deletion only, and highlights every reworded word and dropped line in **Review changes**.
- **Fills forms live inside the app** &mdash; Streams a real Chrome tab into AutoApply, fills profile fields locally, answers CV-settled screening questions with citations, and leaves passwords, consent checkboxes, and the final **Submit** button to you.
- **Tracks replies automatically** &mdash; Optional read-only Gmail sync advances statuses (`To do` &rarr; `Applied` &rarr; `Interview` &rarr; `Offer` / `Rejected`) when companies reply.
- **Private &amp; local-first** &mdash; Runs on `localhost` with a single SQLite database in `data/` (git-ignored) and automatic daily backups. No cloud account, no build step, no framework bloat.

---

## Workflow

```mermaid
flowchart LR
    A["1. Find\nATS feeds & search"] --> B["2. Triage\n0–100 CV fit score"]
    B --> C["3. Tailor\nOne-page LaTeX PDF\n+ diff review"]
    C --> D["4. Apply Live\nStreamed Chrome\n+ local autofill"]
    D --> E["5. Track\nRead-only Gmail\nstatus updates"]
```

---

## Screenshots

### Tailor CVs, Review Every Change &amp; Track Applications

> Each kept posting gets its own tailored one-page PDF, an expandable **Review changes** diff flagging any word not in your original CV, and status updates from Gmail.

<img src="docs/screenshots/applications.png" alt="Applications tab with tailored CV diff and Gmail interview update" width="100%">

<br>

### Live Form Filling Inside the App

> **Apply here** opens the posting in Chrome (with its own persistent profile so you stay signed in) and streams it right beside the fill dock. Every CV-derived answer cites the exact line it came from, and open questions are left for you.

<img src="docs/screenshots/apply.png" alt="Live Chrome view filling the practice application form with CV citations" width="100%">

<br>

### Profile, LaTeX CV &amp; Saved Answers

> Upload a `.tex` file (or a `.zip` with icons and images), fill your structured profile once, and manage reusable answers to recurring screening questions.

<img src="docs/screenshots/profile.png" alt="Profile tab with LaTeX CV upload and structured personal details" width="100%">

<details>
<summary><strong>Preview Light &amp; Dark Themes Side by Side</strong></summary>
<br>
<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/review-light.png" alt="Light theme" width="100%">
      <p align="center"><sub>Light theme</sub></p>
    </td>
    <td width="50%">
      <img src="docs/screenshots/review-dark.png" alt="Dark theme" width="100%">
      <p align="center"><sub>Dark theme</sub></p>
    </td>
  </tr>
</table>
</details>

---

## Quick Start

### Prerequisites

| Requirement | Notes |
|---|---|
| **Python 3.10+** | [python.org/downloads](https://www.python.org/downloads/) (not needed if using Docker) |
| **Gemini API key** | Free tier works &mdash; get one at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| **Google Chrome** | Recommended for applying; if absent, the start scripts install Playwright's Chromium automatically |
| **Tectonic** *(optional)* | Needed to compile tailored CVs to PDF; the start scripts offer to install it into `.tools/` automatically |

### 1. Clone the repository

```bash
git clone https://github.com/<your-username>/autoapply.git
cd autoapply
```

### 2. Run with one command

The start scripts create `.venv/`, install dependencies, prompt for your `GOOGLE_AI_KEY` (writing `.env`), check Chrome/Chromium and Tectonic, and open **http://localhost:8000**.

<table>
<tr>
<th>Windows</th>
<th>macOS / Linux</th>
</tr>
<tr>
<td>

Double-click **`start.bat`**, or in PowerShell:

```powershell
.\start.ps1
```

<sub>Options: <code>.\start.ps1 -Port 8080</code> &middot; <code>.\start.ps1 -NoBrowser</code></sub>

</td>
<td>

```bash
./start.sh
```

<sub>Options: <code>PORT=8080 ./start.sh</code> &middot; <code>NO_BROWSER=1 ./start.sh</code></sub>

</td>
</tr>
</table>

### Or run with Docker

Docker bundles Python, Playwright's Chromium (with Xvfb), and Tectonic so nothing needs to be installed on your host:

```bash
cp .env.example .env          # add your GOOGLE_AI_KEY
docker compose up -d          # open http://localhost:8000
```

Your database, CV, and browser profile are persisted in `./data/`.

<details>
<summary><strong>Manual setup (without start scripts or Docker)</strong></summary>

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS / Linux: source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env          # set GOOGLE_AI_KEY=...
# Optional, if Google Chrome is not installed:
python -m playwright install chromium

python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open [http://localhost:8000](http://localhost:8000).

> **Note:** Run only one instance of the server at a time &mdash; two instances share the Chrome profile in `data/browser/`.

</details>

### 3. Try it safely in 2 minutes

1. Open **Profile** and upload [`examples/sample_cv.tex`](examples/sample_cv.tex) (or your own `.tex` / `.zip` CV).
2. Switch to **Applications** and click **🧪 Practice applying**.
3. AutoApply adds a posting for *Demo Company (practice)* whose form is served locally at `/demo/apply`.
4. Click **Apply here** &rarr; **Fill this page** &rarr; answer the remaining questions &rarr; click **Submit**. Nothing leaves your machine.

---

## How It Works

### Fit Scoring
After searching (or clicking **Score fit**), Gemini rates each posting `0–100` against your CV and explains why. Sort by **Best fit with my CV** to focus on the strongest matches. Uploading a new CV clears old scores so they can be recomputed.

### One-Page LaTeX Tailoring
Tailoring creates a copy for a single posting; your master CV in Profile is never modified.
1. Your original LaTeX preamble is always restored verbatim.
2. Safety checks reject any tailored output with **new URLs**, **new numbers**, or **unbalanced braces** (retried once, then refused).
3. Tectonic compiles the copy and measures page overflow. While it exceeds one page, Gemini trims the least relevant bullets/projects (**deletions only**, verified locally by `only_cuts`) and recompiles until it fits.
4. **Review changes** lists every reworded, dropped, or moved line and highlights words that did not appear in your original CV.

Upload a single `.tex` file, or a `.zip` containing your `.tex` alongside icons/images; downloads come back as a ready-to-compile `.zip` (or `.pdf`).

### Live In-App Applying
1. **Apply here** launches Chrome (parked off-screen, using its own profile in `data/browser/`) and streams the page live into the app.
2. Log in yourself (passwords are never read or filled) and navigate to the form.
3. **Fill this page** maps form labels to your profile keys and fills your values locally. Screening questions settled by your CV (*"Are you currently a student?"*, *"Experience with SQL?"*) are answered with the exact source line shown underneath so you can verify them.
4. Clicking a file upload button opens AutoApply's file picker offering **Use my tailored CV** first.
5. Anything native that can't be streamed (date pickers, captchas, OAuth popups) is one click away with **Show real window**.
6. **You press Submit**, then mark it with **I submitted it**.

---

## Privacy &amp; Safety

| Boundary | Guarantee |
|---|---|
| **Personal data storage** | Everything lives locally in `data/` (SQLite DB, CV, Chrome profile, Gmail token) &mdash; git-ignored by default. Daily backups are saved in `data/backups/` (last 7 kept). |
| **Never sent to Gemini** | Your name, email, phone number, street address, links, and CV contact header are stripped before any model call. |
| **Local form filling** | Gemini only maps form field labels to profile *key names*; your actual personal values are filled locally by Playwright. |
| **Human-in-the-loop** | AutoApply never types passwords, never ticks consent checkboxes, never answers demographic/personal-characteristic questions, and never clicks Submit. |
| **CV honesty** | Original preamble preserved; invented numbers, links, or broken LaTeX are rejected; every diff is shown for review. |

---

## Configuration

Copy `.env.example` to `.env` (or let the start script do it). All settings except `GOOGLE_AI_KEY` are optional:

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_AI_KEY` | *(required)* | Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey) |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model used for scoring, tailoring, form mapping, and email classification |
| `AUTOAPPLY_BROWSER` | `chrome` | `chrome` (installed Google Chrome) or `chromium` (Playwright's bundled browser) |
| `AUTOAPPLY_DATA_DIR` | `./data` | Directory for the SQLite database, CV files, backups, and browser profile |
| `TECTONIC` | *(auto-detected)* | Explicit path to the `tectonic` binary if not on `PATH` or in `.tools/` |

---

## Gmail Updates (Optional)

**Check email** in the Applications tab reads Gmail **read-only** since your last check (first run: last 90 days). Only emails mentioning a company you applied to are classified by Gemini (sender, subject, first 3,000 characters); the rest of your inbox is ignored. Statuses only ever move forward (`To do` &rarr; `Applied` &rarr; `Interview` &rarr; `Offer` / `Rejected`).

<details>
<summary><strong>One-time Gmail setup (~5 minutes)</strong></summary>

1. Open [Google Cloud Console](https://console.cloud.google.com/) and select a project (your AI Studio project works fine).
2. Go to **APIs &amp; Services &rarr; Library** and enable the **Gmail API**.
3. Go to **APIs &amp; Services &rarr; OAuth consent screen**, choose **External**, fill in an app name and email, and add your own Gmail address under **Test users**.
4. Go to **APIs &amp; Services &rarr; Credentials &rarr; Create credentials &rarr; OAuth client ID** and choose **Desktop app**. Download the JSON and save it as `data/gmail_credentials.json`.
5. In AutoApply, open **Applications** and click **Connect Gmail**, then grant read-only access in the browser tab that opens.
   - *Using Docker?* Check `docker compose logs` for the Google authorization URL &mdash; the redirect returns on `localhost:8090`.
6. Your token is stored in `data/gmail_token.json`. Delete that file at any time to disconnect.

</details>

---

## Development

### Project Layout

```text
autoapply/
├── app/
│   ├── main.py                # FastAPI routes, tailoring loop, live stream & demo endpoints
│   ├── db.py                  # SQLite schema, migrations & daily backups
│   ├── ats.py                 # ATS detection from company career URLs
│   ├── search.py              # Direct ATS job board readers + search fallback
│   ├── llm.py                 # Gemini prompts with retries
│   ├── cv.py                  # LaTeX zip handling, safety checks, diffing & Tectonic compile
│   ├── apply.py               # Playwright form extraction, filling & CDP live screencast
│   ├── mail.py                # Read-only Gmail OAuth & status classification
│   └── static/
│       ├── index.html         # Single-page vanilla HTML/CSS/JS UI (no build step)
│       └── demo_apply.html    # Local practice application form (/demo/apply)
├── examples/
│   └── sample_cv.tex          # Fictional LaTeX CV for trying AutoApply
├── docs/
│   ├── STYLEGUIDE.md          # Design tokens, typography & motion guidelines
│   ├── make_screenshots.py    # Reproducible screenshot generator (uses throwaway data)
│   └── screenshots/           # README screenshots
├── tests/
│   └── test_app.py            # Automated unit & integration tests
├── start.sh / start.ps1 / start.bat
├── Dockerfile / docker-compose.yml
└── requirements.txt
```

### Running Tests

```bash
python -m pytest -q
```

Tests that require Chrome or Tectonic are skipped automatically if those tools are not installed.

### Regenerating Screenshots

```bash
python docs/make_screenshots.py
```

Seeds a temporary `.screenshot-data/` folder with a fictional student (`Alex Morgan`) and captures all screenshots into `docs/screenshots/` without touching your `data/` directory.

---

## License

Released under the [MIT License](LICENSE).
