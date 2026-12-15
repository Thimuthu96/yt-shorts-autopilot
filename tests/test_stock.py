"""Story stock: python main.py --stock writes ahead; a publishing run takes the oldest suitable stocked story."""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main as M  # noqa: E402
from autopilot import soundtrack, stock, studio, timeline, topics, writer  # noqa: E402
from autopilot import story as story_mod  # noqa: E402
from autopilot.history import History  # noqa: E402
from tests.test_main import DUE, REAL_MAKE, SAMPLE, TODAY, env  # noqa: E402,F401

CATS = ("history", "science", "psychology", "engineering", "what_if", "luck_games")


def _backlog(n=6):
    topics.save(M.BACKLOG, [{"id": f"t{i}", "title_idea": f"Distinct idea {w}", "category": c, "format": "explainer",
                             "angle": "a", "status": "queued", "used_on": None, "reason": None}
                            for i, (c, w) in enumerate(zip(CATS[:n], ("alpha", "bravo", "charlie", "delta", "echo",
                                                                      "foxtrot")))])


def _story(topic):
    s = copy.deepcopy(SAMPLE)
    s["slug"], s["title"], s["category"] = f"story-{topic.id}", f"Story About {topic.title_idea}", topic.category
    return s


def _stock_files():
    return sorted(M.OUTPUT.glob("*-stock/stock/*.json"))


def test_stock_run_writes_up_to_target_and_marks_topics(env, monkeypatch):
    _backlog()
    env["cfg"]["gus"]["stock_target"] = 3
    monkeypatch.setattr(writer, "write", lambda topic, cfg, catalog, log=print: _story(topic))
    monkeypatch.setattr(writer, "propose_topics", lambda *a, **k: [])
    assert M.main(["--stock"]) == 0
    files = _stock_files()
    assert [f.stem for f in files] == ["story-t0", "story-t1", "story-t2"]
    saved = json.loads(files[0].read_text())
    assert saved["_stock"]["topic_id"] == "t0" and story_mod.validate(stock.plain(saved), story_mod.load_catalog()) == []
    bl = topics.load(M.BACKLOG)
    assert [e["status"] for e in bl] == ["stocked"] * 3 + ["queued"] * 3
    # the Save step resets to origin/main and re-applies: same backlog
    (ch,) = M.OUTPUT.glob("*-stock/backlog_changes.json")
    _backlog()
    assert topics.apply(topics.load(M.BACKLOG), json.loads(ch.read_text())) == bl


def test_stock_full_writes_nothing(env, monkeypatch):
    M.STOCK.mkdir()
    for i in range(4):
        (M.STOCK / f"s{i}.json").write_text(json.dumps({**SAMPLE, "slug": f"s{i}"}))
    monkeypatch.setattr(writer, "write", lambda *a, **k: pytest.fail("the stock is full"))
    assert M.main(["--stock"]) == 0


def test_stock_run_stops_when_gemini_is_down(env, monkeypatch):
    _backlog()

    def down(*a, **k):
        raise RuntimeError("All Gemini models failed")
    monkeypatch.setattr(writer, "write", down)
    monkeypatch.setattr(writer, "propose_topics", lambda *a, **k: [])
    assert M.main(["--stock"]) == 1
    assert all(e["status"] == "queued" for e in topics.load(M.BACKLOG))  # no topic burned


def test_stock_run_gate(env, monkeypatch):
    env["cfg"]["gus"]["enabled"] = False
    monkeypatch.setattr(writer, "write", lambda *a, **k: pytest.fail("gate is off"))
    assert M.main(["--stock", "--scheduled"]) == 0


def _stock_two():
    M.STOCK.mkdir(exist_ok=True)
    for i, (cat, when) in enumerate((("history", "2026-11-19T09:00:00"), ("science", "2026-11-19T09:05:00"))):
        topic = topics.Topic(f"t{i}", f"Distinct idea {i}", cat, "explainer", "a")
        stock.put(_story(topic), topic, M.STOCK.parent, when)


@pytest.fixture
def fast_make(env, monkeypatch):
    """The real make_short with voice, mix and render stubbed (no ffmpeg, no Chromium)."""
    monkeypatch.setattr(M, "make_short", REAL_MAKE)
    monkeypatch.setattr(timeline, "build", lambda s, *a, **k: {"duration": 40.0, "voice": "v"})
    monkeypatch.setattr(soundtrack, "load_tracks", lambda log=print: [])
    monkeypatch.setattr(soundtrack, "mix", lambda voice, tl, s, track, out, db: out)

    def render(s, tl, workdir, **k):
        if env.get("render_fail"):
            raise studio.RenderError("frame 3: boom")
        return Path(workdir) / "video.mp4"
    monkeypatch.setattr(studio, "render", render)
    monkeypatch.setattr(studio, "mux", lambda video, mix, out: Path(out).write_bytes(b"x") or Path(out))
    monkeypatch.setattr(studio, "thumbnail", lambda short, out: out)
    return env


