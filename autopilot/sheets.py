"""Owner-written scripts: sheets/<name>.xlsx or .csv (two columns: field, text) → a staged story.

The owner writes the words and checks the facts; Gemini only stages them (sets, cast, camera, events), so a Short
costs 1-3 Gemini calls instead of ~6-10 and a long video ~N chapters + 1 instead of ~15-30. No research, no hook
score, no fact-check: the sheet's facts are the owner's responsibility.

Rows (top to bottom; field names are case-insensitive, empty rows are skipped):
    format      short | long                    (default short)
    title       <= 60 characters
    category    history | engineering | science | psychology | laws_jobs_customs | luck_games | what_if
                (optional: Gemini picks one)
    source      one working URL per row, at least 2
    comment     optional first comment, a question (<= 150 chars, ends with ?)
    hashtag     optional, one per row (#lighthouse); #Shorts is added by the upload
    thumbnail   long only: 2-4 words for the thumbnail
    chapter     long only: starts a chapter, text = its title (<= 40 chars); 4-8 chapters
    line        the narration, in order: a sentence or phrase per row (Shorts 90-170 words, best 90-115;
                long 1,000-1,800 words). The words are spoken exactly as written.

    pending(folder, fmt) -> [Path]           sheets waiting (oldest first), "short" or "long"
    read(path) -> dict                       the parsed sheet (raises SheetError on an unreadable file)
    problems(sheet) -> [str]                 what must be fixed before staging (no Gemini call is spent)
    stage_short(sheet, cfg, catalog, log) -> story      raises SheetError (problems) / RuntimeError (Gemini down)
    stage_long(sheet, cfg, catalog, log) -> story
    note(workdir, path, status, problems)    records the outcome in <workdir>/sheets_done.json
    python -m autopilot.sheets done output/*/sheets_done.json      (Save steps) staged → sheets/done/,
        failed → sheets/failed/ with <name>.problems.txt beside it
"""
import csv
import io
import json
import re
import shutil
import sys
from pathlib import Path

from autopilot import llm, longwriter, story as story_mod, topics, writer

ROOT = Path(__file__).resolve().parents[1]
SHEETS = ROOT / "sheets"
EXTS = (".csv", ".xlsx")
FIELDS = ("format", "title", "category", "source", "comment", "hashtag", "thumbnail", "chapter", "line")
CHAPTER_WORDS = (60, 450)  # one chapter of a sheet (the whole video is checked against story.LONG)


class SheetError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def log(*a):
    print(*a, flush=True)


# ─── reading ───────────────────────────────────────────────────────────────
def _rows(path: Path) -> list[tuple[str, str]]:
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        ws = load_workbook(path, read_only=True, data_only=True).worksheets[0]
        raw = [list(r[:2]) for r in ws.iter_rows(values_only=True)]
    else:
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:2000], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        raw = [r[:2] for r in csv.reader(io.StringIO(text), dialect)]
    out = []
    for r in raw:
        r = [("" if c is None else str(c)).strip() for c in r] + ["", ""]
        if r[0] or r[1]:
            out.append((r[0].lower(), " ".join(r[1].split())))
    return out


def read(path: Path) -> dict:
    path = Path(path)
    try:
        rows = _rows(path)
    except Exception as e:
        raise SheetError([f"{path.name}: can't read it ({e}); save it as .xlsx or CSV UTF-8"])
    s = {"name": path.stem, "format": "short", "title": "", "category": "", "sources": [], "comment": "",
         "hashtags": [], "thumbnail": "", "chapters": [], "lines": [], "unknown": []}
    if rows and rows[0][0] == "field":
        rows = rows[1:]  # the header row
    for i, (f, t) in enumerate(rows, start=1):
        if f in ("format", "title", "category", "comment", "thumbnail"):
            s[f] = t.lower() if f in ("format", "category") else t
        elif f == "source":
            s["sources"].append(t)
        elif f == "hashtag":
            s["hashtags"].append(t)
        elif f == "chapter":
            s["chapters"].append({"title": t, "lines": []})
        elif f == "line":
            if t:
                s["lines"].append(t)
                if s["chapters"]:
                    s["chapters"][-1]["lines"].append(t)
        else:
            s["unknown"].append(f"row {i}: unknown field {f!r} (use {', '.join(FIELDS)})")
    return s


