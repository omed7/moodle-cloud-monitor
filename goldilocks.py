#!/usr/bin/env python3
# ==============================================================
# goldilocks.py — Moodle Cloud Monitor v2.6.2
# Single-owner edition: watches YOUR courses, deadlines and
# timetable, plus (privately) YOUR grades — and reports to
# Telegram. State lives in Supabase. Loud when broken.
#
# Major changes vs v2.3.0:
#   - State store: JSONBin -> Supabase (single monitor_state row)
#   - Host fixed: moodle.uod.ac -> moodle.duhokcihan.edu.krd
#   - Multi-user removed (no USERS_CONFIG); grades are admin-only
#   - CHAT_ID + IGNORE_COURSES come from repo Variables
#   - QUIET_RUN=1: preview mode — alerts go to admin only (group skipped)
#   - Loud death: aborts alert the admin and exit non-zero
#   - Per-scanner rollback: one broken scanner no longer eats
#     the others' alerts (state is restored, not silently saved)
#   - No silent fallbacks for missing config, ever
#   - Browser download links use each recipient’s Moodle sign-in
#   - v2.5.1: deletion patience (2 consecutive runs) + silent calendar cleanup
#   - v2.5.2: one message per assignment (file scanner skips assign modules)
#   - v2.5.3: content-only file scanner + quiz lifecycle (new/updated/removed)
#   - v2.5.4: opt-in single-topic delivery for one group
#   - v2.5.5: notify on earlier and later assignment due dates
#   - v2.5.6: file replacements, two-scan removals and per-chat results
#   - v2.6.2: adaptive cards, lecture/assignment/folder changes, PDF comparisons
#   - Explicit User-Agent on all requests (Cloudflare-friendly)
# ==============================================================

import cards
import changes
import periods
import pdf_changes
import asyncio
import aiohttp
import os
import socket
import time
import datetime
import json
import html
import sys
from bs4 import BeautifulSoup
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

__version__ = "2.6.2"

# ==========================================
# 1. SETUP & CONFIGURATION (no silent fallbacks)
# ==========================================
MOODLE_RAW    = os.environ.get("MOODLE_API_URL", "").strip()
API_TOKEN     = os.environ.get("MOODLE_API_TOKEN", "").strip()
BOT_TOKEN     = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
TIMETABLE_URL = os.environ.get("TIMETABLE_URL", "").strip()
SUPABASE_URL  = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_KEY  = os.environ.get("SUPABASE_KEY", "").strip()
HEALTHCHECK_URL = os.environ.get("HEALTHCHECK_URL", "").strip()
GH_TOKEN      = os.environ.get("GH_TOKEN", "").strip()
REPO_SLUG     = os.environ.get("GITHUB_REPOSITORY", "").strip()
RUN_MODE      = os.environ.get("RUN_MODE", "").strip() or "scan"
QUIET_RUN     = os.environ.get("QUIET_RUN", "").strip().lower() in ("1", "true", "yes", "on")

SITE_URL   = MOODLE_RAW.rstrip("/")
MOODLE_URL = f"{SITE_URL}/webservice/rest/server.php" if SITE_URL else ""

# Recipients: exactly the IDs listed in the repo Variable. Nobody else, ever.
CHAT_IDS = [c.strip() for c in os.environ.get("CHAT_ID", "").split(",") if c.strip()]

# Opt-in: route ONLY the named group's existing combined broadcasts to one topic.
# Leave unset until a manual test confirms the topic; all other recipients stay as-is.
TOPIC_CHAT_ID = os.environ.get("MOODLE_TOPIC_CHAT_ID", "").strip()
TOPIC_THREAD_RAW = os.environ.get("MOODLE_TOPIC_THREAD_ID", "").strip()
TOPIC_ENABLED = os.environ.get("MOODLE_TOPIC_ENABLED", "").strip() == "1"

# IGNORE_COURSES: course IDs to skip. Non-numeric junk and the "0" placeholder are dropped.
IGNORE_COURSES = [c.strip() for c in os.environ.get("IGNORE_COURSES", "").split(",")
                  if c.strip().isdigit() and c.strip() != "0"]

# The file scanner announces CONTENT only. Activity modules are owned by the
# deadline scanner and are skipped so each event produces exactly one message.
# If a new content type ever shows up in your courses, add it to this set.
CONTENT_MODULES = {"resource", "folder", "url", "page", "book"}

TELEGRAM_URL = f"https://moodle-tele-proxy.fy20155.workers.dev/bot{BOT_TOKEN}/sendMessage"

UA = "MoodleMonitor/2.6"
IRAQ_TZ = ZoneInfo("Asia/Baghdad")

# Per-run reasons for strike alerts ("token rejected" vs "site down")
SERVER_NOTES = []

def config_problems():
    required = {
        "MOODLE_API_URL": MOODLE_RAW,
        "MOODLE_API_TOKEN": API_TOKEN,
        "TELEGRAM_BOT_TOKEN": BOT_TOKEN,
        "ADMIN_CHAT_ID": ADMIN_CHAT_ID,
        "TIMETABLE_URL": TIMETABLE_URL,
        "SUPABASE_URL": SUPABASE_URL,
        "SUPABASE_KEY": SUPABASE_KEY,
    }
    problems = [k for k, v in required.items() if not v]
    if TOPIC_ENABLED or RUN_MODE == "test-topic":
        if (not TOPIC_CHAT_ID.startswith("-100") or len(TOPIC_CHAT_ID) <= 4
                or not TOPIC_CHAT_ID[1:].isascii() or not TOPIC_CHAT_ID[1:].isdigit()):
            problems.append("MOODLE_TOPIC_CHAT_ID must be a supergroup chat ID")
        if TOPIC_CHAT_ID not in CHAT_IDS:
            problems.append("MOODLE_TOPIC_CHAT_ID must be in CHAT_ID")
        if (not TOPIC_THREAD_RAW.isascii() or not TOPIC_THREAD_RAW.isdigit()
                or len(TOPIC_THREAD_RAW) > 19 or int(TOPIC_THREAD_RAW or "0") < 1):
            problems.append("MOODLE_TOPIC_THREAD_ID must be a positive number")
    return problems

