"""Topic backlog: topics/backlog.yaml, a queue of video ideas with category rotation.

    CATEGORIES                                   the topic space (spec §4)
    Topic(id, title_idea, category, format, angle)
    load(path) -> list[dict]                     the backlog entries ([] when the file is missing)
    save(path, backlog)
    next_topic(backlog, history_titles, recent, weights=None) -> Topic | None
                                                 first queued topic that differs in category from the last
                                                 published video, isn't a second `levels` in a row, and whose
                                                 title isn't a near-copy (token Jaccard >= 0.6) of a past title;
                                                 none passes rotation → the first non-duplicate (logged);
                                                 with analytics weights, the most under-served category first
    mark(backlog, id, status, reason=None, date=None)   status queued | stocked | used | failed
    needs_refill(backlog, minimum=10) -> bool    fewer than `minimum` queued
    add(backlog, proposals, history_titles, log) -> int   append writer.propose_topics results as queued
    similar(a, b) -> float                       token Jaccard of two normalized titles
    changes(before, after) -> {"marks", "added"}  what a run did to the backlog (main.py writes it to
                                                 output/<stamp>/backlog_changes.json)
    apply(backlog, changes) -> backlog           re-applies those changes to a newer backlog (idempotent)

    python -m autopilot.topics apply output/*/backlog_changes.json   # the workflow's Save step, after its reset
"""
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

CATEGORIES = ("history", "engineering", "science", "psychology", "laws_jobs_customs", "luck_games", "what_if",
              "levels")
FORMATS = ("explainer", "levels")
STATUSES = ("queued", "stocked", "used", "failed")  # stocked = written ahead, waiting in stories/stock/
SIMILAR = 0.6
RECENT_N = 20  # videos the weighted category shares are measured over
MARK_FIELDS = ("status", "reason", "used_on")
BACKLOG = Path(__file__).resolve().parents[1] / "topics" / "backlog.yaml"


def log(*a):
    print(*a, flush=True)


@dataclass
class Topic:
    id: str
    title_idea: str
    category: str
    format: str
    angle: str


def load(path) -> list[dict]:
    p = Path(path)
    if not p.exists():
        return []
    return list(yaml.safe_load(p.read_text(encoding="utf-8")) or [])


