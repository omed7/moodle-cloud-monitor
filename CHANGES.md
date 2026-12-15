# v2.5.0–v2.6.2 — change summary (review guide)

## v2.6.2 — combined notification and comparison release
- **v2.6.0:** Group posts use a count only for multiple updates. Course labels
  use the lecturer's title and first name when known. Files show size and format;
  quiz alerts cover opening, closing, duration and attempts. Assignment notices
  include available attachments and instructions (expandable above 50 words,
  with an explicit preview for oversized messages).
- **v2.6.1:** An assignment edit can combine a rename, changed instructions, file
  changes and a deadline move. Folders report changes per file with two-scan
  removal protection. Distinguish room changes, swaps, moves, rearrangements,
  cancellations and additions without announcing a change of lecturer.
- **v2.6.2:** Compare page counts or readable page text on eligible PDF updates.
  No finding, unsupported PDF or missing baseline? Send the ordinary update only.
  Background indexing is silent. Same-site Moodle file links include the API
  token for trusted group recipients, as explicitly approved by the owner;
  external links do not receive it. See [RUNBOOK.md](RUNBOOK.md).

## v2.5.6 — file replacements, removal checks and Telegram results
- One disappearing file and one new file with a unique matching title in the
  same course can now produce a single **FILE REPLACED** notice. This is an
  inference, not a comparison of file contents. Different known sections,
  duplicate resource titles and ordinary same-ID updates are not paired.
- **FILE REMOVED** requires two successful course scans with the item absent.
  A return cancels the pending removal. Incomplete scans leave that course alone.
- Telegram logs now distinguish accepted, incomplete and unattempted sends per
  recipient. A failed private copy raises a warning, not a repeat group post.
  See [RUNBOOK.md](RUNBOOK.md) for retry behavior and limits.

## v2.5.5 — assignment deadline changes in both directions
- Existing assignments now alert the group when the due date moves **earlier** or
  **later**. Each notice includes the old and new Iraq dates (with year) and the
  amount shortened/extended. A repeated scan of the same date is silent.
- A switch between **no due date** and a dated deadline is reported as
  "DUE DATE SET" or "DUE DATE REMOVED", not mislabeled as an extension/shortening.
- Assignment state continues to update in Supabase. This change cannot reconstruct
  old dates already overwritten before deployment; there is no automatic replay
  of the previously missed change.

## v2.5.4 — one group topic for all shared updates
- The current combined update message is unchanged. Only the configured group
  receives `message_thread_id`; private recipients keep their normal chat messages.
  Grades and system alerts stay in the admin chat.
- **Disabled by default.** A manual `test-topic` run sends one harmless message to
  the topic without scanning Moodle or changing Supabase. Enable routing only after
  the test is confirmed in Telegram.
- If Telegram rejects a live topic send, the run fails and does not save that
  update to Supabase; the admin is alerted so delivery can be corrected and retried.
  A partially completed multi-chunk send may repeat a chunk on retry.

## v2.5.3 — content-only file scanner + quiz lifecycle (bug fixes)
- The file scanner announces **content only** (files, folders, web links, pages,
  books). Activity modules (assign, quiz, feedback, choice, lesson...) are skipped
  entirely — no more "NEW CONTENT" duplicate alongside an activity message.
- **Quizzes now have their own owner** (like assignments): the deadline scanner reads
  `mod_quiz_get_quizzes_by_courses` and announces **NEW QUIZ ADDED** (with closes
  date), **QUIZ UPDATED** (close date changed) and **🗑️ QUIZ REMOVED** — so a deleted
  quiz is reported, exactly like a deleted file. Quiz calendar events are suppressed
  to keep one message per quiz.
- Silent adoption avoids deploy spam: quizzes already announced via their calendar
  event, and quizzes already closed, are stored without a message.
- Legacy activity entries are cleaned up silently; "FILE REMOVED" applies to
  content only. Stored entries now record their module type.

## v2.5.2 — one message per assignment (bug fix)
- The file scanner no longer reports assignment modules — the deadline scanner is the
  single owner of assignment events (new / extended / deleted).
- No duplicate "NEW CONTENT" for a new assignment, and no stray "FILE REMOVED"
  (legacy entries from older versions are cleaned up silently).
- No links added to assignment messages (Moodle app-links aren't configured, so any
  link would open the web — dropped by request).

## v2.5.1 — deletion patience (bug fix)
- **"TASK DELETED" now requires 2 consecutive missing runs** before firing — a one-run
  flicker produces zero messages (previously: instant false alarm).
- **Calendar-feed items are cleaned up silently** when they disappear; deletion alerts
  apply to **real assignments only** ("assign_" items).
- Fixes the false *"The professor has removed it before the deadline!"* class
  (evidence: last year's "Feedback closes" message).

## Your seven items
1. **MOODLE_API_TOKEN** — code reads it; no fallbacks. (Secret already updated ✓)
2. **TIMETABLE_URL** — secret points at year-2 Group A; the silent year-1 fallback is
   **gone** — missing URL = loud error, never the wrong page.
3. **IGNORE_COURSES** — now a repo **Variable** ("0" = nothing ignored). A `list-courses`
   helper mode reports your enrolled courses whenever the list needs updating.
4. **State store** — JSONBin → **Supabase** (`monitor_state`, row id=1). Load/save
   rewritten; save checks the response and retries once.
5. **CHAT_ID** — repo **Variable**, read fresh every run; **only** the IDs you put
   there receive broadcasts. People/groups/channels all fine.
6. **ADMIN_CHAT_ID** — system alerts **and your grades** (private: admin chat only,
   never the group).
7. **USERS_CONFIG** — deleted. No multi-user code; friends keep group alerts only.

## Reliability — the "never dies silently" batch
- **Loud death:** state/config unreachable → admin alert + non-zero exit → run goes red.
- **No spam:** repeated failures are de-duplicated via the Actions API (one alert per incident).
- **Per-scanner rollback:** a broken scanner no longer discards the healthy scanners'
  alerts; its state is left untouched, so the next good run re-detects everything.
- **QUIET_RUN=1 — preview mode:** the first run sends everything to YOUR admin chat
  only (group untouched) so you can see the format; flip to 0 when ready. The group
  never receives the backlog — only changes after the flip. State is baselined either way.
- **Concurrency guard:** stops two runs from overlapping (e.g. a slow run still going
  when cron-job.org fires the next tick) — overlap protection only, not a trigger.

## Behavior notes
- **Download buttons are back:** file alerts keep "⬇️ Tap to Download File" with your
  Moodle token inside the link — your explicit choice.
  (Trade-off, stated once: anyone with that link can act as you on Moodle.)
- **One trigger only:** cron-job.org. No GitHub backup schedule.
- **Calendar cap:** the "upcoming events" feed defaulted to 20 items; set to **50** —
  the maximum this Moodle build accepts (learned from the first live run: 100 is rejected).
- Timezone-aware timestamps (Iraq time) · TLS verification ON · explicit User-Agent
  (Cloudflare) · version bumps: Python 3.12, checkout@v5, setup-python@v6,
  aiohttp 3.14.3, bs4 4.15.0.

## Files in this review pack
- `goldilocks.py` — the full new script (~754 lines)
- `moodle.yml` — the new workflow
- `RUNBOOK.md` — operations guide
