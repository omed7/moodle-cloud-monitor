"""Offline notification contracts. All API data here is synthetic."""
import unittest
from unittest.mock import AsyncMock
from test_topic_routing import load_monitor
from test_file_lifecycle import item, section


class Cards(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_monitor()
        self.m.IGNORE_COURSES = []
        self.memory = {'deadlines': {}}
        self.task = {'id': 4, 'name': 'Essay', 'duedate': 0, 'intro': '', 'introattachments': []}
        self.quiz = {'id': 8, 'name': 'Quiz', 'course': 2, 'timeopen': 2100000000,
                     'timeclose': 2100003600, 'timelimit': 900, 'attempts': 1}

    async def scan(self, tasks=(), quizzes=()):
        course = {'id': 2, 'fullname': 'Reading', 'assignments': list(tasks)}
        self.m.fetch_data = AsyncMock(side_effect=[{'courses': [course]}, {'quizzes': list(quizzes)},
                                                  {'events': []}])
        notes = []
        self.changed, ok = await self.m.scan_deadlines(self.memory, notes, None)
        self.assertTrue(ok)
        return notes

    async def test_course_title_and_short_name_only(self):
        table = {'A': 'Reading / Dr. Amira Example Hall 2'}
        notes = ['📄 File\n📚 Reading\nTest']
        result = await self.m.label_courses(notes, table, {}, None)
        self.assertIn('Reading • Dr. Amira\n', result[0])
        table['B'] = 'Reading / Mr. Sam Different Hall 3'
        self.assertEqual(notes, await self.m.label_courses(notes, table, {}, None))

    async def test_single_contact_fallback_and_failure(self):
        notes = ['📚 Reading']
        self.m.fetch_data = AsyncMock(side_effect=[{'courses': [{'id': 2, 'contacts': [
            {'fullname': 'Miss Ella Example'}]}]}, TimeoutError()])
        args = (notes, {}, {'reading': '2'}, None)
        self.assertEqual(['📚 Reading • Miss Ella'], await self.m.label_courses(*args))
        self.assertEqual(notes, await self.m.label_courses(*args))

    async def test_file_details_and_header(self):
        resource = item(7)
        resource['contents'][0].update(filename='lesson.pdf', filesize=1536)
        _, notes = self.m.reconcile_files({}, [section(resource)], 'Reading')
        self.assertIn('PDF · 1.5 KB', notes[0])
        self.assertEqual(notes, self.m.chunk_messages(notes))
        message, = self.m.chunk_messages(notes * 2)
        self.assertIn('Moodle • 2 Updates', message)
        self.assertNotIn('Monitor v', message)

    async def test_quotes_threshold_and_attachment(self):
        self.task.update(intro='<p>' + 'Hello ' * 50 + '</p>', introattachments=[
            {'filename': 'A & B.pdf', 'filesize': 2048, 'fileurl': 'do-not-post'}])
        notice, = await self.scan([self.task])
        self.assertNotIn('blockquote', notice)
        self.assertIn('Hello', notice)
        self.assertIn('A &amp; B.pdf', notice)
        self.assertIn('2 KB', notice)
        self.assertNotIn('do-not-post', notice)
        self.task.update(id=5, intro='Hello ' * 51)
        expanded, = await self.scan([self.task])
        self.assertIn('<blockquote expandable>', expanded)
        self.assertEqual(51, expanded.count('Hello'))

    async def test_oversized_and_multiple_cards_are_safe(self):
        self.task['intro'] = '🌎 &amp; ' * 3000
        note, = await self.scan([self.task])
        self.assertIn('preview', note.lower())
        chunks = self.m.chunk_messages([note, note])
        from bs4 import BeautifulSoup
        self.assertEqual(2, len(chunks))
        for msg in chunks:
            visible = BeautifulSoup(msg, 'html.parser').get_text()
            self.assertIn('Essay', visible)
            self.assertLess(len(visible.encode('utf-16-le')) // 2, 4096)
            self.assertEqual(msg.count('<blockquote'), msg.count('</blockquote>'))

    async def test_quiz_changes_to_opening_time_and_settings(self):
        first, = await self.scan(quizzes=[self.quiz])
        for value in ['Opens:', 'Closes:', '15 minutes', 'Attempts: 1']:
            self.assertIn(value, first)
        self.quiz['timeopen'] += 60
        moved, = await self.scan(quizzes=[self.quiz])
        self.assertIn('Opens:', moved)
        self.assertIn('→', moved)
        self.quiz.update(timelimit=0, attempts=0)
        updated, = await self.scan(quizzes=[self.quiz])
        self.assertIn('Unlimited', updated)
        self.assertEqual([], await self.scan(quizzes=[self.quiz]))
        self.assertFalse(self.changed)

    async def test_quiz_feed_outage_does_not_mean_removed(self):
        await self.scan(quizzes=[self.quiz])
        self.m.fetch_data = AsyncMock(side_effect=[{'courses': [{'id': 2, 'assignments': []}]},
                                                  TimeoutError(), {'events': []}])
        await self.m.scan_deadlines(self.memory, [], None)
        self.assertNotIn('miss', self.memory['deadlines']['quiz_8'])
