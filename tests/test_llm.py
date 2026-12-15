"""Gemini client retry rules: 429 by quota id, 503 backoff, quota-exhausted models skipped (no network)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopilot import llm  # noqa: E402


def err429(quota_id=None, delay=None, message="You exceeded your current quota, please check your plan."):
    details = []
    if quota_id:
        details.append({"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [{"quotaId": quota_id}]})
    if delay:
        details.append({"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay})
    return json.dumps({"error": {"code": 429, "message": message, "details": details}})


class R:
    def __init__(self, code, body=""):
        self.status_code, self.text = code, body

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    sleeps, calls = [], []
    monkeypatch.setattr(llm.time, "sleep", sleeps.append)
    monkeypatch.setattr(llm, "_unavailable", set())
    monkeypatch.setattr(llm, "_exhausted", set())

    def use(replies):
        def post(url, headers=None, json=None, timeout=None):
            model = url.split("/models/")[1].split(":")[0]
            calls.append(model)
            return replies[model].pop(0) if isinstance(replies[model], list) else replies[model]
        monkeypatch.setattr(llm.requests, "post", post)
        return calls, sleeps
    return use


def test_quota_info_and_per_minute():
    body = err429("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "37s")
    assert llm.quota_info(body) == ("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", 37.0)
    assert llm.per_minute(body, "GenerateRequestsPerMinutePerProjectPerModel-FreeTier")
    assert not llm.per_minute(err429("GenerateRequestsPerDayPerProjectPerModel-FreeTier"), "x")
    assert not llm.per_minute(err429(), "")  # the grounding answer of Dec 2026: no quota id at all
    assert llm.per_minute("Resource has been exhausted", "")
    assert llm.quota_info("not json") == ("", None)


def test_missing_quota_moves_on_at_once_and_is_not_retried_next_round(env):
    calls, sleeps = env({"m1": R(429, err429()), "m2": R(429, err429())})
    with pytest.raises(RuntimeError, match="daily quota used up"):
        llm.generate_text("hi", ["m1", "m2"], tools=[{"google_search": {}}])
    assert calls == ["m1", "m2"] and sleeps == []  # one ask each, no waiting rounds
    # the plain (ungrounded) quota is separate: m1 is still asked without tools
    calls.clear()
    env({"m1": R(200), "m2": R(200)})
    assert llm.generate_json("hi", ["m1", "m2"]) == {"ok": True}


def test_per_minute_waits_retry_delay_capped(env):
    q = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    calls, sleeps = env({"m1": [R(429, err429(q, "90s")), R(200)]})
    assert llm.generate_json("hi", ["m1"]) == {"ok": True}
    assert sleeps == [60]


def test_busy_backs_off_then_next_model(env):
    calls, sleeps = env({"m1": R(503), "m2": R(200)})
    assert llm.generate_json("hi", ["m1", "m2"]) == {"ok": True}
    assert calls == ["m1", "m1", "m1", "m2"] and sleeps == list(llm.BUSY_WAITS)