# ==========================================
# 2. NETWORK HELPERS
# ==========================================
def safe_html(text):
    if not text: return ""
    clean_text = html.unescape(str(text))
    return clean_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

async def fetch_data(session, url, post_data=None, json_body=None, return_json=True, headers=None):
    h = {"User-Agent": UA}
    if headers: h.update(headers)
    if return_json: h["Accept"] = "application/json"
    if json_body is not None:
        async with session.post(url, json=json_body, headers=h, timeout=20) as resp:
            resp.raise_for_status()
            return await resp.json() if return_json else await resp.text()
    if post_data:
        async with session.post(url, data=post_data, headers=h, timeout=20) as resp:
            resp.raise_for_status()
            return await resp.json() if return_json else await resp.text()
    async with session.get(url, headers=h, timeout=20) as resp:
        resp.raise_for_status()
        return await resp.json() if return_json else await resp.text()

def topic_thread_for(target_chat):
    """Only the configured group gets a topic ID; private chats get none."""
    if TOPIC_ENABLED and str(target_chat) == TOPIC_CHAT_ID:
        return int(TOPIC_THREAD_RAW)
    return None

async def send_telegram(session, message, target_chat, message_thread_id=None):
    """Send one message, optionally to a group topic. Failures are logged."""
    payload = {"chat_id": target_chat, "text": message, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    if message_thread_id is not None:
        payload["message_thread_id"] = message_thread_id
    try:
        result = await fetch_data(session, TELEGRAM_URL, post_data=payload)
        status = result.get('ok') if isinstance(result, dict) else None
        if status is not True:
            print('⚠️ Telegram rejected the message.' if status is False else
                  '⚠️ Unconfirmed Telegram response.')
            return False
        await asyncio.sleep(1)
        return True
    except Exception as exc:
        # Request errors can contain the bot URL. Never print raw exception text.
        print(f'⚠️ Telegram send unconfirmed ({type(exc).__name__}).')
        return False


def broadcast_targets():
    """Unique recipients with non-identifying log labels; send the topic first."""
    targets = []
    counts = {'private': 0, 'group': 0}
    for chat in dict.fromkeys(CHAT_IDS):
        thread = topic_thread_for(chat)
        if thread is not None:
            targets.insert(0, (chat, thread, 'Moodle topic'))
        else:
            kind = 'group' if chat.startswith(('-', '@')) else 'private'
            counts[kind] += 1
            targets.append((chat, None, f'{kind} #{counts[kind]}'))
    return targets


async def deliver_chunks(session, chunks, targets):
    """Count API acceptances, not intended sends or device-level delivery."""
    topic_failed = False
    complete = 0
    for chat, thread, label in targets:
        attempted = accepted = 0
        if not topic_failed:
            for msg in chunks:
                attempted += 1
                if await send_telegram(session, msg, chat, message_thread_id=thread):
                    accepted += 1
                elif thread is not None:
                    topic_failed = True
                    break
        success = accepted == len(chunks)
        complete += int(success)
        prefix = '' if success else '::warning::'
        remaining = len(chunks) - attempted
        suffix = f'; {remaining} unattempted' if remaining else ''
        print(f'{prefix}{label}: {accepted}/{len(chunks)} accepted{suffix}')

    if not targets:
        print('::warning::No broadcast recipients configured; no messages sent.')
    else:
        print(f'Telegram accepted all chunks for {complete}/{len(targets)} chats.')
    if topic_failed:
        await send_alert_dedup(session, '🚨 <b>MOODLE TOPIC DELIVERY FAILED</b>\n'
                               'State was not saved; the next run will retry the updates. '
                               'Check the topic settings and run log.')
        raise SystemExit(1)

async def send_alert_dedup(session, text):
    """Admin alert with de-dupe: if the previous run also failed, stay quiet (no spam)."""
    suppress = False
    if GH_TOKEN and REPO_SLUG:
        try:
            url = f"https://api.github.com/repos/{REPO_SLUG}/actions/runs?per_page=5"
            runs = await fetch_data(session, url, headers={"Authorization": f"token {GH_TOKEN}"})
            cur = os.environ.get("GITHUB_RUN_ID", "")
            prev = [r for r in runs.get("workflow_runs", []) if str(r.get("id")) != cur]
            if prev and prev[0].get("conclusion") == "failure":
                suppress = True
        except Exception as e:
            print(f"⚠️ Alert de-dupe check failed: {e}")
    if suppress:
        print("🔇 Duplicate alert suppressed (previous run already failed).")
        return
    if BOT_TOKEN and ADMIN_CHAT_ID:
        await send_telegram(session, text, ADMIN_CHAT_ID)
    else:
        print("⚠️ Telegram not configured — alert not sent to admin.")

async def abort_run(session, reason):
    """Loud death: alert the admin, then exit non-zero."""
    print(f"🛑 ABORT: {reason}")
    await send_alert_dedup(session, f"🚨 <b>MONITOR ABORTED</b>\n{reason}\n\nNothing was scanned; state is untouched.")
    raise SystemExit(1)

# ==========================================
# 3. CLOUD MEMORY (SUPABASE)
# ==========================================
DEFAULT_MEMORY_KEYS = {"grades": {}, "files": {}, "timetable": {}, "deadlines": {},
                       "server_status": "ok"}

async def load_memory(session):
    """Returns (memory, error). memory=None means: do not run (protect the state)."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None, "Supabase config missing (SUPABASE_URL / SUPABASE_KEY)"
    url = f"{SUPABASE_URL}/rest/v1/monitor_state?id=eq.1&select=data"
    headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
    err = "unknown error"
    for attempt in (1, 2):
        try:
            rows = await fetch_data(session, url, headers=headers)
            if isinstance(rows, list) and rows:
                data = rows[0].get("data") or {}
                if not isinstance(data, dict): data = {}
                for k, v in DEFAULT_MEMORY_KEYS.items():
                    data.setdefault(k, v)
                return data, None
            print("🆕 Store reachable but row empty — starting fresh memory.")
            return json.loads(json.dumps(DEFAULT_MEMORY_KEYS)), None
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            print(f"⚠️ Store load failed (attempt {attempt}/2): {err}")
            await asyncio.sleep(3)
    return None, err

async def save_memory(session, memory):
    """Upsert the single state row. Returns True/False."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("⚠️ save_memory: Supabase not configured.")
        return False
    url = f"{SUPABASE_URL}/rest/v1/monitor_state"
    headers = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}",
               "Content-Type": "application/json",
               "Prefer": "resolution=merge-duplicates,return=minimal"}
    payload = [{"id": 1, "data": memory,
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}]
    for attempt in (1, 2):
        try:
            await fetch_data(session, url, json_body=payload, return_json=False, headers=headers)
            return True
        except Exception as e:
            print(f"⚠️ Store save failed (attempt {attempt}/2): {type(e).__name__}: {e}")
            await asyncio.sleep(3)
    print("❌ STORE SAVE FAILED — this run's state was not persisted.")
    return False

