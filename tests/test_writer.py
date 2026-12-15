import copy
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autopilot import llm, story, writer  # noqa: E402
from autopilot.topics import Topic  # noqa: E402

CAT = story.load_catalog()
SAMPLE = json.loads((ROOT / "stories/sample/lighthouse.json").read_text())
CFG = {"llm": {"model": "m1", "fallback_models": ["m2"]}}
TOPIC = Topic("t1", "Why Lighthouses Flash in Patterns", "engineering", "explainer", "a wait-really angle")
NOTES = ("VERDICT: TRUE\nFACTS:\n- facts [1]\nSOURCES:\n[1] Light characteristic - https://example.org/a\n"
         "[2] Fresnel lens - https://example.org/b\nHASHTAGS: #lighthouse #sailing #engineering")
GROUNDING = {"groundingChunks": [{"web": {"uri": "https://redirect/1", "title": "wikipedia.org"}},
                                 {"web": {"uri": "https://redirect/2", "title": "noaa.gov"}}]}


def good_draft():
    s = copy.deepcopy(SAMPLE)
    s["sources"] = []
    return s


class Fake:
    """Answers each prompt by its "### TASK:" line; queues per task, the last answer repeats."""

    def __init__(self, drafts=None, facts=None, hooks=None, grounded_error=None):
        self.drafts = drafts or [good_draft()]
        self.facts = facts or [{"ok": True, "problems": []}]
        self.hooks = hooks or [{"score": 9, "problems": []}]
        self.grounded_error = grounded_error
        self.prompts = {"draft_story": [], "fact_check": [], "hook_check": [], "research": []}
        self.tools = []

    def _next(self, q, n):
        return copy.deepcopy(q[min(n, len(q) - 1)])

    def text(self, prompt, models, tools=None, temperature=0.7, rounds=2):
        self.prompts["research"].append(prompt)
        self.tools.append(tools)
        if tools and self.grounded_error:
            raise RuntimeError(self.grounded_error)
        return NOTES, (GROUNDING if tools else {})

    def json(self, prompt, models, temperature=0.9):
        task = prompt.split("\n", 1)[0].replace("### TASK:", "").strip()
        self.prompts[task].append(prompt)
        n = len(self.prompts[task]) - 1
        if task == "draft_story":
            return self._next(self.drafts, n)
        if task == "fact_check":
            return self._next(self.facts, n)
        if task == "hook_check":
            return self._next(self.hooks, n)
        raise AssertionError(task)


@pytest.fixture
def fake(monkeypatch):
    def make(**kw):
        f = Fake(**kw)
        monkeypatch.setattr(llm, "generate_text", f.text)
        monkeypatch.setattr(llm, "generate_json", f.json)
        monkeypatch.setattr(writer, "_grounding_down", False)
        monkeypatch.setattr(writer, "TARGET_MAX", 999)  # the 162-word sample: length has its own tests
        monkeypatch.setattr(writer, "wiki_refs", lambda t, c, log=print, **k: [])
        monkeypatch.setattr(writer, "check_url", lambda u: {"https://redirect/1": "https://en.wikipedia.org/wiki/X",
                                                            "https://redirect/2": "https://www.noaa.gov/y"}.get(u, u))
        return f
    return make


def test_happy_path(fake):
    f = fake()
    s = writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert story.validate(s, CAT) == []
    assert [x["url"] for x in s["sources"]][:2] == ["https://en.wikipedia.org/wiki/X", "https://www.noaa.gov/y"]
    assert s["hashtags"][:3] == ["#lighthouse", "#sailing", "#engineering"]
    assert len(f.prompts["draft_story"]) == 1
    assert f.tools[0] == [{"google_search": {}}]
    p = f.prompts["draft_story"][0]
    for word in ("ship_deck", "fresnel_lens", "low_hero", "whipL", "run_to", "plank", "costume_keys", "at_word",
                 "If your ship got hit by a cannonball", "Never reuse its topic", "Why Lighthouses Flash in Patterns",
                 "act fields"):
        assert word in p, word