def save(path, backlog: list[dict], head: str | None = None) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    head = head or "# Gus Explains topic queue (autopilot/topics.py). The daily run takes the next queued topic;\n" \
           "# status: queued | stocked | used | failed. Refilled by Gemini when fewer than gus.min_backlog are queued.\n"
    p.write_text(head + yaml.safe_dump(backlog, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")


def _tokens(title: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", (title or "").lower().replace("'", "")):
        out.add(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def similar(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _duplicate(title: str, history_titles: list[str]) -> str | None:
    for h in history_titles:
        if similar(title, h) >= SIMILAR:
            return h
    return None


def _topic(e: dict) -> Topic:
    return Topic(str(e["id"]), str(e["title_idea"]), str(e.get("category", "")), str(e.get("format", "explainer")),
                 str(e.get("angle", "")))


def deficits(weights: dict, recent: list[dict], n: int = RECENT_N) -> dict[str, float]:
    """How far each category is below its weighted share of the last `n` videos (positive = owed a video)."""
    window = [r.get("category") for r in recent[-n:]]
    total = sum(weights.values()) or 1
    size = max(len(window), 1)
    return {c: w / total * size - window.count(c) for c, w in weights.items()}


def next_topic(backlog: list[dict], history_titles: list[str], recent: list[dict], log=log,
               weights: dict | None = None) -> Topic | None:
    """`weights` (analytics.category_weights): among the topics that keep the rotation, the one whose category is
    furthest below its weighted share of the recent videos goes first (backlog order breaks ties)."""
    last = recent[-1] if recent else {}
    last_cat, last_fmt = last.get("category"), last.get("format")
    fresh = []
    for e in backlog:
        if e.get("status", "queued") != "queued":
            continue
        dup = _duplicate(e.get("title_idea", ""), history_titles)
        if dup:
            log(f"topics: {e['id']} skipped, too close to the published title {dup!r}")
            continue
        fresh.append(e)
    ok = [e for e in fresh if not (last_cat and e.get("category") == last_cat)
          and not (last_fmt == "levels" and e.get("format") == "levels")]
    if ok and weights:
        d = deficits(weights, recent)
        best = max(range(len(ok)), key=lambda i: (round(d.get(ok[i].get("category"), 0.0), 6), -i))
        e = ok[best]
        if best:
            log(f"topics: {e['id']} first: {e.get('category')} is owed {d.get(e.get('category'), 0):.1f} videos "
                "by the analytics weights")
        return _topic(e)
    if ok:
        return _topic(ok[0])
    if fresh:
        log(f"topics: rotation relaxed, every queued topic follows a {last_cat} / {last_fmt} video")
        return _topic(fresh[0])
    return None


def mark(backlog: list[dict], id: str, status: str, reason: str | None = None, date: str | None = None) -> None:
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    for e in backlog:
        if str(e.get("id")) == str(id):
            e["status"], e["reason"] = status, reason
            e["used_on"] = date if status != "queued" else None
            return
    raise KeyError(f"no topic {id!r} in the backlog")


def needs_refill(backlog: list[dict], minimum: int = 10) -> bool:
    return sum(1 for e in backlog if e.get("status", "queued") == "queued") < minimum


def slugify(text: str, n: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower().replace("'", "")).strip("-")
    return s[:n].rstrip("-") or "topic"


def add(backlog: list[dict], proposals: list[dict], history_titles: list[str], log=log) -> int:
    """Append valid, non-duplicate proposals ({title_idea, category, format, angle}) as queued topics."""
    titles = list(history_titles) + [e.get("title_idea", "") for e in backlog]
    ids = {str(e.get("id")) for e in backlog}
    added = 0
    for p in proposals:
        t, cat, fmt, angle = (str(p.get(k) or "").strip() for k in ("title_idea", "category", "format", "angle"))
        if not t or cat not in CATEGORIES or fmt not in FORMATS or not angle:
            log(f"topics: proposal dropped (fields): {p}")
            continue
        if _duplicate(t, titles):
            log(f"topics: proposal dropped (too close to an earlier title): {t}")
            continue
        base = slugify(t)
        tid, k = base, 2
        while tid in ids:
            tid, k = f"{base}-{k}", k + 1
        ids.add(tid)
        titles.append(t)
        backlog.append({"id": tid, "title_idea": t, "category": cat, "format": fmt, "angle": angle,
                        "status": "queued", "used_on": None, "reason": None})
        added += 1
    log(f"topics: {added} new topic(s) queued")
    return added


def changes(before: list[dict], after: list[dict]) -> dict:
    """The marks (status / reason / used_on of an existing topic) and the added topics between two backlogs."""
    old = {str(e.get("id")): e for e in before}
    marks, added = [], []
    for e in after:
        o = old.get(str(e.get("id")))
        if o is None:
            added.append(dict(e))
        elif any(o.get(k) != e.get(k) for k in MARK_FIELDS):
            marks.append({"id": str(e.get("id")), **{k: e.get(k) for k in MARK_FIELDS}})
    return {"marks": marks, "added": added}


def apply(backlog: list[dict], ch: dict, log=log) -> list[dict]:
    """Apply `changes()` output to (a newer copy of) the backlog, in place, and return it. Applying the same changes
    twice equals applying them once: marks set fields, an added topic whose id is there (or whose title is a near
    copy of a queued / used one) is skipped."""
    by_id = {str(e.get("id")): e for e in backlog}
    for m in ch.get("marks") or []:
        e = by_id.get(str(m.get("id")))
        if e is None:
            log(f"topics: mark for {m.get('id')!r} skipped, it isn't in the backlog")
            continue
        if m.get("status") not in STATUSES:
            log(f"topics: mark for {m.get('id')!r} skipped, unknown status {m.get('status')!r}")
            continue
        for k in MARK_FIELDS:
            e[k] = m.get(k)
    for a in ch.get("added") or []:
        tid = str(a.get("id"))
        if tid in by_id:
            continue
        dup = _duplicate(a.get("title_idea", ""), [e.get("title_idea", "") for e in backlog])
        if dup:
            log(f"topics: added topic {a.get('title_idea')!r} skipped, too close to {dup!r}")
            continue
        backlog.append(dict(a))
        by_id[tid] = backlog[-1]
    return backlog


def _main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m autopilot.topics")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("apply", help="re-apply runs' backlog_changes.json files to topics/backlog.yaml")
    a.add_argument("--backlog", type=Path, default=BACKLOG)
    a.add_argument("changes", type=Path, nargs="+")
    args = ap.parse_args(argv)
    backlog = load(args.backlog)
    before = [dict(e) for e in backlog]
    for f in args.changes:
        apply(backlog, json.loads(f.read_text(encoding="utf-8")))
    ch = changes(before, backlog)
    if ch["marks"] or ch["added"]:
        save(args.backlog, backlog)
    log(f"topics: {len(ch['marks'])} mark(s), {len(ch['added'])} new topic(s) applied to {args.backlog.name}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