# ==========================================
# 4. DEADLINES & CALENDAR SCANNER
# ==========================================
def assignment_due_label(timestamp):
    if not timestamp:
        return "No due date"
    return datetime.datetime.fromtimestamp(timestamp, tz=IRAQ_TZ).strftime(
        "%A, %b %d, %Y at %I:%M %p")


def assignment_time_difference(seconds):
    """Human-readable magnitude of a due-date change (timestamps are seconds)."""
    days, remainder = divmod(abs(seconds), 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    parts = []
    for count, unit in ((days, "day"), (hours, "hour"), (minutes, "minute")):
        if count:
            parts.append(f"{count} {unit}{'s' if count != 1 else ''}")
    return ", ".join(parts) or "less than a minute"


class CourseNotices(list):
    def __init__(self):
        super().__init__()
        self.ids = {}

    def register(self, course, cid):
        k = cards.key(course)
        self.ids[k] = cid if self.ids.get(k, cid) == cid else None


async def label_courses(notes, table, ids, session):
    """Decorate only the course line; a failed lookup never blocks a post."""
    names = cards.staff(table)
    result = []
    for notice in notes:
        lines = notice.split('\n')
        pos = 0 if lines[0].startswith('📚 ') else 1
        if len(lines) > pos and lines[pos].startswith('📚 '):
            title = cards.key(lines[pos][2:])
            if title not in names and ids.get(title):
                names[title] = ''
                try:
                    data = await asyncio.wait_for(fetch_data(session, MOODLE_URL, post_data={
                        'wstoken': API_TOKEN, 'wsfunction': 'core_course_get_courses_by_field',
                        'field': 'id', 'value': ids[title], 'moodlewsrestformat': 'json'}), 3)
                    course, = data['courses']
                    contact, = course['contacts']
                    if str(course['id']) == str(ids[title]):
                        name = contact['fullname'].strip()
                        names[title] = cards.short_name(name)
                except Exception:
                    pass  # Unavailable, ambiguous or incomplete: leave the name off.
            if names.get(title):
                lines[pos] += ' • ' + safe_html(names[title])
        result.append('\n'.join(lines))
    return result


def quiz_notice(quiz, old, entry):
    def date(value):
        return assignment_due_label(value) if value else 'Not set'

    def duration(value):
        if not value:
            return 'Unlimited'
        mins, seconds = divmod(value, 60)
        return ' '.join(s for s in [assignment_time_difference(mins * 60) if mins else '',
                                    f'{seconds}s' if seconds else ''] if s)

    rows = [('open', '🟢 Opens', date), ('timestamp', '🔴 Closes', date),
            ('timelimit', '⏳ Duration', duration), ('attempts', '🔁 Attempts', lambda n: str(n or 'Unlimited'))]
    changed = False
    lines = []
    for k, label, fmt in rows:
        if k in ('timelimit', 'attempts'):
            if quiz.get(k) is None:
                if old and k in old:
                    entry[k] = old[k]
                continue
            entry[k] = int(quiz[k])
        value = fmt(entry[k])
        if old and k in old and old[k] != entry[k]:
            changed = True
            value = f'{fmt(old[k])} → {value}'
        lines.append(f'{label}: {value}')
    if old and not changed:
        return None
    title = 'QUIZ UPDATED' if old else 'NEW QUIZ ADDED'
    return '\n'.join([f'📝 <b>{title}</b>', '📚 ' + entry['course'], '📝 ' + entry['name'], *lines])


async def scan_deadlines(memory, notifications, session):
    print("⏳ Scanning Assignments & Deadlines...")
    updates_found = False
    fetched_event_ids = set()
    current_time = int(time.time())

    try:
        assign_data = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "mod_assign_get_assignments",
            "moodlewsrestformat": "json"
        })
        if isinstance(assign_data, dict) and "exception" in assign_data:
            SERVER_NOTES.append("deadlines call failed: " + str(assign_data.get("message", "unknown error")))
            print(f"🛑 Deadlines call failed: {assign_data.get('message')}")
            return False, False

        if not isinstance(assign_data, dict) or not isinstance(assign_data.get('courses'), list):
            SERVER_NOTES.append('Assignment list unavailable')
            return False, False
        course_names = {}
        if assign_data['courses']:
            for course_obj in assign_data["courses"]:
                course_id = str(course_obj.get("id"))
                course_names[course_id] = safe_html(course_obj.get("fullname", "Unknown Course"))
                if course_id in IGNORE_COURSES: continue
                course_name = course_names[course_id]

                if isinstance(notifications, CourseNotices):
                    notifications.register(course_name, course_id)
                for assign in course_obj.get("assignments", []):
                    assign_id = "assign_" + str(assign.get("id"))
                    fetched_event_ids.add(assign_id)
                    event_name = safe_html(assign.get("name", "Unknown Assignment"))
                    timestamp = assign.get("duedate", 0)

                    old_data = memory["deadlines"].get(assign_id)
                    old_timestamp = old_data.get("timestamp") if isinstance(old_data, dict) else old_data

                    entry = {'course': course_name, 'name': event_name, 'timestamp': timestamp}
                    previous = old_data if isinstance(old_data, dict) else {}
                    deadline = None
                    if old_timestamp is not None and timestamp != old_timestamp:
                        if not old_timestamp:
                            title, change = '⏰ DUE DATE SET', ''
                        elif not timestamp:
                            title, change = '⏰ DUE DATE REMOVED', ''
                        elif timestamp > old_timestamp:
                            title = '🟢 DEADLINE EXTENDED'
                            change = 'Extended by: ' + assignment_time_difference(timestamp - old_timestamp) + '\n'
                        else:
                            title = '🔴 DEADLINE MOVED EARLIER'
                            change = 'Shortened by: ' + assignment_time_difference(old_timestamp - timestamp) + '\n'
                        deadline = (title, f'{change}📅 Previous Deadline: {assignment_due_label(old_timestamp)}\n'
                                           f'📅 New Deadline: {assignment_due_label(timestamp)}')
                    edit = changes.assignment(assign, previous, entry, deadline)
                    if old_timestamp is None:
                        if timestamp > current_time or not timestamp:
                            notifications.append(f'🚨 <b>NEW ASSIGNMENT</b>\n📚 {course_name}\n📝 {event_name}'
                                                 f'\n⏰ Due: {assignment_due_label(timestamp)}{cards.task_details(assign)}')
                    elif edit:
                        notifications.append(edit)
                    if entry != old_data:
                        memory['deadlines'][assign_id] = entry
                        updates_found = True

        # Quizzes have their own authoritative feed (assign-style ownership),
        # so a deleted quiz IS reported — the calendar copy is suppressed below.
        quiz_feed_ok = False
        quiz_params = {}
        for i, (cid, cname) in enumerate([(c, n) for c, n in course_names.items() if c not in IGNORE_COURSES]):
            quiz_params[f"courseids[{i}]"] = cid
        if quiz_params:
            try:
                quiz_data = await fetch_data(session, MOODLE_URL, post_data={
                    "wstoken": API_TOKEN, "wsfunction": "mod_quiz_get_quizzes_by_courses",
                    "moodlewsrestformat": "json", **quiz_params
                })
            except Exception as e:
                quiz_data = None
                print(f"⚠️ Quiz feed unavailable this run: {e}")
            if isinstance(quiz_data, dict) and "exception" in quiz_data:
                print(f"⚠️ Quiz feed rejected: {quiz_data.get('message')}")
                quiz_data = None

            quiz_feed_ok = isinstance(quiz_data, dict) and isinstance(quiz_data.get('quizzes'), list)
            for quiz in quiz_data['quizzes'] if quiz_feed_ok else []:
                if str(quiz.get('course')) in IGNORE_COURSES:
                    continue
                quiz_id = "quiz_" + str(quiz.get("id"))
                if quiz_id in fetched_event_ids: continue
                fetched_event_ids.add(quiz_id)
                quiz_name = safe_html(quiz.get("name", "Unknown Quiz"))
                quiz_course = course_names.get(str(quiz.get("course")), "Unknown Course")
                quiz_close = quiz.get("timeclose", 0) or 0
                quiz_open = quiz.get("timeopen", 0) or 0

                old_data = memory["deadlines"].get(quiz_id)

                old = old_data if isinstance(old_data, dict) and 'timestamp' in old_data else None
                entry = {'timestamp': quiz_close, 'name': quiz_name, 'course': quiz_course, 'open': quiz_open}
                message = quiz_notice(quiz, old, entry)
                if not old:
                    for ck, cd in list(memory['deadlines'].items()):
                        if (ck.startswith('cal_') and isinstance(cd, dict) and cd.get('course') == quiz_course
                                and cd.get('name') in (f'{quiz_name} closes', f'{quiz_name} opens')):
                            del memory['deadlines'][ck]
                            message = None
                if entry != old:
                    memory['deadlines'][quiz_id] = entry
                    updates_found = True
                if message and (not quiz_close or quiz_close > current_time or
                                (old and old['timestamp'] != quiz_close)):
                    notifications.append(message)

        # Scan Calendar for non-assignment events (limitnum raised so busy weeks aren't cut off)
        cal_data = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_calendar_get_action_events_by_timesort",
            "moodlewsrestformat": "json", "timesortfrom": current_time, "limitnum": 50
        })
        if isinstance(cal_data, dict) and "exception" in cal_data:
            SERVER_NOTES.append("calendar call failed: " + str(cal_data.get("message", "unknown error")))
            print(f"🛑 Calendar call failed: {cal_data.get('message')}")
            return False, False

        if isinstance(cal_data, dict) and "events" in cal_data:
            for event in cal_data["events"]:
                if event.get("modulename") in ("assign", "quiz"): continue
                event_id = "cal_" + str(event.get("id"))
                fetched_event_ids.add(event_id)
                event_name = safe_html(event.get("name", "Unknown Event"))
                course_name = safe_html(event.get("course", {}).get("fullname", "Unknown Course"))
                timestamp = event.get("timesort")

                old_data = memory["deadlines"].get(event_id)
                old_timestamp = old_data.get("timestamp") if isinstance(old_data, dict) else old_data

                if old_timestamp != timestamp:
                    updates_found = True
                    dt = datetime.datetime.fromtimestamp(timestamp, tz=IRAQ_TZ)
                    date_str = dt.strftime("%A, %b %d at %I:%M %p")
                    if old_timestamp is None:
                        notifications.append(f"🚨 <b>UPCOMING EVENT</b>\n📚 {course_name}\n📝 {event_name}\n⏰ Due: {date_str}")
                    else:
                        notifications.append(f"⚠️ <b>EVENT TIME CHANGED</b>\n📚 {course_name}\n📝 {event_name}\n⏰ New Date: {date_str}")
                    memory["deadlines"][event_id] = {"timestamp": timestamp, "name": event_name, "course": course_name}

        # RULE 3 & RULE 4: DELETIONS (with patience) & SILENCE
        delete_keys = []
        for event_id, event_data in list(memory["deadlines"].items()):
            if event_id in fetched_event_ids:
                continue
            if not isinstance(event_data, dict):
                delete_keys.append(event_id)  # legacy format — drop silently
                continue
            is_assign = str(event_id).startswith("assign_")
            is_quiz = str(event_id).startswith("quiz_")

            if is_quiz and not quiz_feed_ok:
                continue
            # Patience: never trust a single missing run (flickers happen).
            miss = event_data.get("miss", 0)
            if miss < 2:
                miss += 1
                event_data["miss"] = miss
                updates_found = True
            if miss < 2:
                continue

            if is_assign or is_quiz:
                ts = event_data.get("timestamp", 0)
                # Rule 3: removed before it was over
                if ts > current_time or ts == 0:
                    kind = 'ASSIGNMENT' if is_assign else 'QUIZ'
                    notifications.append(f"🗑️ <b>{kind} REMOVED</b>\n📚 {event_data.get('course','Unknown Course')}"
                                         f"\n📝 {event_data.get('name','Unknown')}\nNo longer listed on Moodle.")
                    delete_keys.append(event_id)
                # Rule 4: already over — silent cleanup after 7 days
                elif ts < (current_time - 604800):
                    delete_keys.append(event_id)
            else:
                # Calendar-feed items: clean up silently — the feed's composition
                # changes for non-deletion reasons; never cry wolf for these.
                delete_keys.append(event_id)

        for key in delete_keys:
            del memory["deadlines"][key]
        if delete_keys:
            updates_found = True

        # Items seen this run: clear any patience counter
        for fid in fetched_event_ids:
            d = memory["deadlines"].get(fid)
            if isinstance(d, dict) and d.get("miss"):
                d["miss"] = 0
                updates_found = True

        return updates_found, True
    except Exception as e:
        SERVER_NOTES.append("deadlines scan crashed")
        print(f"🚨 Task Scan Crash: {e}")
        return False, False

