"""CV files: one .tex, or a .zip with the .tex and the files it uses (icons, images)."""
import difflib
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

MAX_FILES = 200
MAX_UNZIPPED = 30_000_000  # stops zip bombs: ZipFile never reads past each file's declared size
PREFERRED = ("main", "cv", "resume")
JUNK = (".aux", ".log", ".out", ".fls", ".fdb_latexmk", ".synctex.gz", ".toc", ".DS_Store")


def read_zip(content: bytes) -> tuple[str, dict[str, bytes]]:
    """Return the main .tex text and the other files, by path relative to the main .tex's folder."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise ValueError("Not a valid .zip file.")
    infos = [i for i in zf.infolist()
             if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not i.filename.endswith(JUNK)]
    if len(infos) > MAX_FILES:
        raise ValueError(f"The zip has more than {MAX_FILES} files.")
    if sum(i.file_size for i in infos) > MAX_UNZIPPED:
        raise ValueError("The unzipped files are larger than 30 MB.")
    files = {}
    for i in infos:
        p = PurePosixPath(i.filename.replace("\\", "/"))
        # Refuse paths that would land outside the CV folder ("../", "/etc", "C:x" on Windows).
        if p.is_absolute() or ".." in p.parts or any(":" in part for part in p.parts):
            raise ValueError(f"Unsafe path in the zip: {i.filename}")
        files[p] = zf.read(i)

    mains = [p for p, data in files.items() if p.suffix.lower() == ".tex" and b"\\documentclass" in data]
    if not mains:
        raise ValueError("No .tex file with \\documentclass in the zip.")
    if len(mains) > 1:
        named = [p for p in mains if p.stem.lower() in PREFERRED]
        if len(named) != 1:
            raise ValueError(f"Several CVs in the zip ({', '.join(map(str, mains))}). Keep one, or name it main.tex.")
        mains = named
    main = mains[0]
    try:
        text = files.pop(main).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{main} must be UTF-8 text.")
    # shortcut: files outside the main .tex's folder are dropped; keep the CV at the top of its own folder
    # shortcut: tailoring only sees the main .tex, not files it \input's; inline them if you split your CV
    return text, {str(p.relative_to(main.parent)): data for p, data in files.items() if p.is_relative_to(main.parent)}


def save_assets(folder: Path, assets: dict[str, bytes]) -> None:
    """Replace the CV's files with these (paths already checked by read_zip)."""
    for old in sorted(folder.rglob("*"), reverse=True) if folder.exists() else []:
        old.unlink() if old.is_file() else old.rmdir()
    for rel, data in assets.items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def asset_files(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()] if folder.exists() else []


WORD = re.compile(r"[A-Za-z][A-Za-z+#-]{2,}")


def plain(line: str) -> str:
    """LaTeX line -> readable text: drop commands, their [options], braces and table/math marks."""
    text = re.sub(r"\\([%$#_])", r"\1", line)  # escaped symbols: 76.5\% -> 76.5%
    text = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", " ", text)
    text = re.sub(r"[{}|&~]|\$(?!\d)|\\", " ", text)  # braces, table/math marks, leftover \& \\ "\ " spacing
    return re.sub(r"\s+", " ", text).strip()


def _body_lines(tex: str) -> list[str]:
    body = tex.split(r"\begin{document}", 1)[-1]
    return [line.strip() for line in body.splitlines() if line.strip() and not line.strip().startswith("%")]


BEGIN = r"\begin{document}"
URL = re.compile(r"https?://[^\s{}]+")
NUMBER = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)?(?!\d|pt\b|em\b|ex\b|cm\b|mm\b|in\b)")  # 15K, 4.3, not sizes like 2pt
EMAIL = re.compile(r"\S+@\S+\.\w+")


def keep_preamble(original: str, tailored: str) -> str:
    """Put the original preamble back, so the tailored CV compiles exactly like yours."""
    if BEGIN not in original or BEGIN not in tailored:
        return tailored
    return original.split(BEGIN, 1)[0] + BEGIN + tailored.split(BEGIN, 1)[1]


def problems(original: str, tailored: str) -> list[str]:
    """Hard signs the tailoring made something up or broke the LaTeX. Empty when it looks safe."""
    out = []
    if links := sorted(set(URL.findall(tailored)) - set(URL.findall(original))):
        out.append("new links " + ", ".join(links))
    body = "\n".join(_body_lines(tailored))  # commented-out lines don't print
    if numbers := sorted(set(NUMBER.findall(plain(body))) - set(NUMBER.findall(plain(original)))):
        out.append("new numbers " + ", ".join(numbers))
    unescaped = re.sub(r"\\[{}]", "", tailored)
    if unescaped.count("{") != unescaped.count("}"):
        out.append("unbalanced braces")
    return out


def text(tex: str) -> str:
    """The CV as plain text for the model, without the contact header (name, phone, links) or email addresses."""
    body = tex.split(BEGIN, 1)[-1].split(r"\end{document}", 1)[0]
    if r"\section" in body:
        body = body[body.index(r"\section"):]
    lines = _body_lines(body)
    return "\n".join(filter(None, (plain(EMAIL.sub("", x)) for x in lines)))


