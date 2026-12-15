"""Owner script sheets: reading (csv / xlsx), problems, staging with a fake Gemini, stock and long-form plumbing."""
import copy
import csv
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autopilot import longform as L, sheets as SH, stock, story as S  # noqa: E402

CAT = S.load_catalog()
V2 = json.loads((ROOT / "stories/sample/lighthouse.json").read_text())
CFG = yaml.safe_load((ROOT / "config.yaml").read_text())
EXAMPLE = ROOT / "sheets/examples/short-example.csv"
SENTENCES = [x.strip() for x in re.findall(r"[^.!?]+[.!?]+", " ".join(b["text"] for b in V2["beats"]))]


def write_csv(path: Path, rows) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    return path


def long_rows(chapters=7):
    rows = [("field", "text"), ("format", "long"), ("title", "Why Lighthouses Flash in Patterns"),
            ("category", "engineering"), ("source", "https://a.example/1"), ("source", "https://b.example/2"),
            ("thumbnail", "Secret Light Codes")]
    for k in range(chapters):
        rows.append(("chapter", f"Part {k + 1}"))
        rows += [("line", x) for x in SENTENCES]
    return rows


# ─── reading and problems ──────────────────────────────────────────────────
def test_example_sheet_reads_clean():
    s = SH.read(EXAMPLE)
    assert s["format"] == "short" and len(s["sources"]) == 4 and SH.problems(s) == []
    assert SH.text_of(s["lines"]).split() == " ".join(b["text"] for b in V2["beats"]).split()


def test_xlsx_and_semicolon_csv(tmp_path):
    from openpyxl import Workbook
    wb = Workbook()
    for r in csv.reader(open(EXAMPLE, encoding="utf-8")):
        wb.active.append(r)
    wb.save(tmp_path / "a.xlsx")
    assert SH.read(tmp_path / "a.xlsx")["lines"] == SH.read(EXAMPLE)["lines"]
    text = EXAMPLE.read_text(encoding="utf-8")
    rows = list(csv.reader(text.splitlines()))
    (tmp_path / "b.csv").write_bytes(("﻿" + "\n".join(";".join(f'"{c}"' for c in r) for r in rows)).encode())
    assert SH.read(tmp_path / "b.csv")["lines"] == SH.read(EXAMPLE)["lines"]


def test_problems_are_listed_before_any_gemini_call(tmp_path):
    p = write_csv(tmp_path / "bad.csv", [("title", "x" * 61), ("source", "not a link"), ("category", "cats"),
                                         ("line", "Too short."), ("colour", "red"), ("comment", "No question")])
    probs = " | ".join(SH.problems(SH.read(p)))
    for part in ("title must be 1-60", "at least 2 source", "category 'cats'", "a Short needs 90-170",
                 "unknown field 'colour'", "comment:"):
        assert part in probs, part


def test_long_sheet_rules(tmp_path):
    assert SH.problems(SH.read(write_csv(tmp_path / "l.csv", long_rows()))) == []
    rows = long_rows(3)
    probs = " | ".join(SH.problems(SH.read(write_csv(tmp_path / "l3.csv", rows))))
    assert "3 chapter rows" in probs and "needs 1000-1800" in probs
    orphan = long_rows()
    orphan.insert(7, ("line", "Before any chapter."))
    assert "chapter row before the first line" in " ".join(SH.problems(SH.read(write_csv(tmp_path / "o.csv", orphan))))


def test_pending_splits_short_and_long(tmp_path):
    write_csv(tmp_path / "a.csv", [("format", "short")])
    write_csv(tmp_path / "b.csv", long_rows(1))
    (tmp_path / "README.md").write_text("x")
    assert [p.name for p in SH.pending(tmp_path, "short")] == ["a.csv"]
    assert [p.name for p in SH.pending(tmp_path, "long")] == ["b.csv"]


def test_words_must_stay_exact():
    lines = ["If your ship sank, you'd swim.", "Fast."]
    ok = [{"text": "If your ship sank,"}, {"text": "you'd swim. Fast."}]
    assert SH.words_problems(ok, lines) == []
    bad = [{"text": "If your boat sank,"}, {"text": "you'd swim. Fast."}]
    assert "from word 3" in SH.words_problems(bad, lines)[0]


# ─── staging (fake Gemini) ─────────────────────────────────────────────────
@pytest.fixture
def gemini(monkeypatch):
    calls = []

    def gen(prompt, models, **kw):
        task = re.search(r"### TASK: (\w+)", prompt).group(1)
        calls.append(task)
        if task == "stage_short":
            st = copy.deepcopy(V2)
            if calls.count("stage_short") == 1:  # first draft rewords a line: redrafted
                st["beats"][1]["text"] = "From the ocean, every lighthouse is"
            return st
        if task == "stage_long_cast":
            return {"cast": V2["cast"], "music_mood": "curious", "summary": "Lights flash codes.",
                    "hashtags": ["#lighthouse", "#sea", "#history"], "set_ideas": ["sea"] * 7}
        if task == "stage_long_chapter":
            beats = copy.deepcopy(V2["beats"])
            if calls.count("stage_long_chapter") > 1:
                beats[0]["transition"] = "iris"
            return {"beats": beats}
        raise AssertionError(task)

    monkeypatch.setattr(SH.llm, "generate_json", gen)
    return calls


