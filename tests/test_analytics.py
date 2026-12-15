"""Category weights from views, and the weighted topic pick (no network)."""
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopilot import analytics, topics  # noqa: E402
from autopilot.history import History  # noqa: E402

CFG = {"gus": {"analytics": {"window_days": 90, "settle_days": 3}}}
TODAY = date(2026, 12, 15)


class FakeHistory:
    def __init__(self, entries):
        self.entries = entries

    def stories(self):
        return self.entries


def _e(vid, cat, day):
    return {"slug": vid, "video_id": vid, "category": cat, "brief_date": day}


class Query:
    def __init__(self, views, seen):
        self.views, self.seen = views, seen

    def reports(self):
        return self

    def query(self, **kw):
        self.seen.append(kw)
        ids = kw["filters"].removeprefix("video==").split(",")
        self.rows = [[i, self.views[i]] for i in ids if i in self.views]
        return self

    def execute(self):
        return {"rows": self.rows}


def test_weights_from_views():
    h = FakeHistory([_e("a", "what_if", "2026-12-01"), _e("b", "what_if", "2026-12-02"),
                     _e("c", "science", "2026-12-01"), _e("d", "science", "2026-12-03"),
                     _e("e", "history", "2026-12-04"),  # only one: stays 1.0
                     _e("f", "luck_games", "2026-12-14")])  # too fresh: not counted
    seen = []
    w = analytics.category_weights(h, CFG, log=lambda *a: None, today=TODAY,
                                   client=Query({"a": 2000, "b": 1600, "c": 400, "d": 500, "e": 3000}, seen))
    assert seen[0]["ids"] == "channel==MINE" and "f" not in seen[0]["filters"]
    # mean of the 5 counted = 1500 → what_if 1800/1500 = 1.2, science 450/1500 = 0.3 → clamped to 0.5
    assert w["what_if"] == 1.2 and w["science"] == 0.5 and w["history"] == 1.0 and w["levels"] == 1.0
    assert set(w) == set(topics.CATEGORIES)


def test_weights_none_when_api_fails_or_disabled(monkeypatch):
    h = FakeHistory([_e("a", "what_if", "2026-12-01")])

    def boom():
        raise RuntimeError("invalid_scope")
    monkeypatch.setattr(analytics, "_client", boom)
    logs = []
    assert analytics.category_weights(h, CFG, log=logs.append, today=TODAY) is None
    assert "views unavailable" in logs[0]
    assert analytics.category_weights(h, {"gus": {"analytics": {"enabled": False}}}, today=TODAY) is None
    assert analytics.category_weights(FakeHistory([]), CFG, log=lambda *a: None, today=TODAY) is None


def _bl(*cats):
    return [{"id": f"t{i}", "title_idea": f"Unique idea {w}", "category": c, "format": "explainer", "status": "queued"}
            for i, (c, w) in enumerate(zip(cats, "abcdefgh"))]


def test_weighted_pick_owes_the_strong_category():
    recent = [{"category": c} for c in ("history", "science", "history", "science", "psychology")]
    w = {c: 1.0 for c in topics.CATEGORIES} | {"what_if": 2.0}
    t = topics.next_topic(_bl("science", "history", "what_if"), [], recent, log=lambda *a: None, weights=w)
    assert t.category == "what_if"
    # without weights: backlog order (rotation only)
    assert topics.next_topic(_bl("science", "history", "what_if"), [], recent, log=lambda *a: None).category == "science"


def test_weighted_pick_keeps_rotation_and_variety():
    w = {c: 1.0 for c in topics.CATEGORIES} | {"what_if": 2.0}
    recent = [{"category": "what_if"}]
    t = topics.next_topic(_bl("what_if", "science"), [], recent, log=lambda *a: None, weights=w)
    assert t.category == "science"  # never twice in a row
    # what_if already has more than its share of the last 20 → another category is owed first
    recent = [{"category": "what_if"}] * 12 + [{"category": "science"}] * 7 + [{"category": "psychology"}]
    t = topics.next_topic(_bl("what_if", "history"), [], recent, log=lambda *a: None, weights=w)
    assert t.category == "history"
