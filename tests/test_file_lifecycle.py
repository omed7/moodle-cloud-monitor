"""Offline course snapshots; no Moodle, Telegram, or database requests."""
import json
import unittest
from unittest.mock import AsyncMock, patch

from test_topic_routing import load_monitor


def item(mid, name='Sample file', kind='resource', time=10):
    return {'id': mid, 'modname': kind, 'name': name,
            'contents': [{'timemodified': time, 'fileurl': f'https://example.invalid/{mid}.pdf'}]}


def section(*modules, sid=4):
    return {'id': sid, 'name': f'Topic {sid}', 'modules': list(modules)}


class FileLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_monitor()
        self.m.IGNORE_COURSES = []
        self.memory = {'files': {}}

    async def scan(self, *responses):
        courses = [{'id': i, 'fullname': f'Course {i}'} for i in range(1, len(responses) + 1)]
        self.m.fetch_data = AsyncMock(side_effect=[{'userid': 8}, courses, *responses])
        notes = []
        before = json.dumps(self.memory, sort_keys=True)
        changed, ok = await self.m.scan_moodle(self.memory, notes, None)
        self.assertTrue(ok)
        self.assertEqual(changed, json.dumps(self.memory, sort_keys=True) != before)
        self.memory = json.loads(json.dumps(self.memory))
        return notes

    async def test_recreated_resource_from_old_state_has_one_current_link(self):
        old = {'name': '📄 File: The Visual Village &amp; Maps', 'time': 4, 'type': 'resource'}
        self.memory['files']['1'] = {'11': old}
        new = item(12, 'THE  Visual Village & Maps')
        new['contents'][0]['fileurl'] = 'https://example.invalid/webservice/pluginfile.php/12/course/file.pdf?x=1&y=2'
        current = [section(new)]
        notice, = await self.scan(current)
        self.assertIn('FILE REPLACED', notice)
        self.assertIn('Topic 4', notice)
        self.assertIn('Village &amp; Maps', notice)
        self.assertIn('file.pdf?x=1&amp;y=2&amp;token=fake-token', notice)
        self.assertEqual(['12'], list(self.memory['files']['1']))
        self.assertEqual([], await self.scan(current))
        self.assertEqual([], await self.scan(current))

    async def test_replacement_on_second_miss_wins_over_deletion(self):
        await self.scan([section(item(1))])
        self.assertEqual([], await self.scan([section()]))
        new = item(2)
        new['contents'][0]['fileurl'] = 'https://example.invalid/webservice/pluginfile.php/2/new.pdf'
        notice, = await self.scan([section(new)])
        self.assertIn('FILE REPLACED', notice)
        self.assertIn('new.pdf?token=fake-token', notice)
        self.assertNotIn('fileurl', json.dumps(self.memory))

    async def test_return_resets_patience_and_same_id_change_is_an_update(self):
        full = [section(item(1))]
        empty = [section()]
        await self.scan(full)
        for response in [empty, full, empty]:
            self.assertEqual([], await self.scan(response))
        updated, = await self.scan([section(item(1, time=20))])
        self.assertIn('FILE UPDATED', updated)
        self.assertEqual([], await self.scan(empty))
        removed, = await self.scan(empty)
        self.assertIn('FILE REMOVED', removed)
        self.assertNotIn('professor', removed.lower())
        self.assertEqual([], await self.scan(empty))

    async def test_failed_or_partial_course_is_atomic_and_preserves_first_miss(self):
        await self.scan([section(item(1))])
        self.assertEqual([], await self.scan([section()]))
        pending = self.memory['files']['1']
        self.assertEqual(1, pending['1']['miss'])
        for response in ([], {'exception': 'oops'}, TimeoutError(), [{}], [section(item(2)), {}],
                         [section({'id': None, 'modname': 'resource'})], [section(item(3), item(3))]):
            with self.subTest(response=response):
                self.assertEqual([], await self.scan(response))
                self.assertEqual(pending, self.memory['files']['1'])
        removed, = await self.scan([section()])
        self.assertIn('FILE REMOVED', removed)

    async def test_duplicate_course_in_one_run_is_only_one_observation(self):
        await self.scan([section(item(1))])
        course = {'id': 1, 'fullname': 'Course 1'}
        self.m.fetch_data = AsyncMock(side_effect=[{'userid': 8}, [course, course],
                                                 [section()], [section()]])
        notes = []
        await self.m.scan_moodle(self.memory, notes, None)
        self.assertEqual([], notes)
        self.assertEqual(1, self.memory['files']['1']['1']['miss'])
        self.assertEqual(3, self.m.fetch_data.await_count)

    async def test_unchanged_old_records_upgrade_silently_and_stabilize(self):
        old = {'type': 'resource', 'time': 10, 'name': '📄 File: Sample file'}
        self.memory['files'] = {'1': {'1': old}}
        self.assertEqual([], await self.scan([section(item(1))]))
        snapshot = json.dumps(self.memory, sort_keys=True)
        self.assertEqual([], await self.scan([section(item(1))]))
        self.assertEqual(snapshot, json.dumps(self.memory, sort_keys=True))

    async def test_ambiguous_or_different_items_are_not_replacements(self):
        for old, new in [
            (section(item(1), item(3)), section(item(2))),
            (section(item(1), item(3)), section(item(2), item(3))),
            (section(item(1)), section(item(2), item(3))),
            (section(item(1)), section(item(1), item(2))),
            (section(item(1)), section(item(2), sid=5)),
            (section(item(1)), section(item(2, kind='page'))),
            (section(item(1, 'Part 1')), section(item(2, 'Part 2'))),
            (section(item(1, 'Unknown File')), section(item(2, 'Unknown File'))),
        ]:
            with self.subTest(old=old, new=new):
                self.memory = {'files': {}}
                await self.scan([old])
                notices = await self.scan([new])
                self.assertTrue(notices)
                self.assertTrue(all('NEW CONTENT' in n for n in notices))

    async def test_courses_never_pair_or_block_one_another(self):
        await self.scan([section(item(1))], [section()])
        added, = await self.scan([section()], [section(item(2))])
        self.assertIn('NEW CONTENT', added)
        changed, = await self.scan([section(item(3)), {}], [section(item(2, time=20))])
        self.assertIn('FILE UPDATED', changed)
        self.assertEqual(1, self.memory['files']['1']['1']['miss'])
        self.m.IGNORE_COURSES = ['1']
        self.assertEqual([], await self.scan([section()]))
        self.assertEqual(1, self.memory['files']['1']['1']['miss'])

    async def test_legacy_ids_are_adopted_and_activity_records_dropped_silently(self):
        for legacy in ([1], {'1': 0}, {'1': 10, '4': {'type': 'quiz'},
                                       '5': {'name': '📥 Assignment: Task'}}):
            self.memory['files']['1'] = legacy
            self.assertEqual([], await self.scan([section(item(1), item(4, kind='quiz'))]))
            self.assertEqual(['1'], list(self.memory['files']['1']))
            self.assertEqual([], await self.scan([section()]))
            self.assertEqual(1, len(await self.scan([section()])))
