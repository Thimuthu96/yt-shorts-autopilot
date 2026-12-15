"""Long-form series (16:9, ~7-10 min, story format "long"), made by three jobs of .github/workflows/longform.yml:

    python -m autopilot.longform prepare --out DIR [--topic TEXT | --story PATH] [--scheduled]
        topic (topics/long_backlog.yaml, analytics-weighted) → longwriter.write_long → voice timeline → music mix →
        DIR/{story.json, timeline.json, mix.wav, plan.json}; plan.json splits the frames into render chunks.
        Writes go=true|false and chunks=[0,1,…] to $GITHUB_OUTPUT for the next jobs.
    python -m autopilot.longform range DIR I      "FROM TO" of chunk I (render.js --landscape --from --to)
    python -m autopilot.longform thumbtime DIR    seconds of the thumbnail frame (chunk 0's job renders it as
        thumb_still.jpg with render.js --stills T --no-captions)
    python -m autopilot.longform save DIR         (the workflow's Save step, on a fresh origin/main) merges DIR's
        history_entry.json into data/history.json, keeps story.json as stories/long/<slug>.json and applies
        long_backlog_changes.json to topics/long_backlog.yaml
    python -m autopilot.longform finish --dir DIR [--no-upload] [--scheduled]
        DIR/chunk_*.mp4 joined → mux (-14 LUFS) → long.mp4, thumbnail.jpg (a frame + the story's thumbnail text),
        metadata.json (chapters) → YouTube upload + thumbnail + first comment → history_entry.json, story copy,
        long_backlog_changes.json (the Save step merges them).

Gate: longform.enabled false → timed (--scheduled) runs stop at prepare; manual runs still make the video and upload
only without --no-upload (the workflow's no_upload input defaults to true until the owner approves a test video).
A timed run also stops when a long video went up in the last longform.min_days_between days.
"""
import argparse
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from autopilot import analytics, longwriter, metadata, sheets, soundtrack, studio, timeline, topics, writer
from autopilot import story as story_mod
from autopilot.history import History

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config.yaml"
HISTORY = ROOT / "data" / "history.json"
LONG_BACKLOG = ROOT / "topics" / "long_backlog.yaml"
LONG_STORIES = ROOT / "stories" / "long"
SHEETS = ROOT / "sheets"  # the owner's scripts (autopilot/sheets.py); format long ones go before the backlog
LONG_HEAD = ("# Gus Explains long-form topic queue (autopilot/longform.py). Each weekly long video takes the next queued "
             "topic;\n# status: queued | used | failed. Refilled by Gemini when fewer than longform.min_backlog are "
             "queued.\n")
FONT = ROOT / "studio" / "fonts" / "Fredoka.ttf"
DEFAULTS = {"enabled": False, "publish_utc": "16:30", "max_seconds": 720, "frames_per_chunk": 2400, "max_chunks": 10, "max_topics": 2,
            "min_days_between": 5, "min_backlog": 3, "refill_count": 6}
SESSION = "long"


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def load_config(path: Path | None = None) -> dict:
    cfg = yaml.safe_load(Path(path or CONFIG).read_text(encoding="utf-8")) or {}
    cfg.setdefault("upload", {})
    return cfg


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("longform") or {})}


def gh_output(**kv) -> None:
    f = os.environ.get("GITHUB_OUTPUT")
    if f:
        with open(f, "a", encoding="utf-8") as fh:
            for k, v in kv.items():
                fh.write(f"{k}={v}\n")


def chunk_ranges(frames: int, per: int, max_chunks: int) -> list[list[int]]:
    n = max(1, min(max_chunks, math.ceil(frames / max(1, per))))
    size = math.ceil(frames / n)
    return [[a, min(frames, a + size)] for a in range(0, frames, size)]


# ─── topics ────────────────────────────────────────────────────────────────
PROPOSE_LONG = """### TASK: propose_long_topics
Propose {n} topics for "Gus Explains" LONG videos (16:9, 7-10 minutes, cartoon explainers of odd, TRUE, checkable
facts). Each topic must hold 5-7 escalating chapters: a list of strange examples, a mechanism with layers, or a
story with twists ("Odd Jobs History Forgot", "How Sailors Survived Months at Sea", "Laws That Made No Sense").
Categories: {cats}. Prefer topics staged in these sets: {sets}. Never repeat or near-copy:
{existing}

Return JSON: {{"topics": [{{"title_idea": "<= 60 chars", "category": "...", "format": "long", "angle": "one or two
sentences: the chapters it could have and the most surprising true detail"}}]}}"""


