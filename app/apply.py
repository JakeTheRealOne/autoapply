"""Fill application forms in a real Chrome window, shown live inside the app.

The window is parked off-screen and streamed to the app, which sends your clicks and keys back to it.
You navigate, log in (the app never fills passwords) and press Submit yourself; this only fills fields.
Only field labels and profile key names go to Gemini; your values are filled in locally.
"""
import json
import os
import re
import time
from datetime import date
from concurrent.futures import ThreadPoolExecutor

from . import db, llm

PROFILE_DIR = db.DATA_DIR / "browser"  # own Chrome profile, so sites keep you logged in between runs
if os.getenv("AUTOAPPLY_IN_DOCKER"):  # the container's Chromium can't read a desktop Chrome's (encrypted) profile
    PROFILE_DIR = db.DATA_DIR / "browser-docker"
_worker = ThreadPoolExecutor(max_workers=1)  # Playwright's sync API only works on the thread that started it
_state = {"pw": None, "ctx": None, "page": None, "fields": {}}
# The live picture of the tab you're applying in. `frame` is a base64 JPEG; `version` changes with frame or status.
_stream = {"on": False, "page": None, "cdp": None, "frame": None, "meta": {}, "version": 0, "chooser": None,
           "file": None, "select": None, "size": None, "shown": False}

YES = {"yes", "y", "true", "1", "agree", "i agree", "checked"}
CHOICE_TYPES = {"select-one", "radio", "aria-radio"}
LINK_FIELD = re.compile(r"url|link|profile|linkedin|github|website|portfolio|site|web", re.I)
# Where you live never answers where you'd like to work (Gemini sometimes maps "preferred city" to `city`).
ADDRESS_KEYS = {"city", "region", "country", "postal_code", "address_line"}
PREFERENCE = re.compile(r"prefer|relocat|willing|interested in|would you like", re.I)
USERNAME_FIELD = re.compile(r"username|handle|user\s*id|without\s+https?", re.I)
YEAR_FIELD = re.compile(r"\byear\b|\byyyy\b", re.I)
MONTH_NAME_HINT = re.compile(r"\b(month\s+yyyy|mon\s+yyyy|january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{4}\b|\bmonth\s+year\b", re.I)
NUMBER_HINT = re.compile(r"\b(number\s+of|how\s+many|in\s+months?|in\s+years?|in\s+weeks?|only\s+numbers?|numeric|digits?\s+only)\b", re.I)
MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()

# Synonym groups used by pick_option when exact/word matching doesn't hit directly.
_SYNONYMS = [
    {"bachelor", "bachelors", "bsc", "bs", "ba", "beng", "undergraduate", "bachelor of science", "bachelor of arts", "bachelor of engineering"},
    {"master", "masters", "msc", "ms", "ma", "meng", "graduate", "master of science", "master of arts", "master of engineering"},
    {"phd", "doctorate", "doctoral", "dphil", "doctor of philosophy"},
    {"be", "belgium", "belgique", "belgie"},
    {"fr", "france"},
    {"de", "germany", "deutschland"},
    {"nl", "netherlands", "the netherlands", "holland"},
    {"uk", "gb", "united kingdom", "great britain"},
    {"us", "usa", "united states", "united states of america"},
    {"ch", "switzerland", "schweiz", "suisse"},
    {"lu", "luxembourg"},
] + [{str(i), f"{i:02d}", MONTHS[i - 1], MONTH_NAMES[i - 1].lower()} for i in range(1, 13)]
_SYN_MAP: dict[str, set[str]] = {}
for _grp in _SYNONYMS:
    for _tok in _grp:
        _SYN_MAP[_tok] = _grp


def _parse_date(value: str) -> tuple[str, str | None, str | None] | None:
    """Parse common date strings -> (year, month_1_12, day_or_None), or None."""
    v = (value or "").strip().lower()
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?", v):
        y, mo, d = m.groups()
    elif m := re.fullmatch(r"(?:(\d{1,2})[-/.])?(\d{1,2})[-/.](\d{4})", v):
        d, mo, y = m.groups()
    elif m := re.fullmatch(r"(?:(\d{1,2})\s+)?([a-z]{3})[a-z]*\.?,?\s+(\d{4})", v):
        if m[2] not in MONTHS:
            return None
        d, mo, y = m[1], str(MONTHS.index(m[2]) + 1), m[3]
    elif m := re.fullmatch(r"(\d{4})", v):
        return m[1], None, None
    else:
        return None
    if mo is not None and not 1 <= int(mo) <= 12:
        return None
    if d is not None and not 1 <= int(d) <= 31:
        return None
    return y, mo, d


def detect_format(f: dict) -> str:
    """Describe the expected input format from DOM attributes, placeholder, and helper text."""
    parts = []
    typ = f.get("type", "")
    mask = f.get("mask", "")
    ph = (f.get("placeholder") or "").strip()
    hint = (f.get("hint") or "").strip()
    pat = (f.get("pattern") or "").strip()
    lbl = f.get("label") or ""
    if typ == "date":
        parts.append("date YYYY-MM-DD")
    elif typ == "month":
        parts.append("month YYYY-MM")
    elif mask:
        parts.append(f"date {mask}")
    elif MONTH_NAME_HINT.search(f"{ph} {hint}"):
        parts.append("Month YYYY (e.g. June 2027)")
    elif YEAR_FIELD.search(f"{lbl} {ph}") and not re.search(r"years?\s+of", lbl, re.I):
        parts.append("4-digit year YYYY")
    if typ == "number" or f.get("inputmode") in ("numeric", "decimal"):
        rng = ""
        if f.get("min") or f.get("max"):
            rng = f" ({f.get('min', '')}..{f.get('max', '')})"
        parts.append(f"number{rng}")
    elif NUMBER_HINT.search(f"{lbl} {ph} {hint}"):
        parts.append("number")
    if USERNAME_FIELD.search(f"{lbl} {ph} {hint}"):
        parts.append("username only (not full URL)")
    if pat:
        parts.append(f"pattern /{pat}/")
    if f.get("maxlength"):
        parts.append(f"max {f['maxlength']} chars")
    if ph and ph not in mask:
        parts.append(f'placeholder "{ph}"')
    if hint:
        parts.append(f'hint "{hint}"')
    return "; ".join(parts)