# ==========================================
# 5. TIMETABLE SCANNER
# ==========================================
def parse_timetable(page_html):
    soup = BeautifulSoup(page_html, 'html.parser')
    tables = soup.find_all('table')
    if not tables: return {}

    table = tables[0]
    rows = table.find_all('tr')
    if not rows: return {}

    headers = [th.get_text(" ", strip=True) for th in rows[0].find_all(['th', 'td'])]
    timetable_data = {}

    for i in range(1, len(rows)):
        r1_cells = rows[i].find_all(['td', 'th'])
        first_cell = r1_cells[0].get_text(strip=True).lower()
        if first_cell in ['saturday', 'sunday', 'monday', 'tuesday', 'wednsday', 'wednesday', 'thursday', 'friday']:
            day_name = r1_cells[0].get_text(" ", strip=True)
            r2_cells = rows[i+1].find_all(['td', 'th']) if i+1 < len(rows) else []
            if not r2_cells or len(r2_cells) < len(r1_cells) - 1:
                raise ValueError('Missing timetable row')
            for j in range(1, len(r1_cells)):
                time_slot = headers[j] if j < len(headers) else f"Slot_{j}"
                subj = r1_cells[j].get_text(" ", strip=True)
                instructor = r2_cells[j-1].get_text(" ", strip=True) if j-1 < len(r2_cells) else ""
                box_id = f"{day_name} ({time_slot})"
                content = f"{subj} / {instructor}".strip(' /')
                if not content: content = "Rest Hour"
                timetable_data[box_id] = content
    return timetable_data

