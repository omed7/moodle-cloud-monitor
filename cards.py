"""Pure Telegram display helpers; raw rich text and file URLs stay out of state."""
import html
import re
from bs4 import BeautifulSoup


def key(text):
    return ' '.join(html.unescape(text).casefold().split())


def short_name(text):
    match = re.search(r'\b(Dr|Mr|Mrs|Ms|Miss|Prof)\.?\s+([^\s,]+)', text, re.I)
    if not match:
        match = re.search(r'\b(Dr|Mr|Mrs|Ms|Prof)\.([^\s,]+)', text, re.I)
    if match:
        title, first = match.groups()
        title = title.title()
        return title + (' ' if title == 'Miss' else '. ') + first
    return ''


def staff(table):
    names = {}
    for slot in table.values():
        subject, sep, rest = slot.partition(' / ')
        if sep:
            name = short_name(rest)
            k = key(subject)
            if name:
                names[k] = name if names.get(k, name) == name else ''
    return names


def file_details(f):
    name = f.get('filename') or ''
    ext = name.rpartition('.')[2].upper() if '.' in name else ''
    parts = [ext] if ext.isalnum() and len(ext) <= 10 else []
    size = f.get('filesize')
    if isinstance(size, int) and size >= 0:
        for unit in ('B', 'KB', 'MB', 'GB'):
            if size < 1024 or unit == 'GB':
                parts.append(f'{round(size, 1):g} {unit}')
                break
            size /= 1024
    return ' · '.join(parts)


def file_line(name, meta):
    details = file_details(dict(meta, filename=name))
    return html.escape(name, quote=False) + (' · ' + details if details else '')


def text_only(raw):
    soup = BeautifulSoup(raw or '', 'html.parser')
    for tag in soup(['style', 'script']):
        tag.decompose()
    for tag in soup(['p', 'br', 'li', 'div', 'tr']):
        tag.insert_after('\n')
    lines = [' '.join(s.split()) for s in soup.get_text().splitlines()]
    text = '\n'.join(x for x in lines if x)
    return re.sub(r'https?://\S*[?&](?:ws)?token=\S+', '[See Moodle]', text, flags=re.I)


def units(text):
    return len(text.encode('utf-16-le')) // 2


def excerpt(text, limit):
    if units(text) <= limit:
        return text
    return text.encode('utf-16-le')[:2*limit].decode('utf-16-le', 'ignore').rstrip() + '…'


def instruction(text, budget=3100):
    if not text:
        return ''
    preview = units(text) > budget
    value = html.escape(excerpt(text, budget), quote=False)
    if len(text.split()) > 50:
        value = f'<blockquote expandable>{value}</blockquote>'
    return value + ('\n<i>Short preview — read the full instructions on Moodle.</i>' if preview else '')


def task_details(task):
    text = text_only(task.get('intro'))
    files = task.get('introattachments') or []
    lines = [file_line(f.get('filename', 'Attachment'), f) for f in files]
    attachments = ('\n📎 Attachments:\n' + '\n'.join(lines)) if lines else ''
    budget = max(250, 3200 - units(attachments))
    return ('\n📋 Instructions\n' + instruction(text, budget) if text else '') + attachments


def pack(notices):
    """Pack intact cards. Telegram's limit applies AFTER HTML parsing."""
    header = f'🎓 <b>Moodle • {len(notices)} Updates</b>\n\n' if len(notices) > 1 else ''
    chunks, cards, total = [], [], 0
    separator = '\n\n────────────\n\n'
    for notice in notices:
        plain = BeautifulSoup(notice, 'html.parser').get_text()
        if units(plain) > 3850:
            # Very long file lists or combined edits: never split inside HTML tags.
            notice = html.escape(excerpt(plain, 3750), quote=False) + '\n<i>Short preview — see Moodle.</i>'
            cost = 3830
        else:
            cost = units(plain)
        if cards and total + cost + units(separator) > 3850:
            chunks.append(header + separator.join(cards))
            cards, total = [], 0
        cards.append(notice)
        total += cost + units(separator)
    if cards:
        chunks.append(header + separator.join(cards))
    return chunks