def test_invalid_first_draft_redrafts_once(fake):
    bad = good_draft()
    bad["beats"][3]["set"]["type"] = "moon_base"
    f = fake(drafts=[bad, good_draft()])
    s = writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert story.validate(s, CAT) == []
    assert len(f.prompts["draft_story"]) == 2
    assert "unknown set 'moon_base'" in f.prompts["draft_story"][1]
    assert "Your previous draft" in f.prompts["draft_story"][1]


def test_two_invalid_drafts_then_valid(fake):
    bad = good_draft()
    bad["beats"][3]["set"]["type"] = "moon_base"
    f = fake(drafts=[bad, bad, good_draft()])
    assert story.validate(writer.write(TOPIC, CFG, CAT, log=lambda *a: None), CAT) == []
    assert len(f.prompts["draft_story"]) == 3 and "moon_base" in f.prompts["draft_story"][2]


def test_three_invalid_drafts_fail(fake):
    bad = good_draft()
    bad["beats"][3]["set"]["type"] = "moon_base"
    f = fake(drafts=[bad])
    with pytest.raises(writer.WriteFailed, match="invalid story"):
        writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert len(f.prompts["draft_story"]) == 3


def test_malformed_draft_redrafted(fake):
    bad = good_draft()
    bad["beats"][2]["events"] = "fire"
    f = fake(drafts=[bad, good_draft()])
    writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert "events must be a list" in f.prompts["draft_story"][1]


def test_spatial_guidance_in_prompt(fake):
    f = fake()
    writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    p = f.prompts["draft_story"][0]
    for w in ("2.34 tall", "barrel 0.9 x 1.1", "x +- 0.325 * dist", "Signs: place them", "declared"):
        assert w in p, w


def test_hook_rescored_after_fact_check_redraft(fake):
    f = fake(facts=[{"ok": False, "problems": ["x"]}, {"ok": True}])
    writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert len(f.prompts["hook_check"]) == 2


def test_hook_number_and_filler_rules():
    s = good_draft()
    s["beats"][0]["text"], s["beats"][1]["text"] = "Lighthouses stand on one coast", "with half the sea,"
    assert any("second-person" in x for x in writer.hook_problems(s))
    s["beats"][1]["text"] = "with 3 dark rocks,"
    assert writer.hook_problems(s) == []
    d = good_draft()
    d["beats"][5]["text"] = "the subscriber count"  # "subscribe" only as a whole word
    assert not [x for x in writer._problems(d, CAT) if "subscribe" in x]
    d["beats"][5]["text"] = "so subscribe now"
    assert [x for x in writer._problems(d, CAT) if "subscribe" in x]


def test_fact_check_fails_twice(fake):
    f = fake(facts=[{"ok": False, "problems": ["the 1823 date is wrong"]}])
    with pytest.raises(writer.WriteFailed, match="fact-check failed"):
        writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert "fact-check: the 1823 date is wrong" in f.prompts["draft_story"][1]
    assert len(f.prompts["fact_check"]) == 2


def test_fact_check_redraft_passes(fake):
    f = fake(facts=[{"ok": False, "problems": ["x"]}, {"ok": True, "problems": []}])
    assert writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert len(f.prompts["draft_story"]) == 2


def test_one_working_source_fails(fake, monkeypatch):
    fake()
    monkeypatch.setattr(writer, "check_url", lambda u: "https://en.wikipedia.org/wiki/X" if u.endswith("/1") else None)
    with pytest.raises(writer.WriteFailed, match="not enough sources"):
        writer.write(TOPIC, CFG, CAT, log=lambda *a: None)


def test_grounding_429_falls_back(fake):
    f = fake(grounded_error="All Gemini models failed — m1: 429 rate limit: RESOURCE_EXHAUSTED")
    logs = []
    s = writer.write(TOPIC, CFG, CAT, log=logs.append)
    assert any("grounding unavailable" in x for x in logs)
    assert f.tools == [[{"google_search": {}}], None]
    assert [x["url"] for x in s["sources"]] == ["https://example.org/a", "https://example.org/b"]


