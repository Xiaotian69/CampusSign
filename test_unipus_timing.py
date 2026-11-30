"""平台计时状态与官方 SDK 正常结束的离线回归。"""
import importlib.util
import threading
import unittest
import json
from pathlib import Path
import tempfile
from unittest.mock import Mock, patch

if importlib.util.find_spec('unipus_guard.timing'):
    from unipus_guard.timing import StudyTiming
else:
    StudyTiming = None


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(StudyTiming, '不能只依靠本机倒计时判断平台计时')
        self.page = Mock()
        self.page.url = 'https://ucontent.unipus.cn/pc.html#/courseware/example'

    def test_running_state_requires_official_sdk_ack(self):
        self.page.evaluate.return_value = {'state': 'STATE_START', 'visible': True, 'focused': True}
        timing = StudyTiming(self.page)
        self.assertTrue(timing.wait_started(timeout=.01))

    def test_missing_sdk_does_not_count_as_recording(self):
        self.page.evaluate.return_value = {'state': 'MISSING', 'visible': True, 'focused': True}
        timing = StudyTiming(self.page)
        with self.assertRaisesRegex(RuntimeError, '计时'):
            timing.wait_started(timeout=.001)

    def test_error_state_is_actionable(self):
        self.page.evaluate.return_value = {'state': 'STATE_ERROR'}
        with self.assertRaisesRegex(RuntimeError, '重新登录'):
            StudyTiming(self.page).wait_started(timeout=.01)

    def test_wait_can_be_cancelled(self):
        stop=threading.Event();stop.set()
        self.assertFalse(StudyTiming(self.page).wait_started(timeout=1,stop_event=stop))
        self.page.evaluate.assert_not_called()

    def test_flush_waits_for_sdk_completion_and_reports_failures(self):
        self.page.evaluate.side_effect = [{'state':'STATE_START'}, {'ok':True}]
        self.assertTrue(StudyTiming(self.page).flush())
        script=self.page.evaluate.call_args.args[0]
        self.assertIn('.stop(',script)
        self.assertNotIn('Date.now',script)
        self.page.evaluate.side_effect = [{'state':'STATE_START'}, {'ok':False}]
        self.assertFalse(StudyTiming(self.page).flush())

    def test_non_course_fixture_does_not_claim_platform_recording(self):
        self.page.url = 'http://127.0.0.1/platform.html'
        timing = StudyTiming(self.page)
        self.assertFalse(timing.required)
        self.assertFalse(timing.flush())

    def test_flush_is_not_sent_twice_when_runner_finally_runs(self):
        self.page.evaluate.side_effect=[{'state':'STATE_START'},{'ok':True}]
        timing=StudyTiming(self.page)
        self.assertTrue(timing.flush())
        self.assertTrue(timing.flush())
        self.assertEqual(self.page.evaluate.call_count,2)

    def test_unverified_legacy_checkpoint_is_not_skipped(self):
        from unipus_guard.config import AppConfig
        from unipus_guard.runner import Runner
        with tempfile.TemporaryDirectory() as folder:
            cfg=AppConfig();cfg.state_dir=folder
            runner=Runner(cfg,logger=Mock())
            runner.timing=Mock(required=True)
            runner._plan_hash=Mock(return_value='same-plan')
            path=Path(folder)/'checkpoint.json'
            path.write_text(json.dumps({'plan_hash':'same-plan','completed':['old-node']}))
            self.assertEqual(runner._load_checkpoint(Mock()),set())
            runner._save_checkpoint('new-node')
            saved=json.loads(path.read_text())
            self.assertEqual(saved['completed'],['new-node'])
            self.assertEqual(saved['legacy_completed'],['old-node'])

    def test_stopped_platform_timer_interrupts_local_dwell(self):
        from unipus_guard.dwell import Dweller
        from unipus_guard.config import DwellConfig
        timing=Mock(required=True)
        timing.sample.return_value={'state':'STATE_STOP'}
        popups=Mock();popups.sweep.return_value=0
        dwell=Dweller(self.page,DwellConfig(seconds=300),popups,Mock(),timing=timing)
        with patch('unipus_guard.dwell.time.time',side_effect=[0,0,16]):
            with self.assertRaisesRegex(RuntimeError,'平台计时持续未运行'):
                dwell.run()


if __name__=='__main__':
    unittest.main()