def format_value(value: str, f: dict) -> str:
    """Adapt a memory value to the field's detected format locally (dates, years, numbers, usernames, URLs)."""
    if not value:
        return value
    typ = f.get("type", "")
    mask = f.get("mask", "")
    ph = (f.get("placeholder") or "").strip()
    hint = (f.get("hint") or "").strip()
    lbl = f.get("label") or ""
    meta = f"{lbl} {ph} {hint}"

    # 1. Explicit date mask (includes type="date" -> YYYY-MM-DD and type="month" -> YYYY-MM)
    if mask:
        return to_mask(value, mask)

    # 2. Month-name + year format (e.g. placeholder "e.g. June 2027" or "Month YYYY")
    if MONTH_NAME_HINT.search(f"{ph} {hint}"):
        parsed = _parse_date(value)
        if parsed and parsed[1]:
            return f"{MONTH_NAMES[int(parsed[1]) - 1]} {parsed[0]}"

    # 3. 4-digit year field (e.g. "Expected graduation year" with "06/2028" or "2028-06-01")
    if YEAR_FIELD.search(f"{lbl} {ph}") and not re.search(r"years?\s+of", lbl, re.I):
        parsed = _parse_date(value)
        if parsed:
            return parsed[0]

    # 4. Numeric fields (e.g. "3 months" -> "3", "3.85 / 4.0" -> "3.85" when scale matches)
    is_num = typ == "number" or f.get("inputmode") in ("numeric", "decimal") or bool(NUMBER_HINT.search(meta))
    if is_num:
        v = value.strip()
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", v):
            if m := re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)", v):
                num, denom = float(m[1].replace(",", ".")), float(m[2].replace(",", "."))
                mx = f.get("max")
                if not mx or abs(denom - float(mx)) < 0.01 or num <= float(mx):
                    return m[1].replace(",", ".")
            elif m := re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*(?:months?|mos?|years?|yrs?|weeks?|wks?|%|gpa)\b\.?", v, re.I):
                return m[1].replace(",", ".")

    # 5. Username / handle from full profile URL (e.g. "https://github.com/ada" -> "ada")
    if value.startswith("http") and USERNAME_FIELD.search(meta):
        parts = [p for p in re.sub(r"[?#].*$", "", value).rstrip("/").split("/") if p]
        if len(parts) >= 3:
            return parts[-1]

    # 6. Phone without country code if explicitly requested by hint
    if (typ == "tel" or "phone" in lbl.lower()) and re.search(r"without\s+country\s+code|local\s+number", hint, re.I):
        return re.sub(r"^\s*\+\d{1,3}[\s.-]*", "", value).strip()

    # 7. Native URL field missing scheme
    if typ == "url" and not value.startswith(("http://", "https://")) and "." in value and " " not in value:
        return "https://" + value

    return value


def fits(f: dict, value: str) -> bool:
    """Local check on a candidate value: options, links, native input types, pattern, range, and maxlength."""
    typ = f.get("type", "")
    if typ in CHOICE_TYPES or (typ == "custom-select" and f.get("options")):
        if pick_option(value, f.get("options", [])) is None:
            return False
    if value.startswith("http") and not LINK_FIELD.search(f.get("label", "")) and typ != "url":
        return False
    if typ == "number":
        try:
            n = float(value)
        except ValueError:
            return False
        if f.get("min"):
            try:
                if n < float(f["min"]):
                    return False
            except ValueError:
                pass
        if f.get("max"):
            try:
                if n > float(f["max"]):
                    return False
            except ValueError:
                pass
    elif typ == "date" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    elif typ == "month" and not re.fullmatch(r"\d{4}-\d{2}", value):
        return False
    elif typ == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        return False
    if pat := f.get("pattern"):
        try:
            if not re.fullmatch(pat, value):
                return False
        except re.error:
            pass
    if (ml := f.get("maxlength")) and len(value) > int(ml):
        return False
    return True


_SHORTLIST_STOP = {"the", "of", "and", "in", "for", "to", "a", "an", "at", "on", "country", "university", "college", "school", "institute"}


def shortlist_options(options: list[str], known: str, limit: int = 60) -> list[str]:
    """Keep all options when short; for huge lists (countries, schools), prioritize full/high-overlap matches from `known`."""
    clean = [o for o in options if o]
    if len(clean) <= limit:
        return clean
    tokens = set(_norm(known).split()) if known else set()
    scored = []
    for idx, o in enumerate(clean):
        otoks = [t for t in _norm(o).split() if t]
        if not otoks:
            continue
        sig = [t for t in otoks if t not in _SHORTLIST_STOP] or otoks
        hits = sum(1 for t in sig if t in tokens)
        if hits:
            scored.append((hits / len(sig), hits, -idx))
    scored.sort(reverse=True)
    chosen = {-neg_idx for _, _, neg_idx in scored[: limit - 10]}
    for idx in range(min(10, len(clean))):
        chosen.add(idx)
    return [clean[i] for i in sorted(chosen)[:limit]]


