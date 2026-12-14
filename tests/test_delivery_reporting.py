"""Offline end-to-end scan, state and broadcast tests with fake recipients."""
from contextlib import redirect_stdout
import io
import json
import unittest
from unittest.mock import AsyncMock, patch

from test_file_lifecycle import item, section
from test_topic_routing import load_monitor


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.m = load_monitor()
        self.m.TOPIC_ENABLED = True
        self.m.IGNORE_COURSES = []
        self.m.HEALTHCHECK_URL = ''
        self.m.RUN_MODE = 'scan'
        self.m.scan_grades = AsyncMock(return_value=(False, True))
        self.m.scan_timetable = AsyncMock(return_value=(False, True))
        self.m.scan_deadlines = AsyncMock(return_value=(False, True))
        self.m.send_alert_dedup = AsyncMock()
        self.state = json.dumps(self.m.DEFAULT_MEMORY_KEYS)
        self.m.load_memory = AsyncMock(side_effect=lambda _: (json.loads(self.state), None))
        self.m.save_memory = AsyncMock(side_effect=self.save)
        self.m.send_telegram = AsyncMock(return_value=True)
        self.output = io.StringIO()

    async def save(self, session, memory):
        self.state = json.dumps(memory)
        return True

    async def run_scan(self, *items):
        self.m.fetch_data = AsyncMock(side_effect=[{'userid': 8}, [{'id': 1, 'fullname': 'Test'}],
                                                 [section(*items)]])
        with redirect_stdout(self.output):
            await self.m.main()
        return self.output.getvalue()

    async def test_counters_saved_on_silent_scans_but_not_unchanged_scans(self):
        await self.run_scan(item(1))
        self.m.send_telegram.reset_mock()
        await self.run_scan()
        self.assertEqual(1, json.loads(self.state)['files']['1']['1']['miss'])
        await self.run_scan(item(1))
        self.assertFalse(json.loads(self.state)['files']['1']['1'].get('miss'))
        await self.run_scan(item(1))
        self.assertEqual(3, self.m.save_memory.await_count)
        self.m.send_telegram.assert_not_awaited()

    async def test_private_failure_does_not_repeat_successful_topic_post(self):
        self.m.CHAT_IDS += ['888', '999']
        self.m.send_telegram.side_effect = [True, False, True]
        log = await self.run_scan(item(1))
        self.assertIn('Moodle topic: 1/1 accepted', log)
        self.assertIn('private #1: 0/1 accepted', log)
        self.assertIn('private #2: 1/1 accepted', log)
        self.assertIn('2/3 chats', log)
        self.assertIn('::warning::', log)
        self.assertNotIn('999', log)
        self.m.save_memory.assert_awaited_once()
        await self.run_scan(item(1))
        self.assertEqual(['-10042', '999', '888'],
                         [c.args[2] for c in self.m.send_telegram.await_args_list])

    async def test_multi_chunk_private_failure_not_counted_as_complete(self):
        self.m.send_telegram.side_effect = [True, True, True, False]
        log = await self.run_scan(item(1, 'x' * 2200), item(2, 'y' * 2200))
        self.assertIn('Moodle topic: 2/2 accepted', log)
        self.assertIn('private #1: 1/2 accepted', log)
        self.assertIn('1/2 chats', log)
        self.m.save_memory.assert_awaited_once()

    async def test_topic_failure_marks_unattempted_chunks_and_aborts(self):
        self.m.send_telegram.return_value = False
        with self.assertRaises(SystemExit):
            await self.run_scan(item(1, 'x' * 2200), item(2, 'y' * 2200))
        self.m.send_telegram.assert_awaited_once()
        self.m.send_alert_dedup.assert_awaited_once()
        self.m.save_memory.assert_not_awaited()
        self.assertIn('2 unattempted', self.output.getvalue())

    async def test_second_topic_chunk_fails_before_any_private_copy(self):
        self.m.send_telegram.side_effect = [True, False]
        with self.assertRaises(SystemExit):
            await self.run_scan(item(1, 'x' * 2200), item(2, 'y' * 2200))
        self.assertEqual(['-10042', '-10042'], [c.args[2] for c in self.m.send_telegram.await_args_list])
        self.m.save_memory.assert_not_awaited()
        self.assertIn('Moodle topic: 1/2 accepted', self.output.getvalue())
        self.assertIn('private #1: 0/2 accepted; 2 unattempted', self.output.getvalue())

    async def test_routing_off_reports_success_without_thread_or_ids(self):
        self.m.TOPIC_ENABLED = False
        log = await self.run_scan(item(1))
        self.assertIn('group #1: 1/1 accepted', log)
        self.assertIn('2/2 chats', log)
        self.assertNotIn('::warning::', log)
        self.assertNotIn('-10042', log)
        for call in self.m.send_telegram.await_args_list:
            self.assertIsNone(call.kwargs.get('message_thread_id'))

    async def test_preview_and_grades_stay_private_and_report_failures(self):
        self.m.QUIET_RUN = True
        self.m.send_telegram.return_value = False

        async def grade(mem, notes, session):
            notes.append('private grade text')
            return True, True

        self.m.scan_grades = grade
        log = await self.run_scan(item(1))
        self.assertEqual(['999', '999'], [c.args[2] for c in self.m.send_telegram.await_args_list])
        self.assertNotIn('private grade text', log)
        self.assertEqual(2, log.count('0/1 accepted'))
        self.m.save_memory.assert_awaited_once()

    async def test_only_boolean_true_is_accepted_and_errors_are_sanitized(self):
        m = load_monitor()
        responses = [{}, None, [], {'ok': 'false'}, {'ok': 1},
                     {'ok': False, 'description': 'private detail'},
                     TimeoutError('private detail'), ValueError('private detail'), {'ok': True}]
        m.fetch_data = AsyncMock(side_effect=responses)
        with patch.object(m.asyncio, 'sleep', AsyncMock()), redirect_stdout(self.output):
            results = [await m.send_telegram(None, 'hidden message', '999') for _ in responses]
        self.assertEqual([False] * (len(responses) - 1) + [True], results)
        for text in ('999', 'private detail', 'hidden message'):
            self.assertNotIn(text, self.output.getvalue())
