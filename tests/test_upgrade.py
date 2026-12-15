"""Pre-release regressions for notifications on real upgrades and timetable changes."""
import unittest
from unittest.mock import AsyncMock

from test_topic_routing import load_monitor


class UpgradeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_monitor()
        self.m.IGNORE_COURSES = []

    async def test_stale_assignment_name_adopted_but_real_deadline_not_suppressed(self):
        old = {'timestamp': 0, 'name': 'Old title', 'course': 'Reading'}
        mem = {'deadlines': {'assign_1': old, 'assign_2': dict(old)}}
        tasks = [{'id': 1, 'name': 'New'}, {'id': 2, 'name': 'Current', 'duedate': 2100000000}]
        course = {'id': 8, 'fullname': 'Reading', 'assignments': tasks}
        async def scan():
            self.m.fetch_data = AsyncMock(side_effect=[{'courses': [course]}, {'quizzes': []}, {'events': []}])
            notes = []
            self.assertTrue((await self.m.scan_deadlines(mem, notes, None))[1])
            return notes
        note, = await scan()
        self.assertIn('DUE DATE SET', note)
        self.assertNotIn('RENAMED', note)
        self.assertEqual([], await scan())
        tasks[0]['name'] = 'Revised'
        revised, = await scan()
        self.assertIn('ASSIGNMENT RENAMED', revised)
        self.assertIn('New → Revised', revised)

    def test_swap_shows_current_short_name(self):
        old = {'a': 'Math / Mr. James Smith Hall 1', 'b': 'Reading / Miss June Green Hall 2'}
        new = {'a': old['b'], 'b': 'Math / Dr. Ana Jones Hall 3'}
        note, = self.m.periods.compare(old, new)
        self.assertIn('Math • Dr. Ana', note)
        self.assertNotIn('James', note)
        self.assertIn('Hall 1 → Hall 3', note)

    async def test_no_guess_at_untitled_lecturer(self):
        notes = ['📚 Math']
        self.m.fetch_data = AsyncMock(return_value={'courses': [
            {'id': 2, 'contacts': [{'fullname': 'Ana Jones'}]}]})
        self.assertEqual(notes, await self.m.label_courses(notes, {}, {'math': '2'}, None))

    def test_moodle_download_uses_the_owner_token_only_for_the_moodle_domain(self):
        url = 'https://example.invalid/webservice/pluginfile.php/3/course/slides.pdf?forcedownload=1'
        link = self.m.content_link(url)
        self.assertIn('slides.pdf?forcedownload=1&amp;token=fake-token', link)
        self.assertNotIn('wstoken=', link)
        external = self.m.content_link('https://attacker.invalid/webservice/pluginfile.php/3/slides.pdf')
        self.assertNotIn('fake-token', external)
        insecure = self.m.content_link(
            'http://example.invalid/webservice/pluginfile.php/3/slides.pdf')
        self.assertNotIn('fake-token', insecure)
        self.assertEqual('', self.m.replacement_link(
            'https://example.invalid.evil/webservice/pluginfile.php/3/slides.pdf'))

    async def test_legacy_superset_of_slots_no_longer_breaks_the_scan(self):
        before = {'Sun (old time)': 'A', 'Sun (9)': 'A', 'Sun (10)': 'B'}
        current = {'Sun (9)': 'A', 'Sun (10)': 'B'}
        memory = {'timetable': before}
        self.m.fetch_data = AsyncMock(return_value='fixture')
        self.m.parse_timetable = lambda _: current
        notes = []
        self.assertEqual((True, True), await self.m.scan_timetable(memory, notes, None))
        self.assertEqual(before, memory['timetable'])
        self.assertEqual((True, True), await self.m.scan_timetable(memory, notes, None))
        self.assertEqual(current, memory['timetable'])
        self.assertEqual([], notes)
        self.assertEqual((False, True), await self.m.scan_timetable(memory, notes, None))
