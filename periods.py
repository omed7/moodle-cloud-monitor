"""Compare timetable periods without assuming a teacher change or a unique weekly class."""
from collections import Counter
from html import escape
import re
from cards import key, short_name


def parse(raw):
    if raw == 'Rest Hour':
        return ('', 'Rest Hour', '')
    course, _, details = raw.partition(' / ')
    room = re.search(r'\b(?:Hall|Lab|Room)\b.*', details, re.I)
    name = short_name(details)
    label = course + (' • ' + name if name else '')
    return key(course), escape(label), escape(room.group() if room else '')


def slot_label(s):
    return escape(s.replace('Wednsday', 'Wednesday'))


def describe(item):
    return ' · '.join(filter(None, item[1:]))


def compare(old, new):
    if not new or (old and old.keys() != new.keys()):
        raise ValueError('Incomplete or changed timetable grid')
    left = {s: parse(old.get(s, 'Rest Hour')) for s in new}
    right = {s: parse(new[s]) for s in new}
    notes, changed = [], []
    for s in new:
        a, b = left[s], right[s]
        if a[0] != b[0]:
            changed.append(s)
        elif a[2] != b[2]:
            notes.append(f'🏫 <b>CLASSROOM CHANGED</b>\n📚 {b[1]}\n📅 {slot_label(s)}\n'
                         f'{a[2] or "Not listed"} → <b>{b[2] or "Not listed"}</b>')
    # Only match one-to-one changes. Unchanged repetitions are irrelevant.
    departures = Counter(left[s][0] for s in changed)
    arrivals = Counter(right[s][0] for s in changed)
    destinations = {right[s][0]: s for s in changed}
    moves = {s: destinations[k] for s in changed if (k := left[s][0])
             and departures[k] == arrivals[k] == 1}
    used = set()
    for start in changed:
        if start in used or start not in moves:
            continue
        path = []
        pos = start
        while pos in moves and pos not in path:
            path.append(pos)
            pos = moves[pos]
        if pos == start:
            title = 'LECTURES SWAPPED' if len(path) == 2 else 'TIMETABLE REARRANGED'
        elif not right[start][0] and not left[pos][0]:
            if len(path) > 1:
                title = 'TIMETABLE REARRANGED'
            elif start.partition(' (')[0] == pos.partition(' (')[0]:
                title = 'LECTURE TIME CHANGED'
            else:
                title = 'LECTURE RESCHEDULED'
            used.add(pos)
        else:
            continue
        used.update(path)
        lines = [f'🔄 <b>{title}</b>']
        for source in path:
            dest = moves[source]
            old_room = left[source][2]
            _, name, new_room = right[dest]
            lines.extend([f'📚 {name}', f'{slot_label(source)} → <b>{slot_label(dest)}</b>'])
            if old_room != new_room:
                lines.append(f'🏫 {old_room or "Not listed"} → {new_room or "Not listed"}')
            elif new_room:
                lines.append(f'🏫 {new_room}')
        if pos != start:
            lines.append(f'🛏️ {slot_label(start)} is now a rest hour.')
        notes.append('\n'.join(lines))

    for s in changed:
        if s in used:
            continue
        a, b = left[s], right[s]
        if not b[0] and not arrivals[a[0]]:
            title = '🛏️ LECTURE CANCELLED'
        elif not a[0] and not departures[b[0]]:
            title = '➕ NEW LECTURE ADDED'
        else:
            title = '📅 TIMETABLE UPDATED'
        notes.append(f'<b>{title}</b>\n{slot_label(s)}\n{describe(a)} → {describe(b)}')
    return notes
