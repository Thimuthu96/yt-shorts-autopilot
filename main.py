"""Gus Explains: two odd-fact cartoon Shorts a day (YouTube Short + Facebook Reel).

One run = one edition: topic (topics/backlog.yaml) → Gemini writer (research, story, checks) → narration timeline →
music + SFX mixes (YouTube / Facebook) → studio render → mux → thumbnail → metadata → publish → history.

    python main.py --session short_a --no-upload                  # make one now, publish nowhere (output/<stamp>-short_a/)
    python main.py --session short_a --topic "Why ..." --no-upload # a topic of your own (the backlog is untouched)
    python main.py --session short_a --story stories/sample/lighthouse.json --no-upload   # no writer: render a story
    python main.py --session short_b --scheduled                  # timed run: gate, late/early skip, once a day
    python main.py --session short_a --platforms facebook         # publish to Facebook only
    python main.py --session short_a --as-edition                 # manual run that fills today's slot
    python main.py --stock                                        # write stories ahead (stories/stock/), no render

A publishing run without --story / --topic takes the oldest suitable story from stories/stock/ (no Gemini needed);
an empty stock → the writer as before.

Timed runs skip while gus.enabled is false. Manual runs always make (and publish unless --no-upload) and don't stop
the timed run of that edition unless --as-edition.
"""
import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from autopilot import analytics, metadata, sheets, soundtrack, stock, studio, timeline, topics, writer
from autopilot import story as story_mod
from autopilot.history import ID_KEYS, PLATFORM_IDS, History

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config.yaml"
HISTORY = ROOT / "data" / "history.json"
BACKLOG = ROOT / "topics" / "backlog.yaml"
OUTPUT = ROOT / "output"
PUBLISHED = ROOT / "stories" / "published"  # every published story, so a re-run for a missed platform re-renders it
STOCK = ROOT / "stories" / "stock"  # stories written ahead of time (python main.py --stock), oldest used first
SHEETS = ROOT / "sheets"  # the owner's scripts (autopilot/sheets.py), staged by the stock run

DEFAULT_SESSIONS = {
    "short_a": {"label": "Short A", "start_utc": "19:25", "publish_note": "~20:00 UTC", "platforms": ["youtube", "facebook"]},
    "short_b": {"label": "Short B", "start_utc": "22:25", "publish_note": "~23:00 UTC", "platforms": ["youtube", "facebook"]},
}
PLATFORMS = ("youtube", "facebook")
GATE_OFF = "gus.enabled is false: timed runs skip until the owner turns it on after the rebrand."


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def minutes_late(now: datetime, start_utc: str) -> int:
    """Minutes since today's start time; negative if a bit early (within 12 h either way)."""
    h, m = (int(x) for x in str(start_utc).split(":"))
    diff = (now.hour * 60 + now.minute - (h * 60 + m)) % (24 * 60)
    return diff - 24 * 60 if diff > 12 * 60 else diff


def load_config(path: Path | None = None) -> dict:
    cfg = yaml.safe_load(Path(path or CONFIG).read_text(encoding="utf-8")) or {}
    if not cfg.get("sessions"):
        log("config.yaml has no 'sessions' section; using the built-in editions")
        cfg["sessions"] = DEFAULT_SESSIONS
    cfg.setdefault("max_late_minutes", 120)
    cfg.setdefault("upload", {})
    return cfg


def platform_off(platform: str, cfg: dict) -> str:
    """'' when the platform can be published to, else why not."""
    if platform == "youtube":
        return "" if cfg["upload"].get("enabled", True) else "upload.enabled is false in config.yaml"
    from autopilot import facebook
    return facebook.disabled_reason(cfg)


# ─── making one Short ──────────────────────────────────────────────────────
def _unique_slug(s: dict, history: History, extra: set | None = None) -> None:
    taken, base, k = history.slugs() | (extra or set()), s["slug"], 2
    while s["slug"] in taken:
        s["slug"] = f"{base[:44]}-{k}"
        k += 1


def _manual_topic(text: str) -> topics.Topic:
    fmt = "levels" if text.strip().lower().startswith("levels of") else "explainer"
    return topics.Topic("manual-" + topics.slugify(text), text.strip(), "levels" if fmt == "levels" else "", fmt, "")