async def scan_timetable(memory, notifications, session):
    print("📅 Scanning Timetable...")
    try:
        page_html = await fetch_data(session, TIMETABLE_URL, return_json=False)
        new_timetable = parse_timetable(page_html)
        old_timetable = memory['timetable']
        if not new_timetable:
            raise ValueError('Empty timetable')
        pending = memory.get('pending_slots')
        if old_timetable and new_timetable.keys() != old_timetable.keys():
            # Older releases accumulated obsolete period keys. Do not turn
            # an incomplete parse or a revised grid into mass cancellations.
            slots = sorted(new_timetable)
            if pending != slots:
                memory['pending_slots'] = slots
                return True, True
            # Preserve actual edits in periods present in both grids.
            old_timetable = {s: old_timetable.get(s, v) for s, v in new_timetable.items()}
        notifications.extend(periods.compare(old_timetable, new_timetable))
        memory.pop('pending_slots', None)
        memory['timetable'] = new_timetable
        return bool(pending) or new_timetable != old_timetable, True
    except Exception as e:
        SERVER_NOTES.append("timetable unreachable or layout changed")
        print(f"🚨 Timetable Scan Crash: {e}")
        return False, False

# ==========================================
# 6. GLOBAL MOODLE FILES SCANNER
# ==========================================
def format_file_name(mod_name, mod_type):
    name_lower = mod_name.lower()
    if mod_type == "url": return f"🔗 Web Link: {mod_name}"
    if mod_type == "folder": return f"📁 Folder: {mod_name}"
    if mod_type == "assign": return f"📥 Assignment: {mod_name}"
    if any(ext in name_lower for ext in [".pdf"]): return f"📄 PDF: {mod_name}"
    if any(ext in name_lower for ext in [".ppt", ".pptx"]): return f"📊 Presentation: {mod_name}"
    if any(ext in name_lower for ext in [".doc", ".docx"]): return f"📝 Word Doc: {mod_name}"
    return f"📄 File: {mod_name}"

def format_iraq_time(timestamp):
    if not timestamp or timestamp == 0: return ""
    dt = datetime.datetime.fromtimestamp(timestamp, tz=IRAQ_TZ)
    return f"\n⏳ Modified: {dt.strftime('%A, %b %d, %Y at %I:%M %p')}"

def content_link(fileurl):
    """Download Moodle files with the bot token, as authorized for the trusted group."""
    if not fileurl:
        return ''
    url = urlsplit(fileurl)
    site = urlsplit(SITE_URL)
    if (url.scheme == 'https' and url.netloc.casefold() == site.netloc.casefold()
            and (url.path.startswith('/webservice/pluginfile.php/')
                 or url.path.startswith('/pluginfile.php/'))):
        return replacement_link(fileurl)
    if url.scheme in ('https', 'http') and url.hostname and not url.username:
        return f"\n🌐 <a href='{html.escape(fileurl, quote=True)}'>Tap to Open Link</a>"
    return ''