def refill(cfg: dict, history: History, backlog: list[dict], log=log) -> int:
    s = settings(cfg)
    queued = sum(1 for e in backlog if e.get("status", "queued") == "queued")
    if queued >= int(s["min_backlog"]):
        return 0
    try:
        from autopilot import llm
        cat = story_mod.load_catalog()
        existing = [v.get("title", "") for v in history.long_stories()] + [e.get("title_idea", "") for e in backlog]
        res = llm.generate_json(PROPOSE_LONG.format(n=int(s["refill_count"]), cats=", ".join(topics.CATEGORIES),
                                                    sets=", ".join(cat["sets"]),
                                                    existing="\n".join(f"- {t}" for t in existing[-60:]) or "(none)"),
                                writer.models(cfg), temperature=0.9)
        props = [dict(p, format="explainer") for p in (res.get("topics") or []) if isinstance(p, dict)]
        k = len(backlog)
        n = topics.add(backlog, props, existing, log=log)  # it takes only the Shorts formats: mark the new ones long
        for e in backlog[k:]:
            e["format"] = "long"
        return n
    except Exception as e:
        log(f"longform: topic refill failed ({e})")
        return 0


def _manual_topic(text: str) -> topics.Topic:
    return topics.Topic("manual-" + topics.slugify(text), text.strip(), "", "long", "")


# ─── prepare ───────────────────────────────────────────────────────────────
def recent_long(history: History, days: int, now: datetime) -> dict | None:
    cut = (now - timedelta(days=days)).strftime("%Y-%m-%d")
    for v in reversed(history.long_stories()):
        if str(v.get("brief_date") or v.get("date") or "") > cut:
            return v
    return None