def save_backlog(backlog: list[dict], before: list[dict] | None, workdir: Path | None) -> None:
    """Write topics/backlog.yaml and, for the workflow, output/<stamp>/backlog_changes.json: what this run changed
    since it loaded the backlog (the Save step resets to origin/main and re-applies it: autopilot.topics apply)."""
    topics.save(BACKLOG, backlog)
    if before is not None and workdir is not None:
        Path(workdir).mkdir(parents=True, exist_ok=True)
        (Path(workdir) / "backlog_changes.json").write_text(
            json.dumps(topics.changes(before, backlog), indent=2, ensure_ascii=False), encoding="utf-8")


def refill(cfg: dict, history: History, backlog: list[dict], log=log, persist: bool = True,
           before: list[dict] | None = None, workdir: Path | None = None) -> None:
    """Gemini proposes new topics when the queue runs low; a failure is logged, never fatal. `persist` false (a
    run that publishes nothing): the new topics stay in memory, topics/backlog.yaml is not written."""
    gus = cfg.get("gus") or {}
    if not topics.needs_refill(backlog, int(gus.get("min_backlog", 10))):
        return
    try:
        existing = history.titles() + [e.get("title_idea", "") for e in backlog]
        props = writer.propose_topics(int(gus.get("refill_count", 15)), existing, cfg)
        if topics.add(backlog, props, history.titles(), log=log) and persist:
            save_backlog(backlog, before, workdir)
    except Exception as e:
        log(f"Topic refill failed (the backlog stays as it is): {e}")


def _write_story(cfg, history, date, catalog, topic_text, workdir, log, persist=True):
    """topic → writer → timeline, up to gus.max_topics topics. Returns (story, timeline, topic, backlog, before)
    (`before` = the backlog as loaded, for backlog_changes.json).
    `persist` false (--no-upload / nothing to publish): failed topics are marked in memory only (so the loop moves
    on) and topics/backlog.yaml is never written."""
    gus = cfg.get("gus") or {}
    vcfg, max_s = cfg["voice"], float((cfg.get("video") or {}).get("max_seconds", 60))
    backlog = None if topic_text else topics.load(BACKLOG)
    before = None if backlog is None else [dict(e) for e in backlog]
    weights = None if topic_text else analytics.category_weights(history, cfg, log)
    refilled, tried = False, 0
    for tried in range(1, int(gus.get("max_topics", 3)) + 1):
        if topic_text:
            topic = _manual_topic(topic_text)
        else:
            topic = topics.next_topic(backlog, history.titles(), history.stories(), log=log, weights=weights)
            if topic is None and not refilled:
                log("The topic backlog has no usable queued topic; asking Gemini for more.")
                refill(cfg, history, backlog, log, persist, before, workdir)
                refilled = True
                topic = topics.next_topic(backlog, history.titles(), history.stories(), log=log, weights=weights)
            if topic is None:
                raise RuntimeError("the topic backlog has no usable queued topic")
        log(f"Topic {tried}: {topic.title_idea} ({topic.category or 'any category'}, {topic.format})")
        try:
            s = writer.write(topic, cfg, catalog, log=log)
            _unique_slug(s, history)
            tl = timeline.build(s, vcfg, workdir, max_s, log=log)
            return s, tl, topic, backlog, before
        except writer.WriteFailed as e:
            reason = str(e)
        except timeline.TooLong as e:
            reason = f"too long: narration {e.seconds:.1f}s"
        log(f"Topic {topic.id} failed: {reason}")
        if topic_text:
            raise RuntimeError(f"the topic {topic_text!r} failed: {reason}")
        topics.mark(backlog, topic.id, "failed", reason[:300], date)
        if persist:
            save_backlog(backlog, before, workdir)
        else:
            log(f"Topic {topic.id} kept queued in topics/backlog.yaml (nothing is published by this run)")
    raise RuntimeError(f"{tried} topics failed in a row; nothing to publish")


def _drop_stocked(path, topic, backlog, before, workdir, date, reason, persist) -> None:
    """A stocked story that can't be used (too long, render error): out of the stock, its topic marked failed."""
    log(f"Stocked story {Path(path).name} dropped: {reason}")
    if not persist:
        return
    stock.note_done(workdir, path, reason)
    if backlog is not None and topic is not None:
        try:
            topics.mark(backlog, topic.id, "failed", reason[:300], date)
            save_backlog(backlog, before, workdir)
        except KeyError:
            pass