def course_snapshot(sections):
    """Validate a whole course before changing its state. Never store links."""
    if not isinstance(sections, list) or not sections:
        raise ValueError('No course sections')
    current, display, activities = {}, {}, set()
    for section in sections:
        if not isinstance(section.get('modules'), list):
            raise ValueError('Missing modules')
        topic = safe_html(section.get('name', 'General Topic'))
        for mod in section['modules']:
            mid = str(mod['id'])
            kind = mod['modname']
            if (not mid.isdecimal() or int(mid) < 1 or mid in current or mid in activities
                    or not isinstance(kind, str) or not kind.strip()):
                raise ValueError('Incomplete or duplicate module')
            if kind not in CONTENT_MODULES:
                activities.add(mid)
                continue
            if kind == 'folder' and 'contents' not in mod:
                raise ValueError('Incomplete folder')
            contents = mod.get('contents', [])
            if not isinstance(contents, list) or not isinstance(mod['name'], str):
                raise ValueError('Incomplete content')
            first = contents[0] if contents else {}
            name = safe_html(format_file_name(mod['name'], kind))
            entry = {'time': first.get('timemodified', 0), 'name': name, 'type': kind}
            if section.get('id') is not None:
                entry['section'] = str(section['id'])
            elif section.get('name'):
                entry['section'] = 'name:' + topic
            current[mid] = entry
            display[mid] = (topic, first.get('fileurl') or mod.get('url', ''), contents)
    return current, display, activities


def unique_resources(entries):
    """Index the entire snapshot, including unchanged namesakes, not just the diff."""
    index = {}
    for mid, entry in entries.items():
        if entry.get('type') != 'resource':
            continue
        # v2.5.5 stores HTML-escaped names with a '📄 File: ' (or similar) prefix.
        title = entry.get('name', '').partition(': ')[2]
        key = ' '.join(html.unescape(title).casefold().split())
        if key and key != 'unknown file':
            index[key] = mid if key not in index else None
    return index


def file_replacements(previous, current):
    old_titles = unique_resources(previous)
    pairs = {}
    for title, new_id in unique_resources(current).items():
        old_id = old_titles.get(title)
        if not old_id or not new_id or old_id in current or new_id in previous:
            continue
        before, after = previous[old_id].get('section'), current[new_id].get('section')
        if before and after and before != after:
            continue
        pairs[new_id] = old_id
    return pairs


def replacement_link(fileurl):
    """Attach the owner's Moodle token only to same-site plugin-file links."""
    if not fileurl or not API_TOKEN:
        return ''
    url = urlsplit(fileurl)
    site = urlsplit(SITE_URL)
    if (url.scheme != 'https' or url.netloc.casefold() != site.netloc.casefold()
            or url.username is not None
            or not (url.path.startswith('/webservice/pluginfile.php/')
                    or url.path.startswith('/pluginfile.php/'))):
        return ''
    query = [(key, value) for key, value in parse_qsl(url.query, keep_blank_values=True)
             if key.casefold() not in ('token', 'wstoken')]
    query.append(('token', API_TOKEN))
    url = url._replace(query=urlencode(query), fragment='')
    return f"\n⬇️ <a href='{html.escape(url.geturl(), quote=True)}'>Tap to Download File</a>"


def reconcile_files(stored, sections, course_name, jobs=None, offset=0):
    """Build new state and notices locally. The caller commits both or neither."""
    current, display, activities = course_snapshot(sections)
    if isinstance(stored, list):
        stored = {str(mid): 0 for mid in stored}
    previous = {}
    for mid, value in stored.items():
        entry = value if isinstance(value, dict) else {'time': value}
        # Activities belong to the deadline scanner. Drop legacy records silently.
        if mid in activities or entry.get('type', 'resource') not in CONTENT_MODULES:
            continue
        if not entry.get('name', '').startswith('📥 Assignment:'):
            previous[mid] = entry

    pairs = file_replacements(previous, current)
    notices = []
    for mid, entry in current.items():
        old = previous.get(mid)
        date = ''
        if entry['type'] == 'folder':
            topic, _, contents = display[mid]
            entry['time'] = 0  # First-file order is not a folder revision.
            note = changes.folder(contents, old, entry, course_name, topic, replacement_link)
            if note:
                notices.append(note)
            continue
        topic, fileurl, contents = display[mid]
        revision = old is not None and old.get('time') != entry['time'] and (old.get('time') or 'name' in old)
        if jobs is not None and entry['type'] == 'resource' and contents:
            index = offset + len(notices) if old is None or revision else None
            pdf_changes.queue(jobs, contents[0], entry, old, index)
        if mid in pairs:
            label = '🔄 <b>FILE REPLACED:</b>'
        elif old is None:
            label = '📢 <b>NEW CONTENT:</b>'
        elif revision:
            label = '🔄 <b>FILE UPDATED:</b>'
            date = format_iraq_time(entry['time'])
        else:
            continue  # The fresh entry also resets a pending miss or adopts an old ID.
        if entry['type'] == 'resource' and contents:
            details = cards.file_details(contents[0])
            if details:
                date = '\n' + details + date
        link = replacement_link(fileurl) if mid in pairs else content_link(fileurl)
        notices.append(f"{label}\n📚 {course_name}\n📂 {topic}\n{entry['name']}{date}{link}")

    retired = set(pairs.values())
    for mid, entry in previous.items():
        if mid in current or mid in retired:
            continue
        if not entry.get('miss'):
            current[mid] = {**entry, 'miss': 1}
            continue
        name = entry.get('name', 'Unknown File')
        notices.append(f'🗑️ <b>FILE REMOVED:</b>\n📚 {course_name}\n{name}\n'
                       'This item is no longer listed on Moodle.')
    return current, notices