def moved(original: str, tailored: str) -> list[str]:
    """First readable line of each block the tailoring moved (a section, a project, a bullet)."""
    a, b = _body_lines(original), _body_lines(tailored)
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    stay = {j + k for _, j, n in matcher.get_matching_blocks() for k in range(n)}
    kept, out, in_block = set(a), [], False
    for j, line in enumerate(b):
        is_moved = j not in stay and line in kept
        if is_moved and not in_block:
            out.append("")
        if is_moved and not out[-1]:
            out[-1] = " ".join(URL.sub("", plain(line)).split())  # structural lines (list starts/ends) read as empty: take the next one
        in_block = is_moved
    return [x for x in out if x]


def changes(original: str, tailored: str) -> list[dict]:
    """Lines the tailoring added/reworded or removed (moved lines are skipped), with words not in the original CV."""
    a, b = _body_lines(original), _body_lines(tailored)
    vocab = {w.lower() for w in WORD.findall(plain(original))}
    kept_a, kept_b = {plain(x) for x in a}, {plain(x) for x in b}
    added, removed = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("delete", "replace"):
            removed += [plain(x) for x in a[i1:i2] if plain(x) and plain(x) not in kept_b]
        if tag in ("insert", "replace"):
            added += [plain(x) for x in b[j1:j2] if plain(x) and plain(x) not in kept_a]
    # A removed line with a similar added line was reworded, not dropped: the added line already shows it.
    similar = lambda x: any(difflib.SequenceMatcher(None, x.lower(), y.lower()).ratio() > 0.5 for y in added)
    out = [{"kind": "added", "text": t,
            "new": sorted({w for w in WORD.findall(t) if w.lower() not in vocab}, key=str.lower)} for t in added]
    return out + [{"kind": "removed", "text": t, "new": []} for t in removed if not similar(t)]


def bundle(tex_name: str, tex: str, folder: Path) -> bytes:
    """A zip you can compile as is: the .tex next to its icons and images."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(tex_name, tex)
        for p in asset_files(folder):
            zf.write(p, p.relative_to(folder).as_posix())
    return buf.getvalue()


# ---------- Compiling to PDF (Tectonic: one program, fetches the LaTeX packages it needs once) ----------

_EXE = "tectonic.exe" if os.name == "nt" else "tectonic"
# Where the start scripts put it (.tools/ in the project), or where Windows users often unpack it.
TECTONIC_PLACES = [Path(__file__).resolve().parent.parent / ".tools" / _EXE,
                   Path(os.environ.get("LOCALAPPDATA", "~")).expanduser() / "Programs" / "tectonic" / _EXE]
# pdfLaTeX-only lines (Jake's resume template has them); Tectonic's engine makes copyable text without them.
PDFTEX_ONLY = re.compile(r"^[ \t]*(\\input\{glyphtounicode\}|\\pdfgentounicode\s*=\s*1)[ \t]*$", re.M)
# Printed at the end: pages, and how much of the last page is used, so we know how much to cut.
MEASURE = (r"\AtEndDocument{\message{AUTOAPPLY-PAGES=\thepage;USED=\the\pagetotal;"
           r"GOAL=\the\pagegoal;LINE=\the\baselineskip;}}")
MEASURED = re.compile(r"AUTOAPPLY-PAGES=(\d+);USED=([\d.]+)pt;GOAL=([\d.]+)pt;LINE=([\d.]+)pt")


def tectonic() -> str | None:
    if found := os.getenv("TECTONIC") or shutil.which("tectonic"):
        return found
    return next((str(p) for p in TECTONIC_PLACES if p.is_file()), None)


def compile_pdf(tex: str, folder: Path) -> tuple[bytes, dict]:
    """The PDF, and its size: pages, plus how full the last page is (in pt) and one line's height."""
    exe = tectonic()
    if exe is None:
        raise RuntimeError("Tectonic, the LaTeX compiler, is not installed (see README, Tailoring).")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for p in asset_files(folder):
            (work / p.relative_to(folder)).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, work / p.relative_to(folder))
        (work / "cv.tex").write_text(PDFTEX_ONLY.sub("", tex).replace(BEGIN, MEASURE + "\n" + BEGIN, 1), encoding="utf-8")
        # continue-on-errors: like Overleaf, get past harmless errors (two packages defining the same symbol)
        run = subprocess.run([exe, "-X", "compile", "-Z", "continue-on-errors", "--keep-logs", "cv.tex"],
                             cwd=work, capture_output=True, text=True, timeout=300)
        log = (work / "cv.log").read_text(encoding="utf-8", errors="replace") if (work / "cv.log").exists() else ""
        size = MEASURED.search(log.replace("\n", ""))  # TeX wraps long log lines
        if not (work / "cv.pdf").exists() or not size:
            errors = [x for x in (log + run.stderr).splitlines() if x.startswith(("!", "error"))]
            raise ValueError("the CV did not compile" + (f": {errors[0].lstrip('! ')}" if errors else ""))
        pages, used, goal, line = size.groups()
        return (work / "cv.pdf").read_bytes(), {"pages": int(pages), "used": float(used), "goal": float(goal),
                                                 "line": float(line)}


def overflow_lines(size: dict) -> int:
    """About how many lines to cut to fit on one page (a few more than measured, since cuts rarely land exactly)."""
    over = (size["pages"] - 2) * size["goal"] + size["used"]
    return max(1, round(over / max(size["line"], 1))) + 2


def only_cuts(before: str, after: str) -> bool:
    """Shortening may only delete: every word left must already be in the same place's text before."""
    words = lambda tex: {w.lower() for w in WORD.findall(plain("\n".join(_body_lines(tex))))}
    return words(after) <= words(before) and len(after) < len(before)
