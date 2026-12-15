"""Long-form writer (16:9, ~7-11 min, format "long"): research → outline → chapters one by one → checks.

    write_long(topic, cfg, catalog, log) -> dict      a valid "long" story, or raises writer.WriteFailed

One Gemini answer can't hold 200+ staged shots, so the video is written as an outline (title, cast, 5-7 chapters with
their goals) and then one chapter per call, each a self-contained run of shots that opens on a fresh set and is
validated on its own (CHAPTER limits; ≤ 2 redrafts with the problems). The assembled story is validated as "long",
its opening scored by the Shorts hook check, and every chapter fact-checked against the notes (one redraft each).
Sources and hashtags come from the research, as for Shorts.
"""
import json

from autopilot import llm, story as story_mod, topics, writer
from autopilot.writer import WriteFailed

CHAPTER = {"words": (120, 320), "shots": (12, 60), "cuts": 3}  # one chapter, checked alone
CHAPTERS = (5, 7)
REFS, CHARS, SOURCES = 5, 6000, 8  # more reading for a long video

OUTLINE = """### TASK: long_outline
You plan one LONG video (16:9, 7-10 minutes, about {words} spoken words) for "Gus Explains", a cartoon channel that
explains odd, TRUE facts. Round-headed cartoon characters act it out in a bright toon 3D world; an unseen narrator
speaks; Gus (look "gus": teal jumper, mustard scarf, round glasses) is the curious guide who appears in every chapter.

TOPIC: {title}
CATEGORY: {category}
ANGLE: {angle}

RESEARCH NOTES (the only facts you may use; nothing DISPUTED may be stated as fact):
{notes}

Plan {cmin}-{cmax} chapters that build on each other: chapter 1 opens with a second-person hook with real stakes and
promises the payoff; each later chapter adds a bigger or stranger layer (a new example, a mechanism, a twist, a
consequence); the last chapter pays off the opening promise with the most surprising detail. Every chapter is
about {per} words and has its own staging idea (a different set or mood from the one before).

Return JSON:
{{"title": "<= 60 chars, curiosity without lying (Why X / How X / The X That Y / What If... / N Odd ...)",
  "slug": "[a-z0-9-] <= 48 chars", "summary": "2-3 sentences, <= 400 chars", "music_mood": "curious|tense|upbeat|epic",
  "comment": "one specific question to viewers, <= 150 chars, ending with ?",
  "thumbnail_text": "2-4 punchy words for the thumbnail (no hashtags)",
  "cast": {{"gus": {{"look": "gus"}}, "<id>": {{"look": {{look keys}}}}}},
  "chapters": [{{"title": "<= 40 chars", "goal": "2-3 sentences: what this chapter shows and which facts from the notes
  it uses", "set_idea": "where it happens (one of the sets)"}}]}}
Cast: 2-5 characters (ids [a-z_]); looks use only these keys and names:
{looks}"""

CHAPTER_PROMPT = """### TASK: long_chapter
You write chapter {n} of {total} of a LONG "Gus Explains" video (16:9 landscape) about: {title}
The narration is spoken by an unseen narrator; the shots stage it with the cast below. Output ONLY this chapter's
shots, as {{"beats": [ shots ]}}.

THIS CHAPTER: "{ch_title}" - {goal} (set idea: {set_idea})
THE WHOLE VIDEO'S CHAPTERS: {plan}
WHAT WAS ALREADY SAID (don't repeat it; continue from here):
{before}

RESEARCH NOTES (the only facts you may use; every number, name, year and claim must come from these notes):
{notes}

CAST (use these ids and looks only): {cast}

## Script
- {wmin}-{wmax} words in this chapter, {smin}-{smax} shots. Fast, plain, vivid spoken English; one idea per
  sentence; concrete numbers, names and years from the notes.
{role}
- No outro, no sign-off, no "subscribe" / "follow" / "like", no questions to the audience, no first person ("I",
  "we") outside quotes, no hype words.

## Shots
- Shot 0 of this chapter has "keep": false (a fresh set: list every prop and character) and a character on screen.
  {transition}
- At most 2 "cut" transitions in this chapter.
{staging}

## Vocabulary (use ONLY these names)
{vocab}

## Example of the shot format and staging density (another video; never reuse its content)
{example}
{previous}{problems}
Return only the JSON object {{"beats": [...]}}."""

ROLE_FIRST = ("- This is the OPENING: shots 0-1 (at most {hook} words together) are the hook: a second-person "
              "scenario with real stakes or a surprising number (\"If you..., you'd actually...\"); then promise "
              "what the video will reveal.")
ROLE_MIDDLE = "- Open by linking to the previous chapter in a few words, then go deeper."
ROLE_LAST = ("- This is the FINAL chapter: deliver the most surprising detail and answer the opening hook, then end "
             "on one short line that ties back to the very first line. No summary of every chapter.")