def text_of(lines: list[str]) -> str:
    return " ".join(lines)


def problems(s: dict) -> list[str]:
    p = list(s["unknown"])
    long_ = s["format"] == "long"
    if s["format"] not in ("short", "long"):
        p.append(f"format must be short or long, not {s['format']!r}")
    if not s["title"] or len(s["title"]) > 60:
        p.append(f"title must be 1-60 characters (it has {len(s['title'])})")
    if s["category"] and s["category"] not in topics.CATEGORIES:
        p.append(f"category {s['category']!r} unknown (use one of {', '.join(topics.CATEGORIES)}, or leave it out)")
    urls = [u for u in s["sources"] if re.match(r"https?://\S+$", u)]
    if len(urls) < 2 or len(urls) != len(s["sources"]):
        p.append("need at least 2 source rows, each one full link (https://...)")
    if s["comment"]:
        p += [f"comment: {x}" for x in story_mod.comment_problems(s["comment"])]
    n = len(text_of(s["lines"]).split())
    lo, hi = story_mod.LONG["words"] if long_ else (story_mod.WORDS_MIN, story_mod.WORDS_MAX)
    if not lo <= n <= hi:
        p.append(f"the line rows have {n} words (a {'long video' if long_ else 'Short'} needs {lo}-{hi})")
    if long_:
        clo, chi = story_mod.LONG["chapters"]
        if not clo <= len(s["chapters"]) <= chi:
            p.append(f"{len(s['chapters'])} chapter rows (need {clo}-{chi})")
        if s["lines"] and s["chapters"] and sum(len(c["lines"]) for c in s["chapters"]) != len(s["lines"]):
            p.append("put a chapter row before the first line row")
        for k, c in enumerate(s["chapters"], 1):
            w = len(text_of(c["lines"]).split())
            if not c["title"] or len(c["title"]) > 40:
                p.append(f"chapter {k}: title must be 1-40 characters")
            if not CHAPTER_WORDS[0] <= w <= CHAPTER_WORDS[1]:
                p.append(f"chapter {k} has {w} words (each needs {CHAPTER_WORDS[0]}-{CHAPTER_WORDS[1]})")
    elif s["chapters"]:
        p.append("chapter rows are for format long only")
    return p


def pending(folder: Path = SHEETS, fmt: str = "short") -> list[Path]:
    out = []
    for path in sorted(p for p in Path(folder).glob("*") if p.suffix.lower() in EXTS and not p.name.startswith("~$")):
        try:
            f = read(path)["format"]
        except SheetError:
            f = "short"  # unreadable: let the Shorts' stock run report it
        if (f == "long") == (fmt == "long"):
            out.append(path)
    return out


# ─── staging ───────────────────────────────────────────────────────────────
def _norm(text: str) -> list[str]:
    return [w for w in (re.sub(r"[^a-z0-9']", "", x.lower()) for x in text.split()) if w]


def words_problems(beats, lines: list[str]) -> list[str]:
    """The shots' texts must be the sheet's words, in order (punctuation and case aside)."""
    got = _norm(" ".join(str(b.get("text", "")) for b in beats if isinstance(b, dict)))
    want = _norm(text_of(lines))
    if got == want:
        return []
    k = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
    return [f"narration changed: the shot texts must be the script's words exactly, in order; from word {k + 1} "
            f"the script says {' '.join(want[k:k + 8])!r} but the shots say {' '.join(got[k:k + 8])!r}"]


SCRIPT_RULES = """## The script (fixed: do not change it)
The narration below is final, written and fact-checked by the channel owner. Split it into shots: the shot texts,
joined in order, must be EXACTLY these words (same words, same order, keep the punctuation); never add, drop, merge
or reword anything. Split at natural phrase breaks: each shot's text is 2-8 words (shot 0 up to 10). Optional "say"
only to spell numbers for the voice.

SCRIPT:
{script}
"""

