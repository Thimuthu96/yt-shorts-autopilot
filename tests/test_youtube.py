"""youtube.post_comment never raises: a refusal is logged and the run goes on."""
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autopilot import youtube  # noqa: E402


class Insert:
    def __init__(self, sent, fail=None):
        self.sent, self.fail = sent, fail

    def insert(self, part, body):
        self.sent.append(body)
        return self

    def execute(self):
        if self.fail:
            raise self.fail
        return {"id": "Ugx1"}


def test_post_comment_body_and_scope(monkeypatch):
    sent, scopes = [], []
    monkeypatch.setattr(youtube, "_client", lambda s: scopes.append(s) or
                        types.SimpleNamespace(commentThreads=lambda: Insert(sent)))
    assert youtube.post_comment("VID", "Why?", log=lambda *a: None) == "Ugx1"
    assert sent == [{"snippet": {"videoId": "VID", "topLevelComment": {"snippet": {"textOriginal": "Why?"}}}}]
    assert scopes == [youtube.COMMENT_SCOPES]


def test_post_comment_refusals_are_logged(monkeypatch):
    def no_scope(s):
        raise RuntimeError("invalid_scope: Bad Request")
    monkeypatch.setattr(youtube, "_client", no_scope)
    logs = []
    assert youtube.post_comment("VID", "Why?", log=logs.append) is None
    assert "invalid_scope" in logs[0]