def test_weak_hook_redrafts_once(fake):
    f = fake(hooks=[{"score": 4, "problems": ["plain fact"]}, {"score": 8}])
    writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert len(f.prompts["draft_story"]) == 2
    assert "hook: hook score 4/10" in f.prompts["draft_story"][1]


def test_hook_rules():
    s = good_draft()
    assert writer.hook_problems(s) == []
    s["beats"][0]["text"], s["beats"][1]["text"] = "Lighthouses stand on the coast", "beside the dark sea,"
    assert any("second-person" in x for x in writer.hook_problems(s))
    s["beats"][0]["text"] = "If you " + "very " * 16 + "long"
    assert any("words" in x for x in writer.hook_problems(s))


def test_hook_rules_still_broken_after_redraft(fake):
    s = good_draft()
    s["beats"][0]["text"], s["beats"][1]["text"] = "Lighthouses stand on the coast", "beside the dark sea,"
    fake(drafts=[s], hooks=[{"score": 3}])
    with pytest.raises(writer.WriteFailed, match="hook check failed"):
        writer.write(TOPIC, CFG, CAT, log=lambda *a: None)


def test_myth_verdict(fake, monkeypatch):
    fake()
    monkeypatch.setattr(llm, "generate_text", lambda *a, **k: ("VERDICT: MYTH\n", {}))
    with pytest.raises(writer.WriteFailed, match="myth"):
        writer.write(TOPIC, CFG, CAT, log=lambda *a: None)


def test_propose_topics(fake, monkeypatch):
    seen = {}

    def gj(prompt, models, temperature=0.9):
        seen["p"], seen["m"] = prompt, models
        return {"topics": [{"title_idea": "Why X", "category": "history", "format": "explainer", "angle": "a"}, "junk"]}
    monkeypatch.setattr(llm, "generate_json", gj)
    out = writer.propose_topics(3, ["Old Title"], CFG)
    assert out == [{"title_idea": "Why X", "category": "history", "format": "explainer", "angle": "a"}]
    assert "Old Title" in seen["p"] and seen["m"] == ["m1", "m2"]


def test_generate_text_parses_grounding(monkeypatch):
    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "hello"}]}, "groundingMetadata": GROUNDING}]}
    sent = {}

    def post(url, headers=None, json=None, timeout=None):
        sent["body"] = json
        return R()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(llm.requests, "post", post)
    text, g = llm.generate_text("hi", ["m1"], tools=[{"google_search": {}}])
    assert text == "hello" and g == GROUNDING
    assert sent["body"]["tools"] == [{"google_search": {}}]
    assert "responseMimeType" not in sent["body"]["generationConfig"]


def test_grounding_failure_is_remembered_for_the_run(fake):
    f = fake(grounded_error="All Gemini models failed — m1: daily quota used up")
    writer.research(TOPIC, CFG, log=lambda *a: None)
    writer.research(TOPIC, CFG, log=lambda *a: None)
    assert f.tools == [[{"google_search": {}}], None, None]  # the second topic doesn't ask for grounding again


def test_wikipedia_texts_reach_the_research_prompt(fake, monkeypatch):
    f = fake()
    refs = [{"url": "https://en.wikipedia.org/wiki/Lighthouse", "title": "Lighthouse", "text": "A lighthouse is..."}]
    monkeypatch.setattr(writer, "wiki_refs", lambda t, c, log=print, **k: refs)
    writer.research(TOPIC, CFG, log=lambda *a: None)
    assert "[W1] Lighthouse - https://en.wikipedia.org/wiki/Lighthouse" in f.prompts["research"][0]
    assert "A lighthouse is..." in f.prompts["research"][0]


class WikiR:
    def __init__(self, data, code=200):
        self.data, self.status_code = data, code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise writer.requests.HTTPError(str(self.status_code))

    def json(self):
        return self.data