# Runs in every frame. Tags each field with data-aa-id so it can be found again to fill it.
EXTRACT_JS = r"""() => {
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none"
      && s.opacity !== "0" && el.getAttribute("aria-hidden") !== "true"
      && (!el.checkVisibility || el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })); };
  // Screen-reader-only words ("Question", "required") are not part of what the label says.
  const SR_ONLY = ".sr-only, .visually-hidden, .a-offscreen, [class*=sr-only], [class*=visually-hidden], [class*=screen-reader]";
  const text = el => {
    if (!el) return "";
    const c = el.querySelector?.(SR_ONLY) ? el.cloneNode(true) : el;
    if (c !== el) c.querySelectorAll(SR_ONLY).forEach(x => x.remove());
    return ((c === el ? el.innerText : c.textContent) || el.textContent || "").replace(/\s+/g, " ").trim();
  };
  // A label wrapping its control would also read the control's text (a dropdown's options): drop the controls first.
  const ownText = l => { const c = l.cloneNode(true); c.querySelectorAll("input, select, textarea, button, [role=listbox]").forEach(x => x.remove()); return text(c); };
  // "*", "required" and "(optional)" markers are not part of the question
  const noStar = s => s.replace(/(\s*(\*+|\(?\s*(required|optional)\s*\)?))+\s*$/i, "");
  const labelOf = el => noStar(rawLabel(el));
  // Placeholders like "Select an option", "Enter text", "YYYY-MM" are not the question itself.
  const PLACEHOLDER = /^[-–—\s]*(please\s+)?(select|choose|pick)(\s+(an?|one|your))?(\s+(option|one|answer|value|item))?\s*(\.\.\.|…)?[-–—\s]*$/i;
  const GENERIC_PH = /^(enter|type|write|search|your\s+answer|e\.g\.|yyyy|mm|dd|[-–—]+)\b/i;
  const real = t => !!t && !PLACEHOLDER.test(t);
  const byIds = (root, ids) => (ids || "").split(/\s+/).filter(Boolean).map(i => text((root.getElementById ? root.getElementById(i) : null) || document.getElementById(i))).filter(real).join(" ");
  const rawLabel = el => {
    const root = el.getRootNode();
    const tries = [
      () => byIds(root, el.getAttribute("aria-labelledby")),
      () => el.id && ownText((root.querySelector?.(`label[for="${CSS.escape(el.id)}"]`) || document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) || document.createElement("i")),
      () => el.closest("label") && ownText(el.closest("label")),
      () => el.getAttribute("aria-label"),
      () => nearLabel(el, el),
      () => el.placeholder && !GENERIC_PH.test(el.placeholder.trim()) ? el.placeholder : ""];
    for (const t of tries) { const v = (t() || "").trim(); if (real(v)) return v; }
    return el.placeholder || el.name || "";
  };
  // Custom widgets keep their label in a nearby element: take the closest label-like text that is not an option.
  const isOptionLabel = x => x.htmlFor && ["radio", "checkbox"].includes(document.getElementById(x.htmlFor)?.type);
  const nearLabel = (start, el) => {
    for (let a = start.parentElement, i = 0; a && i < 5; a = a.parentElement, i++) {
      const hits = [...a.querySelectorAll("label, legend, [class*=label], [class*=title], [class*=question]")]
        .filter(x => !x.contains(el) && !x.querySelector("input, select, textarea") && !isOptionLabel(x) && real(text(x)));
      // The closest text before the field is its question; the first in the block may belong to an earlier one.
      const before = hits.filter(x => x.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
      const hit = before.at(-1) || hits[0];
      if (hit) return text(hit);
      // Tailwind / CSS-in-JS fallback: short preceding heading/paragraph/span inside the immediate field wrapper.
      if (i < 2) {
        const plain = [...a.querySelectorAll("p, h2, h3, h4, h5, span, div")]
          .filter(x => !x.contains(el) && !x.querySelector("input, select, textarea, button, [role=combobox], [role=listbox]")
            && !x.matches("small, [class*=hint], [class*=help], [class*=error], [class*=flag]")
            && (x.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
        const cand = plain.map(x => text(x)).filter(t => t.length >= 2 && t.length <= 160 && real(t) && !GENERIC_PH.test(t));
        if (cand.length) return cand.at(-1);
      }
    }
    return "";
  };
  const hintOf = (el, label) => {
    const root = el.getRootNode();
    const parts = [];
    const desc = byIds(root, el.getAttribute("aria-describedby"));
    if (desc && desc !== label) parts.push(desc);
    const box = el.closest(".field, .form-group, fieldset") || el.parentElement;
    if (box) {
      for (const h of box.querySelectorAll("small, [class*=hint], [class*=help], [class*=format], [class*=note]")) {
        if (h.contains(el) || h.querySelector("input, select, textarea")) continue;
        const t = text(h);
        if (t && t !== label && !parts.includes(t)) parts.push(t);
      }
    }
    return parts.join(" · ").slice(0, 180);
  };
  const groupLabel = el => {
    const legend = el.closest("fieldset")?.querySelector("legend"); if (legend) return text(legend);
    const g = el.closest("[role=radiogroup],[role=group]");
    const root = el.getRootNode();
    const t = g && (g.getAttribute("aria-label") || byIds(root, g.getAttribute("aria-labelledby")));
    return t || nearLabel(el.closest("fieldset") || el.parentElement, el);
  };
  // Custom dropdowns (Select2, Chosen…) hide the real <select> and show their own box next to it.
  const proxyOf = el => {
    for (let a = el.parentElement, i = 0; a && i < 2; a = a.parentElement, i++) {
      const p = [...a.querySelectorAll("[role=combobox], .select2-selection, .chosen-single")].find(x => x !== el && vis(x));
      if (p) return p;
    }
    return null;
  };
  const isPlaceholderOpt = o => !o || o.value === "" || o.disabled || (o.index === 0 && PLACEHOLDER.test(o.text.trim()));
  const detectMask = (type, ph, hint) => {
    if (type === "date") return "YYYY-MM-DD";
    if (type === "month") return "YYYY-MM";
    if (/\b(yyyy|mm|dd)\b/i.test(ph)) return ph;
    const m = hint.match(/\b(?:yyyy[-/.]mm(?:[-/.]dd)?|dd[-/.]mm[-/.]yyyy|mm[-/.]dd[-/.]yyyy|mm[-/.]yyyy)\b/i);
    return m ? m[0] : "";
  };
  // Nearest preceding section heading (h2/h3/h4/role=heading) so repeated fields like "Start date" have context.
  const sectionOf = (el, label) => {
    const root = el.getRootNode();
    const heads = [...(root.querySelectorAll ? root.querySelectorAll("h1, h2, h3, h4, [role=heading]") : [])]
      .filter(h => !h.contains(el) && (h.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
    for (let i = heads.length - 1; i >= 0; i--) {
      const t = noStar(text(heads[i]));
      if (t && t.length <= 80 && t !== label) return t;
    }
    return "";
  };
  // Collect controls across document and any open shadow DOMs; process <select> first so proxies are tagged.
  const collected = [];
  const walk = root => {
    for (const el of root.querySelectorAll("select, input, textarea, [role=combobox], button[aria-haspopup=listbox], [role=radio], [contenteditable=true]"))
      collected.push(el);
    for (const host of root.querySelectorAll("*")) if (host.shadowRoot) walk(host.shadowRoot);
  };
  walk(document);
  const seen = new Set(), out = [], radios = {};
  for (const el of collected) {
    if (seen.has(el)) continue;
    seen.add(el);
    const tag = el.tagName;
    const role = (el.getAttribute("role") || "").toLowerCase();
    // Standalone ARIA radio (button/div with role="radio", not an <input>)
    if (role === "radio" && tag !== "INPUT") {
      if (!vis(el) || el.getAttribute("aria-disabled") === "true") continue;
      const grp = el.closest("[role=radiogroup],[role=group],fieldset") || el.parentElement;
      const gkey = "aria:" + (grp?.dataset.aaGrpKey || (grp && (grp.dataset.aaGrpKey = "g" + Math.random().toString(36).slice(2, 8))) || Math.random());
      const id = el.dataset.aaId || (el.dataset.aaId = "f" + Math.random().toString(36).slice(2, 9));
      const lbl = noStar(groupLabel(el));
      const g = radios[gkey] ||= { id, type: "aria-radio", label: lbl, section: sectionOf(el, lbl), options: [], value: "",
        required: el.getAttribute("aria-required") === "true" || grp?.getAttribute("aria-required") === "true",
        placeholder: "", hint: "", pattern: "", min: "", max: "", maxlength: 0, inputmode: "", mask: "", multi: false };
      const opt = text(el) || el.getAttribute("aria-label") || "";
      if (opt) { g.options.push(opt); if (el.getAttribute("aria-checked") === "true") g.value = opt; el.dataset.aaGroup = g.id; }
      continue;
    }
    // Standalone custom dropdown (<button aria-haspopup="listbox"> or <div role="combobox"> with no hidden <select>)
    if ((role === "combobox" || el.getAttribute("aria-haspopup") === "listbox") && tag !== "INPUT" && tag !== "SELECT") {
      if (el.dataset.aaProxy || !vis(el) || el.disabled || el.getAttribute("aria-disabled") === "true") continue;
      const id = el.dataset.aaId || (el.dataset.aaId = "f" + Math.random().toString(36).slice(2, 9));
      const root = el.getRootNode();
      const cur = text(el);
      const val = PLACEHOLDER.test(cur) ? "" : cur;
      const ctrlId = el.getAttribute("aria-controls") || el.getAttribute("aria-owns") || "";
      const lb = ctrlId && ((root.getElementById ? root.getElementById(ctrlId) : null) || document.getElementById(ctrlId));
      const opts = lb ? [...lb.querySelectorAll("[role=option]")].map(o => text(o)).filter(Boolean) : [];
      const lbl = labelOf(el).slice(0, 200);
      out.push({ id, type: "custom-select", label: lbl, section: sectionOf(el, lbl),
        required: el.getAttribute("aria-required") === "true",
        value: val, proxy: false, mask: "", placeholder: "", hint: hintOf(el, lbl), pattern: "", min: "", max: "",
        maxlength: 0, inputmode: "", multi: false, options: opts });
      continue;
    }
    // Rich-text contenteditable answer box
    if (el.getAttribute("contenteditable") === "true" && tag !== "INPUT" && tag !== "TEXTAREA") {
      if (!vis(el)) continue;
      const id = el.dataset.aaId || (el.dataset.aaId = "f" + Math.random().toString(36).slice(2, 9));
      const lbl = labelOf(el).slice(0, 200);
      out.push({ id, type: "contenteditable", label: lbl, section: sectionOf(el, lbl),
        required: el.getAttribute("aria-required") === "true",
        value: text(el), proxy: false, mask: "", placeholder: el.getAttribute("data-placeholder") || "",
        hint: hintOf(el, lbl), pattern: "", min: "", max: "", maxlength: 0, inputmode: "", multi: false, options: [] });
      continue;
    }
    let type = role === "combobox" && tag === "INPUT" ? "combobox" : (el.type || tag).toLowerCase();
    const isDropInput = type === "combobox" || el.getAttribute("aria-haspopup") === "listbox";
    if (["hidden", "submit", "button", "reset", "image", "search"].includes(type) || el.disabled || (el.readOnly && !isDropInput)) continue;
    let proxy = null;
    if (type === "select-one" && !vis(el)) {
      proxy = proxyOf(el); if (!proxy) continue;
      proxy.dataset.aaProxy = el.dataset.aaId || (el.dataset.aaId = "f" + Math.random().toString(36).slice(2, 9));
      // Options loaded as you type ("enter 3 or more characters") aren't in the <select> yet: type to search.
      if (![...el.options].some(o => !isPlaceholderOpt(o))) type = "search-select";
    } else if (type === "file") {
      // Usually hidden behind a styled button, so look at its box; one inside a closed dialog isn't on the page.
      if (!vis(el) && !vis(el.parentElement)) continue;
    } else if (!vis(el) && !([...(el.labels || [])].some(vis) && ["radio", "checkbox"].includes(type))) continue;
    // ^ styled radios and checkboxes (Bootstrap) hide the real input at opacity 0 and show their label instead
    const id = el.dataset.aaId || (el.dataset.aaId = "f" + Math.random().toString(36).slice(2, 9));
    if (type === "radio") {
      const lbl = noStar(groupLabel(el) || el.name);
      const g = radios[el.name || id] ||= { id, type, label: lbl, section: sectionOf(el, lbl), options: [], value: "",
        required: el.required || el.closest("[aria-required=true]") !== null,
        placeholder: "", hint: "", pattern: "", min: "", max: "", maxlength: 0, inputmode: "", mask: "", multi: false };
      g.options.push(labelOf(el)); if (el.checked) g.value = labelOf(el);
      if (el.required) g.required = true;
      el.dataset.aaGroup = g.id; continue;
    }
    // A custom dropdown's box often carries the question (aria-labelledby) when the hidden <select> has no label.
    const root = el.getRootNode();
    const byProxy = proxy && byIds(root, proxy.getAttribute("aria-labelledby"));
    const lbl = (byProxy && real(byProxy) ? noStar(byProxy) : labelOf(el)).slice(0, 200);
    const ph = (el.placeholder || "").trim().slice(0, 120);
    const hint = hintOf(el, lbl);
    const multi = type === "combobox" && (el.getAttribute("aria-multiselectable") === "true" || el.hasAttribute("multiple")
      || !!el.closest("[aria-multiselectable=true], [class*=multi-select], [class*=multiselect]"));
    let val = "";
    if (type === "checkbox") val = el.checked ? "yes" : "";
    else if (["file", "password"].includes(type)) val = "";
    else if (tag === "SELECT") { const so = el.selectedOptions[0]; val = isPlaceholderOpt(so) ? "" : so.text.trim(); }
    else if (type === "tel" && /^\s*\+?\d{0,4}\s*$/.test(el.value)) val = "";  // "+1" alone is a preset country code
    else if (type === "combobox" && !el.value) {
      const sv = el.closest("[class*=control],[class*=select]")?.querySelector("[class*=singleValue],[class*=single-value]");
      val = sv && real(text(sv)) ? text(sv) : "";
    } else val = el.value;
    out.push({ id, type, label: lbl, section: sectionOf(el, lbl),
      required: el.required || [el, proxy].some(x => x?.getAttribute("aria-required") === "true"),
      value: val, proxy: !!proxy, placeholder: ph, hint, multi,
      pattern: el.getAttribute("pattern") || "", min: el.getAttribute("min") || "", max: el.getAttribute("max") || "",
      maxlength: el.maxLength > 0 && el.maxLength < 100000 ? el.maxLength : 0,
      inputmode: el.getAttribute("inputmode") || "",
      mask: detectMask(type, ph, hint),
      options: tag === "SELECT" ? [...el.options].filter(o => !isPlaceholderOpt(o)).map(o => o.text.trim()) : [] });
  }
  return out.concat(Object.values(radios));
}"""


