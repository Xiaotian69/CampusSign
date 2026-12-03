"""U校园三步界面离线测试，所有数据隔离到临时目录。"""
from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import unipus_ui
from test_desktop_ui import collect_texts


class UnipusUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for key, value in [('DATA_DIR', root), ('STATE_DIR', root / 'state'),
                           ('CONFIG_PATH', root / 'ui-config.json')]:
            p = patch.object(unipus_ui, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.app = tk.Tk()
        self.app.withdraw()
        self.app._ensure_disclaimer = Mock(return_value=True)
        self.page = unipus_ui.UnipusPage(self.app, self.app)
        self.page.pack(fill='both', expand=True)
        self.app.update_idletasks()

    def tearDown(self):
        for timer in self.app.tk.call('after', 'info'):
            self.app.after_cancel(timer)
        self.app.destroy()

    def ready(self):
        p = patch.object(self.page, '_login_state', return_value=(True, '已保存登录'))
        p.start()
        self.addCleanup(p.stop)
        self.page.set_courses('默认账号', [{'index': 0, 'title': '英语甲'}, {'index': 1, 'title': '英语乙'}])
        self.page.course_list.selection_set(1)
        self.page.select_course()

    def test_three_steps_and_no_account_creation_required(self):
        text = ' '.join(collect_texts(self.page))
        for label in ('① 登录', '② 选择课程', '③ 开始学习', '登录 U校园'):
            self.assertIn(label, text)
        self.assertEqual(self.page.account.get(), '默认账号')
        self.assertTrue(self.page.start_button.instate(['disabled']))
        self.assertFalse(self.page.details.winfo_manager())

    def test_required_only_is_visible_and_enabled_by_default(self):
        self.assertIn('仅学习必修内容',' '.join(collect_texts(self.page)))
        self.assertTrue(self.page._base_config().target.only_required)
        self.assertIn('仅学习必修',self.page.summary.cget('text'))

    def test_no_answer_mode_uses_duration_goal(self):
        cfg=self.page._base_config()
        self.assertTrue(getattr(cfg.target,'time_only',False))
        self.assertFalse(cfg.dwell.advance_when_done)

    def test_switch_to_time_only_clears_answer_and_submit_settings(self):
        self.page.var_answer.set(next(k for k,v in unipus_ui.ANSWER_LABELS.items() if v=='api'))
        self.page.var_submit.set(True)
        self.assertTrue(callable(getattr(self.page,'use_time_only',None)))
        self.page.use_time_only()
        self.assertEqual(self.page._base_config().answer.mode,'off')
        self.assertFalse(self.page._base_config().answer.submit)

    def test_explicit_all_content_choice_is_persisted(self):
        self.assertTrue(hasattr(self.page,'var_only_required'),'需要单独保存必修范围设置')
        self.page.var_only_required.set(False)
        self.assertTrue(self.page._save_config())
        self.page.var_only_required.set(True)
        self.page._load_config()
        self.assertFalse(self.page.var_only_required.get())
        self.assertFalse(self.page._base_config().target.only_required)

    def test_old_ui_config_defaults_to_required_only(self):
        unipus_ui.CONFIG_PATH.write_text('{"minutes": 60}',encoding='utf-8')
        self.page._load_config()
        self.assertTrue(self.page._base_config().target.only_required)

    def test_login_only_logs_in_and_discovers_courses(self):
        with patch.object(self.page.runner, 'login') as login, \
                patch.object(self.page.runner, 'start') as start:
            self.page.login()
        login.assert_called_once()
        start.assert_not_called()
        self.assertIn('mycourse', login.call_args.args[1].target.course_page)

    def test_start_uses_selected_course(self):
        self.ready()
        with patch.object(self.page.runner, 'start') as start:
            self.page.start()
        self.assertEqual(start.call_args.args[1].target.book, '英语乙')
        self.assertEqual(start.call_args.args[1].dwell.minutes, 120)

    def test_start_without_course_gives_next_step(self):
        with patch.object(self.page, '_login_state', return_value=(True, '已登录')), \
                patch.object(self.page.runner, 'start') as start:
            self.page.start()
        start.assert_not_called()
        self.assertIn('选择课程', self.page.status.get())

    def test_invalid_duration_is_rejected_instead_of_silent_default(self):
        self.ready()
        self.page.var_minutes_total.set('abc')
        with patch('unipus_ui.messagebox.showerror') as error, \
                patch.object(self.page.runner, 'start') as start:
            self.page.start()
        error.assert_called_once()
        start.assert_not_called()

    def test_switching_accounts_keeps_course_selection_separate(self):
        self.ready()
        self.page.store.add('第二个账号')
        self.page.account.set('第二个账号')
        self.page.change_account()
        self.assertEqual(self.page.course_list.size(), 0)
        self.assertTrue(self.page.start_button.instate(['disabled']))
        self.page.account.set('默认账号')
        self.page.change_account()
        self.assertEqual(self.page.selected_course()['title'], '英语乙')

    def test_manual_course_link_overrides_old_account_link(self):
        self.ready()
        account = self.page.store.get('默认账号')
        account.url = 'https://ucontent.unipus.cn/old'
        url = 'https://ucontent.unipus.cn/pc.html#/new/courseware/unit'
        with patch('unipus_ui.simpledialog.askstring', return_value=url):
            self.page.paste_course_link()
        with patch.object(self.page.runner, 'start') as start:
            self.page.start()
        self.assertEqual(start.call_args.args[0].url, url)
        self.assertEqual(start.call_args.args[1].target.url, url)
        self.assertFalse(start.call_args.args[1].target.book)

    def test_manual_course_link_rejects_login_and_non_course_domains(self):
        with patch('unipus_ui.simpledialog.askstring', return_value='https://sso.unipus.cn/login'), \
                patch('unipus_ui.messagebox.showerror') as error:
            self.page.paste_course_link()
        error.assert_called_once()

    def test_course_link_without_scheme_is_normalized(self):
        url = 'ucontent.unipus.cn/_explorationpc_default/pc.html?cid=123#/courseware/unit'
        with patch('unipus_ui.simpledialog.askstring', return_value=url), \
                patch('unipus_ui.messagebox.showerror') as error:
            self.page.paste_course_link()
        error.assert_not_called()
        self.assertEqual(self.page.selected_course()['url'], 'https://' + url)

    def test_course_link_handles_quotes_and_html_ampersands(self):
        url = '"https://ucontent.unipus.cn/pc.html?cid=123&amp;source=cloud#/courseware/unit"'
        with patch('unipus_ui.simpledialog.askstring', return_value=url), \
                patch('unipus_ui.messagebox.showerror') as error:
            self.page.paste_course_link()
        error.assert_not_called()
        self.assertIn('&source=cloud', self.page.selected_course()['url'])

    def test_login_success_does_not_start_automatically(self):
        event = {'event': 'finished', 'kind': 'login', 'account': '默认账号',
                 'status': 'ready', 'result': {'courses': [{'index': 0, 'title': '英语'}]}}
        with patch.object(self.page.runner, 'poll', return_value=[event]), \
                patch.object(self.page.runner, 'start') as start:
            self.page.poll()
        self.assertEqual(self.page.course_list.size(), 1)
        start.assert_not_called()

    def test_single_course_is_selected_after_login(self):
        self.page.set_courses('默认账号', [{'index': 0, 'title': '英语'}])
        self.assertEqual(self.page.selected_course()['title'], '英语')

    def test_current_run_summary_keeps_error_visible(self):
        self.ready()
        self.page.on_event({'event': 'finished', 'kind': 'study', 'account': '默认账号',
                            'status': 'error', 'error': '所选课程打不开', 'result': {}})
        self.assertIn('所选课程打不开', self.page.status.get())

    def test_advanced_and_account_manager_have_visible_actions(self):
        self.page.open_advanced()
        self.assertIn('每节停留', ' '.join(collect_texts(self.page._advanced)))
        self.page.open_accounts()
        text = ' '.join(collect_texts(self.page._accounts_window))
        for label in ('添加账号', '课程与单元…', '开始全部已配置账号', '全部停止'):
            self.assertIn(label, text)

    def test_app_close_waits_for_unipus_shutdown(self):
        from desktop_ui import App
        self.app.pages = {'unipus': self.page}
        self.app.busy = False
        self.app.status = self.page.status
        self.app.save_preferences = Mock()
        self.app.close = Mock()
        with patch.object(self.page, 'shutdown', return_value=False) as shutdown, \
                patch.object(self.app, 'destroy') as destroy:
            App.close(self.app)
        shutdown.assert_called_once()
        destroy.assert_not_called()

    def test_small_window_keeps_start_settings_and_status_visible(self):
        from desktop_ui import App
        App._build_style(self.app)
        self.ready()
        self.app.geometry('700x480')
        self.app.deiconify()
        self.app.update()
        limit = self.app.winfo_rooty() + self.app.winfo_height()
        self.assertLessEqual(self.page.status_label.winfo_rooty() + self.page.status_label.winfo_height(), limit)
        for widget in (self.page.start_button, self.page.stop_button, self.page.details_button):
            self.assertTrue(widget.winfo_ismapped())
            self.assertGreater(widget.winfo_width(), 40)

    def test_account_settings_can_change_course_without_right_click(self):
        self.ready()
        with patch('unipus_ui.simpledialog.askstring', return_value=None):
            self.page.edit_account()
        win = getattr(self.page, '_account_settings', None)
        self.assertIsNotNone(win, '课程与单元应打开可见的设置窗口')
        boxes = [w for w in win.winfo_children() if isinstance(w, tk.ttk.Combobox)]
        self.assertEqual(len(boxes), 1)
        boxes[0].current(0)
        save = next(w for w in win.winfo_children() if isinstance(w, tk.ttk.Button) and w.cget('text') == '保存')
        save.invoke()
        self.assertEqual(self.page.selected_course()['title'], '英语甲')

    def test_advanced_has_deepseek_key_endpoint_and_model(self):
        self.page.open_advanced()
        text = ' '.join(collect_texts(self.page._advanced))
        for label in ('DeepSeek API Key', '接口地址', '模型'):
            self.assertIn(label, text)

    def test_deepseek_settings_reach_worker_without_saving_key(self):
        self.assertTrue(hasattr(self.page, 'var_api_key'), '需提供 API Key 输入框')
        self.page.var_api_key.set('example-private-key')
        self.page.var_llm_base.set('https://api.deepseek.com/v1')
        self.page.var_llm_model.set('deepseek-chat')
        cfg = self.page._base_config()
        self.assertEqual(cfg.answer.llm_api_key, 'example-private-key')
        self.assertEqual(cfg.answer.llm_model, 'deepseek-chat')
        self.assertTrue(self.page._save_config())
        self.assertNotIn('example-private-key', unipus_ui.CONFIG_PATH.read_text(encoding='utf-8'))

    def test_summary_explains_missing_deepseek_key(self):
        label = next(k for k, v in unipus_ui.ANSWER_LABELS.items() if v == 'llm')
        with patch.dict('os.environ', {}, clear=True):
            self.page.var_answer.set(label)
            self.assertIn('填写', self.page.summary.cget('text'))

    def test_answer_failure_is_visible_in_details(self):
        self.page.on_event({'event': 'answer_summary', 'account': '默认账号', 'filled': 0,
                            'submitted': False, 'notes': ['DeepSeek 请求失败：401，请检查 API Key']})
        self.assertIn('401', self.page.output.get('1.0', 'end'))
        self.assertTrue(self.page.details.winfo_manager())


if __name__ == '__main__':
    unittest.main()
