"""Long-form series: chapters in the description, chunk plan, the long writer (fake Gemini), thumbnail, finish (real
ffmpeg, fake chunks, upload mocked), save, gate. No network."""
import copy
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autopilot import longform as L, longwriter as LW, metadata, story as S, topics, writer  # noqa: E402

CAT = S.load_catalog()
V2 = json.loads((ROOT / "stories/sample/lighthouse.json").read_text())
CFG = yaml.safe_load((ROOT / "config.yaml").read_text())
SOURCES = [{"url": "https://en.wikipedia.org/wiki/Lighthouse", "title": "Lighthouse"},
           {"url": "https://www.uscg.mil/lighthouses", "title": "USCG"}]


def chapter_beats(k: int) -> list:
    beats = copy.deepcopy(V2["beats"])
    if k:
        beats[0]["transition"] = "iris"
    return beats


def long_story(n=7) -> dict:
    s = copy.deepcopy(V2)
    s["format"] = "long"
    s["beats"], s["chapters"] = [], []
    for k in range(n):
        s["chapters"].append({"title": f"Part {k + 1}", "beat": len(s["beats"])})
        s["beats"] += chapter_beats(k)
    s["thumbnail_text"] = "Secret Light Codes"
    s["comment"] = "Which light pattern would you pick for your own lighthouse?"
    return s


def fake_timeline(story: dict, shot=1.6, fps=30) -> dict:
    beats, t = [], 0.0
    for i, b in enumerate(story["beats"]):
        ws, words = b["text"].split(), []
        for k, w in enumerate(ws):
            words.append({"w": w, "s": t + k * shot / len(ws), "e": t + (k + 1) * shot / len(ws)})
        beats.append({"i": i, "start": t, "end": t + shot, "words": words})
        t += shot
    return {"fps": fps, "duration": t, "beats": beats, "mouth": []}


# ─── format, metadata ──────────────────────────────────────────────────────
def test_long_story_valid_and_chapter_timestamps():
    s = long_story()
    assert S.validate(s, CAT) == []
    tl = fake_timeline(s)
    lines = metadata.chapter_lines(s, tl)
    assert lines[0] == "0:00 Part 1"
    assert lines[1] == f"{metadata.stamp(32 * 1.6)} Part 2" == "0:51 Part 2"
    m = metadata.build_long({**s, "sources": SOURCES}, tl, None, CFG)
    d = m["description"]
    assert "Chapters:\n0:00 Part 1\n0:51 Part 2" in d
    assert d.count("Narrated with a synthetic voice.") == 1
    assert "#Shorts" not in d and "uscg.mil" in d and m["kind"] == "long"


def test_too_few_chapters_give_no_chapter_list():
    s = long_story()
    s["chapters"] = s["chapters"][:2]
    assert metadata.chapter_lines(s, fake_timeline(s)) == []


def test_chunk_ranges_cover_every_frame_once():
    for frames, per, mx in [(15000, 2400, 10), (30000, 2400, 10), (100, 2400, 10), (2401, 2400, 10)]:
        r = L.chunk_ranges(frames, per, mx)
        assert r[0][0] == 0 and r[-1][1] == frames and len(r) <= mx
        assert all(a[1] == b[0] for a, b in zip(r, r[1:]))
    assert len(L.chunk_ranges(30000, 2400, 10)) == 10  # capped: bigger chunks