def make_short(cfg: dict, history: History, session: str, date: str, story_path: str | None = None,
               topic_text: str | None = None, log=log, persist: bool = True, reuse: bool = False,
               use_stock: bool = False) -> dict | None:
    """Make one Short in output/<stamp>-<session>/: short.mp4 (YouTube mix), short_fb.mp4 (Facebook mix),
    thumbnail.jpg, story.json, timeline.json, metadata.json. Raises on failure (nothing is published).
    `use_stock`: take the oldest suitable story from stories/stock/ first (no --story / --topic)."""
    workdir = OUTPUT / f"{now_utc().strftime('%Y%m%d-%H%M%S')}-{session}"
    workdir.mkdir(parents=True, exist_ok=True)
    catalog = story_mod.load_catalog()
    video_cfg = cfg.get("video") or {}
    max_s = float(video_cfg.get("max_seconds", 60))
    topic = backlog = before = s = stock_path = None
    if use_stock and not story_path and not topic_text:
        picked = stock.pick(STOCK, history, catalog, log=log,
                            drop=(lambda p, why: stock.note_done(workdir, p, why)) if persist else None)
        if picked:
            stock_path, raw = picked
            s, topic = stock.plain(raw), stock.topic_of(raw)
            backlog = topics.load(BACKLOG) if topic else None
            before = None if backlog is None else [dict(e) for e in backlog]
            log(f"Story from the stock: {stock_path.name} ({s['title']}; {len(stock.items(STOCK)) - 1} left)")
            try:
                tl = timeline.build(s, cfg["voice"], workdir, max_s, log=log)
            except timeline.TooLong as e:
                _drop_stocked(stock_path, topic, backlog, before, workdir, date,
                              f"too long: narration {e.seconds:.1f}s", persist)
                topic = backlog = before = s = stock_path = None
        else:
            log("The story stock is empty; writing one now.")
    if s is not None:
        pass
    elif story_path:
        s = json.loads(Path(story_path).read_text(encoding="utf-8"))
        problems = story_mod.validate(s, catalog)
        if problems:
            raise RuntimeError(f"story {story_path} is invalid: " + "; ".join(problems[:8]))
        log(f"Story from {story_path}: {s['title']}")
        if not reuse:  # a re-run for a missed platform keeps the published story's slug
            _unique_slug(s, history)
        tl = timeline.build(s, cfg["voice"], workdir, max_s, log=log)
    else:
        s, tl, topic, backlog, before = _write_story(cfg, history, date, catalog, topic_text, workdir, log, persist)

    tracks = soundtrack.load_tracks(log=log)
    yt = soundtrack.pick_track(tracks, s["music_mood"], "youtube", s["slug"])
    fb = soundtrack.pick_track(tracks, s["music_mood"], "facebook", s["slug"])
    log(f"Music: YouTube {yt['file'] if yt else 'none'}, Facebook {fb['file'] if fb else 'none'}"
        + ("" if fb else " (no track cleared for Facebook: the Reel has no music)"))
    db = float(video_cfg.get("music_db", -20))
    mix_yt = soundtrack.mix(workdir / "voice.wav", tl, s, yt, workdir / "mix_yt.wav", db)
    mix_fb = mix_yt if fb is yt else soundtrack.mix(workdir / "voice.wav", tl, s, fb, workdir / "mix_fb.wav", db)
    try:
        video = studio.render(s, tl, workdir, log=log, scale=float(video_cfg.get("render_scale") or 1.0),
                              timeout_minutes=float(video_cfg.get("render_timeout_minutes") or 45))
    except Exception as e:
        if stock_path:  # never retried: the next run would pick the same broken story
            _drop_stocked(stock_path, topic, backlog, before, workdir, date, f"render failed: {str(e)[:200]}", persist)
        raise
    short = studio.mux(video, mix_yt, workdir / "short.mp4")
    short_fb = workdir / "short_fb.mp4"
    if mix_fb is mix_yt:
        shutil.copyfile(short, short_fb)
    else:
        studio.mux(video, mix_fb, short_fb)
    thumb = studio.thumbnail(short, workdir / "thumbnail.jpg")
    meta = metadata.build(s, yt, cfg)
    caption = metadata.reel_caption(s, fb, cfg)
    (workdir / "metadata.json").write_text(json.dumps({**meta, "fb_caption": caption}, indent=2, ensure_ascii=False))
    (workdir / "story.json").write_text(json.dumps(s, indent=2, ensure_ascii=False))
    entry = {"date": date, "brief_date": date, "published_at": now_utc().isoformat(timespec="seconds"),
             "session": session, "kind": "short", "slug": s["slug"], "title": meta["title"],
             "category": s.get("category"), "format": s.get("format"), "topic_id": topic.id if topic else None,
             "voice": tl.get("voice"), "music_yt": yt["file"] if yt else None, "music_fb": fb["file"] if fb else None,
             "seconds": round(float(tl["duration"]), 1),
             "source": "stock" if stock_path else ("story" if story_path else "writer")}
    log(f"Made {s['slug']}: {tl['duration']:.1f}s → {short}")
    return {"video": short, "video_fb": short_fb, "thumbnail": thumb, "meta": meta, "fb_caption": caption,
            "entry": entry, "story": s, "topic": topic, "backlog": backlog, "backlog_before": before,
            "workdir": workdir, "stock_path": stock_path}