def _norm(s: str) -> str:
    s = re.sub(r"['’]s\b", "", (s or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _is_negated(o: str, v: str) -> bool:
    return bool(re.match(r"^(?:non|not)\s+", o)) and not re.match(r"^(?:non|not)\s+", v)


def pick_option(value: str, options: list[str]) -> int | None:
    """Index of the option that matches value: exact -> synonym -> option contains value -> longest value contains option."""
    v = _norm(value)
    if not v:
        return None
    norm = [_norm(o) for o in options]
    # 1. Exact match
    for i, o in enumerate(norm):
        if o == v:
            return i
    # 2. Exact synonym match (e.g. "Master's" <-> "Master of Science", "06" <-> "June", "BE" <-> "Belgium")
    syns = _SYN_MAP.get(v)
    if syns:
        for i, o in enumerate(norm):
            if o in syns:
                return i
    # 3. Option contains value as whole words ("Yes" -> "Yes, I am", never "Belgium" -> "Non-Belgium")
    for i, o in enumerate(norm):
        if o and not _is_negated(o, v) and f" {v} " in f" {o} ":
            return i
    # 4. Value contains option as whole words (prefer the longest option so "Computer Science" beats "Science")
    best = None
    for i, o in enumerate(norm):
        if o and len(o) >= 2 and not _is_negated(o, v) and f" {o} " in f" {v} ":
            if best is None or len(o) > len(norm[best]):
                best = i
    if best is not None:
        return best
    # 5. Synonym word containment (e.g. "Master's" -> "Master of Science (MSc)")
    if syns:
        for i, o in enumerate(norm):
            if o and not _is_negated(o, v) and any(len(s) >= 3 and f" {s} " in f" {o} " for s in syns):
                return i
    return None


def _add_date_parts(values: dict[str, str], prefix: str, raw: str) -> None:
    parsed = _parse_date(raw)
    if not parsed:
        return
    y, mo, _ = parsed
    values[f"{prefix}_year"] = y
    if mo:
        values[f"{prefix}_month"] = MONTH_NAMES[int(mo) - 1]


def profile_values(profile: dict, answers: dict) -> dict[str, str]:
    """Everything a form can be filled with, by key: profile fields, numbered list entries, saved answers."""
    skip = {"search_interests", "search_location", "education", "experience", "mail_checked_at"}
    values = {k: v for k, v in profile.items() if k not in skip and isinstance(v, str) and v.strip()}
    for k in ("earliest_start", "latest_end"):
        if values.get(k):
            _add_date_parts(values, k, values[k])
    for name in ("education", "experience"):
        try:
            items = json.loads(profile.get(name) or "[]")
        except ValueError:
            items = []
        for i, entry in enumerate(items):
            values.update({f"{name}.{i}.{k}": v for k, v in entry.items() if v})
            for dk in ("start", "end"):
                if entry.get(dk):
                    _add_date_parts(values, f"{name}.{i}.{dk}", entry[dk])
    full = f"{values.get('first_name', '')} {values.get('last_name', '')}".strip()
    if full:
        values["full_name"] = full
    if values.get("phone"):
        values["phone_full"] = f"{values.get('phone_code', '')} {values['phone']}".strip()
    values.update({f"answer: {q}": a for q, a in answers.items() if a})
    return values


# ---------- Browser (runs on the worker thread) ----------

# "chrome" is your installed Google Chrome (sites trust it most); "chromium" is Playwright's bundled browser.
BROWSER_CHANNEL = os.getenv("AUTOAPPLY_BROWSER", "chrome").strip().lower() or "chrome"
OFFSCREEN = (-32000, 0)  # the window is real (sites block headless Chrome) but parked out of sight; the app streams it
CHROME_ARGS = [
    f"--window-position={OFFSCREEN[0]},{OFFSCREEN[1]}", "--window-size=1280,900",
    # Keep painting while out of sight, or the stream freezes.
    "--disable-features=CalculateNativeWinOcclusion", "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding", "--disable-background-timer-throttling",
]


def _context():
    if _state["ctx"] is None:
        from playwright.sync_api import sync_playwright
        if _state["pw"] is None:
            _state["pw"] = sync_playwright().start()
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        launch = lambda channel: _state["pw"].chromium.launch_persistent_context(
            str(PROFILE_DIR), channel=None if channel == "chromium" else channel, headless=False, no_viewport=True, args=CHROME_ARGS)
        try:
            ctx = launch(BROWSER_CHANNEL)
        except Exception as e:
            # No Google Chrome installed: use Playwright's own Chromium (`python -m playwright install chromium`).
            if BROWSER_CHANNEL != "chrome" or "is not found" not in str(e):
                raise
            ctx = launch("chromium")
        ctx.on("close", lambda _: _state.update(ctx=None, page=None))  # you closed the window
        _state["ctx"] = ctx
    return _state["ctx"]


def _track(page) -> None:
    """Follow the tab we opened, and any tab it opens ("Apply" buttons often do); not tabs Chrome opens itself."""
    _state["page"] = page
    page.on("popup", _track)
    # With a listener, Chrome's own file dialog (which would open off-screen) is replaced by the app's.
    page.on("filechooser", lambda chooser: _bump(chooser=chooser, file={"multiple": chooser.is_multiple()}))


def _current_page():
    page = _state["page"]
    if page is not None and not page.is_closed():
        return page
    pages = [p for p in _context().pages if not p.is_closed()]
    page = pages[-1] if pages else _context().new_page()
    _track(page)
    return page


def _open(url: str) -> None:
    blank = [p for p in _context().pages if not p.is_closed() and p.url == "about:blank"]
    page = blank[0] if blank else _context().new_page()
    _track(page)
    page.goto(url, wait_until="domcontentloaded")
    page.bring_to_front()


def _extract() -> list[dict]:
    page = _current_page()
    fields = []
    for i, frame in enumerate(page.frames):
        try:
            found = frame.evaluate(EXTRACT_JS)
        except Exception:  # detached or still-loading frame: skip it, the rest of the page still fills
            continue
        fields += [{**f, "frame": i} for f in found]
    _state["fields"] = {f["id"]: f for f in fields}
    return fields


SET_SELECT_JS = """([sel, label]) => {
  const el = document.querySelector(sel);
  const o = [...el.options].find(o => o.value !== "" && o.text.trim() === label)
    || [...el.options].find(o => o.text.trim() === label);
  if (!o) throw new Error("option not found");
  const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
  if (setter) setter.call(el, o.value); else el.value = o.value;
  for (const t of ["input", "change"]) el.dispatchEvent(new Event(t, { bubbles: true }));
  if (window.jQuery) window.jQuery(el).trigger("change");
}"""
# The open list of a custom dropdown: tags each visible option with data-aa-opt and returns their texts.
LISTED_JS = """() => {
  document.querySelectorAll("[data-aa-opt]").forEach(o => o.removeAttribute("data-aa-opt"));
  const items = [...document.querySelectorAll(
    "[role=option], [role=treeitem], [role=menuitem], [role=listbox] li, " +
    "[data-automation-id=promptOption], .select2-results__option, .chosen-results li"
  )].filter(o => o.getBoundingClientRect().height > 0 && o.getAttribute("aria-disabled") !== "true"
      && !/message|loading|no-results/.test(o.className));  // "Searching…", "No results found"
  items.forEach((o, i) => o.setAttribute("data-aa-opt", i));
  return items.map(o => (o.innerText || o.textContent).replace(/\\s+/g, " ").trim());
}"""


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def _phone_matches(actual: str, expected: str) -> bool:
    """True if actual phone digits match expected, or match its national suffix (widget moved country code to a badge)."""
    a, e = _digits(actual), _digits(expected)
    if not a or not e:
        return False
    if a == e:
        return True
    # E.g. expected "+32 470 11 22 33" -> "32470112233", widget kept national "470112233" or "0470112233"
    return len(a) >= 7 and (e.endswith(a) or e.endswith(a.lstrip("0")))


def _click_listed(frame, value: str, required: bool, f: dict | None = None) -> None:
    """Click the option of the open dropdown list that matches value; keep polling until a match arrives."""
    options = []
    matched = None
    for _ in range(10):
        frame.wait_for_timeout(300)
        options = frame.evaluate(LISTED_JS)
        matched = pick_option(value, options)
        if matched is not None:
            break
    if matched is not None:
        frame.click(f'[data-aa-opt="{matched}"]', timeout=3000)
    elif options or required:  # a list without our value: ask you rather than pick something else
        if f is not None and options and not f.get("options"):
            f["options"] = options  # surface live options in the questions bar so the user gets a dropdown
        frame.page.keyboard.press("Escape")
        raise ValueError("no matching option")


def _scroll_center(locator) -> None:
    """Scroll target to viewport center so sticky headers or GDPR footers don't intercept clicks."""
    try:
        locator.evaluate("e => e.scrollIntoView({block: 'center', inline: 'nearest'})")
    except Exception:
        pass


def _blur_and_check(frame, sel: str, allow_single_value: bool = False) -> None:
    """Dispatch blur and verify the widget did not silently wipe its value (common on React/Workday)."""
    ok = frame.evaluate("""([sel, allowSv]) => {
      const el = document.querySelector(sel);
      if (!el) return true;
      el.blur?.();
      if ((el.value || "").trim()) return true;
      if (allowSv) {
        const box = el.closest("[class*=control],[class*=select],[class*=multi],[role=combobox]") || el.parentElement;
        if (box?.querySelector("[class*=singleValue],[class*=single-value],[class*=multiValue],[class*=tag],[class*=chip]")) return true;
      }
      return false;
    }""", [sel, allow_single_value])
    if not ok:
        raise ValueError("value cleared after blur")


def _failure_reason(exc: Exception) -> str:
    msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    low = msg.lower()
    if "intercepts pointer events" in low:
        return "Blocked by an overlay or cookie banner — dismiss it on the page"
    if "no matching option" in low:
        return "No matching option in the dropdown"
    if "value cleared after blur" in low:
        return "Field cleared its value after blur — fill it on the page"
    if "phone field changed" in low:
        return "Phone widget reformatted the number — check it on the page"
    if "timeout" in low:
        return "Field did not respond in time"
    return msg[:140]


def _peek_custom_options(fields: list[dict]) -> None:
    """For portal-mounted custom dropdowns with no DOM options yet, click to read live options, then Escape."""
    page = _current_page()
    peeked = 0
    for f in fields:
        if f["type"] != "custom-select" or f.get("value") or f.get("options") or peeked >= 8:
            continue
        frame = _find_frame(page, f)
        sel = f'[data-aa-id="{f["id"]}"]'
        try:
            _scroll_center(frame.locator(sel))
            frame.click(sel, timeout=2000)
            for _ in range(4):
                frame.wait_for_timeout(150)
                opts = frame.evaluate(LISTED_JS)
                if opts:
                    f["options"] = opts
                    break
            frame.page.keyboard.press("Escape")
            frame.wait_for_timeout(100)
            peeked += 1
        except Exception:
            try:
                frame.page.keyboard.press("Escape")
            except Exception:
                pass


def _fill_one(frame, f: dict, value: str) -> None:
    sel = f'[data-aa-id="{f["id"]}"]'
    typ = f["type"]
    if typ in CHOICE_TYPES:
        i = pick_option(value, f["options"])
        if i is None:
            raise ValueError("no matching option")
        if typ == "radio":
            loc = frame.locator(f'[data-aa-group="{f["id"]}"]').nth(i)
            _scroll_center(loc)
            loc.check(force=True, timeout=3000)
        elif typ == "aria-radio":
            loc = frame.locator(f'[data-aa-group="{f["id"]}"]').nth(i)
            _scroll_center(loc)
            loc.click(timeout=3000)
        elif f.get("proxy"):  # hidden behind a custom dropdown: set it directly; fallback to clicking proxy if needed
            frame.evaluate(SET_SELECT_JS, [sel, f["options"][i]])
            if not frame.eval_on_selector(sel, "e => e.value"):
                _scroll_center(frame.locator(f'[data-aa-proxy="{f["id"]}"]'))
                frame.click(f'[data-aa-proxy="{f["id"]}"]', timeout=3000)
                _click_listed(frame, f["options"][i], required=True, f=f)
        else:
            _scroll_center(frame.locator(sel))
            frame.select_option(sel, label=f["options"][i], timeout=3000)
    elif typ == "custom-select":  # Workday/Radix/MUI button dropdown: click to open, then pick matching option
        loc = frame.locator(sel)
        _scroll_center(loc)
        loc.click(timeout=3000)
        _click_listed(frame, value, required=True, f=f)
    elif typ == "checkbox":
        _scroll_center(frame.locator(sel))
        frame.set_checked(sel, value.strip().lower() in YES, timeout=3000)
    elif typ == "search-select":  # options load as you type: open it, type, click the match
        loc = frame.locator(f'[data-aa-proxy="{f["id"]}"]')
        _scroll_center(loc)
        loc.click(timeout=3000)
        frame.wait_for_timeout(200)
        frame.page.keyboard.type(value, delay=30)  # into the search box the dropdown just focused
        _click_listed(frame, value, required=True, f=f)
    elif typ == "combobox":  # react-select, Workday: type sequentially to trigger search, click match, verify
        box = frame.locator(sel)
        _scroll_center(box)
        if f.get("multi") and "," in value:
            tags = [t.strip() for t in value.split(",") if t.strip()]
            added = 0
            for tag in tags[:10]:
                box.click(timeout=3000)
                box.press("Control+A")
                box.press("Delete")
                box.press_sequentially(tag, delay=20, timeout=5000)
                try:
                    _click_listed(frame, tag, required=False, f=f)
                    added += 1
                except ValueError:
                    frame.page.keyboard.press("Escape")
            if not added:
                raise ValueError("no matching option")
        else:
            val = format_value(value, f)
            box.click(timeout=3000)
            box.press("Control+A")
            box.press("Delete")
            box.press_sequentially(val, delay=20, timeout=5000)
            _click_listed(frame, val, required=False, f=f)
            _blur_and_check(frame, sel, allow_single_value=True)
    elif typ == "contenteditable":
        box = frame.locator(sel)
        _scroll_center(box)
        box.click(timeout=3000)
        box.press("Control+A")
        box.press("Delete")
        frame.page.keyboard.insert_text(format_value(value, f))
    elif typ == "tel":
        # Phone widgets reformat and pick the country flag as you type, and often start with "+1": clear, then type.
        val = format_value(value, f)
        box = frame.locator(sel)
        _scroll_center(box)
        box.click(timeout=3000)
        box.press("Control+A")
        box.press("Delete")
        box.press_sequentially(val, delay=20, timeout=5000)
        if not _phone_matches(box.input_value(), val):
            box.fill(val, timeout=3000)
            if not _phone_matches(box.input_value(), val):
                raise ValueError("the phone field changed the number")
    else:
        val = format_value(value, f)
        loc = frame.locator(sel)
        _scroll_center(loc)
        loc.fill(val, timeout=3000)
        if val.strip():
            _blur_and_check(frame, sel)


def to_mask(value: str, mask: str) -> str:
    """Write a date the way the field's placeholder asks ("June 2028" or "06/2028" into "YYYY-MM" gives "2028-06").
    Anything it can't read, or a mask that needs a day the value lacks, is left as it is."""
    if not mask:
        return value
    parsed = _parse_date(value)
    if not parsed:
        return value
    y, mo, d = parsed
    if (re.search(r"mm", mask, re.I) and not mo) or (re.search(r"dd", mask, re.I) and not d):
        return value
    out = re.sub(r"yyyy", y, mask, flags=re.I)
    out = re.sub(r"mm", (mo or "").zfill(2), out, flags=re.I)
    return re.sub(r"dd", (d or "").zfill(2), out, flags=re.I)


def _find_frame(page, f: dict):
    """Locate the frame owning `f` even if ad/tracker iframes shifted page.frames indices since extract."""
    idx = f.get("frame", 0)
    sel = f'[data-aa-id="{f["id"]}"]'
    if 0 <= idx < len(page.frames):
        fr = page.frames[idx]
        try:
            if fr.locator(sel).count() > 0 or fr.locator(f'[data-aa-group="{f["id"]}"]').count() > 0:
                return fr
        except Exception:
            pass
    for fr in page.frames:
        try:
            if fr.locator(sel).count() > 0 or fr.locator(f'[data-aa-group="{f["id"]}"]').count() > 0:
                return fr
        except Exception:
            continue
    return page.frames[idx] if 0 <= idx < len(page.frames) else page.main_frame


def _fill(items: list[tuple[dict, str]]) -> dict[str, str]:
    page = _current_page()
    failed: dict[str, str] = {}
    for f, value in items:
        if f["type"] in ("password", "file"):  # passwords are always yours; files need a PDF we can't build
            continue
        frame = _find_frame(page, f)
        try:
            _fill_one(frame, f, value)
        except Exception as e:
            failed[f["id"]] = _failure_reason(e)
    return failed


def _on_worker(fn, *args):
    return _worker.submit(fn, *args).result()


# ---------- Live stream of the tab (runs on the worker thread) ----------

PUMP_MS = 30  # Playwright only handles browser events while it is busy, so the stream keeps it waiting in short steps
# Keys forwarded by name; printable characters arrive as text instead (any keyboard layout, accents included).
NAMED_KEYS = {"Backspace", "Tab", "Enter", "Escape", "Delete", "Insert", "Home", "End", "PageUp", "PageDown",
              "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Shift", "Control", "Alt", "Meta", " "}
SELECT_AT_JS = """([x, y]) => {
  document.querySelector("[data-aa-select]")?.removeAttribute("data-aa-select");
  const el = document.elementFromPoint(x, y)?.closest("select");
  if (!el || el.multiple || el.disabled) return null;
  el.setAttribute("data-aa-select", "");
  return { options: [...el.options].map(o => o.text.trim()), selected: el.selectedIndex };
}"""


def _bump(**changes) -> None:
    _stream.update(changes, version=_stream["version"] + 1)


def _attach() -> None:
    """Screencast the tab being applied in; again when it changes (an Apply button opened a new tab)."""
    page = _current_page()
    if _stream["page"] is page and _stream["cdp"] is not None:
        return
    _detach()
    if _stream["size"]:
        page.set_viewport_size(_stream["size"])
    cdp = page.context.new_cdp_session(page)

    def on_frame(p):  # Chrome sends a frame only when the page repaints, and waits for the ack before the next
        _bump(frame=p["data"], meta=p["metadata"])
        try:
            cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]})
        except Exception:
            pass

    cdp.on("Page.screencastFrame", on_frame)
    cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 75})
    _bump(page=page, cdp=cdp, url=page.url, select=None)