def _staging() -> str:
    """The Shorts draft prompt's staging rules (camera, ids, space and scale, signs), reused as they are."""
    d = writer.DRAFT
    return d[d.index("- Every shot has at least one event"):d.index("## Vocabulary")].strip()


def _looks(catalog: dict) -> str:
    return "\n".join(f"{k}: {', '.join(map(str, catalog[k]))}" for k in ("costumes", "hats", "glasses", "held_props")
                     if k in catalog) + ("\nlook keys: costume, hat, glasses, prop; shirt / pants / hatColor = "
                                         "\"#RRGGBB\"; beard, mustache, badge = true; crown, helmet = true")


def outline(topic, notes: str, cfg: dict, catalog: dict) -> dict:
    words = sum(story_mod.LONG["words"]) // 2
    cmin, cmax = CHAPTERS
    res = llm.generate_json(OUTLINE.format(
        words=words, title=topic.title_idea, angle=topic.angle or "(find the most surprising true angle)",
        category=topic.category or "any", notes=notes.strip(), cmin=cmin, cmax=cmax, per=words // ((cmin + cmax) // 2),
        looks=_looks(catalog)), writer.models(cfg), temperature=0.7)
    if not isinstance(res, dict) or not isinstance(res.get("chapters"), list) or not isinstance(res.get("cast"), dict):
        raise WriteFailed("long outline: not a JSON outline")
    res["chapters"] = [c for c in res["chapters"] if isinstance(c, dict) and c.get("title")][:cmax]
    if len(res["chapters"]) < cmin:
        raise WriteFailed(f"long outline: {len(res['chapters'])} chapters (need {cmin}-{cmax})")
    res["cast"].setdefault("gus", {"look": "gus"})
    return res


def _chapter_story(plan: dict, beats: list, topic, sources: list) -> dict:
    """One chapter as a standalone story, for the validator (CHAPTER limits) and the fact-check."""
    return {"slug": "chapter", "title": plan.get("title") or topic.title_idea, "version": 2,
            "category": topic.category if topic.category in topics.CATEGORIES else "history", "format": "explainer",
            "music_mood": "curious", "cast": plan["cast"], "beats": beats, "sources": sources,
            "summary": "A chapter.", "hashtags": ["#a", "#b", "#c"], "comment": plan.get("comment") or "Why?"}


def chapter_problems(plan, beats, topic, sources, catalog) -> list[str]:
    if not isinstance(beats, list) or not beats:
        return ["the chapter needs a non-empty \"beats\" list"]
    p = story_mod.validate(_chapter_story(plan, beats, topic, sources), catalog, CHAPTER)
    text = " ".join(str(b.get("text", "")) for b in beats if isinstance(b, dict))
    p += [f"narration: no {f!r}" for f, rx in writer.FILLER_RX if rx.search(text)]
    if isinstance(beats[0], dict) and beats[0].get("keep"):
        p.append("beat 0: a chapter opens on a fresh set (keep false)")
    return [x for x in p if not x.startswith(("summary", "comment:", "need 3-5 hashtags"))]


