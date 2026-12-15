"""Story stock: stories written ahead of time (stories/stock/<slug>.json), so a timed run only voices, renders and
uploads. Gemini outages, quota limits and redrafts then cost a stock run (no deadline) instead of an edition.

    python main.py --stock                          # the stock workflow: write until gus.stock_target are stocked
    items(folder) -> [(path, story)]                 stocked stories, oldest first (story["_stock"] = its topic)
    pick(folder, history, catalog, log) -> (path, story) | None
                                                    the first that is still valid, not a near-copy of a published
                                                    title and keeps the category rotation (relaxed when none does)
    put(story, topic, outdir, date) -> path         a written story into <outdir>/stock/ (the Save step copies it)
    plain(story) -> story                           without the "_stock" bookkeeping
    topic_of(story) -> Topic | None

    python -m autopilot.stock add output/*/stock/*.json      # the Save step: new stories into stories/stock/
    python -m autopilot.stock done output/*/stock_done.json  # the Save step: published / dropped ones out

A stocked story's topic has status "stocked" in topics/backlog.yaml (never picked again); publishing marks it used.
A stocked story that breaks (invalid against a newer catalog, too long, render error) is dropped: stock_done.json.
"""
import json
import shutil
import sys
from pathlib import Path

from autopilot import story as story_mod, topics

ROOT = Path(__file__).resolve().parents[1]
STOCK = ROOT / "stories" / "stock"
META = "_stock"


def log(*a):
    print(*a, flush=True)


def plain(s: dict) -> dict:
    return {k: v for k, v in s.items() if k != META}


def topic_of(s: dict) -> topics.Topic | None:
    m = s.get(META) or {}
    if not m.get("topic_id"):
        return None
    return topics.Topic(str(m["topic_id"]), str(m.get("title_idea") or s.get("title", "")),
                        str(m.get("category") or s.get("category", "")), str(s.get("format", "explainer")),
                        str(m.get("angle") or ""))


def items(folder: Path = STOCK) -> list[tuple[Path, dict]]:
    out = []
    for p in sorted(Path(folder).glob("*.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log(f"stock: {p.name} unreadable ({e}), skipped")
            continue
        if isinstance(s, dict):
            out.append((p, s))
    return sorted(out, key=lambda x: (str((x[1].get(META) or {}).get("written_at", "")), x[0].name))


def pick(folder: Path, history, catalog: dict, log=log, drop=None) -> tuple[Path, dict] | None:
    """`drop(path, reason)` is told about stocked stories that can never be used (invalid / duplicate)."""
    recent = history.stories()
    last = recent[-1] if recent else {}
    titles, slugs = history.titles(), history.slugs()
    usable = []
    for p, s in items(folder):
        problems = story_mod.validate(plain(s), catalog)
        reason = ("invalid: " + "; ".join(problems[:3])) if problems else None
        sheet = str((s.get(META) or {}).get("source", "")).startswith("sheet")
        # an owner's sheet may revisit a published subject on purpose: only its slug must be new
        if not reason and (s.get("slug") in slugs or (not sheet and topics._duplicate(s.get("title", ""), titles))):
            reason = "already published (title or slug)"
        if reason:
            log(f"stock: {p.name} dropped, {reason}")
            if drop:
                drop(p, reason)
            continue
        usable.append((p, s))
    # the owner's sheets go before the writer's stories
    usable.sort(key=lambda x: not str((x[1].get(META) or {}).get("source", "")).startswith("sheet"))
    for p, s in usable:
        if last.get("category") and s.get("category") == last.get("category"):
            continue
        if last.get("format") == "levels" and s.get("format") == "levels":
            continue
        return p, s
    if usable:
        log(f"stock: rotation relaxed, every stocked story follows a {last.get('category')} / {last.get('format')} video")
        return usable[0]
    return None


def put(s: dict, topic, outdir: Path, written_at: str, source: str = "writer") -> Path:
    d = Path(outdir) / "stock"
    d.mkdir(parents=True, exist_ok=True)
    meta = {"topic_id": topic.id if topic else None, "title_idea": topic.title_idea if topic else None,
            "category": topic.category if topic else None, "angle": topic.angle if topic else None,
            "written_at": written_at, "source": source}
    path = d / f"{s['slug']}.json"
    path.write_text(json.dumps({**s, META: meta}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def note_done(workdir: Path, path: Path, why: str) -> None:
    """Record in <workdir>/stock_done.json that a stocked story is used up (published) or dropped."""
    f = Path(workdir) / "stock_done.json"
    Path(workdir).mkdir(parents=True, exist_ok=True)
    done = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    if not any(d.get("file") == Path(path).name for d in done):
        done.append({"file": Path(path).name, "why": why})
    f.write_text(json.dumps(done, indent=2), encoding="utf-8")


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m autopilot.stock")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="copy written stories (output/*/stock/*.json) into stories/stock/")
    a.add_argument("files", type=Path, nargs="+")
    d = sub.add_parser("done", help="remove the stories that output/*/stock_done.json lists from stories/stock/")
    d.add_argument("files", type=Path, nargs="+")
    for p in (a, d):
        p.add_argument("--stock", type=Path, default=STOCK)
    args = ap.parse_args(argv)
    args.stock.mkdir(parents=True, exist_ok=True)
    n = 0
    if args.cmd == "add":
        for f in args.files:
            if not (args.stock / f.name).exists():
                shutil.copyfile(f, args.stock / f.name)
                n += 1
        log(f"stock: {n} new stor{'y' if n == 1 else 'ies'} in {args.stock.name}/")
    else:
        for f in args.files:
            for entry in json.loads(f.read_text(encoding="utf-8")):
                target = args.stock / Path(str(entry.get("file", ""))).name
                if target.suffix == ".json" and target.exists():
                    target.unlink()
                    n += 1
                    log(f"stock: {target.name} removed ({entry.get('why')})")
        log(f"stock: {n} removed, {len(list(args.stock.glob('*.json')))} left")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
