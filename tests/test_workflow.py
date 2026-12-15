"""The workflow, its setup action and the cron-job.org script agree with config.yaml (no network)."""
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import setup_cronjobs as C  # noqa: E402

WF = ROOT / ".github" / "workflows" / "autopilot.yml"
SECRETS = {"GEMINI_API_KEY", "YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "FB_PAGE_ID", "FB_PAGE_TOKEN"}


@pytest.fixture(scope="module")
def wf():
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def sessions():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))["sessions"]


def _on(wf):
    return wf.get("on", wf.get(True))  # PyYAML reads the bare key `on` as True


def _mapping(expr: str) -> dict:
    """{cron: edition} from "github.event.schedule == '<cron>' && '<edition>'" pairs."""
    return dict(re.findall(r"github\.event\.schedule == '([^']+)' && '([a-z_]+)'", expr))


def test_only_the_gus_workflows_are_left():
    assert sorted(p.name for p in WF.parent.iterdir()) == ["autopilot.yml", "longform.yml", "stock.yml"]


def test_longform_workflow_prepares_renders_in_chunks_and_saves():
    lf = yaml.safe_load((WF.parent / "longform.yml").read_text(encoding="utf-8"))
    on = _on(lf)
    crons = [c["cron"].split() for c in on["schedule"]]
    assert all(c[4] == "6" for c in crons)  # weekly, Saturdays
    assert int(crons[0][1]) == 8  # right after Gemini's 08:00 UTC reset, before the stock run
    assert on["workflow_dispatch"]["inputs"]["no_upload"]["default"] is True  # manual = test video by default
    assert lf["concurrency"]["group"] == "longform"
    jobs = lf["jobs"]
    assert jobs["render"]["needs"] == "prepare" and "fromJSON(needs.prepare.outputs.chunks)" in \
        jobs["render"]["strategy"]["matrix"]["chunk"]
    assert set(jobs["finish"]["needs"]) == {"prepare", "render"}
    for job in jobs.values():
        for st in job["steps"]:
            run = st.get("run", "")
            assert "${{" not in run, f"{st.get('name')}: pass inputs through env"
    render = next(s for s in jobs["render"]["steps"] if "render.js" in s.get("run", ""))
    assert all(x in render["run"] for x in ("--landscape", "--from", "--to", "--name"))
    prep = next(s for s in jobs["prepare"]["steps"] if s.get("id") == "prep")
    assert "FB_PAGE_TOKEN" not in prep["env"] and "GEMINI_API_KEY" in prep["env"]
    save = next(s for s in jobs["finish"]["steps"] if s.get("name") == "Save history")
    for part in ("python -m autopilot.longform save", "data/history.json", "topics/long_backlog.yaml",
                 "stories/long/", 'git reset -q --hard "origin/$GITHUB_REF_NAME"'):
        assert part in save["run"], part


def test_stock_workflow_writes_ahead_and_saves():
    st = yaml.safe_load((WF.parent / "stock.yml").read_text(encoding="utf-8"))
    crons = [c["cron"] for c in _on(st)["schedule"]]
    assert all(int(c.split()[1]) >= 8 for c in crons)  # after Gemini's daily reset (08:00 UTC)
    assert st["concurrency"]["group"] == "stock"
    steps = st["jobs"]["write-ahead"]["steps"]
    write = next(s for s in steps if s.get("name") == "Write stories ahead")
    assert "python main.py" in write["run"] and "--stock" in write["run"] and "${{" not in write["run"]
    assert set(write["env"]) >= {"GEMINI_API_KEY", "YT_REFRESH_TOKEN"}  # YouTube: analytics read only
    assert "FB_PAGE_TOKEN" not in write["env"]
    save = next(s for s in steps if s.get("name") == "Save the stock")
    for part in ("python -m autopilot.stock add", "python -m autopilot.topics apply", "stories/stock/",
                 "python -m autopilot.sheets done", "git add -A sheets/",
                 'git reset -q --hard "origin/$GITHUB_REF_NAME"'):
        assert part in save["run"], part