STAGE_SHORT = """### TASK: stage_short
You stage a finished script as a "Gus Explains" YouTube Short: round-headed cartoon characters act it out in a
bright toon 3D world while an unseen narrator speaks; Gus (look "gus") is the curious guide when a guide helps.

TITLE: {title}
CATEGORY: {category}

{rules}
## Shots
- {shots_min}-{shots_max} shots. Shot 0 is the thumbnail: show the stake mid-action.
{staging}

## Vocabulary (use ONLY these names)
{vocab}

## Story JSON (top level)
{{"slug": "[a-z0-9-] <= 48 chars", "title": "{title}", "version": 2, "category": "{cat_field}",
 "format": "explainer", "music_mood": "curious|tense|upbeat|epic", "cast": {{"id": {{"look": "gus" | {{look keys}}}}}},
 "beats": [ shots ], "summary": "2-3 sentences, <= 400 chars, only what the script says", "hashtags": ["#..." 3-5]}}
{shot_format}
## Example: one complete approved story (pattern only; never reuse its content)
{example}
{previous}{problems}
Return only the JSON object."""

CAST_LONG = """### TASK: stage_long_cast
You plan the staging of a finished LONG video script (16:9, "Gus Explains": round-headed cartoon characters in a
bright toon 3D world, an unseen narrator; Gus (look "gus") is the guide in every chapter).

TITLE: {title}
CHAPTERS: {chapters}
SCRIPT:
{script}

Return JSON: {{"cast": {{"gus": {{"look": "gus"}}, "<id>": {{"look": {{look keys}}}}}} (2-5 characters, ids [a-z_]),
"music_mood": "curious|tense|upbeat|epic", "category": "{category}", "summary": "2-3 sentences, <= 400 chars, only
what the script says", "hashtags": ["#..." 3-5], "set_ideas": ["one set (and mood) per chapter, different from the
one before"]}}
Categories: {cats}. Sets: {sets}.
Looks use only these keys and names:
{looks}"""

STAGE_CHAPTER = """### TASK: stage_long_chapter
You stage chapter {n} of {total} ("{ch_title}") of a finished LONG "Gus Explains" video (16:9) titled {title}.
Output ONLY this chapter's shots, as {{"beats": [ shots ]}}. Set idea: {set_idea}.
CAST (use these ids and looks only): {cast}

{rules}
## Shots
- {smin}-{smax} shots. Shot 0 of this chapter has "keep": false (a fresh set: list every prop and character) and a
  character on screen. {transition} At most 3 "cut" transitions in this chapter.
{staging}

## Vocabulary (use ONLY these names)
{vocab}
{shot_format}
## Example of the shot format and staging density (another video; never reuse its content)
{example}
{previous}{problems}
Return only the JSON object {{"beats": [...]}}."""


def _shot_format() -> str:
    d = writer.DRAFT
    return d[d.index('Each shot: {{"text"'):d.index("(sources stay [] ")].strip()


def _common(catalog: dict) -> dict:
    return {"staging": longwriter._staging().format(half=catalog.get("frame_half_width", 0.325)),
            "vocab": writer.vocabulary(catalog), "example": writer.example_text(),
            "shot_format": _shot_format().replace("{{", "{").replace("}}", "}")}


def _extra(problems, previous, key="beats"):
    prev = ("\n\n## Your previous draft (fix the problems below; keep the script's words)\n"
            + json.dumps(previous if key is None else {key: previous}, separators=(",", ":"))) if previous else ""
    probs = ("\n\n## Problems to fix (rejected until every one is gone)\n"
             + "\n".join(f"- {x}" for x in problems)) if problems else ""
    return prev, probs


def _topic(s: dict, fmt: str) -> topics.Topic:
    return topics.Topic("sheet-" + topics.slugify(s["name"]), s["title"], s["category"], fmt, "")


def _sources(s: dict) -> list[dict]:
    return [{"url": u, "title": u} for u in s["sources"]]


def _finish_meta(st: dict, s: dict) -> dict:
    st["title"] = s["title"]
    if s["comment"]:
        st["comment"] = s["comment"]
    else:
        st.pop("comment", None)
    if s["thumbnail"]:
        st["thumbnail_text"] = s["thumbnail"]
    return st