def draft_chapter(i: int, plan: dict, topic, notes: str, catalog: dict, cfg: dict, said: list[str],
                  problems=None, previous=None) -> list:
    chs, n = plan["chapters"], len(plan["chapters"])
    wmin, wmax = CHAPTER["words"]
    per = sum(story_mod.LONG["words"]) // 2 // n
    role = (ROLE_FIRST.format(hook=writer.HOOK_MAX_WORDS) if i == 0 else ROLE_LAST if i == n - 1 else ROLE_MIDDLE)
    prev = ("\n\n## Your previous draft of this chapter (fix the problems below, keep what works)\n"
            + json.dumps({"beats": previous}, separators=(",", ":"))) if previous else ""
    probs = ("\n\n## Problems to fix (the chapter is rejected until every one is gone)\n"
             + "\n".join(f"- {x}" for x in problems)) if problems else ""
    c = chs[i]
    res = llm.generate_json(CHAPTER_PROMPT.format(
        n=i + 1, total=n, title=plan.get("title") or topic.title_idea, ch_title=c.get("title"), goal=c.get("goal", ""),
        set_idea=c.get("set_idea", "any"), plan=" | ".join(f"{k + 1}. {x.get('title')}" for k, x in enumerate(chs)),
        before=("\n".join(said)[-3500:] or "(nothing yet: this is the opening)"), notes=notes.strip(),
        cast=json.dumps(plan["cast"], separators=(",", ":")), wmin=max(wmin, per - 60), wmax=min(wmax, per + 60),
        smin=max(CHAPTER["shots"][0], per // 6), smax=min(CHAPTER["shots"][1], per // 4 + 8), role=role,
        transition=("" if i == 0 else "Its transition is \"iris\" (a new chapter)."),
        staging=_staging().format(half=catalog.get("frame_half_width", 0.325)), vocab=writer.vocabulary(catalog),
        example=writer.example_text(), previous=prev, problems=probs),
        writer.models(cfg), temperature=0.8)
    beats = res.get("beats") if isinstance(res, dict) else res
    return beats if isinstance(beats, list) else []


def _valid_chapter(i, plan, topic, notes, catalog, cfg, said, sources, log, problems=None, previous=None) -> list:
    beats = draft_chapter(i, plan, topic, notes, catalog, cfg, said, problems, previous)
    for k in range(writer.VALIDATE_REDRAFTS + 1):
        p = chapter_problems(plan, beats, topic, sources, catalog)
        if not p:
            return beats
        if k == writer.VALIDATE_REDRAFTS:
            break
        log(f"longwriter: chapter {i + 1} invalid ({len(p)}): {'; '.join(p[:5])}; redraft {k + 1}")
        beats = draft_chapter(i, plan, topic, notes, catalog, cfg, said, p, beats or None)
    raise WriteFailed(f"long chapter {i + 1} invalid: " + "; ".join(p[:6]))


def _title(t: str) -> str:
    t = " ".join(str(t).split())
    return t if len(t) <= 60 else t[:61].rsplit(" ", 1)[0].rstrip(" ,:;-")


def assemble(plan: dict, chapters: list[list], topic, sources: list, tags: list) -> dict:
    beats, marks = [], []
    for c, ch in zip(plan["chapters"], chapters):
        marks.append({"title": str(c.get("title"))[:40], "beat": len(beats)})
        beats += ch
    s = {"slug": plan.get("slug") or topics.slugify(plan.get("title") or topic.title_idea, 48),
         "title": _title(plan.get("title") or topic.title_idea), "version": 2,
         "category": topic.category if topic.category in topics.CATEGORIES else plan.get("category", "history"),
         "format": "long", "music_mood": plan.get("music_mood") or "curious", "cast": plan["cast"], "beats": beats,
         "chapters": marks, "summary": plan.get("summary", ""), "thumbnail_text": plan.get("thumbnail_text", ""),
         "comment": plan.get("comment") or ""}
    if not story_mod.comment_problems(s["comment"]) == []:
        s.pop("comment")
    return writer._finish(s, topics.Topic(topic.id, topic.title_idea, topic.category, "long", topic.angle),
                          sources, tags)


def write_long(topic, cfg: dict, catalog: dict, log=print) -> dict:
    log(f"longwriter: topic {topic.id!r}: {topic.title_idea}")
    notes, sources, tags = writer.research(topic, cfg, log, refs_n=REFS, chars=CHARS, max_sources=SOURCES)
    plan = outline(topic, notes, cfg, catalog)
    log(f"longwriter: outline {plan.get('title')!r}: " + " | ".join(c["title"] for c in plan["chapters"]))
    chapters, said = [], []
    for i in range(len(plan["chapters"])):
        beats = _valid_chapter(i, plan, topic, notes, catalog, cfg, said, sources, log)
        fc = writer.fact_check(_chapter_story(plan, beats, topic, sources), notes, cfg)
        if not fc["ok"]:
            log(f"longwriter: chapter {i + 1} fact-check failed: {'; '.join(fc['problems'][:4])}; redrafting once")
            beats = _valid_chapter(i, plan, topic, notes, catalog, cfg, said, sources, log,
                                   ["fact-check: " + x for x in fc["problems"] or ["unsupported claims"]], beats)
            fc = writer.fact_check(_chapter_story(plan, beats, topic, sources), notes, cfg)
            if not fc["ok"]:
                raise WriteFailed(f"long chapter {i + 1} fact-check failed: " + "; ".join(fc["problems"][:4]))
        chapters.append(beats)
        said.append(" ".join(b["text"] for b in beats))
        log(f"longwriter: chapter {i + 1}/{len(plan['chapters'])} ok ({len(beats)} shots, "
            f"{sum(len(b['text'].split()) for b in beats)} words)")
    s = assemble(plan, chapters, topic, sources, tags)
    p = story_mod.validate(s, catalog)
    if p:
        raise WriteFailed("long story invalid: " + "; ".join(p[:6]))
    hp = writer.hook_problems(s)
    if hp:
        raise WriteFailed("long hook check failed: " + "; ".join(hp))
    log(f"longwriter: {s['slug']!r} ({len(s['beats'])} shots, {story_mod.words(s)} words, "
        f"{len(s['chapters'])} chapters) passed every check")
    return s