def prepare(cfg: dict, out: Path, topic_text: str | None = None, story_path: str | None = None,
            scheduled: bool = False, log=log) -> dict | None:
    s_cfg = settings(cfg)
    now = datetime.now(timezone.utc)
    if scheduled and not s_cfg["enabled"]:
        log("longform.enabled is false: timed long-form runs skip until the owner approves a test video.")
        return None
    history = History(HISTORY)
    if scheduled:
        last = recent_long(history, int(s_cfg["min_days_between"]), now)
        if last:
            log(f"A long video went up on {last.get('brief_date')} ({last.get('title')}); this week's is done.")
            return None
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    catalog = story_mod.load_catalog()
    backlog = before = topic = sheet = None
    s = None
    if not story_path and not topic_text:
        for path in sheets.pending(SHEETS, "long"):
            try:
                s = sheets.stage_long(sheets.read(path), cfg, catalog, log=log)
                sheet = path.name
                log(f"Long video from the sheet {path.name}: {s['title']}")
                break
            except sheets.SheetError as e:
                log(f"Sheet {path.name} rejected: {e}")
                sheets.note(out, path, "failed", e.problems)
    if s is not None:
        pass
    elif story_path:
        s = json.loads(Path(story_path).read_text(encoding="utf-8"))
        p = story_mod.validate(s, catalog)
        if p or s.get("format") != "long":
            raise RuntimeError(f"story {story_path} is not a valid long story: " + "; ".join(p[:6] or ["format"]))
        log(f"Long story from {story_path}: {s['title']}")
    else:
        if not topic_text:
            backlog = topics.load(LONG_BACKLOG)
            before = [dict(e) for e in backlog]
            refill(cfg, history, backlog, log)
        weights = None if topic_text else analytics.category_weights(history, cfg, log)
        s = None
        for tried in range(1, int(s_cfg["max_topics"]) + 1):
            topic = _manual_topic(topic_text) if topic_text else topics.next_topic(
                backlog, [v.get("title", "") for v in history.long_stories()], history.long_stories(), log=log,
                weights=weights)
            if topic is None:
                raise RuntimeError("topics/long_backlog.yaml has no usable queued topic")
            log(f"Long topic {tried}: {topic.title_idea} ({topic.category or 'any category'})")
            try:
                s = longwriter.write_long(topic, cfg, catalog, log=log)
                break
            except writer.WriteFailed as e:
                log(f"Long topic {topic.id} failed: {e}")
                if topic_text:
                    raise RuntimeError(f"the topic {topic_text!r} failed: {e}")
                topics.mark(backlog, topic.id, "failed", str(e)[:300], now.strftime("%Y-%m-%d"))
        if backlog is not None:
            _changes(out, before, backlog)
        if s is None:
            raise RuntimeError("no long topic could be written")
    taken, base, k = history.slugs(), s["slug"], 2
    while s["slug"] in taken:
        s["slug"] = f"{base[:44]}-{k}"
        k += 1
    try:
        tl = timeline.build(s, cfg["voice"], out, float(s_cfg["max_seconds"]), log=log)
    except timeline.TooLong as e:
        if sheet:
            sheets.note(out, SHEETS / sheet, "failed", [f"the narration is {e.seconds:.0f} s, over longform.max_seconds "
                                                        f"({s_cfg['max_seconds']} s): cut some lines"])
        if backlog is not None and topic is not None:
            topics.mark(backlog, topic.id, "failed", f"too long: {e.seconds:.0f}s", now.strftime("%Y-%m-%d"))
            _changes(out, before, backlog)
        raise
    tracks = soundtrack.load_tracks(log=log)
    yt = soundtrack.pick_track(tracks, s["music_mood"], "youtube", s["slug"])
    soundtrack.mix(out / "voice.wav", tl, s, yt, out / "mix.wav", float((cfg.get("video") or {}).get("music_db", -20)))
    frames = math.ceil(tl["duration"] * tl["fps"])
    plan = {"slug": s["slug"], "title": s["title"], "frames": frames, "seconds": tl["duration"],
            "chunks": chunk_ranges(frames, int(s_cfg["frames_per_chunk"]), int(s_cfg["max_chunks"])),
            "topic_id": topic.id if topic else None, "music": yt["file"] if yt else None, "voice": tl.get("voice"),
            "sheet": sheet}
    (out / "story.json").write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    log(f"Prepared {s['slug']}: {tl['duration']:.0f}s, {frames} frames in {len(plan['chunks'])} chunks"
        f" (music: {plan['music'] or 'none'})")
    return plan


def _changes(out: Path, before, backlog) -> None:
    (Path(out) / "long_backlog_changes.json").write_text(
        json.dumps(topics.changes(before, backlog), indent=2, ensure_ascii=False), encoding="utf-8")


def publish_cfg(cfg: dict, now: datetime, log=log) -> dict:
    """A timed run uploads in the morning (fresh Gemini quota) but goes public at longform.publish_utc: the upload
    config's review_window_hours (youtube.upload: private + publishAt) is set to the hours until then. Unchanged
    when the time has passed (< 20 min away) or uploads aren't public."""
    t = settings(cfg).get("publish_utc")
    if not t or cfg["upload"].get("privacy_status") != "public":
        return cfg
    hh, mm = (int(x) for x in str(t).split(":"))
    wait = (now.replace(hour=hh, minute=mm, second=0, microsecond=0) - now).total_seconds() / 3600
    if wait < 1 / 3:
        return cfg
    log(f"longform: goes public at {t} UTC ({wait:.1f} h from now)")
    return {**cfg, "upload": {**cfg["upload"], "review_window_hours": round(wait, 3)}}


# ─── finish ────────────────────────────────────────────────────────────────
def join(chunks: list[Path], out: Path) -> Path:
    lst = out.parent / "chunks.txt"
    lst.write_text("".join(f"file '{c.resolve()}'\n" for c in chunks), encoding="utf-8")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
                   check=True)
    return out


def thumb_time(story: dict, tl: dict) -> float:
    """The thumbnail frame: the middle of the story's thumbnail_beat (default shot 1, the hook's payoff)."""
    beats = tl.get("beats") or []
    if not beats:
        return 0.0
    k = story.get("thumbnail_beat", 1 if len(beats) > 1 else 0)
    b = beats[min(max(0, int(k)), len(beats) - 1)]
    return round((b["start"] + b["end"]) / 2, 1)


