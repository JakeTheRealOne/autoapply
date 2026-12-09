"""Read Gmail (read-only) and move applications forward when companies reply."""
import base64
import os
import time

from . import db, llm
from .apply import _norm
from .search import html_to_text

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS = db.DATA_DIR / "gmail_credentials.json"  # OAuth client you download from Google Cloud
TOKEN = db.DATA_DIR / "gmail_token.json"              # written after you allow access
API = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_MESSAGES = 300  # shortcut: newest 300 per check, enough unless you skip checking for months
FIRST_LOOKBACK_DAYS = 90
OPEN_STATUSES = ("todo", "applied", "interview")

# outcome -> (statuses it may move from, status it moves to). Statuses only move forward.
RULES = {
    "received": ({"todo"}, "applied"),
    "interview": ({"todo", "applied"}, "interview"),
    "offer": ({"todo", "applied", "interview"}, "offer"),
    "rejected": ({"todo", "applied", "interview"}, "rejected"),
}


def next_status(current: str, outcome: str) -> str | None:
    rule = RULES.get(outcome)
    return rule[1] if rule and current in rule[0] else None


def mentions(msg: dict, company: str) -> bool:
    """Does the sender, subject or preview name the company? (also as one word, e.g. a domain: bnpparibasfortis.be)"""
    hay, name = _norm(f"{msg['from']} {msg['subject']} {msg['snippet']}"), _norm(company)
    if not name:
        return False
    joined = name.replace(" ", "")
    return f" {name} " in f" {hay} " or (len(joined) >= 5 and joined in hay.replace(" ", ""))


def status() -> dict:
    return {"configured": CREDENTIALS.exists(), "connected": TOKEN.exists()}


def connect() -> None:
    """Opens Google's consent page in your browser and waits (up to 5 minutes) for you to allow read-only access."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not CREDENTIALS.exists():
        raise FileNotFoundError(f"Put your OAuth client file at {CREDENTIALS} first (see README).")
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
    if os.getenv("AUTOAPPLY_IN_DOCKER"):
        # No browser to open in a container: Google's link is printed in the server log (docker compose logs),
        # and its redirect comes back through the published port.
        port = int(os.getenv("AUTOAPPLY_OAUTH_PORT") or 8090)
        creds = flow.run_local_server(port=port, bind_addr="0.0.0.0", open_browser=False, timeout_seconds=300)
    else:
        creds = flow.run_local_server(port=0, open_browser=True, timeout_seconds=300)
    TOKEN.write_text(creds.to_json(), encoding="utf-8")


def _session():
    from google.auth.transport.requests import AuthorizedSession, Request
    from google.oauth2.credentials import Credentials
    if not TOKEN.exists():
        raise PermissionError("Connect Gmail first.")
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid:
        creds.refresh(Request())  # RefreshError if you revoked access: main asks you to connect again
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return AuthorizedSession(creds)


def _get(s, path: str, **params) -> dict:
    r = s.get(f"{API}/{path}", params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def recent_messages(s, after: int) -> list[dict]:
    q = f"after:{after} -category:promotions -category:social"
    ids, token = [], None
    while len(ids) < MAX_MESSAGES:
        page = _get(s, "messages", q=q, maxResults=100, **({"pageToken": token} if token else {}))
        ids += [m["id"] for m in page.get("messages", [])]
        token = page.get("nextPageToken")
        if not token:
            break
    out = []
    for mid in ids[:MAX_MESSAGES]:
        m = _get(s, f"messages/{mid}", format="metadata", metadataHeaders=["From", "Subject"])
        h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
        out.append({"id": mid, "from": h.get("from", ""), "subject": h.get("subject", ""),
                    "snippet": m.get("snippet", ""), "at": int(m.get("internalDate", 0)) // 1000})
    return out


def body_text(s, mid: str) -> str:
    plain, html = [], []

    def walk(part):
        data = (part.get("body") or {}).get("data")
        if data:
            text = base64.urlsafe_b64decode(data + "===").decode("utf-8", "replace")
            if part.get("mimeType") == "text/plain":
                plain.append(text)
            elif part.get("mimeType") == "text/html":
                html.append(text)
        for child in part.get("parts") or []:
            walk(child)

    walk(_get(s, f"messages/{mid}", format="full").get("payload", {}))
    return "\n".join(plain) or html_to_text("\n".join(html))


def check() -> dict:
    """Read new mail, keep what mentions a company you applied to, classify it, move statuses forward."""
    with db.connect() as conn:
        apps = [dict(r) for r in conn.execute(
            f"SELECT id, company, title, status FROM internships WHERE status IN {OPEN_STATUSES}")]
        seen = {r[0] for r in conn.execute("SELECT message_id FROM mail_events")}
        last = conn.execute("SELECT value FROM profile WHERE key = 'mail_checked_at'").fetchone()
    started = int(time.time())
    if not apps:
        return {"read": 0, "matched": 0, "updates": []}
    # One day of overlap so nothing slips between checks; seen messages are skipped.
    after = int(last[0]) - 86400 if last else started - FIRST_LOOKBACK_DAYS * 86400
    s = _session()
    messages = [m for m in recent_messages(s, after) if m["id"] not in seen]
    companies = {a["company"] for a in apps}
    candidates = sorted((m for m in messages if any(mentions(m, c) for c in companies)), key=lambda m: m["at"])
    for m in candidates:
        m["body"] = body_text(s, m["id"])[:3000]
    verdicts = llm.classify_emails(candidates, apps) if candidates else {}

    by_id, updates = {a["id"]: a for a in apps}, []
    with db.connect() as conn:
        for i, m in enumerate(candidates):  # oldest first, so "received" then "rejected" ends at rejected
            app_id, outcome = verdicts.get(i, (None, "other"))
            app = by_id.get(app_id)
            new = next_status(app["status"], outcome) if app else None
            conn.execute(
                "INSERT OR IGNORE INTO mail_events (message_id, internship_id, outcome, sender, subject, received_at, new_status) "
                "VALUES (?, ?, ?, ?, ?, datetime(?, 'unixepoch'), ?)",
                (m["id"], app["id"] if app else None, outcome, m["from"], m["subject"], m["at"], new or ""))
            if new:
                conn.execute("UPDATE internships SET status = ? WHERE id = ?", (new, app["id"]))
                app["status"] = new
                updates.append({"id": app["id"], "company": app["company"], "title": app["title"],
                                "status": new, "subject": m["subject"]})
        conn.execute("INSERT INTO profile (key, value) VALUES ('mail_checked_at', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(started),))
    return {"read": len(messages), "matched": len(candidates), "updates": updates}
