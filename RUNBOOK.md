# RUNBOOK — Moodle Cloud Monitor v2.6.2

**What it is:** on each external trigger, a GitHub Actions job checks Cihan University's
e-learning system (moodle.duhokcihan.edu.krd) for your course files, deadlines
and timetable changes — plus your grades — and messages Telegram.

## Upgrading from v2.5.6
- No new settings, database tables or manual reset. Leave the existing state in
  place. The first scans adopt assignment details, folder inventories and PDF
  baselines without posting them. Real changes can still alert during rollout.
  Assignment text is stored as plain text for before/after notices. New file
  notifications include your Moodle API token on same-site file-download links
  (per your approval for the trusted group); external links receive no token.
  Older messages are not edited.
- Changed schedule grids are confirmed on two successful observations before
  replacing the grid. Common periods are compared; new slot keys are adopted.
  An incomplete or empty response does not count as a cancellation.
- For standalone Moodle PDF resources, read up to three files per scan (updates
  first). A successful baseline saves per-page text hashes, not PDFs, full PDF
  text or download URLs. Unchanged indexed resources are not downloaded again.
  **PDF baselines** in the Actions log reports completed and deferred work.
  Transient parser/timeouts get one retry. A failed revision cannot reuse the
  previous fingerprint. Each file is limited to 10 MiB and 250 pages, with
  separate download and parser limits. Encrypted/unsupported files are skipped.
- A same-ID update with comparable versions may show a new page count or the
  positions where extracted text changed. Layout, images and handwriting are not
  compared. Inconclusive comparisons do not add commentary to Telegram. Replacement
  IDs start a new baseline. Metadata alerts continue independently.
- Rollback: revert the release PR through GitHub, including the workflow and all
  Python modules. Keep the Supabase row; the old scanner may discard new metadata
  and uses its older download-link behavior. Reapplying will rebuild baselines.

**Repo:** github.com/omed7/moodle-cloud-monitor — **State:** Supabase (`monitor_state`, row id=1)

## The moving parts
| Piece | Role |
|---|---|
| cron-job.org | Calls GitHub on an externally configured schedule |
| GitHub Actions | Runs `goldilocks.py` |
| Supabase | The memory — what the monitor has already seen |
| Cloudflare Worker | Relay that delivers messages to Telegram |

## Where the settings live
GitHub → repo → Settings → Secrets and variables → Actions

**Secrets:** `MOODLE_API_URL` · `MOODLE_API_TOKEN` · `TELEGRAM_BOT_TOKEN` ·
`ADMIN_CHAT_ID` · `TIMETABLE_URL` · `SUPABASE_URL` · `SUPABASE_KEY`
**Variables:** `CHAT_ID` (who gets alerts) · `IGNORE_COURSES` ("0" = nobody) ·
`QUIET_RUN` (1 = preview: admin-only) · `HEALTHCHECK_URL` (optional)

## Send all shared updates to one group topic (optional)
- Keep `CHAT_ID` unchanged; it still lists every broadcast recipient.
- Once this PR is merged, create **two** repository Variables:
  `MOODLE_TOPIC_CHAT_ID` = the group's `-100…` ID;
  `MOODLE_TOPIC_THREAD_ID` = the topic's number from its share link.
  **Do not create `MOODLE_TOPIC_ENABLED` yet.** Until enabled, group delivery
  continues exactly as before (no topic routing).
- Actions → Moodle Cloud Monitor → Run workflow → mode `test-topic`. This sends
  one harmless test message **to the topic only**; it does not scan Moodle or
  touch Supabase. Check that the message landed in the intended topic.
- Only after the test succeeds, create the Variable `MOODLE_TOPIC_ENABLED` = `1`.
  Future combined alerts go to that topic in the group; other `CHAT_ID` recipients
  keep normal messages. Grades and system alerts remain private to `ADMIN_CHAT_ID`.
- To stop routing, delete `MOODLE_TOPIC_ENABLED` (or change it to `0`).
  This restores the former group delivery on the next run. Old messages stay put.
- A failed topic send fails the run and does not save those updates; correct the
  setting or disable routing, then the next run retries. With multiple message
  chunks, a chunk sent before the failure could be repeated on retry.

## File changes and temporary gaps
- A changed timestamp on the same module ID is a **FILE UPDATED** alert. If a
  resource disappears and a new ID has the same unique title in that course,
  expect one **FILE REPLACED** alert instead of a new/deleted pair. Both known
  sections must agree. Case and whitespace don't matter; numbers and extensions do.
  The match is inferred, not a byte comparison. Old records may lack a section.
  Replacement downloads use Moodle's browser link and may require sign-in.
- Otherwise new content is announced immediately. A missing item stays in memory
  silently until the **second successful scan of that course** still finds it
  absent. If it returns first, the count resets. A removal means no longer
  listed, not proof of deletion. Two real absences can still be temporary.
- A failed request, missing modules list or empty sections response does not
  count. A valid section with `modules: []` does. Other courses keep running.
  A first scan after upgrade may save section information without a notification.

## Reading Telegram results
In the GitHub Actions run log, look for lines such as:

```text
Moodle topic: 2/2 accepted
private #1: 1/2 accepted
Telegram accepted all chunks for 1/2 chats.
```

These are message **chunks**, not Moodle events. Labels follow `CHAT_ID` order
within each category; duplicate recipients are counted once. Only an explicit
`ok: true` from the relay counts. This does not prove a device displayed the
message. A timeout can mean the actual outcome is unknown.

The topic goes first. On topic failure, later sends are marked unattempted;
the run fails before saving. Other recipient failures raise Actions warnings,
not a repeat of successful group posts. The normal state save still happens,
so a failed private copy is **not automatically retried**. Check the recipient
list and whether the bot can message that chat. Preview and grade results are
reported separately and remain private.

## Assignment deadline changes
When a professor changes an existing assignment's due date, **both** earlier and
later dates generate a shared update with the previous date, new date and time
changed. Adding/removing a due date from an open-ended assignment is reported
separately. These go to the same recipients/topic as other course updates;
private grades and system alerts still go to the admin. Previously missed changes
cannot be replayed from Supabase after the old date was overwritten.

## System alerts (sent to ADMIN chat only) — what each one means
| Alert | When it fires | What it means · what to do |
|---|---|---|
| 🚨 MONITOR ABORTED | The run couldn't read its memory (Supabase) or a setting is missing | It refused to run blind — nothing was scanned, state untouched. Usually a missing/expired key: check the run log, fix, the next run proceeds. Won't re-DM for the same incident. |
| 🚨 SYSTEM ALERT | One of the four sources failed twice in a row | Usually a site hiccup (Moodle down, timetable page changed). Only that source pauses; the others keep alerting. Cause is listed; if it persists, read the run log. |
| ✅ CONNECTION RESTORED | After a SYSTEM ALERT, everything works again | Nothing to do — back to normal. |
| (log only) 🔇 Duplicate alert suppressed | Outage still ongoing but you already got one alert | Deliberate anti-spam; the run still goes red so you can see it. |

## When courses change — semester vs year (IMPORTANT)
Old courses are only **deleted by the university at a YEAR boundary** — inside a year,
previous-semester courses stay enrolled.

- **Semester flip (within a year, e.g. 3 → 4):** old courses remain → run the
  `list-courses` helper (Actions → Run workflow → mode: list-courses), then add the
  finished courses' IDs to `IGNORE_COURSES`. *(This is what the ignore list is for.)*
- **Year flip (e.g. year 2 → year 3):** the university deletes last year's courses
  automatically → check the helper; usually nothing to do.

To update the list: Variables → `IGNORE_COURSES` → paste IDs, comma-separated.
If the variable doesn't exist yet: New repository variable → name `IGNORE_COURSES` → paste.

## Restart after a long outage
1. Actions tab → open the latest run → read it. Most common: "MONITOR ABORTED — Cloud state unreachable".
2. **Token expired?** Moodle → Preferences → Web services → Manage tokens → copy the
   32-character value — paste ONLY that (if it arrives with a `wstoken: ` prefix, delete
   the prefix). → GitHub secret `MOODLE_API_TOKEN` → Update.
3. cron-job.org → job enabled? GitHub PAT stored there still valid? Failure-notifications ON.
4. First run: `QUIET_RUN`=1 → baseline messages arrive in YOUR admin chat (group untouched) → add the bot to the group → set `QUIET_RUN`=0.
5. Watch the next two runs: green + no unexpected messages = done.

## Soft-launch checklist (first time)
- [ ] Workflow pushed, secrets/variables in place
- [ ] Run 1: mode `scan`, `QUIET_RUN=1` → baseline messages arrive in your admin chat (format preview; group untouched)
- [ ] Add the bot to the group, then set `QUIET_RUN=0` → the group starts receiving only NEW changes from that moment on (never the baseline backlog)
- [ ] Run 2 → expect silence (baseline is current)
- [ ] cron-job.org re-enabled → first dispatch lands within ~10 min

## Troubleshooting
| Symptom | Likely cause | Fix |
|---|---|---|
| Runs red / MONITOR ABORTED | Supabase or config | Check the run log; fix missing/expired value |
| No runs at all | Trigger died | cron-job.org dashboard: job enabled? PAT valid? |
| "token rejected" in log | Token re-minted/revoked | Re-mint, update secret (see Restart #2) |
| No Telegram messages | Worker or bot token | Test the worker URL / re-check `TELEGRAM_BOT_TOKEN` |
| Duplicate broadcast | Overlapping runs | Concurrency guard is on; check for manual runs |

## Notes & quirks
- The university leaves **course dates junk** (some say 2020). We never rely on dates —
  watching = enrollment + `IGNORE_COURSES`.
- Cloudflare fronts the Moodle; the script sends an explicit User-Agent to stay unblocked.
- Supabase free tier pauses after ~7 days of **zero** activity — never matters while
  running; if parked for weeks, one dashboard tap wakes it.
- If alarms feel silent for a whole day: check Actions → latest runs. Green runs and
  no messages = genuinely quiet. (And if you ever set up Healthchecks, that covers it too.)
