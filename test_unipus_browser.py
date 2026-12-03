"""真实无头浏览器配合本地夹具；不访问 U校园，不使用真实账号。"""
import logging
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from unipus_guard.browser import launch
from unipus_guard.config import AppConfig
from unipus_guard.runner import Runner
from unipus_guard.selftest import start_fixture_server
from unipus_runner import discover_courses


class LocalBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, platform_url = start_fixture_server()
        cls.base = platform_url.rsplit('/', 1)[0]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = AppConfig()
        self.cfg.browser.headless = True
        self.cfg.browser.profile_dir = str(Path(self.tmp.name) / 'browser')
        self.cfg.state_dir = str(Path(self.tmp.name) / 'state')
        self.cfg.log_dir = str(Path(self.tmp.name) / 'logs')
        self.cfg.target.course_page = self.base + '/courses.html'
        self.cfg.target.url = self.base + '/platform.html#/courseware/example'
        self.cfg.target.book = '大学英语（示例）'
        self.cfg.target.login_timeout = 10
        self.logger = logging.getLogger('unipus-offline-test')

    def test_login_discovers_courses_and_releases_profile_before_return(self):
        with patch('unipus_runner.job_logger', return_value=self.logger):
            result = discover_courses(self.cfg, threading.Event(), lambda _: None, timeout=10)
        self.assertEqual([c['title'] for c in result['courses']], ['大学英语（示例）', '英语阅读（示例）'])
        self.assertTrue((Path(self.cfg.state_dir) / 'cookies.json').exists())
        browser = launch(self.cfg.browser, self.logger)
        browser.close()

    def test_selected_course_opens_in_new_tab(self):
        browser = launch(self.cfg.browser, self.logger)
        try:
            runner = Runner(self.cfg, logger=self.logger, stop_event=threading.Event())
            self.assertTrue(runner._enter_course(browser.page))
            self.assertIsNot(runner._course_page, browser.page)
            self.assertIn('#/courseware/english', runner._course_page.url)
        finally:
            browser.close()

    def test_cancel_before_login_does_not_launch_browser(self):
        stop = threading.Event()
        stop.set()
        with patch('unipus_runner.job_logger', return_value=self.logger), \
                patch('unipus_guard.browser.launch') as browser:
            result = discover_courses(self.cfg, stop, lambda _: None)
        browser.assert_not_called()
        self.assertEqual(result, {})

    def test_progress_changes_do_not_change_course_identity(self):
        from unipus_guard.courses import CourseBook
        browser = launch(self.cfg.browser, self.logger)
        try:
            browser.page.goto(self.cfg.target.course_page)
            book = CourseBook(browser.page)
            selected = book.discover()[0].title
            browser.page.locator('.progress').evaluate("el => el.innerText = '学习进度 90% · 新教师'")
            self.assertEqual(book.pick(selected).title, '大学英语（示例）')
        finally:
            browser.close()

    def test_short_chinese_course_name_is_visible(self):
        from unipus_guard.courses import CourseBook
        browser = launch(self.cfg.browser, self.logger)
        try:
            browser.page.set_content('<div class="course-card" style="width:350px;height:80px">'
                                     '<span class="course-name">英语</span><p>学习进度 10%</p></div>')
            self.assertEqual([c.title for c in CourseBook(browser.page).discover()], ['英语'])
        finally:
            browser.close()

    def answer_fixture(self):
        browser = launch(self.cfg.browser, self.logger)
        self.addCleanup(browser.close)
        browser.page.goto(self.base + '/unipus-incomplete.html')
        return browser.page

    def test_incomplete_notice_is_acknowledged_without_confirming_submission(self):
        from unipus_guard.popups import PopupGuard
        page = self.answer_fixture()
        page.evaluate('window.showIncomplete()')
        PopupGuard().sweep([page])
        self.assertEqual(page.evaluate('window.stats.ack'), 1)
        self.assertEqual(page.evaluate('window.stats.submits'), 0)
        self.assertEqual(page.locator('[role=dialog]').count(), 0)

    def test_dangerous_submit_confirmation_still_is_not_acknowledged(self):
        from unipus_guard.popups import PopupGuard, dismiss_blockers
        page = self.answer_fixture()
        page.locator('#modal').evaluate('el => el.innerHTML = `<div role="dialog" class="ant-modal">是否提交试卷？<button onclick="window.stats.confirms++">确定</button></div>`')
        PopupGuard().sweep([page])
        dismiss_blockers(page)
        self.assertEqual(page.evaluate('window.stats.confirms'), 0)

    def test_bank_of_words_is_not_mistaken_for_one_choice_question(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        filler = QuestionFiller(page)
        layout = filler.detect()
        self.assertEqual(layout.answer_slots, 10)
        self.assertIn('last_question_marker_10', layout.text)
        report = filler.fill([f'word{i}' for i in range(1, 11)])
        self.assertTrue(report.ok)
        self.assertEqual(page.locator('#outside-search').input_value(), '')
        self.assertEqual(page.locator('#blank10').input_value(), 'word10')

    def test_input_that_did_not_keep_answer_is_not_counted_as_filled(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        page.locator('#blank10').evaluate("el => el.addEventListener('blur', () => el.value = '')")
        report = QuestionFiller(page).fill([f'word{i}' for i in range(1, 11)])
        self.assertFalse(report.ok)
        self.assertEqual(report.filled, 9)

    def test_rejected_submit_is_reported_as_failure(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        ok, info = QuestionFiller(page).submit(allow=True)
        self.assertFalse(ok)
        self.assertIn('未作答', info)

    def test_fully_filled_submission_succeeds_with_visible_success(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        filler = QuestionFiller(page)
        report = filler.fill([f'word{i}' for i in range(1, 11)])
        self.assertTrue(report.ok)
        ok, _ = filler.submit(allow=True)
        self.assertTrue(ok)

    def test_deepseek_answer_flow_fills_all_ten_blanks_before_submit(self):
        import json
        from unipus_guard.answer import AnswerEngine
        from unipus_guard.answer.llm import LLMAnswerProvider
        from unipus_guard.config import AnswerConfig
        page = self.answer_fixture()
        engine = AnswerEngine(page, AnswerConfig(mode='llm', submit=True, llm_api_key='offline-test-key'))
        with patch.object(engine, '_ensure_open_id', return_value=True), \
                patch.object(LLMAnswerProvider, '_chat', return_value=json.dumps(
                    {'answers': [f'word{i}' for i in range(1, 11)]})) as chat:
            result = engine.solve()
        self.assertEqual(result.filled, 10)
        self.assertTrue(result.submitted)
        self.assertEqual(page.evaluate('window.stats.submits'), 1)
        self.assertEqual(page.evaluate('window.stats.ack'), 0)
        self.assertEqual(chat.call_args.args[0], 'offline-test-key')
        self.assertIn('last_question_marker_10', chat.call_args.args[1])

    def test_answer_submit_confirmation_does_not_accept_delete_dialog(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        page.locator('#modal').evaluate('el => el.innerHTML = `<div role="dialog" class="ant-modal">是否删除课程？<div class="ant-modal-footer"><button onclick="window.stats.confirms++">确定</button></div></div>`')
        self.assertFalse(QuestionFiller(page)._confirm())
        self.assertEqual(page.evaluate('window.stats.confirms'), 0)

    def test_answer_submit_confirmation_accepts_only_submit_dialog(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        page.locator('#modal').evaluate('el => el.innerHTML = `<div role="dialog" class="ant-modal">确认提交答案？<div class="ant-modal-footer"><button onclick="window.stats.confirms++">确定</button></div></div>`')
        self.assertTrue(QuestionFiller(page)._confirm())
        self.assertEqual(page.evaluate('window.stats.confirms'), 1)

    def test_incomplete_notice_split_into_blocks_is_acknowledged(self):
        from unipus_guard.popups import PopupGuard, dismiss_blockers
        page = self.answer_fixture()
        for dismiss in (lambda p: PopupGuard().sweep([p]), dismiss_blockers):
            with self.subTest(dismiss=dismiss):
                page.locator('#modal').evaluate('el => el.innerHTML = `<div role="dialog" class="ant-modal"><p>还有10道题</p><p>没有作答，请完成后提交。</p><button onclick="this.parentElement.remove()">我知道了</button></div>`')
                dismiss(page)
                self.assertEqual(page.locator('[role=dialog]').count(), 0)

    def test_old_grade_is_not_success_for_a_new_submission(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        page.locator('#modal').evaluate('el => el.innerHTML = `<div class="grade">上次得分80</div>`')
        page.locator('#submit').evaluate('el => el.onclick = () => window.stats.submits++')
        filler = QuestionFiller(page)
        original = filler._wait_success
        with patch.object(filler, '_wait_success', side_effect=lambda *a, **kw: original(*a, timeout=.3, **kw)):
            ok, _ = filler.submit(allow=True)
        self.assertFalse(ok)

    def test_changed_grade_confirms_new_submission(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        page.locator('#modal').evaluate('el => el.innerHTML = `<div class="grade">上次得分80</div>`')
        page.locator('#submit').evaluate('el => el.onclick = () => document.querySelector(".grade").innerText = "本次得分90"')
        ok, info = QuestionFiller(page).submit(allow=True)
        self.assertTrue(ok)
        self.assertIn('90', info)

    def test_new_empty_grade_is_not_submission_success(self):
        from unipus_guard.answer.fill import QuestionFiller
        page = self.answer_fixture()
        page.locator('#submit').evaluate('el => el.onclick = () => document.getElementById("modal").innerHTML = `<div class="grade" style="width:100px;height:24px"></div>`')
        filler = QuestionFiller(page)
        original = filler._wait_success
        with patch.object(filler, '_wait_success', side_effect=lambda *a, **kw: original(*a, timeout=.3, **kw)):
            ok, _ = filler.submit(allow=True)
        self.assertFalse(ok)

    def test_article_a_in_word_bank_is_filled_as_text(self):
        from unipus_guard.answer.fill import QuestionFiller
        browser = launch(self.cfg.browser, self.logger)
        self.addCleanup(browser.close)
        page = browser.page
        page.set_content('<div class="question-wrap"><div class="option-wrap">'
                         '<span>a</span><span>the</span></div><input type="text"></div>')
        for word in ('a', 'I'):
            with self.subTest(word=word):
                report = QuestionFiller(page).fill([word])
                self.assertTrue(report.ok)
                self.assertEqual(report.kind, 'blank')
                self.assertEqual(page.locator('input').input_value(), word)

    def test_native_visibility_events_reach_course_handlers(self):
        page = self.answer_fixture()
        count = page.evaluate("""() => {let count=0;document.addEventListener('visibilitychange',()=>count++);
            document.dispatchEvent(new Event('visibilitychange'));return count;}""")
        self.assertEqual(count, 1)

    def test_official_timing_sdk_is_observed_and_cleanly_stopped(self):
        from unipus_guard.timing import StudyTiming
        page = self.answer_fixture()
        page.evaluate("window.timeline={state:'STATE_START',stop(callback){this.state='STATE_STOP';callback();}}")
        timing = StudyTiming(page, required=True)
        self.assertTrue(timing.wait_started(timeout=1))
        self.assertTrue(timing.flush())
        self.assertEqual(page.evaluate('window.timeline.state'), 'STATE_STOP')


if __name__ == '__main__':
    unittest.main()
