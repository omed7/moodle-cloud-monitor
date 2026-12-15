"""Best-effort comparisons for standalone Moodle PDF resources.

Only normalized text fingerprints per page enter memory. A missing, failed or
inconclusive comparison never generates a notice or explains itself in chat.
"""
import asyncio
from dataclasses import dataclass
import hashlib
import io
import json
import os
import subprocess
import sys
from urllib.parse import parse_qsl, urlsplit

BATCH = 3
MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 250


def fingerprint(data):
    from pypdf import PdfReader

    if not data.startswith(b'%PDF-') or len(data) > MAX_BYTES:
        raise ValueError('Not an eligible PDF')
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted or not 0 < len(reader.pages) <= MAX_PAGES:
        raise ValueError('Unsupported PDF')
    pages = []
    for page in reader.pages:
        text = ' '.join((page.extract_text() or '').split())
        if not text or '\ufffd' in text or '(cid:' in text:
            pages.append(None)
        else:
            pages.append(hashlib.sha256(text.encode()).hexdigest()[:32])
    return pages


def describe(before, after):
    if not (isinstance(before, list) and before and isinstance(after, list) and after):
        return ''
    if len(before) != len(after):
        # Page shifts make a position-by-position comparison misleading.
        return f'Pages: {len(before)} → {len(after)}'
    changed = [str(i) for i, (a, b) in enumerate(zip(before, after), 1) if a and b and a != b]
    if not changed:
        return ''
    label = 'page' if len(changed) == 1 else 'pages'
    suffix = f' and {len(changed) - 12} more' if len(changed) > 12 else ''
    return f'Text changed on {label} ' + ', '.join(changed[:12]) + suffix


def isolated_reader(data):
    # A slow or malformed PDF must not tie up a scan or log document contents.
    run = subprocess.run([sys.executable, os.path.abspath(__file__)], input=data,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         env={'PYTHONPATH': os.environ.get('PYTHONPATH', '')},
                         timeout=8, check=True)
    return json.loads(run.stdout)


async def read_pdf(session, file, site, token):
    url = urlsplit(file['fileurl'])
    base = urlsplit(site)
    size = file.get('filesize')
    if (not token or url.scheme != 'https' or base.scheme != 'https'
            or not url.hostname or url.netloc != base.netloc or url.username is not None
            or not url.path.startswith('/webservice/pluginfile.php/')
            or any(k != 'forcedownload' for k, _ in parse_qsl(url.query, keep_blank_values=True))
            or not isinstance(size, int) or not 0 < size <= MAX_BYTES):
        raise ValueError('Ineligible file')
    data = bytearray()
    async with session.get(url.geturl(), params={'token': token}, allow_redirects=False,
                           headers={'User-Agent': 'MoodleMonitor/2.6'}, timeout=7) as response:
        if response.status != 200:
            raise ValueError('Download unavailable')
        async for chunk in response.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > size:
                raise ValueError('File size changed')
    if len(data) != size:
        raise ValueError('Incomplete PDF')
    return await asyncio.to_thread(isolated_reader, bytes(data))


@dataclass
class Job:
    file: dict
    entry: dict
    before: list | None
    index: int | None


def queue(jobs, file, entry, old, index):
    if not (file.get('filename') or '').lower().endswith('.pdf'):
        return
    prior = old or {}
    if index is None and 'pdf' in prior:
        entry['pdf'] = prior['pdf']
        return
    # No baseline for a skipped revision: never compare with a stale version.
    if index is None and prior.get('pdf_retry'):
        entry['pdf_retry'] = True
    jobs.append(Job(file, entry, prior.get('pdf'), index))


async def process(jobs, notices, session, site, token):
    # Run after all course snapshots: actual alerts get priority over backfill.
    selected = sorted(jobs, key=lambda job: job.index is None)[:BATCH]
    if not selected:
        return False
    completed = 0
    for job in selected:
        try:
            pages = await read_pdf(session, job.file, site, token)
            detail = describe(job.before, pages)
        except Exception as exc:
            # Never log the exception text: request errors can include the URL.
            print(f'PDF comparison skipped ({type(exc).__name__}).')
            if job.entry.pop('pdf_retry', False) or isinstance(exc, ValueError):
                job.entry['pdf'] = None
            else:
                job.entry['pdf_retry'] = True
            continue
        job.entry.pop('pdf_retry', None)
        job.entry['pdf'] = pages
        completed += 1
        if job.index is not None and detail:
            notices[job.index] += f'\n📊 <b>Detected changes</b>\n{detail}'
    print(f'PDF baselines: {completed}/{len(selected)} read, {len(jobs) - len(selected)} deferred.')
    return True


if __name__ == '__main__':
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    print(json.dumps(fingerprint(sys.stdin.buffer.read(MAX_BYTES + 1))))