async def scan_moodle(memory, notifications, session):
    print("🔍 Scanning Moodle for files...")
    updates_found = False

    try:
        user_data = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_webservice_get_site_info", "moodlewsrestformat": "json"
        })
        if not user_data or "exception" in user_data:
            SERVER_NOTES.append("Moodle token rejected")
            print(f"🛑 Moodle Token Rejected: {user_data}")
            return False, False

        user_id = user_data.get("userid")
        if not user_id:
            SERVER_NOTES.append("Moodle: no user id")
            return False, False

        courses = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_enrol_get_users_courses",
            "moodlewsrestformat": "json", "userid": user_id
        })
        if not isinstance(courses, list):
            SERVER_NOTES.append("Moodle: course list failed")
            return False, False

        files = memory['files']
        jobs = []
        seen_courses = set()
        for course in courses:
            try:
                course_id = str(course['id'])
                if course_id in IGNORE_COURSES or course_id in seen_courses:
                    continue
                seen_courses.add(course_id)
                course_name = safe_html(course['fullname'])
                if isinstance(notifications, CourseNotices):
                    notifications.register(course_name, course_id)
                sections = await fetch_data(session, MOODLE_URL, post_data={
                    "wstoken": API_TOKEN, "wsfunction": "core_course_get_contents",
                    "moodlewsrestformat": "json", "courseid": course_id
                })
                stored = files.get(course_id, {})
                course_jobs = []
                next_files, notices = reconcile_files(stored, sections, course_name, course_jobs,
                                                      len(notifications))
                jobs.extend(course_jobs)
            except Exception as exc:
                print(f"⚠️ Course file scan skipped ({type(exc).__name__}); retained prior state.")
                continue
            if next_files != stored:
                updates_found = True
            if next_files != stored or course_jobs:
                files[course_id] = next_files
            notifications.extend(notices)

        # Refresh fingerprints only after validating every course. Jobs hold a
        # reference to the fresh state, including when a backfill is the only edit.
        if await pdf_changes.process(jobs, notifications, session, SITE_URL, API_TOKEN):
            updates_found = True

        return updates_found, True
    except Exception as e:
        SERVER_NOTES.append("Moodle scan crashed")
        print(f"🚨 Global Moodle Scan Crash: {e}")
        return False, False

# ==========================================
# 7. PRIVATE GRADES SCANNER (admin only)
# ==========================================
async def scan_grades(memory, notifications, session):
    print("🎓 Scanning grades (private, admin-only)...")
    updates_found = False

    try:
        user_data = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_webservice_get_site_info", "moodlewsrestformat": "json"
        })
        if not user_data or "exception" in user_data:
            SERVER_NOTES.append("grades: token rejected")
            print(f"🛑 Grades Token Rejected: {user_data}")
            return False, False

        user_id = user_data.get("userid")
        courses = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_enrol_get_users_courses",
            "moodlewsrestformat": "json", "userid": user_id
        })
        if not isinstance(courses, list):
            SERVER_NOTES.append("grades: course list failed")
            return False, False

        for course in courses:
            course_id = str(course['id'])
            course_name = safe_html(course['fullname'])
            if course_id in IGNORE_COURSES: continue

            if course_id not in memory["grades"]:
                memory["grades"][course_id] = {}

            try:
                grade_data = await fetch_data(session, MOODLE_URL, post_data={
                    "wstoken": API_TOKEN, "wsfunction": "gradereport_user_get_grade_items",
                    "moodlewsrestformat": "json", "courseid": course_id, "userid": user_id
                })
            except Exception as e:
                print(f"⚠️ Grades fetch failed for course {course_id}: {e}")
                continue

            if isinstance(grade_data, dict) and "usergrades" in grade_data and len(grade_data["usergrades"]) > 0:
                fetched_grade_items = set()
                for item in grade_data["usergrades"][0].get("gradeitems", []):
                    raw_name = item.get("itemname")
                    raw_grade = item.get("gradeformatted")
                    if not raw_name or not raw_grade or str(raw_grade).strip() in ["", "-", "None"]:
                        continue
                    item_name = safe_html(raw_name)
                    grade_val = safe_html(raw_grade)
                    fetched_grade_items.add(item_name)
                    old_grade = memory["grades"][course_id].get(item_name)

                    if old_grade != grade_val:
                        memory["grades"][course_id][item_name] = grade_val
                        updates_found = True
                        if old_grade is None:
                            notifications.append(f"🌟 <b>NEW GRADE:</b> {course_name}\n📝 {item_name}\n✅ Score: <b>{grade_val}</b>")
                        else:
                            notifications.append(f"⚠️ <b>GRADE UPDATED:</b> {course_name}\n📝 {item_name}\n❌ Old: {old_grade}\n✅ New: <b>{grade_val}</b>")

                for old_item_name in list(memory["grades"][course_id].keys()):
                    if old_item_name not in fetched_grade_items:
                        notifications.append(f"🗑️ <b>GRADE REMOVED:</b> {course_name}\n📝 {old_item_name}\n✅ The professor has deleted this grade from the portal.")
                        del memory["grades"][course_id][old_item_name]
                        updates_found = True

        return updates_found, True
    except Exception as e:
        SERVER_NOTES.append("grades scan crashed")
        print(f"🚨 Grades Scan Crash: {e}")
        return False, False

# ==========================================
# 8. MESSAGE HELPERS + MAIN
# ==========================================
def chunk_messages(notifs):
    return cards.pack(notifs)

async def run_list_courses(session):
    print("📚 list-courses mode")
    try:
        info = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_webservice_get_site_info", "moodlewsrestformat": "json"})
        if "exception" in info:
            raise RuntimeError(str(info.get("message")))
        courses = await fetch_data(session, MOODLE_URL, post_data={
            "wstoken": API_TOKEN, "wsfunction": "core_enrol_get_users_courses",
            "moodlewsrestformat": "json", "userid": info.get("userid")})
        lines = [f"📚 <b>Course list</b> — {safe_html(info.get('fullname', '?'))} (id {info.get('userid')})"]
        for c in sorted(courses, key=lambda x: x["id"]):
            end = c.get("enddate") or 0
            end_s = datetime.datetime.fromtimestamp(end, tz=IRAQ_TZ).strftime("%Y-%m-%d") if end else "no end date"
            lines.append(f"• <code>{c['id']}</code> — {safe_html(c.get('fullname',''))} (ends {end_s})")
        msg = "\n".join(lines)
        print(msg.replace("<code>", "").replace("</code>", "").replace("<b>", "").replace("</b>", ""))
        if BOT_TOKEN and ADMIN_CHAT_ID:
            await send_telegram(session, msg, ADMIN_CHAT_ID)
    except Exception as e:
        print(f"🚨 list-courses failed: {e}")

