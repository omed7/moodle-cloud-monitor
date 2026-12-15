"""Changes to individual assignments, folder contents and lecture periods."""
import unittest
from unittest.mock import AsyncMock
import json
from test_file_lifecycle import item, section
from test_topic_routing import load_monitor


class DifferenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_monitor()
        self.m.IGNORE_COURSES = []
        self.memory = {'deadlines': {}}
        self.task = {'id': 7, 'name': 'Essay', 'intro': '<p>Write 100 words.</p>',
                     'introattachments': [], 'duedate': 0}
        self.folder = item(3, 'Audio', 'folder')
        self.files = [{'type': 'file', 'filepath': '/', 'filename': f'{x}.mp3', 'filesize': 4096,
                       'timemodified': 10, 'fileurl': f'https://example.invalid/{x}'} for x in 'AB']
        self.stored = {'3': {'type': 'folder', 'time': 1, 'name': '📁 Folder: Audio'}}

    async def scan(self):
        data = {'id': 8, 'fullname': 'Writing', 'assignments': [self.task]}
        self.m.fetch_data = AsyncMock(side_effect=[{'courses': [data]}, {'quizzes': []}, {'events': []}])
        notes = []
        changed, ok = await self.m.scan_deadlines(self.memory, notes, None)
        self.assertTrue(ok)
        self.memory = json.loads(json.dumps(self.memory))
        return notes

    async def test_old_assignment_adoption_and_combined_edit(self):
        self.memory['deadlines']['assign_7'] = {'course': 'Writing', 'name': 'Essay', 'timestamp': 0}
        self.assertFalse(await self.scan())
        self.task.update(intro='Write  <b>100</b> words.')
        self.assertFalse(await self.scan())
        self.task.update(name='New essay', intro='Write 200 words.', duedate=2100000000,
                         introattachments=self.files[:1])
        note, = await self.scan()
        for part in ('ASSIGNMENT UPDATED', 'ASSIGNMENT RENAMED', '100 words', '200 words',
                     'DUE DATE SET', 'ATTACHMENT ADDED', 'A.mp3'):
            self.assertIn(part, note)
        self.assertNotIn('fileurl', json.dumps(self.memory))
        self.assertFalse(await self.scan())

    async def test_changes_classified_without_replaying_old_tasks(self):
        await self.scan()
        for field, value, title in [('intro', '', 'INSTRUCTIONS REMOVED'),
                                    ('intro', 'New', 'INSTRUCTIONS ADDED'),
                                    ('introattachments', self.files[:1], 'ATTACHMENT ADDED'),
                                    ('introattachments', [dict(self.files[0], filesize=50)], 'ATTACHMENT REPLACED'),
                                    ('introattachments', [], 'ATTACHMENT REMOVED')]:
            self.task[field] = value
            note, = await self.scan()
            self.assertIn(title, note)

    def folder_scan(self):
        self.folder['contents'] = self.files
        self.stored, notices = self.m.reconcile_files(self.stored, [section(self.folder)], 'Reading')
        self.stored = json.loads(json.dumps(self.stored))
        return notices

    def test_folder_baseline_order_and_nonfirst_change(self):
        self.assertFalse(self.folder_scan())
        self.files.reverse()
        self.assertFalse(self.folder_scan())
        self.files[1]['filesize'] += 20
        self.files.append(dict(self.files[1], filename='C.mp3'))
        note, = self.folder_scan()
        self.assertIn('FOLDER UPDATED', note)
        self.assertIn('A.mp3', note)
        self.assertIn('C.mp3', note)
        self.assertNotIn('B.mp3', note)
        self.assertNotIn('fileurl', json.dumps(self.stored))
        self.assertFalse(self.folder_scan())

    def test_folder_two_misses_reset_and_ambiguous_input(self):
        self.folder_scan()
        lost = self.files.pop()
        self.assertFalse(self.folder_scan())
        self.files.append(lost)
        self.assertFalse(self.folder_scan())
        self.files.pop()
        self.assertFalse(self.folder_scan())
        self.files.append({'type': 'file'})
        with self.assertRaises(ValueError):
            self.folder_scan()
        self.files.pop()
        notice, = self.folder_scan()
        self.assertIn('Removed', notice)
        self.assertIn('B.mp3', notice)
        self.assertFalse(self.folder_scan())

    async def schedule(self, before, after):
        periods = ['Sunday (9)', 'Sunday (10)', 'Monday (11)', 'Monday (12)']
        def table(seq):
            return {k: ('Rest Hour' if not v else v[0] + ' / Dr. Ada Surname Hall ' + v[1:])
                    for k, v in zip(periods, seq)}
        self.m.fetch_data = AsyncMock(return_value='fixture')
        self.m.parse_timetable = lambda _: table(after)
        memory = {'timetable': table(before)}
        notes = []
        self.assertEqual((True, True), await self.m.scan_timetable(memory, notes, None))
        self.assertEqual(table(after), memory['timetable'])
        self.assertEqual((False, True), await self.m.scan_timetable(memory, [], None))
        self.assertNotIn('Surname', str(notes))
        return notes

    async def test_swaps_room_and_cycles(self):
        a, b, c = 'A1', 'B2', 'C3'
        for old, new, label in [([a,b], [b,a], 'LECTURES SWAPPED'),
                                ([a], ['A2'], 'CLASSROOM CHANGED'),
                                ([a,b,c], [b,c,a], 'TIMETABLE REARRANGED'),
                                ([a,None], [None,'A3'], 'LECTURE TIME CHANGED'),
                                ([a,b,None], [None,b,a], 'LECTURE RESCHEDULED'),
                                ([a], [None], 'LECTURE CANCELLED'),
                                ([None], [a], 'NEW LECTURE ADDED')]:
            notice, = await self.schedule(old, new)
            self.assertIn(label, notice)

    async def test_ambiguous_multiples_do_not_invent_moves(self):
        notes = await self.schedule(['A1','A1',None,None], [None,None,'A1','A1'])
        self.assertIn('TIMETABLE UPDATED', str(notes))
        self.assertNotIn('CANCELLED', str(notes))
