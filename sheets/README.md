# Your own scripts (sheets)

Write a video's words yourself in Excel. The autopilot only stages them: it picks the sets, characters, camera and
actions, then voices, renders and uploads. That takes 1–3 Gemini calls per Short instead of about 6–10, and about
6–8 per long video instead of 15–30. Without sheets, everything stays automatic as before.

**The facts are yours to check.** A sheet skips the research and the fact-check. Every claim must be true and
backed by the sources you list.

## How

1. Copy `examples/short-template.xlsx` (Short) or `examples/long-template.xlsx` (long video). Fill it in and save
   it as `.xlsx`, or as **CSV UTF-8**. `examples/short-example.csv` is a finished Short.
2. Optional: check it on your computer with `python -m autopilot.sheets check sheets/your-file.xlsx`. It shows
   the problems a run would reject, without calling Gemini.
3. Put the file in this folder (`sheets/`, not `examples/`), commit and push.
4. When it gets used:
   - **Shorts:** the next stock run (09:20 or 13:20 UTC, or Actions → "Gus Explains stock" → Run workflow) stages
     the sheet into the story stock. It goes out before the automatic stories, in the next free edition.
   - **Long videos:** the next weekly run uses the oldest long sheet before any backlog topic. A manual test run
     (`no_upload`) also uses it, but leaves the sheet where it is.
5. Afterwards the sheet is moved by the run:
   - `sheets/done/`: used. You can see it in the run's commit.
   - `sheets/failed/`: rejected, with `<name>.problems.txt` beside it. Fix the sheet, move it back into
     `sheets/`, and push.

## Rows (column A = field, column B = text, top to bottom)

| field | needed | what |
|---|---|---|
| `format` | no (default `short`) | `short` or `long` |
| `title` | yes | at most 60 characters |
| `category` | no | `history`, `engineering`, `science`, `psychology`, `laws_jobs_customs`, `luck_games`, `what_if` (empty = Gemini picks) |
| `source` | yes, at least 2 | one full link per row (`https://…`); they go in the description |
| `comment` | no | the first comment under the video: one question, ending with `?`, at most 150 characters, no links |
| `hashtag` | no | one per row, e.g. `#lighthouse` (`#Shorts` is added automatically) |
| `thumbnail` | long only | 2–4 big words on the thumbnail |
| `chapter` | long only | starts a chapter; the text is its title (at most 40 characters). 4–8 chapters |
| `line` | yes | the narration, one sentence or phrase per row, spoken **exactly** as written |

**Length:**
- A Short is 90–170 words; 90–115 is best (about 35 seconds).
- A long video is 1,000–1,800 words (about 7–11 minutes), with 60–450 words per chapter.

**Writing tips (what the automatic writer does):**
- The first line is the hook: "If you…, you'd…", or a surprising number.
- One idea per sentence, with no "I", "we", "subscribe" or outro.
- In a Short, the last line leads back into the first, so the video loops.
- Write numbers the way they should be spoken if they're unusual ("twenty miles").
