"""U校园调度与选课回归；不连接真实平台。"""
import importlib.util
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import urlsplit
from unittest.mock import Mock, patch

from unipus_guard.accounts import Account
from unipus_guard.config import AppConfig
from unipus_guard.courses import Course
from unipus_guard.runner import Runner

if importlib.util.find_spec('unipus_runner'):
    import unipus_runner
else:
    unipus_runner = None


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(unipus_runner, '需要独立于 Tk 的 U校园后台调度器')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = AppConfig()
        self.cfg.state_dir = str(Path(self.tmp.name) / 'state')
        self.runner = unipus_runner.UnipusRunner(concurrency=1)
        self.threads = patch('unipus_runner.threading.Thread')
        self.thread = self.threads.start()
        self.addCleanup(self.threads.stop)

    def test_queued_settings_and_account_are_snapshots(self):
        self.runner.start(Account('甲'), self.cfg)
        account = Account('乙', units='2')
        self.runner.start(account, self.cfg)
        self.cfg.dwell.minutes = 999
        account.units = '3'
        job = self.runner.jobs['乙']
        self.assertEqual(job.config.dwell.minutes, 120)
        self.assertEqual(job.config.target.units, '2')
        self.assertEqual(job.status, 'queued')

    def test_login_blocks_start_for_same_account(self):
        account = Account('甲')
        self.runner.login(account, self.cfg)
        with self.assertRaisesRegex(ValueError, '登录|运行'):
            self.runner.start(account, self.cfg)
        self.thread.assert_called_once()

    def test_stop_all_removes_queued_jobs(self):
        for name in ('甲', '乙', '丙'):
            self.runner.start(Account(name), self.cfg)
        self.runner.stop_all()
        self.assertEqual(self.runner.jobs['乙'].status, 'stopped')
        self.assertEqual(self.runner.jobs['丙'].status, 'stopped')
        self.runner.poll()
        self.thread.assert_called_once()

    def test_worker_error_is_not_reported_as_done(self):
        self.runner.start(Account('甲'), self.cfg)
        job = self.runner.jobs['甲']

        def fail(*args, **kwargs):
            kwargs['bus'].set_state('error', error='课程加载失败')
            return {}

        with patch('unipus_guard.runner.Runner') as engine, \
                patch('unipus_runner.job_logger', return_value=Mock()):
            engine.return_value.run.side_effect = lambda: fail(bus=engine.call_args.kwargs['bus'])
            self.runner._worker(job)
        events = self.runner.poll()
        self.assertEqual(job.status, 'error')
        self.assertIn('课程加载失败', job.detail)
        self.assertTrue(any(e.get('event') == 'finished' for e in events))

    def test_login_browser_closes_before_ready_and_worker_never_reads_ui(self):
        self.runner.login(Account('甲'), self.cfg)
        job = self.runner.jobs['甲']
        with patch('unipus_runner.discover_courses', return_value={'courses': []}), \
                patch('unipus_runner.job_logger', return_value=Mock()):
            self.runner._worker(job)
        self.assertEqual(job.status, 'login')
        self.runner.poll()
        self.assertEqual(job.status, 'ready')
        self.assertFalse(self.runner.busy)

    def test_stopped_login_does_not_become_ready(self):
        self.runner.login(Account('甲'), self.cfg)
        job = self.runner.jobs['甲']
        self.runner.stop('甲')
        with patch('unipus_runner.discover_courses', return_value={'courses': []}), \
                patch('unipus_runner.job_logger', return_value=Mock()):
            self.runner._worker(job)
        self.runner.poll()
        self.assertEqual(job.status, 'stopped')

    def test_next_job_waits_until_main_thread_polls_completion(self):
        self.runner.start(Account('甲'), self.cfg)
        self.runner.start(Account('乙'), self.cfg)
        with patch('unipus_guard.runner.Runner'), \
                patch('unipus_runner.job_logger', return_value=Mock()):
            self.runner._worker(self.runner.jobs['甲'])
        self.thread.assert_called_once()
        self.runner.poll()
        self.assertEqual(self.thread.call_count, 2)
        self.assertEqual(self.runner.jobs['乙'].status, 'running')


class CourseEntryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig()
        self.cfg.target.book = '选择的课程'
        self.cfg.target.skip_login_wait = True
        self.page = Mock()
        self.page.url = self.cfg.target.course_page
        self.page.context.pages = [self.page]
        self.page.is_closed.return_value = False
        self.stop = threading.Event()
        self.runner = Runner(self.cfg, logger=Mock(), stop_event=self.stop)

    def test_missing_selected_course_never_opens_builtin_course(self):
        with patch('unipus_guard.runner.goto', return_value=True) as goto, \
                patch('unipus_guard.runner.wait_for_login', return_value=True), \
                patch('unipus_guard.runner.CourseBook') as book:
            book.return_value.discover.return_value = []
            book.return_value.wait_courses.return_value = []
            self.assertFalse(self.runner._enter_course(self.page))
        self.assertEqual([c.args[1] for c in goto.call_args_list], [self.cfg.target.course_page])

    def test_unmatched_selected_course_never_opens_builtin_course(self):
        with patch('unipus_guard.runner.goto', return_value=True) as goto, \
                patch('unipus_guard.runner.wait_for_login', return_value=True), \
                patch('unipus_guard.runner.CourseBook') as book:
            book.return_value.discover.return_value = [Course(0, '另一门课程')]
            book.return_value.wait_courses.return_value = [Course(0, '另一门课程')]
            book.return_value.pick.return_value = None
            self.assertFalse(self.runner._enter_course(self.page))
        self.assertEqual(goto.call_count, 1)

    def test_wait_for_login_is_cancellable(self):
        from unipus_guard.browser import wait_for_login
        self.stop.set()
        self.assertFalse(wait_for_login(self.page, timeout=0.1, stop_event=self.stop))
        self.page.wait_for_timeout.assert_not_called()

    def test_sso_redirect_with_course_domain_in_query_is_not_logged_in(self):
        from unipus_guard.browser import wait_for_login
        self.page.url = 'https://sso.unipus.cn/cas?service=https://ucloud.unipus.cn/user/student/mycourse'
        self.assertFalse(wait_for_login(self.page, ('ucloud.unipus.cn',), timeout=.001))

    def test_manually_closed_login_window_returns_without_waiting(self):
        from unipus_guard.browser import wait_for_login
        self.page.is_closed.return_value = True
        self.assertFalse(wait_for_login(self.page, ('ucloud.unipus.cn',), timeout=.001))
        self.page.wait_for_timeout.assert_not_called()

    def test_course_opened_in_new_tab_is_used(self):
        from unipus_guard.courses import Course
        content = Mock()
        content.url = 'https://ucontent.unipus.cn/pc.html#/courseware/example'
        content.is_closed.return_value = False
        self.page.context.pages = [self.page]
        with patch('unipus_guard.runner.goto', return_value=True), \
                patch('unipus_guard.runner.wait_for_login', return_value=True), \
                patch('unipus_guard.runner.CourseBook') as book:
            book.return_value.wait_courses.return_value = [Course(0, '选择的课程')]
            book.return_value.discover.return_value = [Course(0, '选择的课程')]
            book.return_value.click.side_effect = lambda _: setattr(self.page.context, 'pages', [self.page, content]) or True
            self.assertTrue(self.runner._enter_course(self.page))
        self.assertIs(self.runner._course_page, content)

    def test_course_name_prefers_exact_match(self):
        from unipus_guard.courses import Course, CourseBook
        book = CourseBook(self.page)
        courses = [Course(0, '英语进阶'), Course(1, '英语')]
        with patch.object(book, 'discover', return_value=courses):
            self.assertEqual(book.pick('英语').index, 1)

    def test_ambiguous_course_name_is_rejected(self):
        from unipus_guard.courses import Course, CourseBook
        book = CourseBook(self.page)
        courses = [Course(0, '英语甲'), Course(1, '英语乙')]
        with patch.object(book, 'discover', return_value=courses):
            self.assertIsNone(book.pick('英语'))

    def test_preexisting_course_tab_is_not_used(self):
        old = Mock()
        old.url = 'https://ucontent.unipus.cn/pc.html#/old/courseware/other'
        old.is_closed.return_value = False
        self.page.context.pages = [self.page, old]
        with patch('unipus_guard.runner.goto', return_value=True), \
                patch('unipus_guard.runner.wait_for_login', return_value=True), \
                patch('unipus_guard.runner.CourseBook') as book:
            book.return_value.wait_courses.return_value = [Course(0, '选择的课程')]
            book.return_value.pick.return_value = Course(0, '选择的课程')
            book.return_value.click.return_value = False
            self.assertFalse(self.runner._enter_course(self.page))

    def test_old_account_unit_override_is_validated(self):
        if unipus_runner is None:
            self.skipTest('调度器尚未实现')
        runner = unipus_runner.UnipusRunner()
        with patch('unipus_runner.threading.Thread'), self.assertRaisesRegex(ValueError, '单元|units'):
            runner.start(Account('甲', units='invalid'), self.cfg)


if __name__ == '__main__':
    unittest.main()