def _detach() -> None:
    cdp, _stream["cdp"], _stream["page"] = _stream["cdp"], None, None
    if cdp is not None:
        try:
            cdp.send("Page.stopScreencast")
            cdp.detach()
        except Exception:  # the tab is already gone
            pass


def _pump() -> None:
    if not _stream["on"] or _state["ctx"] is None:
        _detach()
        _stream["pumping"] = False
        return
    try:
        _attach()
        page = _stream["page"]
        page.wait_for_timeout(PUMP_MS)  # frames, popups and file choosers are handled during this wait
        if page.url != _stream.get("url"):
            _bump(url=page.url)
    except Exception:  # tab closed or mid-navigation: attach again next round
        _detach()
        time.sleep(PUMP_MS / 1000)
    _worker.submit(_pump)  # queued behind any fill or click, so those never wait more than one step


def _start(size: dict) -> None:
    _stream["on"] = True
    _resize(size)
    if not _stream.get("pumping"):
        _stream["pumping"] = True
        _worker.submit(_pump)


def _resize(size: dict) -> None:
    _stream["size"] = size
    if _stream["page"] is not None:
        _stream["page"].set_viewport_size(size)


def _input(events: list[dict]) -> dict:
    page = _stream["page"] or _current_page()
    out = {}
    for e in events:
        kind, typ = e.get("kind"), e.get("type")
        if kind in ("mouse", "wheel"):
            x, y = float(e.get("x", 0)), float(e.get("y", 0))
            page.mouse.move(x, y)
            if kind == "wheel":
                page.mouse.wheel(float(e.get("dx", 0)), float(e.get("dy", 0)))
                continue
            button, count = e.get("button", "left"), int(e.get("count", 1))
            if typ == "down" and button == "left":
                picked = page.evaluate(SELECT_AT_JS, [x, y])
                if picked:  # Chrome's dropdown list is its own window the stream can't show: the app draws it
                    out["select"] = picked
                    _stream["skip_up"] = True
                    continue
            if typ == "down":
                page.mouse.down(button=button, click_count=count)
            elif typ == "up":
                if _stream.pop("skip_up", False):
                    continue
                page.mouse.up(button=button, click_count=count)
        elif kind == "text":
            page.keyboard.insert_text(str(e.get("text", "")))
        elif kind == "key":
            key, text = str(e.get("key", "")), e.get("text")
            try:
                if typ == "down" and text:
                    page.keyboard.type(str(text))
                elif key in NAMED_KEYS or len(key) == 1:  # single characters here are shortcuts like Ctrl+A
                    (page.keyboard.down if typ == "down" else page.keyboard.up)(key)
            except Exception:  # a key Playwright doesn't know: skip it rather than stop the rest
                pass
    return out