async def main():
    print(f"🤖 Moodle Cloud Monitor v{__version__} | mode={RUN_MODE} | preview={QUIET_RUN} | "
          f"{datetime.datetime.now(IRAQ_TZ).strftime('%Y-%m-%d %H:%M')} (Iraq)")
    connector = aiohttp.TCPConnector(family=socket.AF_INET)  # TLS verification is ON
    async with aiohttp.ClientSession(connector=connector) as session:
        problems = config_problems()
        if problems:
            await abort_run(session, "Missing configuration: " + ", ".join(problems))

        if RUN_MODE == "test-topic":
            # Sends one harmless message only; never scans or touches Supabase.
            sent = await send_telegram(session, "test",
                                       TOPIC_CHAT_ID, message_thread_id=int(TOPIC_THREAD_RAW))
            if not sent:
                print("❌ Topic test failed. Normal group routing is still disabled.")
                raise SystemExit(1)
            print("✅ Topic test sent. Normal group routing is still disabled.")
            return

        if RUN_MODE == "list-courses":
            await run_list_courses(session)
            return

        if not CHAT_IDS:
            print("⚠️ CHAT_ID is empty — group broadcasts will go nowhere.")

        memory, err = await load_memory(session)
        if memory is None:
            await abort_run(session, f"Cloud state unreachable ({err}). Refusing to run blind (database lock).")

        grade_notifications = []  # -> admin only

        # Snapshot each scanner's section so a failed scanner can't half-save state
        snap = {
            "files": json.loads(json.dumps(memory["files"])),
            "deadlines": json.loads(json.dumps(memory["deadlines"])),
            "timetable": json.loads(json.dumps(memory["timetable"])),
            "grades": json.loads(json.dumps(memory["grades"])),
        }

        n_moodle, n_timetable, n_deadlines = CourseNotices(), [], CourseNotices()
        results = await asyncio.gather(
            scan_moodle(memory, n_moodle, session),
            scan_timetable(memory, n_timetable, session),
            scan_deadlines(memory, n_deadlines, session),
            scan_grades(memory, grade_notifications, session),
            return_exceptions=True,
        )

        def unpack(r):
            return r if isinstance(r, tuple) and len(r) == 2 else (False, False)
        moodle_updated, moodle_ok = unpack(results[0])
        timetable_updated, timetable_ok = unpack(results[1])
        deadlines_updated, deadlines_ok = unpack(results[2])
        grades_updated, grades_ok = unpack(results[3])

        failures = []
        if not moodle_ok:
            failures.append("course files"); memory["files"] = snap["files"]
        if not timetable_ok:
            failures.append("timetable"); memory["timetable"] = snap["timetable"]
        if not deadlines_ok:
            failures.append("deadlines"); memory["deadlines"] = snap["deadlines"]
        if not grades_ok:
            failures.append("grades"); memory["grades"] = snap["grades"]
        if failures:
            print(f"⚠️ Scanners failed: {', '.join(failures)} — their state was left untouched (nothing lost).")

        any_updates = moodle_updated or timetable_updated or deadlines_updated or grades_updated
        all_servers_ok = moodle_ok and timetable_ok and deadlines_ok and grades_ok
        memory_changed = False

        if not all_servers_ok:
            current_status = memory.get("server_status", "ok")
            cause = (" — cause: " + "; ".join(dict.fromkeys(SERVER_NOTES))) if SERVER_NOTES else ""
            if current_status == "ok":
                print("⚠️ Some services missed a beat (Strike 1).")
                memory["server_status"] = "warning"
                memory_changed = True
            elif current_status == "warning":
                await send_alert_dedup(session, f"🚨 <b>SYSTEM ALERT</b>\nSome university services failed two scans in a row{cause}. I'll stay quiet about this until they recover.")
                memory["server_status"] = "failed"
                memory_changed = True
            else:
                print("❌ Services still down. Remaining silent.")
        else:
            current_status = memory.get("server_status", "ok")
            if current_status in ["failed", "warning"]:
                if current_status == "failed" and BOT_TOKEN and ADMIN_CHAT_ID:
                    await send_telegram(session, "✅ <b>CONNECTION RESTORED</b>\nThe university services are back online.", ADMIN_CHAT_ID)
                memory["server_status"] = "ok"
                memory_changed = True
                print("✅ Services recovered.")

        # Broadcasts — healthy scanners only
        group_notifs = (n_moodle if moodle_ok else []) + (n_timetable if timetable_ok else []) + (n_deadlines if deadlines_ok else [])
        if group_notifs:
            labeled = await label_courses(group_notifs, memory['timetable'],
                                          n_moodle.ids | n_deadlines.ids, session)
            chunks = chunk_messages(labeled)
            if QUIET_RUN:
                chunks[0] += "\n\n🔍 <i>Preview mode — these normally go to the group.</i>"
                targets = [(ADMIN_CHAT_ID, None, 'PREVIEW (admin only)')]
            else:
                targets = broadcast_targets()
            await deliver_chunks(session, chunks, targets)
            memory_changed = True
        if grade_notifications and grades_ok:
            await deliver_chunks(session, grade_notifications, [(ADMIN_CHAT_ID, None, 'Grades (admin only)')])
            memory_changed = True

        if memory_changed or any_updates:
            if await save_memory(session, memory):
                print("☁️ State saved to Supabase.")
        else:
            print("🛑 No changes — skipped saving (no wasted request).")

        if HEALTHCHECK_URL:
            try:
                await fetch_data(session, HEALTHCHECK_URL, return_json=False)
                print("❤️ Healthcheck ping sent.")
            except Exception as e:
                print(f"⚠️ Healthcheck ping failed: {e}")

        print("✅ Run complete.")

if __name__ == "__main__":
    asyncio.run(main())