def stage_short(s: dict, cfg: dict, catalog: dict, log=log) -> dict:
    p = problems(s)
    if p:
        raise SheetError(p)
    if s["format"] != "short":
        raise SheetError(["this sheet is format long"])
    n = len(text_of(s["lines"]).split())
    c = _common(catalog)
    topic = _topic(s, "explainer")
    prev = probs = None
    for k in range(writer.VALIDATE_REDRAFTS + 1):
        pv, pr = _extra(probs, prev, key=None)
        st = llm.generate_json(STAGE_SHORT.format(
            title=s["title"], category=s["category"] or "pick the best of: " + ", ".join(topics.CATEGORIES),
            cat_field=s["category"] or "...", rules=SCRIPT_RULES.format(script="\n".join(s["lines"])),
            shots_min=max(15, n // 6), shots_max=min(40, n // 3 + 6), previous=pv, problems=pr, **c),
            writer.models(cfg), temperature=0.7)
        st = writer._finish(st, topic, _sources(s), s["hashtags"]) if isinstance(st, dict) else st
        if isinstance(st, dict):
            _finish_meta(st, s)
        probs = writer._problems(st, catalog) if isinstance(st, dict) else ["the answer must be one JSON object"]
        if isinstance(st, dict):
            probs = words_problems(st.get("beats") or [], s["lines"]) + probs
        if not probs:
            hp = writer.hook_problems(st)
            if hp:
                log(f"sheets: {s['name']}: hook advice (not enforced on owner scripts): {'; '.join(hp)}")
            log(f"sheets: {s['name']} staged ({len(st['beats'])} shots, {story_mod.words(st)} words)")
            return st
        log(f"sheets: {s['name']}: staging problems ({len(probs)}): {'; '.join(probs[:4])}"
            + ("; redrafting" if k < writer.VALIDATE_REDRAFTS else ""))
        prev = st if isinstance(st, dict) else None
    raise SheetError(["Gemini couldn't stage it within the checks: " + "; ".join(probs[:6])])


def stage_long(s: dict, cfg: dict, catalog: dict, log=log) -> dict:
    p = problems(s)
    if p:
        raise SheetError(p)
    if s["format"] != "long":
        raise SheetError(["this sheet is format short"])
    c = _common(catalog)
    chs = s["chapters"]
    res = llm.generate_json(CAST_LONG.format(
        title=s["title"], chapters=" | ".join(x["title"] for x in chs), script=text_of(s["lines"]),
        category=s["category"] or "...", cats=", ".join(topics.CATEGORIES), sets=", ".join(catalog["sets"]),
        looks=longwriter._looks(catalog)), writer.models(cfg), temperature=0.6)
    if not isinstance(res, dict) or not isinstance(res.get("cast"), dict):
        raise SheetError(["Gemini's cast plan was not a JSON object (try again later)"])
    res["cast"].setdefault("gus", {"look": "gus"})
    if not s["category"] and res.get("category") in topics.CATEGORIES:
        s = {**s, "category": res["category"]}
    topic = _topic(s, "long")
    ideas = [str(x) for x in res.get("set_ideas") or []]
    plan = {"title": s["title"], "cast": res["cast"], "comment": s["comment"] or None,
            "chapters": [{"title": x["title"]} for x in chs], "summary": res.get("summary", ""),
            "music_mood": res.get("music_mood"), "thumbnail_text": s["thumbnail"],
            "slug": topics.slugify(s["title"], 48)}
    limits = {"words": CHAPTER_WORDS, "shots": (8, 90), "cuts": 3}
    chapters = []
    for i, ch in enumerate(chs):
        n = len(text_of(ch["lines"]).split())
        prev = probs = None
        for k in range(writer.VALIDATE_REDRAFTS + 1):
            pv, pr = _extra(probs, prev)
            out = llm.generate_json(STAGE_CHAPTER.format(
                n=i + 1, total=len(chs), ch_title=ch["title"], title=s["title"],
                set_idea=ideas[i] if i < len(ideas) else "any set, different from the chapter before",
                cast=json.dumps(res["cast"], separators=(",", ":")),
                rules=SCRIPT_RULES.format(script="\n".join(ch["lines"])), smin=max(8, n // 6),
                smax=min(90, n // 3 + 6), transition="" if i == 0 else "Its transition is \"iris\" (a new chapter).",
                previous=pv, problems=pr, **c), writer.models(cfg), temperature=0.7)
            beats = out.get("beats") if isinstance(out, dict) else out
            beats = beats if isinstance(beats, list) else []
            probs = words_problems(beats, ch["lines"]) if beats else ["the chapter needs a non-empty \"beats\" list"]
            if beats:
                st = longwriter._chapter_story(plan, beats, topic, _sources(s))
                probs += [x for x in story_mod.validate(st, catalog, limits)
                          if not x.startswith(("summary", "comment:", "need 3-5 hashtags"))]
                if isinstance(beats[0], dict) and beats[0].get("keep"):
                    probs.append("beat 0: a chapter opens on a fresh set (keep false)")
            if not probs:
                break
            log(f"sheets: {s['name']} chapter {i + 1}: problems ({len(probs)}): {'; '.join(probs[:4])}"
                + ("; redrafting" if k < writer.VALIDATE_REDRAFTS else ""))
            prev = beats or None
        if probs:
            raise SheetError([f"chapter {i + 1} couldn't be staged within the checks: " + "; ".join(probs[:5])])
        chapters.append(beats)
        log(f"sheets: {s['name']} chapter {i + 1}/{len(chs)} staged ({len(beats)} shots)")
    st = longwriter.assemble(plan, chapters, topic, _sources(s), s["hashtags"] + list(res.get("hashtags") or []))
    _finish_meta(st, s)
    p = story_mod.validate(st, catalog)
    if p:
        raise SheetError(["the assembled video is invalid: " + "; ".join(p[:6])])
    log(f"sheets: {s['name']} staged as a long video ({len(st['beats'])} shots, {story_mod.words(st)} words, "
        f"{len(st['chapters'])} chapters)")
    return st


# ─── bookkeeping ───────────────────────────────────────────────────────────
def note(workdir: Path, path: Path, status: str, why: list[str] | None = None) -> None:
    f = Path(workdir) / "sheets_done.json"
    Path(workdir).mkdir(parents=True, exist_ok=True)
    done = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    done = [d for d in done if d.get("file") != Path(path).name]
    done.append({"file": Path(path).name, "status": status, "problems": list(why or [])})
    f.write_text(json.dumps(done, indent=2, ensure_ascii=False), encoding="utf-8")


def apply_done(files: list[Path], folder: Path = SHEETS, log=log) -> int:
    n = 0
    for f in files:
        for d in json.loads(Path(f).read_text(encoding="utf-8")):
            src = Path(folder) / d["file"]
            if not src.exists():
                continue
            sub = "done" if d["status"] == "staged" else "failed"
            dest = Path(folder) / sub
            dest.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), dest / src.name)
            if sub == "failed":
                (dest / f"{src.stem}.problems.txt").write_text(
                    "Fix these, then move the sheet back into sheets/:\n\n"
                    + "\n".join(f"- {x}" for x in d.get("problems") or ["(no detail)"]) + "\n", encoding="utf-8")
            log(f"sheets: {src.name} → sheets/{sub}/")
            n += 1
    return n


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m autopilot.sheets")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("done", help="move staged sheets to sheets/done/, failed ones to sheets/failed/")
    d.add_argument("files", type=Path, nargs="+")
    c = sub.add_parser("check", help="check sheets without Gemini (problems a run would reject)")
    c.add_argument("files", type=Path, nargs="*")
    a = ap.parse_args(argv)
    if a.cmd == "done":
        apply_done(a.files)
        return 0
    bad = 0
    for path in a.files or [p for p in sorted(SHEETS.glob("*")) if p.suffix.lower() in EXTS]:
        try:
            s = read(path)
            p = problems(s)
        except SheetError as e:
            s, p = None, e.problems
        ok = f"OK: {s['format']}, {len(text_of(s['lines']).split())} words" if s and not p else ""
        print(f"{path.name}: " + (ok or "\n  - " + "\n  - ".join(p)))
        bad += bool(p)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