def _choose(index) -> None:
    page = _stream["page"] or _current_page()
    if index is not None:
        page.select_option("[data-aa-select]", index=int(index), timeout=3000)


def _give_files(files: list[dict]) -> None:
    chooser = _stream["chooser"]
    _bump(chooser=None, file=None)
    if chooser is not None and files:
        chooser.set_files(files)


def _show_window(show: bool) -> None:
    """Bring the real Chrome window on screen, for anything the stream can't do; or park it again."""
    page = _stream["page"] or _current_page()
    cdp = page.context.new_cdp_session(page)
    try:
        window = cdp.send("Browser.getWindowForTarget")["windowId"]
        cdp.send("Browser.setWindowBounds", {"windowId": window, "bounds": {"windowState": "normal"}})
        left, top = (80, 60) if show else OFFSCREEN
        cdp.send("Browser.setWindowBounds", {"windowId": window, "bounds": {"left": left, "top": top}})
    finally:
        cdp.detach()
    if show:
        page.bring_to_front()
    _bump(shown=show)


def _navigate(action: str) -> None:
    page = _stream["page"] or _current_page()
    {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[action](wait_until="commit", timeout=10000)


# ---------- API used by main ----------

def open_url(url: str) -> None:
    _on_worker(_open, url)


CASCADE_TYPES = {"select-one", "radio", "aria-radio", "custom-select", "combobox", "search-select"}


def _public(f: dict, known: str = "", reason: str = "") -> dict:
    out = {k: f[k] for k in ("id", "type", "label", "required")}
    opts = f.get("options") or []
    out["options"] = shortlist_options(opts, known) if known and len(opts) > 60 else opts
    if f.get("section"):
        out["section"] = f["section"]
    if fmt := detect_format(f):
        out["format"] = fmt
    if f.get("placeholder"):
        out["placeholder"] = f["placeholder"]
    if f.get("hint"):
        out["hint"] = f["hint"]
    if reason:
        out["reason"] = reason
    return out


def _answer_from_cv(questions: list[dict], plan: list, fields: list[dict], known: str, job: dict):
    """Move questions settled by your CV/facts/saved answers into the plan, respecting detected format and options.
    Checkboxes stay yours: they are usually consent."""
    candidates = [f for f in questions if f["type"] != "checkbox"]
    if not known or not candidates:
        return questions, []
    # What is chosen elsewhere on the form, for "if you selected Other above…" questions.
    chosen = [(f["label"], f["value"]) for f in fields if f["type"] in CHOICE_TYPES and f["value"]]
    chosen += [(f["label"], v) for f, v in plan if f["type"] in CHOICE_TYPES]
    found = llm.answer_from_cv([_public(f, known) for f in candidates], known, job,
                               "\n".join(f"{label}: {v}" for label, v in chosen), date.today().isoformat())
    still, answered = [], []
    for f in questions:
        answer, why = found.get(f["id"], ("", ""))
        formatted = format_value(answer, f) if answer else ""
        if formatted and f in candidates and fits(f, formatted):
            plan.append((f, formatted))
            answered.append({"id": f["id"], "label": f["label"], "answer": formatted, "why": why})
        else:
            still.append(f)
    return still, answered


def _plan_and_fill(fields: list[dict], target_empty: list[dict], job: dict, values: dict[str, str],
                   known: str) -> tuple[int, list[dict], list[dict], dict[str, str], bool]:
    """Map, answer from CV, and fill `target_empty` fields; returns (filled_count, answered, questions, failed_map, cascaded)."""
    askable = [f for f in target_empty if f["type"] not in ("file", "password")]
    mappable = [f for f in askable if f["type"] != "checkbox"]
    mappable_for_llm = [_public(f) for f in mappable]
    keys = llm.map_fields(mappable_for_llm, list(values), job) if mappable and values else {}
    plan, questions = [], []
    for f in askable:
        key = "" if f["type"] == "checkbox" else keys.get(f["id"], "")
        raw_value = "" if key in ADDRESS_KEYS and PREFERENCE.search(f["label"]) else values.get(key, "")
        value = format_value(raw_value, f) if raw_value else ""
        if value and fits(f, value):
            plan.append((f, value))
        else:
            questions.append(f)
    questions, answered = _answer_from_cv(questions, plan, fields, known, job)
    # A date or value already typed in the wrong format ("06/2028" where the page wants "YYYY-MM") is rewritten as asked.
    if target_empty is None or len(target_empty) == len([f for f in fields if not f["value"]]):
        for f in fields:
            if f["value"]:
                reformatted = format_value(f["value"], f)
                if reformatted != f["value"] and fits(f, reformatted):
                    plan.append((f, reformatted))
    raw_failed = _on_worker(_fill, plan) if plan else {}
    failed_map = raw_failed if isinstance(raw_failed, dict) else {fid: "" for fid in raw_failed}
    questions += [f for f, _ in plan if f["id"] in failed_map]
    cascaded = any(f["type"] in CASCADE_TYPES and f["id"] not in failed_map for f, _ in plan)
    return (
        len(plan) - len(failed_map),
        [a for a in answered if a["id"] not in failed_map],
        questions,
        failed_map,
        cascaded,
    )


def fill_page(job: dict, values: dict[str, str], known: str = "") -> dict:
    """Fill every empty field we have a value for (formatted to match the field's expected format/options),
    or that your CV and facts (`known`) answer; runs a second pass if selecting a dropdown reveals new fields."""
    fields = _on_worker(_extract)
    if any(f["type"] == "custom-select" and not f["value"] and not f.get("options") for f in fields):
        _on_worker(_peek_custom_options, fields)
    empty = [f for f in fields if not f["value"]]
    filled, answered, questions, failed_map, cascaded = _plan_and_fill(fields, empty, job, values, known)

    # Pass 2: if a dropdown/radio changed the form (e.g. Country -> State/Province or Yes -> follow-up), fill new fields.
    if cascaded:
        seen_ids = {f["id"] for f in fields}
        empty_opt_ids = {f["id"] for f in fields if f["type"] == "select-one" and not f.get("options")}
        time.sleep(0.45)
        fields2 = _on_worker(_extract)
        newly_ready = [
            f for f in fields2
            if not f["value"] and (f["id"] not in seen_ids or (f["id"] in empty_opt_ids and f.get("options")))
        ]
        if newly_ready:
            if any(f["type"] == "custom-select" and not f.get("options") for f in newly_ready):
                _on_worker(_peek_custom_options, newly_ready)
            f2, a2, q2, fail2, _ = _plan_and_fill(fields2, newly_ready, job, values, known)
            filled += f2
            answered += a2
            failed_map.update(fail2)
            # Replace any previously empty-option question with Pass 2's outcome
            replaced = {f["id"] for f in newly_ready}
            questions = [q for q in questions if q["id"] not in replaced] + q2
            fields = fields2
            empty = [f for f in fields if not f["value"]]

    questions.sort(key=lambda f: not f["required"])
    return {
        "fields": len(fields),
        "filled": filled,
        "answered": answered,
        "questions": [_public(f, reason=failed_map.get(f["id"], "")) for f in questions],
        "files": [f["label"] for f in empty if f["type"] == "file"],
        "passwords": sum(f["type"] == "password" for f in fields),
        "failed_reasons": {k: v for k, v in failed_map.items() if v},
    }


def form_snapshot() -> dict:
    """Sanitized DOM structure of the current form (zero personal values) for debugging broken sites."""
    def _snap():
        fields = _extract()
        if any(f["type"] == "custom-select" and not f["value"] and not f.get("options") for f in fields):
            _peek_custom_options(fields)
        page = _current_page()
        return {
            "url": page.url,
            "fields": [
                {
                    "type": f["type"],
                    "section": f.get("section", ""),
                    "label": f["label"],
                    "required": f["required"],
                    "format": detect_format(f),
                    "placeholder": f.get("placeholder", ""),
                    "hint": f.get("hint", ""),
                    "pattern": f.get("pattern", ""),
                    "min": f.get("min", ""),
                    "max": f.get("max", ""),
                    "maxlength": f.get("maxlength", 0),
                    "proxy": f.get("proxy", False),
                    "multi": f.get("multi", False),
                    "options": f.get("options", [])[:80],
                    "has_value": bool(f.get("value")),
                }
                for f in fields
            ],
        }
    return _on_worker(_snap)


def stream_start(width: int, height: int) -> None:
    """Show the tab in the app at this size (also used when the app's view is resized)."""
    _on_worker(_start, {"width": max(320, min(int(width), 2560)), "height": max(240, min(int(height), 1600))})


def stream_stop() -> None:
    _stream["on"] = False  # the pump stops and detaches on its next step


def stream_snapshot() -> dict:
    """What the app shows: the latest frame, the page address, and any dropdown or file request waiting."""
    s = _stream
    return {"version": s["version"], "on": s["on"], "frame": s["frame"], "meta": s["meta"], "url": s.get("url", ""),
            "file": s.get("file"), "shown": s["shown"]}


def stream_input(events: list[dict]) -> dict:
    return _on_worker(_input, events)


def stream_choose(index) -> None:
    _on_worker(_choose, index)


def stream_files(files: list[dict]) -> None:
    _on_worker(_give_files, files)


def stream_window(show: bool) -> None:
    _on_worker(_show_window, show)


def stream_navigate(action: str) -> None:
    _on_worker(_navigate, action)


def field_type(field_id: str) -> str:
    return _state["fields"].get(field_id, {}).get("type", "")


def fill_answers(items: list[tuple[str, str]]) -> list[str]:
    """Fill fields you answered, by the ids from the last fill_page. Returns ids that failed."""
    plan = [(_state["fields"][i], v) for i, v in items if i in _state["fields"]]
    res = _on_worker(_fill, plan) if plan else {}
    failed = list(res) if isinstance(res, dict) else list(res)
    return failed + [i for i, _ in items if i not in _state["fields"]]