def test_publish_takes_the_oldest_stocked_story_and_marks_it_used(fast_make, monkeypatch):
    _backlog()
    topics.mark(bl := topics.load(M.BACKLOG), "t0", "stocked", None, TODAY)
    topics.mark(bl, "t1", "stocked", None, TODAY)
    topics.save(M.BACKLOG, bl)
    _stock_two()
    monkeypatch.setattr(writer, "write", lambda *a, **k: pytest.fail("the writer isn't needed"))
    monkeypatch.setattr(writer, "propose_topics", lambda *a, **k: [])
    assert M.main(["--session", "short_a", "--scheduled", "--platforms", "youtube"]) == 0
    entry = History(M.HISTORY).stories()[-1]
    assert entry["slug"] == "story-t0" and entry["source"] == "stock" and entry["topic_id"] == "t0"
    assert topics.load(M.BACKLOG)[0]["status"] == "used"
    (done,) = M.OUTPUT.glob("*-short_a/stock_done.json")
    assert json.loads(done.read_text()) == [{"file": "story-t0.json", "why": "published"}]
    published = json.loads((M.PUBLISHED / "story-t0.json").read_text())
    assert "_stock" not in published


def test_stock_rotation_skips_same_category(fast_make, monkeypatch):
    M.HISTORY.write_text(json.dumps({"videos": [{"brief_date": "2026-11-19", "session": "short_b", "slug": "old",
                                                 "title": "Old", "category": "history", "video_id": "a"}]}))
    _stock_two()
    picked = stock.pick(M.STOCK, History(M.HISTORY), story_mod.load_catalog(), log=lambda *a: None)
    assert picked[0].name == "story-t1.json"  # t0 is history again


def test_invalid_or_published_stock_is_dropped(env, tmp_path):
    _stock_two()
    bad = json.loads((M.STOCK / "story-t0.json").read_text())
    bad["beats"][2]["events"] = [{"at_word": 0, "do": "impact", "at": [0, 0, 0], "impact": "sparks"}]
    (M.STOCK / "story-t0.json").write_text(json.dumps(bad))
    M.HISTORY.write_text(json.dumps({"videos": [{"brief_date": "2026-11-19", "session": "short_b",
                                                 "slug": "story-t1", "title": "x", "video_id": "a"}]}))
    dropped = []
    assert stock.pick(M.STOCK, History(M.HISTORY), story_mod.load_catalog(), log=lambda *a: None,
                      drop=lambda p, why: dropped.append((p.name, why))) is None
    assert [d[0] for d in dropped] == ["story-t0.json", "story-t1.json"]
    assert "unknown impact" in dropped[0][1] and "already published" in dropped[1][1]


def test_too_long_stocked_story_is_dropped_and_the_writer_steps_in(fast_make, monkeypatch):
    _backlog()
    _stock_two()
    calls = []

    def build(s, *a, **k):
        calls.append(s["slug"])
        if s["slug"] == "story-t0":
            raise timeline.TooLong(66.0)
        return {"duration": 40.0, "voice": "v"}
    monkeypatch.setattr(timeline, "build", build)
    monkeypatch.setattr(writer, "write", lambda topic, cfg, catalog, log=print: _story(topic))
    monkeypatch.setattr(writer, "propose_topics", lambda *a, **k: [])
    assert M.main(["--session", "short_a", "--scheduled", "--platforms", "youtube"]) == 0
    assert calls[0] == "story-t0" and History(M.HISTORY).stories()[-1]["source"] == "writer"
    (done,) = M.OUTPUT.glob("*-short_a/stock_done.json")
    assert json.loads(done.read_text())[0] == {"file": "story-t0.json", "why": "too long: narration 66.0s"}


def test_render_error_drops_the_stocked_story(fast_make, monkeypatch):
    _backlog()
    _stock_two()
    fast_make["render_fail"] = True
    assert M.main(["--session", "short_a", "--scheduled", "--platforms", "youtube"]) == 1
    (done,) = M.OUTPUT.glob("*-short_a/stock_done.json")
    assert "render failed" in json.loads(done.read_text())[0]["why"]
    assert topics.load(M.BACKLOG)[0]["status"] == "failed"


def test_no_upload_never_takes_from_the_stock(fast_make, monkeypatch):
    _backlog()
    _stock_two()
    monkeypatch.setattr(writer, "write", lambda topic, cfg, catalog, log=print: _story(topic))
    assert M.main(["--session", "short_a", "--no-upload"]) == 0
    assert not list(M.OUTPUT.glob("*/stock_done.json"))
    assert len(list(M.STOCK.glob("*.json"))) == 2


def test_cli_add_and_done(tmp_path):
    out, dest = tmp_path / "out", tmp_path / "stock"
    out.mkdir()
    (out / "a.json").write_text("{}")
    (out / "b.json").write_text("{}")
    assert stock._main(["add", "--stock", str(dest), str(out / "a.json"), str(out / "b.json")]) == 0
    assert sorted(p.name for p in dest.iterdir()) == ["a.json", "b.json"]
    done = tmp_path / "stock_done.json"
    done.write_text(json.dumps([{"file": "a.json", "why": "published"}, {"file": "../evil.json", "why": "x"}]))
    assert stock._main(["done", "--stock", str(dest), str(done)]) == 0
    assert sorted(p.name for p in dest.iterdir()) == ["b.json"]