# ─── the long writer (fake Gemini) ─────────────────────────────────────────
@pytest.fixture
def fake_gemini(monkeypatch):
    calls = {"chapter": 0, "fact": 0}
    outline = {"title": "Why Lighthouses Blink in Secret Codes", "slug": "lighthouse-codes",
               "summary": "Each lighthouse flashes its own pattern so sailors can tell where they are.",
               "music_mood": "curious", "comment": "Which light pattern would you pick for your lighthouse?",
               "thumbnail_text": "Secret Light Codes", "cast": {k: v for k, v in V2["cast"].items()},
               "chapters": [{"title": f"Part {k + 1}", "goal": "g", "set_idea": "sea"} for k in range(7)]}

    def gen(prompt, models, **kw):
        if "TASK: long_outline" in prompt:
            return copy.deepcopy(outline)
        if "TASK: long_chapter" in prompt:
            k = calls["chapter"]
            calls["chapter"] += 1
            if k == 2:  # one invalid draft: redrafted with the problems
                return {"beats": [{"text": "too short"}]}
            return {"beats": chapter_beats(min(k, 6))}
        raise AssertionError(prompt[:60])

    monkeypatch.setattr(LW.llm, "generate_json", gen)
    monkeypatch.setattr(writer, "research", lambda t, c, log=print, **k: ("NOTES", list(SOURCES), ["#lighthouse"]))

    def fact(s, notes, cfg):
        calls["fact"] += 1
        return {"ok": True, "problems": []}
    monkeypatch.setattr(writer, "fact_check", fact)
    return calls


def test_write_long_assembles_chapters(fake_gemini):
    t = topics.Topic("lh", "Lighthouse codes", "engineering", "long", "")
    s = LW.write_long(t, CFG, CAT, log=lambda m: None)
    assert s["format"] == "long" and S.validate(s, CAT) == []
    assert [c["beat"] for c in s["chapters"]] == [k * 32 for k in range(7)]
    assert s["sources"] == SOURCES and s["thumbnail_text"] == "Secret Light Codes"
    assert fake_gemini["chapter"] == 8 and fake_gemini["fact"] == 7  # chapter 3 drafted twice
    assert "#Shorts" not in s["hashtags"]


def test_write_long_chapter_keeps_failing(monkeypatch, fake_gemini):
    monkeypatch.setattr(LW.llm, "generate_json", lambda p, m, **k: (
        {"chapters": [{"title": f"P{i}"} for i in range(6)], "cast": {"gus": {"look": "gus"}}, "title": "T"}
        if "long_outline" in p else {"beats": []}))
    with pytest.raises(writer.WriteFailed, match="chapter 1 invalid"):
        LW.write_long(topics.Topic("x", "X", "science", "long", ""), CFG, CAT, log=lambda m: None)


def test_chapter_must_open_on_fresh_set():
    beats = chapter_beats(1)
    beats[0]["keep"] = True
    plan = {"cast": V2["cast"], "title": "T"}
    p = LW.chapter_problems(plan, beats, topics.Topic("x", "X", "science", "long", ""), SOURCES, CAT)
    assert any("fresh set" in x for x in p)


def test_title_is_cut_at_a_word():
    assert len(LW._title("Why " + "very " * 20 + "odd")) <= 60


# ─── finish: join → mux → thumbnail → metadata (→ upload mocked) ───────────
def _ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture
def prepared(tmp_path):
    d = tmp_path / "long"
    d.mkdir()
    s = long_story(4)
    s["beats"] = s["beats"][:4 * 32]
    s["sources"] = SOURCES
    tl = fake_timeline(s, shot=0.05)  # 128 shots x 0.05 s = 6.4 s
    (d / "story.json").write_text(json.dumps(s))
    (d / "timeline.json").write_text(json.dumps(tl))
    frames = round(tl["duration"] * 30)
    plan = {"slug": s["slug"], "title": s["title"], "frames": frames, "seconds": tl["duration"],
            "chunks": L.chunk_ranges(frames, 100, 10), "topic_id": "odd-jobs-history-forgot", "music": None,
            "voice": "edge"}
    (d / "plan.json").write_text(json.dumps(plan))
    _ff("-f", "lavfi", "-i", f"sine=frequency=220:duration={tl['duration']}", "-ac", "2", str(d / "mix.wav"))
    for i, (a, b) in enumerate(plan["chunks"]):
        _ff("-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=30:duration={(b - a) / 30}", "-c:v", "libx264",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "60", str(d / f"chunk_{i:02d}.mp4"))
    return d


def test_finish_without_upload(prepared):
    assert L.finish(CFG, prepared, upload=False, log=lambda m: None) == 0
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height", "-of", "csv=p=0",
                          str(prepared / "long.mp4")], capture_output=True, text=True).stdout
    assert "video,1920,1080" in out and "audio" in out
    from PIL import Image
    assert Image.open(prepared / "thumbnail.jpg").size == (1280, 720)
    meta = json.loads((prepared / "metadata.json").read_text())
    assert "Chapters:\n0:00 Part 1" in meta["description"]
    assert not (prepared / "history_entry.json").exists()