def publish(made: dict, pending: list[str], cfg: dict) -> tuple[dict, list[str]]:
    """Each platform on its own: a failure is logged and never blocks (or repeats) the other.
    Returns (entry with the ids it got, failed platforms)."""
    entry, failed = dict(made["entry"]), []
    if "youtube" in pending:
        try:
            from autopilot import youtube
            entry["video_id"] = youtube.upload(made["video"], made["meta"], cfg, log=log)
            if cfg["upload"].get("set_thumbnail", True):
                youtube.set_thumbnail(entry["video_id"], made["thumbnail"], log=log)
            comment = str((made.get("story") or {}).get("comment") or "").strip()
            if cfg["upload"].get("first_comment", True) and comment:
                cid = youtube.post_comment(entry["video_id"], comment, log=log)
                if cid:
                    entry["comment_id"] = cid
        except Exception as e:
            log(f"YouTube upload failed: {e}")
            failed.append("youtube")
    if "facebook" in pending:
        try:
            from autopilot import facebook
            entry["fb_reel_id"] = facebook.publish_reel(made["video_fb"], made["fb_caption"], cfg,
                                                        cover=made["thumbnail"], log=log)
        except Exception as e:
            log(f"Facebook Reel failed: {e}")
            failed.append("facebook")
    return entry, failed


def _after_publish(made: dict, cfg: dict, history: History, date: str) -> None:
    """Save the story (stories/published/<slug>.json), mark its topic used, refill a low backlog. The workflow
    commits these from output/<stamp>/ (story.json, backlog_changes.json) after resetting to origin/main."""
    PUBLISHED.mkdir(parents=True, exist_ok=True)
    (PUBLISHED / f"{made['story']['slug']}.json").write_text(json.dumps(made["story"], indent=2, ensure_ascii=False))
    if made.get("stock_path"):
        stock.note_done(made["workdir"], made["stock_path"], "published")
    backlog, topic = made.get("backlog"), made.get("topic")
    if backlog is None or topic is None:
        return
    try:
        topics.mark(backlog, topic.id, "used", None, date)
    except KeyError:
        return
    before, workdir = made.get("backlog_before"), made.get("workdir")
    save_backlog(backlog, before, workdir)
    refill(cfg, history, backlog, before=before, workdir=workdir)


# ─── the stock (stories written ahead) ─────────────────────────────────────
def stage_sheets(cfg: dict, history: History, catalog: dict, workdir: Path, log=log) -> int:
    """The owner's Short scripts (sheets/*.xlsx|csv, format short) → staged stories in the stock, before anything
    the writer makes. A sheet with problems is moved to sheets/failed/ with the reasons (by the Save step); Gemini
    down → the sheets wait for the next run. Returns how many were staged."""
    waiting = sheets.pending(SHEETS, "short")
    if not waiting:
        return 0
    log(f"Sheets: {len(waiting)} Short script(s) waiting: {', '.join(p.name for p in waiting)}")
    taken, n = {s.get("slug") for _, s in stock.items(STOCK)}, 0
    for path in waiting:
        try:
            s = sheets.stage_short(sheets.read(path), cfg, catalog, log=log)
        except sheets.SheetError as e:
            log(f"Sheet {path.name} rejected: {e}")
            sheets.note(workdir, path, "failed", e.problems)
            continue
        except RuntimeError as e:
            log(f"Sheets: Gemini unavailable, the sheets wait for the next run ({str(e)[:200]})")
            break
        _unique_slug(s, history, taken)
        taken.add(s["slug"])
        p = stock.put(s, None, workdir, now_utc().isoformat(timespec="seconds"), source=f"sheet:{path.name}")
        sheets.note(workdir, path, "staged")
        n += 1
        log(f"Stocked {p.name} from the sheet {path.name}: {s['title']}")
    return n


