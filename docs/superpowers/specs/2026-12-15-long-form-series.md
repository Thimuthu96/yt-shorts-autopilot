# Gus Explains: long-form series (design, 2026-12-15)

## Why

The YouTube Partner Program needs 1,000 subscribers and either 4,000 public long-form watch hours in 12 months or
10 M Shorts views in 90 days. Shorts watch time doesn't count towards the 4,000 hours. The Shorts get about 1,000
views each and 99 % of viewers are new, so subscribers come slowly. A weekly long video does three things: it
builds the watch hours, it gives a Short's viewer something more to watch, and it adds the channel's own
search-friendly topics. The Shorts keep running unchanged.

## What

- **One video a week.** Written Saturday 08:15 UTC, right after Gemini's daily quota reset and before the stock run (retry
  11:15 UTC); uploaded private, public at 16:30 UTC, 11:30 am New York. (A first test at 14:37 UTC failed: Gemini was
  overloaded (503) and the day's free quota was already spent by the Shorts and the stock.)
- **Length:** 7–10 minutes, 1,000–1,800 words, 16:9 at 1920 × 1080.
- **Same look as the Shorts:** the world, the cast and Gus as guide.
- **Captions:** the shot's line as a one-line subtitle at 87 % height, instead of the one-word Shorts caption.
- **Story format `"long"`:**
  - 100–380 shots and up to 14 cuts.
  - 4–8 `chapters` of `{title ≤ 40, beat}`, each at least 10 shots; the first opens on beat 0.
  - The chapters become the description's YouTube chapter list, starting at `0:00`.
- **Written fresh, not stitched from Shorts**, so it isn't reused content. The writer (`autopilot/longwriter.py`):
  1. Research with more reading: 5 Wikipedia texts of up to 6,000 characters each, plus grounding, keeping up to 8 sources.
  2. An outline: title, slug, summary, mood, first comment, thumbnail text, cast, and 5–7 chapters with goals.
  3. Each chapter in its own Gemini call. It knows what was already said, opens on a fresh set (`keep: false`, iris
     transition) and is checked alone (120–320 words, 12–60 shots, ≤ 3 cuts, ≤ 2 redrafts).
  4. Each chapter is fact-checked against the notes, with 1 redraft.
  5. Assembly, then the whole story is validated as `long` and shots 0–1 must pass the hook rules.
- **Thumbnail:**
  - A frame rendered without subtitles (`render.js --no-captions`).
  - The outline's `thumbnail_text` on top in Fredoka with an ink outline, at 1280 × 720.
  - Uploaded with `thumbnails.set`, which works for long videos.
- **Topics:**
  - `topics/long_backlog.yaml`: 6 seed topics, refilled by Gemini when fewer than 3 are queued.
  - The order is weighted by the Shorts' analytics category weights.
  - No two long videos in a row share a category.

## How it runs (`.github/workflows/longform.yml`)

| job | does | time (est.) |
|---|---|---|
| prepare | `longform prepare`: write (Gemini), voice (edge-tts), music mix, `plan.json` | 20–40 min |
| render ×N | `render.js --landscape --from A --to B`, one job per chunk of ≤ 2,400 frames (80 s), in parallel | ~30–40 min |
| finish | join the chunks (concat, no re-encode), mux at −14 LUFS, thumbnail, metadata, upload, first comment, Save | ~15 min |

- **Rendering speed.** A 10-minute video is 18,000 frames, about 3.7 hours in one job at ~0.73 s a frame. Parallel
  chunks bring that to roughly 40 minutes; the public repo has unlimited Actions minutes.
- **Chunk seams.** The engine is stateful at shot changes, so each chunk job walks the engine to its first frame
  without drawing (`renderAt(t, false)`, about 5 ms a frame). Two chunks join frame-identical to one straight render.
- **Gate and spacing:**
  - `longform.enabled: false` stops the weekly run in prepare.
  - Manual runs default to `no_upload` and keep the video as an artifact for the owner.
  - A weekly run skips when a long video went up in the last `min_days_between` (5) days.
- **History:**
  - Entries have `kind: "long"` and `session: "long"`.
  - `History.stories()` (the Shorts' rotation, stock and analytics) leaves them out; `History.long_stories()` lists them.
  - The story is kept as `stories/long/<slug>.json`.
- **Quota:**
  - YouTube: one more upload a week (~1,600 units) and a thumbnail (50). Shorts use ~3,300 a day of 10,000.
  - Gemini: about 15–30 calls, after the 08:00 UTC reset, shared with the stock runs.

## Risks and choices

- **Long Gemini answers can fail validation.** Splitting the work by chapter keeps each answer as long as a Short's.
  A chapter that still fails after 2 redrafts fails the topic, and the next topic is tried
  (`longform.max_topics` = 2).
- **Retention on a 10-minute cartoon is unproven.** That's why the series starts off: the owner watches a test video
  first. After launch, check average view duration in YouTube Studio; under ~35 % means shorter chapters.
- **Not chosen:**
  - Compilations of past Shorts: reused-content risk and no new value.
  - Daily long videos: Gemini quota, and no proven retention yet.