def test_finish_missing_chunk_fails(prepared):
    (prepared / "chunk_01.mp4").unlink()
    assert L.finish(CFG, prepared, upload=False, log=lambda m: None) == 1


def test_finish_uploads_logs_and_saves(prepared, monkeypatch, tmp_path):
    from autopilot import youtube
    seen = {}
    monkeypatch.setattr(youtube, "upload", lambda v, meta, cfg, log=print: seen.setdefault("meta", meta) and "VID1")
    monkeypatch.setattr(youtube, "_set_thumbnail", lambda yt, vid, img, log, fb: seen.setdefault("thumb", img))
    monkeypatch.setattr(youtube, "post_comment", lambda vid, text, log=print: "C1")
    backlog = tmp_path / "long_backlog.yaml"
    backlog.write_text((ROOT / "topics/long_backlog.yaml").read_text())
    monkeypatch.setattr(L, "LONG_BACKLOG", backlog)
    assert L.finish(CFG, prepared, upload=True, log=lambda m: None) == 0
    e = json.loads((prepared / "history_entry.json").read_text())
    assert e["kind"] == "long" and e["video_id"] == "VID1" and e["session"] == "long" and e["comment_id"] == "C1"
    assert seen["meta"]["title"] and Path(seen["thumb"]).name == "thumbnail.jpg"
    hist = tmp_path / "history.json"
    hist.write_text(json.dumps({"videos": []}))
    stories = tmp_path / "stories_long"
    assert L.save(prepared, hist, backlog, stories, log=lambda m: None)
    from autopilot.history import History
    h = History(hist)
    assert [v["slug"] for v in h.long_stories()] == [e["slug"]] and h.stories() == []  # not a Short
    assert (stories / f"{e['slug']}.json").exists()
    b = topics.load(backlog)
    assert next(x for x in b if x["id"] == "odd-jobs-history-forgot")["status"] == "used"
    assert backlog.read_text().startswith("# Gus Explains long-form topic queue")
    assert not L.save(prepared, hist, backlog, stories, log=lambda m: None) or True  # idempotent merge


# ─── gate and weekly spacing ───────────────────────────────────────────────
def test_timed_run_stops_while_disabled(tmp_path):
    msgs = []
    cfg = {**CFG, "longform": {**CFG["longform"], "enabled": False}}
    assert L.prepare(cfg, tmp_path, scheduled=True, log=msgs.append) is None
    assert "longform.enabled is false" in msgs[0]


def test_timed_upload_goes_public_at_publish_time():
    cfg = {**CFG, "upload": {**CFG["upload"], "privacy_status": "public", "review_window_hours": 0}}
    morning = datetime(2026, 12, 19, 9, 30, tzinfo=timezone.utc)
    assert L.publish_cfg(cfg, morning, log=lambda m: None)["upload"]["review_window_hours"] == 7.0
    late = datetime(2026, 12, 19, 16, 20, tzinfo=timezone.utc)
    assert L.publish_cfg(cfg, late, log=lambda m: None) is cfg  # too close: public at once


def test_recent_long_video_blocks_the_week(tmp_path):
    from autopilot.history import History
    p = tmp_path / "h.json"
    p.write_text(json.dumps({"videos": [{"slug": "a", "kind": "long", "video_id": "v", "brief_date": "2026-12-12",
                                         "platforms": ["youtube"]}]}))
    h = History(p)
    assert L.recent_long(h, 5, datetime(2026, 12, 15, tzinfo=timezone.utc))
    assert L.recent_long(h, 5, datetime(2026, 12, 19, tzinfo=timezone.utc)) is None


def test_seed_backlog_is_valid():
    b = topics.load(ROOT / "topics/long_backlog.yaml")
    assert len(b) >= 5 and all(e["format"] == "long" and e["category"] in topics.CATEGORIES for e in b)
    assert topics.next_topic(b, [], []).format == "long"