def thumbnail(video: Path, story: dict, tl: dict, out: Path, still: Path | None = None) -> Path:
    """1280x720: `still` (a frame rendered without subtitles: render.js --no-captions) or the video's frame at
    thumb_time, with the story's thumbnail_text in big Fredoka letters (white, ink outline) at the lower left."""
    from PIL import Image, ImageDraw, ImageFont
    raw = out.with_suffix(".raw.jpg")
    if still is not None and Path(still).exists():
        raw.write_bytes(Path(still).read_bytes())
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{thumb_time(story, tl):.2f}", "-i", str(video),
                        "-frames:v", "1", "-q:v", "2", str(raw)], check=True)
    im = Image.open(raw).convert("RGB").resize((1280, 720))
    text = " ".join(str(story.get("thumbnail_text") or "").split()).upper()
    if text:
        d = ImageDraw.Draw(im)
        size = 132
        font = ImageFont.truetype(str(FONT), size)
        words, lines = text.split(), []
        for w in words:  # two lines at most, each under 62 % of the width
            if lines and d.textlength(lines[-1] + " " + w, font=font) < 0.62 * 1280:
                lines[-1] += " " + w
            else:
                lines.append(w)
        while len(lines) > 2 or max(d.textlength(x, font=font) for x in lines) > 0.62 * 1280:
            size -= 8
            font = ImageFont.truetype(str(FONT), size)
            lines = [" ".join(words[:math.ceil(len(words) / 2)]), " ".join(words[math.ceil(len(words) / 2):])]
            lines = [x for x in lines if x]
        try:
            font.set_variation_by_axes([700])
        except Exception:
            pass
        y = 720 - 48 - len(lines) * int(size * 1.05)
        for line in lines:
            d.text((56, y), line, font=font, fill="#FFFFFF", stroke_width=max(6, size // 14), stroke_fill="#17142B")
            y += int(size * 1.05)
    im.save(out, quality=92)
    raw.unlink(missing_ok=True)
    return out


def finish(cfg: dict, d: Path, upload: bool, scheduled: bool = False, log=log) -> int:
    d = Path(d)
    plan = json.loads((d / "plan.json").read_text(encoding="utf-8"))
    s = json.loads((d / "story.json").read_text(encoding="utf-8"))
    tl = json.loads((d / "timeline.json").read_text(encoding="utf-8"))
    chunks = sorted(d.glob("chunk_*.mp4"))
    if len(chunks) != len(plan["chunks"]):
        log(f"Expected {len(plan['chunks'])} rendered chunks, found {len(chunks)}")
        return 1
    video = join(chunks, d / "video.mp4")
    final = studio.mux(video, d / "mix.wav", d / "long.mp4")
    thumb = thumbnail(final, s, tl, d / "thumbnail.jpg", d / "thumb_still.jpg")
    tracks = soundtrack.load_tracks(log=log)
    yt = next((t for t in tracks if t["file"] == plan.get("music")), None)
    meta = metadata.build_long(s, tl, yt, cfg)
    (d / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"Made {s['slug']}: {tl['duration']:.0f}s → {final}")
    if not upload:
        log("No upload (no_upload, or a test run): the video, thumbnail and metadata are in the run's artifacts.")
        return 0
    from autopilot import youtube
    vid = youtube.upload(final, meta, publish_cfg(cfg, datetime.now(timezone.utc), log) if scheduled else cfg, log=log)
    youtube._set_thumbnail(None, vid, thumb, log, "YouTube keeps its own frame")
    entry = {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "published_at":
             datetime.now(timezone.utc).isoformat(timespec="seconds"), "session": SESSION, "kind": "long",
             "slug": s["slug"], "title": meta["title"], "category": s.get("category"), "format": "long",
             "topic_id": plan.get("topic_id"), "voice": plan.get("voice"), "music_yt": plan.get("music"),
             "seconds": round(float(tl["duration"]), 1), "chapters": len(s.get("chapters") or []), "video_id": vid,
             "trigger": "timed" if scheduled else "manual", "counts": True, "platforms": ["youtube"]}
    entry["brief_date"] = entry["date"]
    comment = str(s.get("comment") or "").strip()
    if cfg["upload"].get("first_comment", True) and comment:
        cid = youtube.post_comment(vid, comment, log=log)
        if cid:
            entry["comment_id"] = cid
    if plan.get("sheet"):
        entry["source"] = "sheet"
        sheets.note(d, d / plan["sheet"], "staged")  # the Save step moves it to sheets/done/
    (d / "history_entry.json").write_text(json.dumps(entry, indent=2, ensure_ascii=False), encoding="utf-8")
    if plan.get("topic_id"):
        backlog = topics.load(LONG_BACKLOG)
        before = [dict(e) for e in backlog]
        prep = d / "long_backlog_changes.json"  # prepare's marks (failed topics) and refill: kept, plus "used"
        if prep.exists():
            topics.apply(backlog, json.loads(prep.read_text(encoding="utf-8")), log=log)
        try:
            topics.mark(backlog, plan["topic_id"], "used", None, entry["date"])
        except KeyError:
            log(f"longform: topic {plan['topic_id']} is not in topics/long_backlog.yaml")
        _changes(d, before, backlog)
    return 0


def save(d: Path, history_path: Path = HISTORY, backlog_path: Path = LONG_BACKLOG, stories: Path = LONG_STORIES,
         log=log, sheet_dir: Path | None = None) -> bool:
    """Merge one run's results into the repo files. True when something changed."""
    d, changed = Path(d), False
    entry = d / "history_entry.json"
    if entry.exists():
        e = json.loads(entry.read_text(encoding="utf-8"))
        h = History(history_path)
        if h.add(e):
            h.save()
            changed = True
            log(f"longform: {e.get('slug')} logged in {Path(history_path).name}")
        src = d / "story.json"
        if src.exists() and e.get("slug"):
            stories.mkdir(parents=True, exist_ok=True)
            (stories / f"{e['slug']}.json").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            changed = True
    if (d / "sheets_done.json").exists():
        changed = bool(sheets.apply_done([d / "sheets_done.json"], sheet_dir or SHEETS, log=log)) or changed
    ch = d / "long_backlog_changes.json"
    if ch.exists():
        backlog = topics.load(backlog_path)
        before = [dict(x) for x in backlog]
        topics.apply(backlog, json.loads(ch.read_text(encoding="utf-8")), log=log)
        diff = topics.changes(before, backlog)
        if diff["marks"] or diff["added"]:
            topics.save(backlog_path, backlog, LONG_HEAD)
            changed = True
            log(f"longform: {len(diff['marks'])} mark(s), {len(diff['added'])} new topic(s) → {Path(backlog_path).name}")
    return changed


# ─── CLI ───────────────────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m autopilot.longform")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--out", type=Path, required=True)
    pp.add_argument("--topic", default="")
    pp.add_argument("--story", default="")
    pp.add_argument("--scheduled", action="store_true")
    rp = sub.add_parser("range")
    rp.add_argument("dir", type=Path)
    rp.add_argument("i", type=int)
    tp = sub.add_parser("thumbtime")
    tp.add_argument("dir", type=Path)
    sp = sub.add_parser("save")
    sp.add_argument("dir", type=Path)
    fp = sub.add_parser("finish")
    fp.add_argument("--dir", type=Path, required=True)
    fp.add_argument("--no-upload", action="store_true")
    fp.add_argument("--scheduled", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "range":
        lo, hi = json.loads((a.dir / "plan.json").read_text())["chunks"][a.i]
        print(lo, hi)
        return 0
    if a.cmd == "thumbtime":
        print(thumb_time(json.loads((a.dir / "story.json").read_text()), json.loads((a.dir / "timeline.json").read_text())))
        return 0
    if a.cmd == "save":
        save(a.dir)
        return 0
    cfg = load_config()
    if a.cmd == "prepare":
        try:
            plan = prepare(cfg, a.out, a.topic or None, a.story or None, a.scheduled)
        except Exception as e:
            log(f"Long video failed: {e}")
            gh_output(go="false", chunks="[]")
            return 1
        gh_output(go="true" if plan else "false", chunks=json.dumps(list(range(len(plan["chunks"])))) if plan else "[]")
        return 0
    if a.scheduled and not settings(cfg)["enabled"]:
        log("longform.enabled is false: no upload.")
        return finish(cfg, a.dir, False, a.scheduled)
    return finish(cfg, a.dir, not a.no_upload, a.scheduled)


if __name__ == "__main__":
    sys.exit(main())