def test_wiki_query():
    assert writer.wiki_query("Why Ships Were Wrapped in Sheet Copper") == "Ships Wrapped Sheet Copper"


def test_wiki_refs_titles_from_gemini_then_search(monkeypatch):
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {"titles": ["Copper sheathing", "Nope", "Copper"]})
    pages = {"Copper sheathing": {"1": {"title": "Copper sheathing", "fullurl": "https://en.wikipedia.org/wiki/C",
                                        "extract": "copper"}},
             "Nope": {"-1": {"title": "Nope", "missing": ""}},
             "Copper": {"1": {"title": "Copper sheathing", "fullurl": "https://en.wikipedia.org/wiki/C",
                              "extract": "copper"}}}  # a redirect to the same page: kept once
    calls = []
    monkeypatch.setattr(writer.requests, "get", lambda url, headers=None, timeout=None, params=None:
                        calls.append(params["titles"]) or WikiR({"query": {"pages": pages[params["titles"]]}}))
    refs = writer.wiki_refs(TOPIC, CFG, log=lambda *a: None)
    assert [r["title"] for r in refs] == ["Copper sheathing"] and calls == ["Copper sheathing", "Nope", "Copper"]

    # no titles resolve → keyword search, then those pages
    monkeypatch.setattr(llm, "generate_json", lambda *a, **k: {"titles": []})
    answers = [WikiR({"query": {"search": [{"title": "Knocker-up"}]}}),
               WikiR({"query": {"pages": {"2": {"title": "Knocker-up", "fullurl": "https://en.wikipedia.org/wiki/K",
                                                "extract": "peas"}}}})]
    monkeypatch.setattr(writer.requests, "get", lambda *a, **k: answers.pop(0))
    assert [r["title"] for r in writer.wiki_refs(TOPIC, CFG, log=lambda *a: None)] == ["Knocker-up"]


def test_wiki_refs_never_raise(monkeypatch):
    def gemini_down(*a, **k):
        raise RuntimeError("All Gemini models failed")
    monkeypatch.setattr(llm, "generate_json", gemini_down)
    monkeypatch.setattr(writer.time, "sleep", lambda s: None)
    monkeypatch.setattr(writer.requests, "get", lambda *a, **k: WikiR({}, 429))
    assert writer.wiki_refs(TOPIC, CFG, log=lambda *a: None) == []


def test_long_draft_is_redrafted_shorter(fake, monkeypatch):
    long_, short = good_draft(), good_draft()
    for b in short["beats"][1:]:
        b["text"] = " ".join(b["text"].split()[:3]) if len(b["text"].split()) > 3 else b["text"]
        b.pop("say", None)
        for ev in b.get("events") or []:
            ev["at_word"] = min(ev["at_word"], len(b["text"].split()) - 1)
    assert story.words(short) <= 125 and story.validate({**short, "sources": SAMPLE["sources"]}, CAT) == []
    f = fake(drafts=[long_, short])
    monkeypatch.setattr(writer, "TARGET_MAX", 125)
    s = writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    assert story.words(s) <= 125 and len(f.prompts["draft_story"]) == 2
    assert "too long for a Short: 162 words" in f.prompts["draft_story"][1]


def test_long_draft_kept_when_redrafts_cannot_cut_it(fake, monkeypatch):
    f = fake()
    monkeypatch.setattr(writer, "TARGET_MAX", 125)
    logs = []
    s = writer.write(TOPIC, CFG, CAT, log=logs.append)
    assert story.words(s) == 162 and len(f.prompts["draft_story"]) == 1 + writer.VALIDATE_REDRAFTS
    assert any("kept (the redrafts didn't shorten it)" in x for x in logs)


def test_draft_prompt_asks_for_a_short_looping_script(fake):
    f = fake()
    writer.write(TOPIC, CFG, CAT, log=lambda *a: None)
    p = f.prompts["draft_story"][0]
    assert "90-115 words in total" in p and "LOOP" in p and "thumbnail" in p and "18-28 shots" in p