def test_stage_short(gemini):
    st = SH.stage_short(SH.read(EXAMPLE), CFG, CAT, log=lambda m: None)
    assert gemini == ["stage_short", "stage_short"]
    assert S.validate(st, CAT) == [] and st["title"] == "Why Lighthouses Flash in Patterns"
    assert [x["url"] for x in st["sources"]][0] == "https://en.wikipedia.org/wiki/Light_characteristic"
    assert st["comment"].endswith("?")


def test_stage_short_rejects_a_bad_sheet_without_gemini(gemini, tmp_path):
    with pytest.raises(SH.SheetError, match="source"):
        SH.stage_short(SH.read(write_csv(tmp_path / "x.csv", [("title", "T"), ("line", "a b c")])), CFG, CAT)
    assert gemini == []


def test_stage_long(gemini, tmp_path):
    st = SH.stage_long(SH.read(write_csv(tmp_path / "l.csv", long_rows())), CFG, CAT, log=lambda m: None)
    assert gemini == ["stage_long_cast"] + ["stage_long_chapter"] * 7
    assert st["format"] == "long" and S.validate(st, CAT) == []
    assert [c["title"] for c in st["chapters"]] == [f"Part {k + 1}" for k in range(7)]
    assert st["thumbnail_text"] == "Secret Light Codes"


# ─── stock run, pick, Save-step moves ──────────────────────────────────────
def test_stock_run_stages_sheets_first(gemini, tmp_path, monkeypatch):
    import main as Mm
    from autopilot.history import History
    monkeypatch.setattr(Mm, "SHEETS", tmp_path / "sheets")
    monkeypatch.setattr(Mm, "STOCK", tmp_path / "stock")
    monkeypatch.setattr(Mm, "OUTPUT", tmp_path / "out")
    (tmp_path / "sheets").mkdir()
    (tmp_path / "sheets" / EXAMPLE.name).write_bytes(EXAMPLE.read_bytes())
    write_csv(tmp_path / "sheets" / "broken.csv", [("title", "Broken")])
    (tmp_path / "h.json").write_text(json.dumps({"videos": []}))
    cfg = {**CFG, "gus": {**CFG["gus"], "stock_target": 1}}
    assert Mm.stock_run(cfg, History(tmp_path / "h.json"), log=lambda *a: None) == 0
    work = next((tmp_path / "out").glob("*-stock"))
    put = list((work / "stock").glob("*.json"))
    assert len(put) == 1 and json.loads(put[0].read_text())["_stock"]["source"] == "sheet:short-example.csv"
    done = {d["file"]: d["status"] for d in json.loads((work / "sheets_done.json").read_text())}
    assert done == {"broken.csv": "failed", "short-example.csv": "staged"}
    SH.apply_done([work / "sheets_done.json"], tmp_path / "sheets", log=lambda m: None)
    assert (tmp_path / "sheets/done/short-example.csv").exists()
    assert "need at least 2 source" in (tmp_path / "sheets/failed/broken.problems.txt").read_text()
    assert SH.pending(tmp_path / "sheets", "short") == []


def test_pick_prefers_sheet_stories(tmp_path):
    from autopilot.history import History
    (tmp_path / "h.json").write_text(json.dumps({"videos": []}))
    a = {**copy.deepcopy(V2), "slug": "auto-one"}
    b = {**copy.deepcopy(V2), "slug": "sheet-one"}
    stock.put(a, None, tmp_path, "2026-12-01T00:00:00")
    stock.put(b, None, tmp_path, "2026-12-02T00:00:00", source="sheet:x.csv")
    p, s = stock.pick(tmp_path / "stock", History(tmp_path / "h.json"), CAT, log=lambda *a: None)
    assert s["slug"] == "sheet-one"


def test_longform_save_moves_the_long_sheet(tmp_path):
    d = tmp_path / "run"
    d.mkdir()
    (tmp_path / "sheets").mkdir()
    write_csv(tmp_path / "sheets" / "long.csv", long_rows())
    SH.note(d, tmp_path / "sheets" / "long.csv", "staged")
    (tmp_path / "h.json").write_text(json.dumps({"videos": []}))
    assert L.save(d, tmp_path / "h.json", tmp_path / "b.yaml", tmp_path / "st", log=lambda m: None,
                  sheet_dir=tmp_path / "sheets")
    assert (tmp_path / "sheets/done/long.csv").exists()
