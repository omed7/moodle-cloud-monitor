"""Pure differences for Moodle activity and folder metadata."""
import html
import cards


def inventory(contents):
    """Index by path, not order; never retain authenticated download links."""
    result = {}
    for f in contents:
        if f.get('type') in ('dir', 'directory'):
            continue
        name = f.get('filename')
        if not name or not isinstance(name, str):
            raise ValueError('Missing filename')
        path = (f.get('filepath') or '/').rstrip('/') + '/' + name
        if path in result:
            raise ValueError('Duplicate file path')
        result[path] = {k: f[k] for k in ('filesize', 'timemodified') if k in f}
    return result


def changes(old, new, patience=False):
    """Yield display lines and carry forward only unconfirmed folder misses."""
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before is None:
            action = 'Added'
        elif after is None:
            if patience and not before.get('miss'):
                new[path] = dict(before, miss=1)
                continue
            action = 'Removed'
        elif any(before[k] != after[k] for k in before.keys() & after.keys()):
            action = 'Updated'
        else:
            continue
        yield action, path, cards.file_line(path.lstrip('/'), after if after is not None else before)


def assignment(task, previous, entry, deadline):
    """Adopt new fields silently on upgrade. Absent fields are not explicit removals."""
    edits = [deadline] if deadline else []
    # v2.5.6 only refreshed stored titles when the deadline changed.
    if (previous.get('track_title') or previous != entry or 'intro' in task
            or 'introattachments' in task):
        entry['track_title'] = True
    if previous.get('track_title') and previous.get('name') and previous['name'] != entry['name']:
        edits.append(('🏷️ ASSIGNMENT RENAMED', f"{previous['name']} → {entry['name']}"))
    if isinstance(task.get('intro'), str):
        entry['instructions'] = cards.text_only(task['intro'])
        old, new = previous.get('instructions'), entry['instructions']
        if old is not None and old.split() != new.split():
            if old and new:
                details = ('Previously:\n' + cards.instruction(old, 1050) +
                           '\nNow:\n' + cards.instruction(new, 1600))
                edits.append(('✏️ INSTRUCTIONS UPDATED', details))
            elif new:
                edits.append(('📋 INSTRUCTIONS ADDED', cards.instruction(new)))
            else:
                edits.append(('🗑️ INSTRUCTIONS REMOVED', 'No written instructions are currently listed.'))
    elif 'instructions' in previous:
        entry['instructions'] = previous['instructions']
    if isinstance(task.get('introattachments'), list):
        try:
            entry['attachments'] = inventory(task['introattachments'])
        except (ValueError, AttributeError, TypeError):
            pass
    if 'attachments' in previous:
        current = entry.setdefault('attachments', previous['attachments'])
        for action, _, line in changes(previous['attachments'], current):
            title = 'REPLACED' if action == 'Updated' else action.upper()
            edits.append((f'📎 ATTACHMENT {title}', line))
    if not edits:
        return None
    heading = edits[0][0] if len(edits) == 1 else '📝 ASSIGNMENT UPDATED'
    lines = [f'<b>{heading}</b>', '📚 ' + entry['course'], '📝 ' + entry['name']]
    for title, detail in edits:
        if len(edits) > 1:
            lines.append(f'<b>{title}</b>')
        lines.append(detail)
    return '\n'.join(lines)


def folder(contents, old, entry, course, topic, browser_link):
    current = inventory(contents)
    entry['members'] = current
    if old is None:
        title = 'NEW FOLDER'
        before = {}
    elif 'members' not in old:
        return None
    else:
        title = 'FOLDER UPDATED'
        before = old['members']
    urls = {(f.get('filepath') or '/').rstrip('/') + '/' + f['filename']: f.get('fileurl')
            for f in contents if f.get('filename')}
    count = len(current)
    lines = []
    for action, path, line in changes(before, current, patience=True):
        link = browser_link(urls.get(path)) if action != 'Removed' else ''
        lines.append(f'<b>{action}:</b> {line}{link}')
    if not lines and old is not None:
        return None
    return '\n'.join([f'📁 <b>{title}</b>', f'📚 {course}', f'📂 {topic}', entry['name'],
                      *lines, f'Total files: {count}'])
