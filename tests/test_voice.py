"""edge-tts retry budget: past EDGE_BUDGET the video falls back to Piper instead of running out the job clock."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopilot import voice  # noqa: E402


def test_edge_gives_up_when_retries_pass_the_budget(tmp_path, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(voice.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(voice.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    tries = []

    async def refuse(text, v, rate, mp3):
        tries.append(text)
        clock["t"] += voice.EDGE_BUDGET  # one slow failure eats the whole budget
        raise RuntimeError("close code 1006")
    monkeypatch.setattr(voice, "_speak", refuse)
    logs = []
    assert voice._edge([{"text": "one two"}], "v", "+0%", tmp_path, logs.append) is None
    assert len(tries) == 1  # no further waits once the budget is spent
    assert any("fallback voice" in x for x in logs)