def test_backup_crons_match_edition_and_concurrency(wf, sessions):
    crons = [c["cron"] for c in _on(wf)["schedule"]]
    assert crons == ["42 19 * * *", "42 22 * * *"]
    job = wf["jobs"]["make-and-upload"]
    edition = _mapping(next(s for s in job["steps"] if s.get("name") == "Make and publish")["env"]["EDITION"])
    group = _mapping(job["concurrency"]["group"])
    assert edition == group == {"42 19 * * *": "short_a", "42 22 * * *": "short_b"}
    for cron, key in edition.items():  # backup = start_utc + 17 min, every day
        m, h, *rest = cron.split()
        sh, sm = (int(x) for x in sessions[key]["start_utc"].split(":"))
        assert (int(h) * 60 + int(m)) - (sh * 60 + sm) == 17 and rest == ["*", "*", "*"]
    assert set(edition.values()) == set(sessions)


def test_inputs_secrets_and_timeout(wf, sessions):
    inputs = _on(wf)["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"session", "platforms", "as_edition", "scheduled", "story", "topic", "no_upload"}
    assert inputs["session"]["options"] == list(sessions)
    job = wf["jobs"]["make-and-upload"]
    assert job["timeout-minutes"] == 90
    used = set(re.findall(r"secrets\.([A-Z_]+)", WF.read_text(encoding="utf-8")))
    assert used == SECRETS
    run = next(s for s in job["steps"] if s.get("name") == "Make and publish")["run"]
    for flag in ("--scheduled", "--as-edition", "--no-upload", "--story", "--topic", "--platforms"):
        assert flag in run
    assert "${{" not in run  # inputs reach the script only through env (no injection)


def test_save_step_commits_history_backlog_and_stories(wf):
    save = next(s for s in wf["jobs"]["make-and-upload"]["steps"] if s.get("name") == "Save history")
    run = save["run"]
    assert save["if"] == "always()"
    for part in ("python -m autopilot.history add", "python -m autopilot.history stories",
                 "python -m autopilot.topics apply", "git add data/history.json topics/backlog.yaml",
                 "stories/published/", "python -m autopilot.stock done", "stories/stock/",
                 'git reset -q --hard "origin/$GITHUB_REF_NAME"'):
        assert part in run, part


def test_setup_action():
    act = yaml.safe_load((ROOT / ".github" / "actions" / "setup" / "action.yml").read_text(encoding="utf-8"))
    assert act["runs"]["using"] == "composite"
    text = yaml.safe_dump(act)
    for part in ("node-version: '22'", "npm ci", "playwright install --with-deps chromium", "python-version: '3.12'",
                 "pip install -r requirements.txt", "ffmpeg", "ms-playwright", "cache: npm", "cache: pip"):
        assert part in text, part


def test_cronjobs_dry_run_no_network(monkeypatch, capsys, sessions):
    def boom(*a, **k):
        raise AssertionError("network call in a dry run")
    monkeypatch.setattr(C.requests, "Session", boom)
    monkeypatch.setattr(C.getpass, "getpass", boom)
    assert C.main(["--dry-run", "--delete-retired"]) == 0
    out = capsys.readouterr().out
    assert "Gus Explains · short_a     19:25 UTC, every day" in out
    assert "Gus Explains · short_b     22:25 UTC, every day" in out
    assert "CryptoFX · news_morning" in out and "Dry run: nothing changed." in out


def test_cronjobs_jobs_and_retired(sessions):
    job = C.job_for("short_a", sessions["short_a"], "tok", enabled=True)
    assert job["title"] == "Gus Explains · short_a"
    assert job["schedule"]["hours"] == [19] and job["schedule"]["minutes"] == [25] and job["schedule"]["wdays"] == [-1]
    assert '"session": "short_a"' in job["extendedData"]["body"] and '"scheduled": "true"' in job["extendedData"]["body"]
    existing = {"CryptoFX · short_a": 1, "CryptoFX · gold": 2, "Gus Explains · short_a": 3, "Other job": 4}
    assert C.retired(existing, sessions) == ["CryptoFX · gold", "CryptoFX · short_a"]


def test_history_copy_stories(tmp_path):
    import json
    from autopilot.history import copy_stories
    run = tmp_path / "output" / "run1"
    run.mkdir(parents=True)
    (run / "history_entry.json").write_text(json.dumps({"slug": "why-x", "video_id": "a"}))
    (run / "story.json").write_text('{"slug": "why-x"}')
    lone = tmp_path / "output" / "run2"
    lone.mkdir()
    (lone / "history_entry.json").write_text(json.dumps({"slug": "why-y", "video_id": "b"}))
    logs = []
    dest = tmp_path / "stories" / "published"
    assert copy_stories([run / "history_entry.json", lone / "history_entry.json"], dest, log=logs.append) == 1
    assert (dest / "why-x.json").read_text() == '{"slug": "why-x"}' and len(logs) == 1