def stock_run(cfg: dict, history: History, log=log) -> int:
    """Write stories until gus.stock_target are stocked: research + story + checks only (no voice, no render).
    Each lands in output/<stamp>-stock/stock/ and its topic is marked "stocked"; the stock workflow's Save step
    copies them into stories/stock/. Returns 1 only when stories were needed and none could be written."""
    gus = cfg.get("gus") or {}
    target, max_failed = int(gus.get("stock_target", 4)), int(gus.get("max_topics", 3))
    now = now_utc()
    date, workdir = now.strftime("%Y-%m-%d"), OUTPUT / f"{now.strftime('%Y%m%d-%H%M%S')}-stock"
    catalog = story_mod.load_catalog()
    from_sheets = stage_sheets(cfg, history, catalog, workdir, log)
    have = stock.items(STOCK)
    need = target - len(have) - from_sheets
    log(f"Stock: {len(have) + from_sheets} stocked ({', '.join(p.stem for p, _ in have) or 'none'}"
        f"{f' + {from_sheets} from sheets' if from_sheets else ''}), target {target}")
    if need <= 0:
        log("The stock is full; nothing to write.")
        return 0
    backlog = topics.load(BACKLOG)
    before = [dict(e) for e in backlog]
    recent = history.stories() + [{"category": s.get("category"), "format": s.get("format")} for _, s in have]
    titles = history.titles() + [s.get("title", "") for _, s in have]
    taken = {s.get("slug") for _, s in have}
    written = failed = 0
    refilled = False
    weights = analytics.category_weights(history, cfg, log)
    while written < need and failed < max_failed:
        topic = topics.next_topic(backlog, titles, recent, log=log, weights=weights)
        if topic is None and not refilled:
            refill(cfg, history, backlog, log, True, before, workdir)
            refilled = True
            topic = topics.next_topic(backlog, titles, recent, log=log, weights=weights)
        if topic is None:
            log("Stock: no usable queued topic left")
            break
        log(f"Stock topic: {topic.title_idea} ({topic.category or 'any category'}, {topic.format})")
        try:
            s = writer.write(topic, cfg, catalog, log=log)
        except writer.WriteFailed as e:
            log(f"Topic {topic.id} failed: {e}")
            topics.mark(backlog, topic.id, "failed", str(e)[:300], date)
            failed += 1
            continue
        except RuntimeError as e:  # Gemini unreachable: stop without burning topics
            log(f"Stock: Gemini unavailable, stopping ({str(e)[:200]})")
            break
        _unique_slug(s, history, taken)
        path = stock.put(s, topic, workdir, now_utc().isoformat(timespec="seconds"))
        topics.mark(backlog, topic.id, "stocked", None, date)
        taken.add(s["slug"])
        titles.append(s.get("title", ""))
        recent.append({"category": s.get("category"), "format": s.get("format")})
        written += 1
        log(f"Stocked {path.name}: {s['title']} ({story_mod.words(s)} words)")
    if topics.changes(before, backlog)["marks"] or topics.changes(before, backlog)["added"]:
        save_backlog(backlog, before, workdir)
    refill(cfg, history, backlog, log, True, before, workdir)
    log(f"Stock: wrote {written}, {len(have) + from_sheets + written} stocked")
    return 0 if written or from_sheets else 1


