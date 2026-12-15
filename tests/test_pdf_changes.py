"""Offline PDF comparison and incremental baseline tests."""
import io
import json
import unittest
from unittest.mock import AsyncMock, patch, MagicMock

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from test_file_lifecycle import item, section
from test_topic_routing import load_monitor
import pdf_changes as pdf


def document(*pages):
    out = io.BytesIO()
    writer = PdfWriter()
    for value in pages:
        page = writer.add_blank_page(400, 500)
        if value:
            font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                     NameObject('/Subtype'): NameObject('/Type1'),
                                     NameObject('/BaseFont'): NameObject('/Helvetica')})
            page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({
                NameObject('/F'): font})})
            obj = DecodedStreamObject()
            obj.set_data(f'BT /F 12 Tf 10 400 Td ({value}) Tj ET'.encode())
            page[NameObject('/Contents')] = obj
    writer.write(out)
    return out.getvalue()


class PDFTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_monitor()
        self.mem = {'files': {}}
        self.site = 'https://example.invalid'
        self.url = self.site + '/webservice/pluginfile.php/4/mod_resource/content/2/test.pdf'
        self.a = pdf.fingerprint(document('Original first page', 'Second page'))
        self.b = pdf.fingerprint(document('Updated text', 'Second page'))

    def test_only_verified_differences(self):
        self.assertNotIn('Original', str(self.a))
        self.assertIn('page 1', pdf.describe(self.a, self.b))
        self.assertIn('2 → 3', pdf.describe(self.a, self.b + [None]))
        self.assertNotIn('page 1', pdf.describe(self.a, self.b + [None]))
        for other in (None, self.a, [None, None], [], pdf.fingerprint(document('Original  first page', 'Second page'))):
            self.assertFalse(pdf.describe(self.a, other))

    def resource(self, mid, stamp):
        resource = item(mid, name=f'Course {mid}', time=stamp)
        resource['contents'][0].update(fileurl=self.url, filename='test.pdf', filesize=1200)
        return resource

    async def scan(self, *items):
        self.m.fetch_data = AsyncMock(side_effect=[{'userid': 1}, [{'id': 1, 'fullname': 'Reading'}],
                                                   [section(*items)]])
        notes = []
        changed, ok = await self.m.scan_moodle(self.mem, notes, MagicMock())
        self.assertTrue(ok)
        state = json.dumps(self.mem)
        self.assertNotIn('fake-token', state)
        self.assertNotIn('fileurl', state)
        self.mem = json.loads(state)
        return changed, notes

    async def test_backfill_once_then_one_enriched_update(self):
        f = self.resource(1, 100)
        self.mem['files']['1'] = self.m.reconcile_files({}, [section(f)], 'Reading')[0]
        with patch.object(pdf, 'read_pdf', AsyncMock(side_effect=[self.a, self.b])) as read:
            self.assertEqual((True, []), await self.scan(f))
            self.assertEqual((False, []), await self.scan(f))
            _, (note,) = await self.scan(self.resource(1, 200))
            self.assertIn('FILE UPDATED', note)
            self.assertIn('page 1', note)
            self.assertIn('token=fake-token', note)
            self.assertEqual(2, read.await_count)

    async def test_failed_update_discards_stale_comparison(self):
        with patch.object(pdf, 'read_pdf', AsyncMock(side_effect=[self.a, TimeoutError(), self.b, self.b])):
            await self.scan(self.resource(1, 10))
            for stamp in (20, 30, 40):
                _, (note,) = await self.scan(self.resource(1, stamp))
                self.assertIn('FILE UPDATED', note)
                self.assertNotIn('Detected changes', note)
                self.assertNotIn('failed', note.lower())
                self.assertNotIn('no changes', note.lower())

    async def test_changed_resource_takes_priority_over_backfill(self):
        baseline = [self.resource(i, 1) for i in range(1, 9)]
        self.mem['files']['1'] = self.m.reconcile_files({}, [section(*baseline)], 'Reading')[0]
        with patch.object(pdf, 'read_pdf', AsyncMock(return_value=self.a)) as read:
            _, notes = await self.scan(*baseline)
            self.assertFalse(notes)
            self.assertEqual(pdf.BATCH, read.await_count)
            read.reset_mock()
            read.return_value = self.b
            _, (note,) = await self.scan(*baseline[1:], self.resource(1, 2))
            self.assertIn('page 1', note)
            self.assertLessEqual(read.await_count, pdf.BATCH)

    def test_isolated_parser_with_a_real_pdf_stream(self):
        self.assertEqual(self.a, pdf.isolated_reader(document('Original first page', 'Second page')))
        with self.assertRaises(ValueError):
            pdf.fingerprint(b'not-a-pdf')

    async def test_comparison_remains_on_its_own_course_after_other_alerts(self):
        old = self.resource(3, 1)
        saved = self.m.reconcile_files({}, [section(old)], 'Reading')[0]
        saved['3']['pdf'] = self.a
        self.mem['files']['2'] = saved
        courses = [{'id': 1, 'fullname': 'Drama'}, {'id': 2, 'fullname': 'Reading'}]
        self.m.fetch_data = AsyncMock(side_effect=[{'userid': 1}, courses, [section(item(1))],
                                                  [section(self.resource(3, 2))]])
        notes = []
        with patch.object(pdf, 'read_pdf', AsyncMock(return_value=self.b)):
            self.assertEqual((True, True), await self.m.scan_moodle(self.mem, notes, None))
        first, second = notes
        self.assertNotIn('Detected changes', first)
        self.assertIn('Reading', second)
        self.assertIn('Detected changes', second)

    async def test_non_moodle_links_and_large_files_are_not_requested(self):
        session = MagicMock()
        for link in [self.url.replace('example.', 'foreign.'), self.url.replace('https:', 'http:'),
                     self.site + '/other/path', self.url + '?token=x']:
            with self.assertRaises(ValueError):
                await pdf.read_pdf(session, {'fileurl': link, 'filesize': 100}, self.site, 'fake')
        with self.assertRaises(ValueError):
            await pdf.read_pdf(session, {'fileurl': self.url, 'filesize': 20_000_000}, self.site, 'fake')
        session.get.assert_not_called()