# ─── the edition ───────────────────────────────────────────────────────────
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Gus Explains: make and publish one Short")
    p.add_argument("--session", default="", help="short_a | short_b (the edition; required)")
    p.add_argument("--platforms", default="all", help="all | youtube | facebook | youtube,facebook")
    p.add_argument("--scheduled", action="store_true",
                   help="timed run (outside timer / backup cron): gate, late/early skip, once per edition per day")
    p.add_argument("--as-edition", action="store_true", help="manual run that fills today's slot (timed run skips)")
    p.add_argument("--force", action="store_true", help="timed run: make it even if this edition is already up today")
    p.add_argument("--no-upload", action="store_true", help="make it only, publish nowhere")
    p.add_argument("--story", default="", metavar="PATH", help="render this story JSON (skips the writer)")
    p.add_argument("--topic", default="", metavar="TEXT", help="write about this topic instead of the backlog's next")
    p.add_argument("--stock", action="store_true",
                   help="write stories ahead into stories/stock/ (up to gus.stock_target); no render, no upload")
    args = p.parse_args(argv)

    cfg = load_config()
    if args.stock:
        if args.scheduled and not (cfg.get("gus") or {}).get("enabled", False):
            log(GATE_OFF)
            return 0
        return stock_run(cfg, History(HISTORY))
    now = now_utc()
    today = now.strftime("%Y-%m-%d")
    session_key = (args.session or "").strip().lower()
    if session_key not in cfg["sessions"]:
        log(f"Unknown edition {session_key!r}. Choose one of: {', '.join(cfg['sessions'])}")
        return 1
    session = cfg["sessions"][session_key]
    label = session.get("label", session_key)

    if args.scheduled and not (cfg.get("gus") or {}).get("enabled", False):
        log(GATE_OFF)
        return 0
    if args.scheduled and session.get("start_utc"):
        late = minutes_late(now, session["start_utc"])
        log(f"Timed run for the {label} edition (due {session['start_utc']} UTC, started {late:+d} min)")
        if late > cfg["max_late_minutes"]:
            log(f"Started more than {cfg['max_late_minutes']} min late, so the {label} edition is skipped "
                "(it would clash with the next edition). Use Run workflow to make it anyway.")
            return 0
        if late < -30:
            log(f"Started {-late} min before {session['start_utc']} UTC, so the {label} edition is skipped. "
                "Check the timer's time and time zone.")
            return 0

    wanted = [x for x in (session.get("platforms") or PLATFORMS) if x in PLATFORMS]
    asked = (args.platforms or "all").strip().lower()
    if asked not in ("", "all"):
        req = {x.strip() for x in asked.split(",") if x.strip()}
        if req - set(PLATFORMS):
            log(f"Unknown platform(s) {sorted(req - set(PLATFORMS))}. Choose from: all, {', '.join(PLATFORMS)}")
            return 1
        wanted = [x for x in wanted if x in req]
    pending = []
    for plat in wanted:
        why = platform_off(plat, cfg)
        if why:
            log(f"{plat.title()} skipped: {why}")
        else:
            pending.append(plat)
    if args.no_upload:
        pending = []

    history = History(HISTORY)
    story_path, reuse = args.story or None, False
    if args.scheduled and not args.force and not args.no_upload:
        done = [x for x in pending if history.published_on(today, session_key, x)]
        if done:
            log(f"The {label} edition for {today} is already published on {', '.join(done)}.")
        if done and len(done) == len(pending):
            log("Nothing to do.")
            return 0
        if not pending:
            log(f"No platform to publish the {label} edition to; nothing to do.")
            return 0
        pending = [x for x in pending if x not in done]
        if done and not story_path:  # a re-run for the platform the first run missed: the same story
            prev = history.today_story(today, session_key)
            saved = PUBLISHED / f"{prev['slug']}.json" if prev else None
            if saved and saved.exists():
                story_path, reuse = str(saved), True
                log(f"Re-making {prev['slug']} for {', '.join(pending)} from {saved}")
            else:
                log("The earlier story of this slot isn't saved; a new one is made for the missing platform.")
    if not args.scheduled:
        log("Manual run: " + ("makes it only (--no-upload)." if args.no_upload else "makes and publishes now"
                              + (" and fills today's slot." if args.as_edition else
                                 "; the timed run of this edition still goes ahead.")))
    log(f"Edition: {label} → {', '.join(pending) or 'no upload'}")

    try:
        made = make_short(cfg, history, session_key, today, story_path=story_path, topic_text=args.topic or None,
                          persist=bool(pending), reuse=reuse,
                          use_stock=bool(pending) and (cfg.get("gus") or {}).get("use_stock", True))
    except Exception as e:
        log(f"Short failed: {e}")
        return 1
    if made is None:
        return 1
    if not pending:
        log(f"Made only (nothing published): {made['workdir']}")
        return 0
    entry, failed = publish(made, pending, cfg)
    if any(entry.get(k) for k in ID_KEYS):
        entry["trigger"] = "timed" if args.scheduled else "manual"
        entry["counts"] = bool(args.scheduled or args.as_edition)
        entry["platforms"] = [x for x, keys in PLATFORM_IDS.items() if any(entry.get(k) for k in keys)]
        # the workflow merges this file into the latest data/history.json (safe with parallel runs)
        (Path(made["workdir"]) / "history_entry.json").write_text(json.dumps(entry, indent=2, ensure_ascii=False))
        history.add(entry)
        history.save()
        _after_publish(made, cfg, history, today)
    if failed:
        log(f"Not published on: {', '.join(failed)} (see the errors above)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
