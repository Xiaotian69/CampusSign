"""U校园学习：登录 → 选择课程 → 开始；其他操作集中在设置中。"""
from dataclasses import replace
import math
import html
import os
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from urllib.parse import urlsplit

from paths import data_root
from unipus_guard.accounts import AccountStore, paths_for
from unipus_guard.config import AppConfig, atomic_write_json, parse_index_spec, read_json
from unipus_runner import UnipusRunner
from window_utils import place_in_work_area

CARD = '#ffffff'
TEXT = '#1f2430'
MUTED = '#6b7280'
ACCENT = '#2f6bff'
FONT = 'Microsoft YaHei UI'
DATA_DIR = data_root() / 'unipus-data'
CONFIG_PATH = DATA_DIR / 'ui-config.json'
STATE_DIR = DATA_DIR / 'state'
DEFAULTS = {
    'url': '', 'units': 'all', 'minutes_per_node': 5, 'minutes_total': 120,
    'rotate_minutes': 25, 'answer_mode': 'off', 'submit': False, 'rate': 1.0, 'concurrency': 2,
    'llm_base_url': 'https://api.deepseek.com/v1', 'llm_model': 'deepseek-chat',
    'only_required': True,
}
ANSWER_LABELS = {
    '只学时长（不答题）': 'off', '平台答案接口': 'api',
    '平台接口 + DeepSeek 兜底': 'api_then_llm', 'DeepSeek 答题': 'llm',
}
STATE_TEXT = {
    'login': '正在登录', 'queued': '排队中', 'running': '学习中', 'stopping': '正在停止',
    'ready': '已登录', 'done': '本次已结束', 'stopped': '已停止', 'error': '出现问题',
}


class UnipusPage(tk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, bg=CARD)
        self.app = app
        self.store = AccountStore.load(STATE_DIR)
        self.runner = UnipusRunner()
        self.course_data = {}
        self._verified = set()
        self._advanced = None
        self._accounts_window = None
        self._poll_id = None
        self._closed = False
        self.account = tk.StringVar()
        self.status = tk.StringVar(value='第 1 步：点击“登录 U校园”，在浏览器中完成登录。')
        self.var_status = self.status
        self.var_minutes_node = tk.StringVar(value='5')
        self.var_minutes_total = tk.StringVar(value='120')
        self.var_rotate = tk.StringVar(value='25')
        self.var_rate = tk.StringVar(value='1.0')
        self.var_concurrency = tk.StringVar(value='2')
        self.var_units = tk.StringVar(value='all')
        self.var_url = tk.StringVar()
        self.var_answer = tk.StringVar(value=next(iter(ANSWER_LABELS)))
        self.var_submit = tk.BooleanVar(value=False)
        self.var_only_required = tk.BooleanVar(value=True)
        self.var_api_key = tk.StringVar()  # 与课程学习一致：Key 只在本次打开期间使用。
        self.var_llm_base = tk.StringVar(value=DEFAULTS['llm_base_url'])
        self.var_llm_model = tk.StringVar(value=DEFAULTS['llm_model'])
        self._load_config()
        self._build()
        self._refresh_accounts()
        for var in (self.var_minutes_node, self.var_minutes_total, self.var_answer,
                    self.var_submit, self.var_units, self.var_rate, self.var_api_key, self.var_only_required):
            var.trace_add('write', lambda *_: self._refresh_summary())
        self._poll_id = self.app.after(200, self.poll)

    def _label(self, parent, text, **kwargs):
        return tk.Label(parent, text=text, bg=CARD, fg=TEXT, font=(FONT, 10), **kwargs)

    def _build(self):
        tk.Label(self, text='U校园学习', bg=CARD, fg=TEXT, font=(FONT, 20, 'bold')).pack(anchor='w')
        tk.Label(self, text='登录 → 选择课程 → 开始学习 · 下次可使用已保存的账号和课程',
                 bg=CARD, fg=MUTED, font=(FONT, 10)).pack(anchor='w', pady=(2, 16))
        step1 = tk.Frame(self, bg=CARD)
        step1.pack(fill='x')
        self._label(step1, '① 登录').pack(side='left', padx=(0, 12))
        self.account_picker = ttk.Combobox(step1, textvariable=self.account, state='readonly', width=15)
        self.account_picker.pack(side='left')
        self.account_picker.bind('<<ComboboxSelected>>', self.change_account)
        self.login_button = ttk.Button(step1, text='登录 U校园', style='Accent.TButton', command=self.login)
        self.login_button.pack(side='left', padx=8)
        ttk.Button(step1, text='账号管理…', command=self.open_accounts).pack(side='left')
        self.login_hint = tk.Label(self, bg=CARD, fg=MUTED, anchor='w', font=(FONT, 9))
        self.login_hint.pack(fill='x', pady=(5, 0))
        # 先分配底部操作区，课程列表使用剩余空间，矮窗口也能看见停止与状态。
        self.run_section = tk.Frame(self, bg=CARD)
        self.run_section.pack(side='bottom', fill='x', pady=(12, 0))
        step2 = tk.Frame(self, bg=CARD)
        step2.pack(fill='both', expand=True, pady=(12, 0))
        top = tk.Frame(step2, bg=CARD)
        top.pack(fill='x')
        self._label(top, '② 选择课程').pack(side='left')
        self.refresh_button = ttk.Button(top, text='刷新课程', command=self.login)
        self.refresh_button.pack(side='right')
        self.link_button = ttk.Button(top, text='粘贴课程链接…', command=self.paste_course_link)
        self.link_button.pack(side='right', padx=6)
        self.course_hint = tk.Label(step2, text='登录后自动读取“我的课程”，点击选择要学习的一门。',
                                    bg=CARD, fg=MUTED, anchor='w', font=(FONT, 9))
        self.course_hint.pack(fill='x', pady=(5, 6))
        box = tk.Frame(step2, bg=CARD)
        box.pack(fill='both', expand=True)
        self.course_list = tk.Listbox(box, selectmode='browse', height=5, exportselection=False,
                                     font=(FONT, 10), activestyle='none', relief='solid', bd=1,
                                     selectbackground=ACCENT, selectforeground='white')
        self.course_list.pack(side='left', fill='both', expand=True)
        scroll = ttk.Scrollbar(box, command=self.course_list.yview)
        scroll.pack(side='right', fill='y')
        self.course_list.configure(yscrollcommand=scroll.set)
        self.course_list.bind('<<ListboxSelect>>', self.select_course)
        step3 = tk.Frame(self.run_section, bg=CARD)
        step3.pack(fill='x')
        options = tk.Frame(step3, bg=CARD)
        options.pack(fill='x')
        self._label(options, '③ 开始学习').pack(side='left')
        self.details_button = ttk.Button(options, text='运行详情 ▸', command=self.toggle_details)
        self.details_button.pack(side='right')
        self.advanced_button = ttk.Button(options, text='高级设置…', command=self.open_advanced)
        self.advanced_button.pack(side='right', padx=6)
        row = tk.Frame(step3, bg=CARD)
        row.pack(fill='x', pady=(8, 0))
        self._label(row, '本次学习').pack(side='left')
        self.duration = ttk.Spinbox(row, from_=1, to=1440, increment=30, width=5,
                                   textvariable=self.var_minutes_total)
        self.duration.pack(side='left', padx=5)
        self._label(row, '分钟').pack(side='left', padx=(0, 14))
        self.start_button = ttk.Button(row, text='开始学习', style='Accent.TButton', command=self.start)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(row, text='停止', command=self.stop)
        self.stop_button.pack(side='left', padx=6)
        self.time_only_button = ttk.Button(row, text='只学时长', command=self.use_time_only)
        self.time_only_button.pack(side='left', padx=6)
        self.required_only_check = ttk.Checkbutton(step3, text='仅学习必修内容',
                                                   variable=self.var_only_required)
        self.required_only_check.pack(anchor='w', pady=(7, 0))
        self.summary = tk.Label(self.run_section, bg=CARD, fg=MUTED, anchor='w', justify='left',
                                wraplength=680, font=(FONT, 9))
        self.summary.pack(fill='x', pady=(9, 0))
        self.status_label = tk.Label(self.run_section, textvariable=self.status, bg=CARD, fg=TEXT,
                                     anchor='w', justify='left', wraplength=680, font=(FONT, 10, 'bold'))
        self.status_label.pack(fill='x', pady=(6, 4))
        self.details = tk.Frame(self.run_section, bg=CARD)
        toolbar = tk.Frame(self.details, bg=CARD)
        toolbar.pack(fill='x', pady=(5, 4))
        ttk.Button(toolbar, text='打开日志目录', command=self.open_log).pack(side='left')
        ttk.Button(toolbar, text='打开数据目录', command=self.open_data_dir).pack(side='left', padx=6)
        self.output = tk.Text(self.details, height=6, state='disabled', wrap='word', font=(FONT, 9))
        self.output.pack(fill='both', expand=True)

    def _data(self, name=None):
        name = name or self.account.get()
        if name not in self.course_data:
            account = self.store.get(name)
            data = read_json(paths_for(account, STATE_DIR).state / 'desktop-course.json', {}) if account else {}
            data = data if isinstance(data, dict) else {}
            data.setdefault('courses', [])
            if account and not data.get('selected'):
                old_url = account.url or self.var_url.get().strip()
                if old_url:
                    data['manual'] = data['selected'] = {'title': '已保存的课程链接', 'url': old_url, 'book': ''}
            self.course_data[name] = data
        return self.course_data[name]

    def _save_course(self, name=None):
        name = name or self.account.get()
        account = self.store.get(name)
        if account:
            try:
                atomic_write_json(paths_for(account, STATE_DIR).state / 'desktop-course.json', self._data(name))
            except OSError:
                self.status.set('课程选择暂未保存，请检查数据目录的写入权限。')

    def selected_course(self, name=None):
        return self._data(name).get('selected') or {}

    def _course_rows(self, name=None):
        data = self._data(name)
        rows = [{'title': c['title'], 'book': c['title'], 'url': ''}
                for c in data.get('courses', []) if isinstance(c, dict) and c.get('title')]
        if data.get('manual'):
            rows.append(data['manual'])
        return rows

    def _render_courses(self):
        self.course_list.configure(state='normal')
        self.course_list.delete(0, 'end')
        selected = self.selected_course()
        rows = self._course_rows()
        for index, row in enumerate(rows):
            self.course_list.insert('end', row['title'] + ('（课程链接）' if row.get('url') else ''))
            if row == selected:
                self.course_list.selection_set(index)
        self.course_hint.configure(text=(f'共 {len(rows)} 门，点击选择一门课程。' if rows else
                                          '还没有课程。请先登录；读取不到时可点击“粘贴课程链接…”。'))

    def set_courses(self, name, courses):
        data = self._data(name)
        data['courses'] = courses
        rows = self._course_rows(name)
        if data.get('selected') not in rows:
            data['selected'] = rows[0] if len(rows) == 1 else {}
        self._save_course(name)
        if name == self.account.get():
            self._render_courses()
            self._update_controls()

    def select_course(self, event=None):
        if self.runner.active(self.account.get()):
            return
        selection = self.course_list.curselection()
        if selection:
            self._data()['selected'] = self._course_rows()[selection[0]]
            self._save_course()
        self._update_controls()

    def _refresh_accounts(self):
        names = [a.name for a in self.store.accounts]
        self.account_picker.configure(values=names)
        if self.account.get() not in names:
            self.account.set(names[0] if names else '')
        self.change_account()

    def change_account(self, event=None):
        self._render_courses()
        job = self.runner.jobs.get(self.account.get())
        self.status.set(job.detail if job else self._next_step())
        self._update_controls()

    def _login_state(self, name):
        if name in self._verified:
            return True, '已登录 · 选择课程后即可开始'
        account = self.store.get(name)
        if not account:
            return False, '请先添加账号'
        paths = paths_for(account, STATE_DIR)
        raw = read_json(paths.state / 'cookies.json', {}) or {}
        for cookie in raw.get('cookies', []):
            try:
                if (cookie.get('name') and cookie.get('value') and
                        float(cookie.get('expires', -1)) > time.time()):
                    return True, '已保存登录 · 开始时会自动验证，失效时请重新登录'
            except (TypeError, ValueError):
                continue
        return False, '未登录 · 点击“登录 U校园”，在浏览器中扫码或输入密码'

    def _next_step(self):
        if not self._login_state(self.account.get())[0]:
            return '第 1 步：点击“登录 U校园”，在浏览器中完成登录。'
        if not self.selected_course():
            return '第 2 步：请选择一门课程；没有列表时可刷新课程或粘贴课程链接。'
        return '第 3 步：设置本次学习时长，点击“开始学习”。'

    def _update_controls(self):
        name = self.account.get()
        busy = self.runner.active(name)
        job = self.runner.jobs.get(name)
        logged_in, hint = self._login_state(name)
        self.login_hint.configure(text=job.detail if busy else hint)
        self.login_button.configure(text='登录中…' if busy and job.kind == 'login' else '登录 U校园',
                                    state='disabled' if busy or not name else 'normal')
        self.refresh_button.configure(state='disabled' if busy or not logged_in else 'normal')
        self.link_button.configure(state='disabled' if busy or not name else 'normal')
        self.course_list.configure(state='disabled' if busy else 'normal')
        self.duration.configure(state='disabled' if busy else 'normal')
        self.required_only_check.configure(state='disabled' if busy else 'normal')
        self.time_only_button.configure(state='disabled' if busy else 'normal')
        self.start_button.configure(state='normal' if not busy and logged_in and self.selected_course() else 'disabled')
        self.stop_button.configure(state='normal' if busy and job.status != 'stopping' else 'disabled')
        self._refresh_summary()
        self._refresh_manager()

    def _refresh_summary(self):
        if not hasattr(self, 'summary'):
            return
        course = self.selected_course()
        mode = self.var_answer.get().split('（')[0]
        submit = ' · 自动提交已开启' if self.var_submit.get() and ANSWER_LABELS.get(self.var_answer.get()) != 'off' else ''
        minutes = self.var_minutes_total.get()
        only_required = self.var_only_required.get()
        job = self.runner.jobs.get(self.account.get())
        if job and job.kind == 'study' and self.runner.active(job.name):
            minutes = f'{job.config.dwell.minutes:g}'
            mode = next(label for label, value in ANSWER_LABELS.items() if value == job.config.answer.mode).split('（')[0]
            submit = ' · 自动提交已开启' if job.config.answer.submit else ''
            only_required = job.config.target.only_required
        needs_key = ANSWER_LABELS.get(self.var_answer.get()) in ('llm', 'api_then_llm')
        key = self.var_api_key.get().strip() or os.environ.get('UNIPUS_LLM_KEY', '').strip()
        if job and job.kind == 'study' and self.runner.active(job.name):
            needs_key = job.config.answer.mode in ('llm', 'api_then_llm')
            key = job.config.answer.resolved_llm_key()
        hint = '\n请在“高级设置…”中填写 DeepSeek API Key。' if needs_key and not key else ''
        scope = '仅学习必修' if only_required else '学习全部内容'
        self.summary.configure(text=(f"当前选择：{self.account.get()} · {course.get('title') or '尚未选择课程'}\n"
                                     f"学习设置：{minutes} 分钟 · {scope} · {mode}{submit}{hint}"))

    def _allow(self):
        ensure = getattr(self.app, '_ensure_disclaimer', None)
        return ensure is None or ensure('同意并继续')

    def login(self, name=None):
        name = name or self.account.get()
        account = self.store.get(name)
        if not account or not self._allow():
            return
        try:
            self.runner.login(account, self._base_config(validate=False))
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.status.set(f'「{name}」：请在浏览器中完成登录，课程列表会自动读取。')
        self._update_controls()

    def start(self, name=None):
        name = name or self.account.get()
        if not self._login_state(name)[0]:
            self.status.set('请先点击“登录 U校园”完成登录。')
            return False
        course = self.selected_course(name)
        if not course:
            self.status.set('请先选择课程；读取不到时可刷新课程或粘贴课程链接。')
            return False
        if not self._allow():
            return False
        try:
            cfg = self._base_config()
            cfg.target.book = course.get('book', '')
            cfg.target.url = course.get('url') or cfg.target.course_page
            if cfg.answer.mode in ('llm', 'api_then_llm') and not cfg.answer.resolved_llm_key():
                raise ValueError('请打开“高级设置…”，填写 DeepSeek API Key 后再开始。')
            account = replace(self.store.get(name), url=course.get('url', ''))
            errors = cfg.validate()
            if errors:
                raise ValueError('\n'.join(errors))
            self.runner.concurrency = int(self.var_concurrency.get())
            self.runner.start(account, cfg)
        except (ValueError, TypeError) as exc:
            messagebox.showerror('无法开始学习', str(exc), parent=self)
            return False
        self._save_config()
        job = self.runner.jobs.get(name)
        action = '排队等待学习' if job and job.status == 'queued' else '正在开始'
        self.status.set(f'「{name}」：{action}《{course["title"]}》…')
        self._update_controls()
        return True

    def stop(self, name=None):
        self.runner.stop(name or self.account.get())
        self.status.set('正在停止并关闭浏览器，请稍候…')
        self._update_controls()

    def stop_all(self):
        self.runner.stop_all()
        self.status.set('已取消排队，正在停止所有账号…')
        self._update_controls()

    def start_all(self):
        ready = [a.name for a in self.store.accounts if a.enabled and not self.runner.active(a.name)
                 and self._login_state(a.name)[0] and self.selected_course(a.name)]
        started = sum(bool(self.start(name)) for name in ready)
        self.status.set(f'已安排 {started} 个账号；未登录、未选课或正在运行的账号已跳过。')

    def paste_course_link(self):
        if self.runner.active(self.account.get()):
            return
        url = simpledialog.askstring('粘贴课程链接',
            '在 U校园浏览器中打开要学习的课程，复制地址栏的完整链接粘贴到这里。\n'
            '需要课程内容页（ucontent.unipus.cn），请勿粘贴登录页或“我的课程”页。',
            initialvalue=self.selected_course().get('url', ''), parent=self)
        if url is None:
            return
        url = self._normalize_url(url)
        if not self._valid_url(url):
            messagebox.showerror('课程链接不正确', '请粘贴 ucontent.unipus.cn 的完整课程内容页链接。', parent=self)
            return
        course = {'title': '手动选择的课程', 'url': url, 'book': ''}
        self._data()['manual'] = self._data()['selected'] = course
        self._save_course()
        self._render_courses()
        self.status.set(self._next_step())
        self._update_controls()

    @staticmethod
    def _normalize_url(url):
        url = html.unescape(str(url)).strip().strip('\"\'<>').strip()
        url = url.replace('\u200b', '').replace('\ufeff', '')
        if url.startswith('//'):
            url = 'https:' + url
        elif url.lower().startswith('ucontent.unipus.cn/'):
            url = 'https://' + url
        return url

    @staticmethod
    def _valid_url(url):
        try:
            parsed = urlsplit(url)
            return (parsed.scheme in ('http', 'https') and parsed.hostname == 'ucontent.unipus.cn'
                    and parsed.path not in ('', '/') and not parsed.username and not parsed.password)
        except ValueError:
            return False

    def _base_config(self, validate=True):
        cfg = AppConfig()

        def number(var, label, default, lo, hi, integer=False):
            try:
                value = float(var.get().strip())
                if not math.isfinite(value) or not lo <= value <= hi or (integer and not value.is_integer()):
                    raise ValueError()
                return int(value) if integer else value
            except (ValueError, TypeError):
                if validate:
                    raise ValueError(f'{label}请填写 {lo:g}–{hi:g} 之间的' + ('整数。' if integer else '数字。')) from None
                return default

        cfg.dwell.minutes = number(self.var_minutes_total, '本次学习时长', 120, 1, 1440)
        cfg.dwell.seconds = number(self.var_minutes_node, '每节停留时间', 5, .5, 60) * 60
        cfg.dwell.rate = number(self.var_rate, '视频倍速', 1, .5, 16)
        cfg.target.rotate_minutes = number(self.var_rotate, '切换单元间隔', 25, 0, 180)
        number(self.var_concurrency, '同时运行账号数', 2, 1, 6, integer=True)
        cfg.target.units = self.var_units.get().strip() or 'all'
        cfg.target.only_required = self.var_only_required.get()
        if validate:
            try:
                parse_index_spec(cfg.target.units)
            except ValueError:
                raise ValueError('单元范围请填 all（全部）、1、1,3 或 2-4。') from None
        cfg.target.order = 'rotate' if cfg.target.rotate_minutes else 'linear'
        cfg.target.url = cfg.target.course_page
        cfg.target.login_timeout = 300
        cfg.answer.mode = ANSWER_LABELS.get(self.var_answer.get(), 'off')
        cfg.answer.submit = self.var_submit.get() and cfg.answer.mode != 'off'
        cfg.target.time_only = cfg.answer.mode == 'off'
        cfg.dwell.advance_when_done = not cfg.target.time_only
        cfg.answer.llm_api_key = self.var_api_key.get().strip()
        cfg.answer.llm_base_url = self.var_llm_base.get().strip().rstrip('/')
        if cfg.answer.llm_base_url.endswith('/chat/completions'):
            cfg.answer.llm_base_url = cfg.answer.llm_base_url[:-len('/chat/completions')]
        cfg.answer.llm_model = self.var_llm_model.get().strip()
        if validate and cfg.answer.mode in ('llm', 'api_then_llm'):
            try:
                parsed = urlsplit(cfg.answer.llm_base_url)
                if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                        or parsed.username or parsed.password or parsed.query or parsed.fragment):
                    raise ValueError()
            except ValueError:
                raise ValueError('DeepSeek 接口地址请填写完整的 http(s) 基础地址。') from None
            if not cfg.answer.llm_model:
                raise ValueError('请填写 DeepSeek 模型名称，例如 deepseek-chat。')
        cfg.state_dir = str(STATE_DIR)
        cfg.log_dir = str(DATA_DIR / 'logs')
        return cfg

    def use_time_only(self):
        self.var_answer.set(next(label for label, mode in ANSWER_LABELS.items() if mode == 'off'))
        self.var_submit.set(False)
        if self._save_config():
            self.status.set('已切换为只学时长：不答题、不提交，已完成内容继续停留。点击“开始学习”运行。')

    def _config_vars(self):
        return {'minutes_per_node': self.var_minutes_node, 'minutes_total': self.var_minutes_total,
                'rotate_minutes': self.var_rotate, 'rate': self.var_rate, 'concurrency': self.var_concurrency,
                'units': self.var_units, 'url': self.var_url,
                'llm_base_url': self.var_llm_base, 'llm_model': self.var_llm_model}

    def _load_config(self):
        data = read_json(CONFIG_PATH, {})
        data = data if isinstance(data, dict) else {}
        merged = {**DEFAULTS, **data}
        for key, var in self._config_vars().items():
            var.set(str(merged[key]))
        self.var_answer.set(next((label for label, mode in ANSWER_LABELS.items()
                                  if mode == merged['answer_mode']), next(iter(ANSWER_LABELS))))
        self.var_submit.set(bool(merged['submit']))
        self.var_only_required.set(bool(merged['only_required']))
        self.account.set(data.get('account', ''))

    def _save_config(self):
        try:
            cfg = self._base_config()
            payload = {'minutes_per_node': cfg.dwell.seconds / 60, 'minutes_total': cfg.dwell.minutes,
                       'rotate_minutes': cfg.target.rotate_minutes, 'rate': cfg.dwell.rate,
                       'concurrency': int(self.var_concurrency.get()), 'units': cfg.target.units,
                       'url': self.var_url.get(), 'answer_mode': cfg.answer.mode,
                       'submit': cfg.answer.submit, 'account': self.account.get(),
                       'llm_base_url': cfg.answer.llm_base_url, 'llm_model': cfg.answer.llm_model}
            payload['only_required'] = cfg.target.only_required
            atomic_write_json(CONFIG_PATH, payload)
            self.store.concurrency = payload['concurrency']
            self.store.save()
            return True
        except (OSError, ValueError) as exc:
            self.status.set(f'设置未保存：{exc}')
            return False

    def open_advanced(self):
        if self._advanced is not None and self._advanced.winfo_exists():
            self._advanced.lift()
            return
        win = self._advanced = tk.Toplevel(self)
        win.title('U校园 · 高级设置')
        win.configure(bg=CARD)
        win.transient(self.app)
        footer = tk.Frame(win, bg=CARD)
        footer.pack(side='bottom', fill='x', padx=18, pady=14)

        def save():
            try:
                self._base_config()
            except ValueError as exc:
                messagebox.showerror('请检查设置', str(exc), parent=win)
                return
            if self._save_config():
                win.destroy()
                self._update_controls()

        ttk.Button(footer, text='保存设置', style='Accent.TButton', command=save).pack(side='right')
        tk.Label(footer, text='设置在下次开始时生效。', bg=CARD, fg=MUTED).pack(side='left')
        scroll_box = tk.Frame(win, bg=CARD)
        scroll_box.pack(fill='both', expand=True, padx=18, pady=(16, 0))
        canvas = tk.Canvas(scroll_box, bg=CARD, highlightthickness=0, width=610, height=590)
        scroll = ttk.Scrollbar(scroll_box, orient='vertical', command=canvas.yview)
        scroll.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)
        canvas.configure(yscrollcommand=scroll.set)
        body = tk.Frame(canvas, bg=CARD)
        body_id = canvas.create_window((0, 0), window=body, anchor='nw')
        body.bind('<Configure>', lambda _: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda event: canvas.itemconfigure(body_id, width=event.width))
        win.bind('<MouseWheel>', lambda event: canvas.yview_scroll(-int(event.delta / 120), 'units'))
        rows = [('每节停留', self.var_minutes_node, '分钟；完成后可提前进入下一节'),
                ('切换单元间隔', self.var_rotate, '分钟；0 表示按顺序学习'),
                ('视频倍速', self.var_rate, '默认 1 倍'),
                ('单元范围', self.var_units, 'all = 全部；示例：1 / 1,3 / 2-4'),
                ('同时运行账号数', self.var_concurrency, '默认 2；其余账号依次排队')]
        for i, (label, var, hint) in enumerate(rows):
            self._label(body, label).grid(row=i+7, column=0, sticky='w', pady=7, padx=(0, 14))
            ttk.Entry(body, textvariable=var, width=10).grid(row=i+7, column=1, sticky='w')
            tk.Label(body, text=hint, bg=CARD, fg=MUTED).grid(row=i+7, column=2, sticky='w', padx=10)
        self._label(body, '答题方式').grid(row=0, column=0, sticky='w', pady=7)
        ttk.Combobox(body, textvariable=self.var_answer, values=list(ANSWER_LABELS),
                     state='readonly', width=26).grid(row=0, column=1, columnspan=2, sticky='w')
        ttk.Checkbutton(body, text='自动提交答案（正式提交）', variable=self.var_submit).grid(
            row=4, column=1, columnspan=2, sticky='w', pady=8)
        ttk.Separator(body).grid(row=6, column=0, columnspan=3, sticky='ew', pady=10)
        self._label(body, 'DeepSeek API Key').grid(row=1, column=0, sticky='w', padx=(0, 14), pady=6)
        self.api_key_entry = ttk.Entry(body, textvariable=self.var_api_key, show='●', width=36)
        self.api_key_entry.grid(row=1, column=1, columnspan=2, sticky='ew')
        self._label(body, '接口地址').grid(row=2, column=0, sticky='w', pady=6)
        ttk.Entry(body, textvariable=self.var_llm_base, width=36).grid(row=2, column=1, columnspan=2, sticky='ew')
        self._label(body, '模型').grid(row=3, column=0, sticky='w', pady=6)
        ttk.Entry(body, textvariable=self.var_llm_model, width=24).grid(row=3, column=1, columnspan=2, sticky='w')
        tk.Label(body, text='选择 DeepSeek 答题方式并填写 Key 即可；地址与模型已预填。\n'
                           'Key 仅在本次打开期间使用，关闭程序后需重新填写。',
                 bg=CARD, fg=MUTED, justify='left').grid(row=5, column=0, columnspan=3, sticky='w', pady=(8, 2))
        place_in_work_area(self, win)

    def open_accounts(self):
        if self._accounts_window is not None and self._accounts_window.winfo_exists():
            self._accounts_window.lift()
            return
        win = self._accounts_window = tk.Toplevel(self)
        win.title('U校园 · 账号管理')
        win.configure(bg=CARD)
        win.transient(self.app)
        tk.Label(win, text='每个账号分别登录、选择课程；登录数据互相独立。', bg=CARD,
                 fg=MUTED).pack(anchor='w', padx=16, pady=(14, 8))
        footer = tk.Frame(win, bg=CARD)
        footer.pack(side='bottom', fill='x', padx=16, pady=12)
        ttk.Button(footer, text='开始全部已配置账号', command=self.start_all).pack(side='left')
        ttk.Button(footer, text='全部停止', command=self.stop_all).pack(side='left', padx=6)
        ttk.Button(footer, text='关闭', command=win.destroy).pack(side='right')
        actions = tk.Frame(win, bg=CARD)
        actions.pack(side='bottom', fill='x', padx=16, pady=(8, 0))
        for label, command in [('添加账号', self.add_account), ('登录 / 刷新课程', self.login),
                               ('课程与单元…', self.edit_account), ('开始', self.start),
                               ('停止', self.stop), ('删除', self.remove_account)]:
            ttk.Button(actions, text=label, command=command).pack(side='left', padx=(0, 5))
        self.accounts_tree = ttk.Treeview(win, columns=('name', 'status', 'course'), show='headings', height=7)
        for key, title, width in [('name', '账号', 100), ('status', '状态', 100), ('course', '课程', 300)]:
            self.accounts_tree.heading(key, text=title)
            self.accounts_tree.column(key, width=width)
        self.accounts_tree.pack(fill='both', expand=True, padx=16)

        def selected(event):
            items = self.accounts_tree.selection()
            if items:
                name = self.accounts_tree.item(items[0], 'values')[0]
                if self.account.get() != name:
                    self.account.set(name)
                    self.change_account()

        self.accounts_tree.bind('<<TreeviewSelect>>', selected)
        self._refresh_manager()
        place_in_work_area(self, win)

    def _refresh_manager(self):
        if self._accounts_window is None or not self._accounts_window.winfo_exists():
            return
        tree = self.accounts_tree
        existing = set(tree.get_children())
        for account in self.store.accounts:
            key = account.slug
            job = self.runner.jobs.get(account.name)
            status = STATE_TEXT[job.status] if job else self._login_state(account.name)[1].split(' · ')[0]
            values = (account.name, status, self.selected_course(account.name).get('title') or '尚未选择')
            if key in existing:
                if tuple(tree.item(key, 'values')) != values:
                    tree.item(key, values=values)
                existing.remove(key)
            else:
                tree.insert('', 'end', iid=key, values=values)
            if account.name == self.account.get() and tree.selection() != (key,):
                tree.selection_set(key)
        for key in existing:
            tree.delete(key)

    def add_account(self):
        name = simpledialog.askstring('添加账号', '为账号取一个容易识别的名称（例如：备用账号）：', parent=self)
        if not name or not name.strip():
            return
        try:
            self.store.add(name.strip())
        except (ValueError, OSError) as exc:
            messagebox.showerror('无法添加', str(exc), parent=self)
            return
        self.account.set(name.strip())
        self._refresh_accounts()

    def edit_account(self):
        if self.runner.active(self.account.get()):
            self.status.set('请先停止这个账号，再修改课程与单元。')
            return
        account = self.store.get(self.account.get())
        if account is None:
            return
        previous = getattr(self, '_account_settings', None)
        if previous is not None and previous.winfo_exists():
            previous.lift()
            return
        win = self._account_settings = tk.Toplevel(self)
        win.title(f'U校园 · {account.name}的课程与单元')
        win.configure(bg=CARD)
        win.transient(self.app)
        rows = self._course_rows(account.name)
        selected = self.selected_course(account.name)
        self._label(win, '学习课程').pack(anchor='w', padx=18, pady=(16, 4))
        picker = ttk.Combobox(win, values=[r['title'] for r in rows], state='readonly', width=42)
        picker.pack(fill='x', padx=18)
        if selected in rows:
            picker.current(rows.index(selected))
        hint = '在这里选择已读取的课程；需要新课程时回主页面刷新。' if rows else '请先在主页面登录读取课程，或粘贴课程链接。'
        tk.Label(win, text=hint, bg=CARD, fg=MUTED).pack(anchor='w', padx=18, pady=(4, 12))
        self._label(win, '这个账号的单元范围').pack(anchor='w', padx=18)
        units = tk.StringVar(value=account.units)
        ttk.Entry(win, textvariable=units).pack(fill='x', padx=18, pady=5)
        tk.Label(win, text='留空使用公共设置；all = 全部；示例：1 / 1,3 / 2-4。',
                 bg=CARD, fg=MUTED).pack(anchor='w', padx=18)

        def save():
            if self.runner.active(account.name):
                messagebox.showinfo('请先停止', '这个账号正在登录或运行，请停止后再修改。', parent=win)
                return
            old_units = account.units
            try:
                parse_index_spec(units.get().strip() or 'all')
                account.units = units.get().strip()
                self.store.save()
            except (ValueError, OSError) as exc:
                account.units = old_units
                messagebox.showerror('无法保存', str(exc), parent=win)
                return
            if picker.current() >= 0:
                self._data(account.name)['selected'] = rows[picker.current()]
                self._save_course(account.name)
            win.destroy()
            self.change_account()

        ttk.Button(win, text='保存', style='Accent.TButton', command=save).pack(anchor='e', padx=18, pady=16)
        place_in_work_area(self, win)

    def remove_account(self):
        name = self.account.get()
        if self.runner.active(name):
            messagebox.showinfo('暂时无法删除', '请先停止这个账号。', parent=self)
            return
        if len(self.store.accounts) <= 1:
            messagebox.showinfo('保留一个账号', '请至少保留一个账号；需要换号时可添加新账号。', parent=self)
            return
        if messagebox.askyesno('删除账号', f'从列表中删除“{name}”？已保存的数据目录会保留。', parent=self):
            self.store.remove(name)
            self.course_data.pop(name, None)
            self._verified.discard(name)
            self._refresh_accounts()

    def toggle_details(self):
        if self.details.winfo_manager():
            self.details.pack_forget()
            self.details_button.configure(text='运行详情 ▸')
        else:
            self.details.pack(fill='both', expand=True, pady=(4, 0))
            self.details_button.configure(text='运行详情 ▾')

    def _append(self, text):
        from unipus_guard.logging_setup import redact
        self.output.configure(state='normal')
        self.output.insert('end', time.strftime('%H:%M:%S ') + redact(text) + '\n')
        if int(self.output.index('end-1c').split('.')[0]) > 500:
            self.output.delete('1.0', '100.0')
        self.output.see('end')
        self.output.configure(state='disabled')

    def poll(self):
        if self._closed:
            return
        for event in self.runner.poll():
            self.on_event(event)
        self._update_controls()
        self._poll_id = self.app.after(200, self.poll)

    def on_event(self, event):
        name = event['account']
        selected = name == self.account.get()
        job = self.runner.jobs.get(name)
        kind = event.get('event')
        text = ''
        if kind == 'finished':
            status = event['status']
            if status == 'ready':
                self._verified.add(name)
                data = event.get('result') or {}
                if data.get('url'):
                    self._data(name)['manual'] = self._data(name)['selected'] = {
                        'url': data['url'], 'book': '', 'title': data.get('title') or '浏览器中选择的课程'}
                self.set_courses(name, data.get('courses', []))
                text = ('已登录，课程列表已更新。请选择课程后点击“开始学习”。' if data.get('courses') else
                        '已登录，但未读取到课程列表。请刷新课程，或粘贴课程链接。')
            elif status == 'error':
                text = str(event.get('error') or '本次运行失败，请重新登录或刷新课程后重试。')
            elif status == 'stopped':
                text = '已停止；需要继续时可再次点击“开始学习”。'
            else:
                result = event.get('result') or {}
                text = f'本次学习已结束 · 处理 {result.get("attempted", 0)} 个任务点。'
            self._append(f'[{name}] {text}')
        elif kind == 'state':
            text = {'waiting_login': '请在浏览器中完成登录，登录后自动读取课程。',
                    'reading_courses': '已进入“我的课程”，正在读取列表…',
                    'loading_course': '正在打开所选课程…', 'planning': '正在读取课程目录…',
                    'running': '开始学习，当前章节和进度将显示在这里。',
                    'error': str(event.get('error') or '运行失败，请重试。')}.get(event.get('state'), '')
            if event.get('state') == 'error':
                self._append(f'[{name}] {text}')
        elif kind == 'node_start':
            text = f'{event.get("title", "")}（{event.get("index")}/{event.get("total")}）'
            if job:
                job.detail = text
            self._append(f'[{name}] {text}')
        elif kind == 'dwell':
            base = job.detail.split(' · 本节剩余')[0] if job else '学习中'
            try:
                seconds = max(0, int(float(event.get('remaining') or 0)))
                text = f'{base} · 本节剩余 {seconds // 60} 分 {seconds % 60} 秒'
            except (ValueError, TypeError):
                text = base
        elif kind == 'timing':
            state = event.get('state')
            text = {'STATE_START': '平台计时连接已启动，正在学习。',
                    'STATE_ERROR': '平台计时连接报错，请重新登录并核对学习记录。',
                    'STATE_STOP': '平台计时已暂停。',
                    'MISSING': '正在等待官网计时组件…'}.get(state, '正在等待平台计时连接…')
            self._append(f'[{name}] {text}')
        elif kind == 'timing_flushed':
            text = ('官网计时会话已正常结束，请在学习记录核对入账时长。' if event.get('ok') else
                    '未收到官网计时结束确认，本地停留不能视为平台已入账。')
            self._append(f'[{name}] {text}')
        elif kind == 'answer_summary':
            notes = '；'.join(str(note) for note in event.get('notes', []))
            text = f'本页填写 {event.get("filled", 0)} 道题 · ' + ('已提交' if event.get('submitted') else '未提交')
            self._append(f'[{name}] {text}' + (f'；{notes}' if notes else ''))
            if notes and selected and not self.details.winfo_manager():
                self.toggle_details()
        elif kind in ('node_done', 'answer'):
            self._append(f'[{name}] ' + (f'已处理：{event.get("title", "")}' if kind == 'node_done'
                                        else f'本页填写 {event.get("filled", 0)} 道题'))
        if text:
            if job and kind != 'dwell':
                job.detail = text
            if selected:
                self.status.set(f'「{name}」：{text}')

    def open_data_dir(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(DATA_DIR))

    def open_log(self):
        account = self.store.get(self.account.get())
        if account:
            directory = paths_for(account, STATE_DIR).logs
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))

    def shutdown(self):
        self.runner.stop_all()
        self.runner.poll()
        if self.runner.busy:
            return False
        self._closed = True
        if self._poll_id:
            self.app.after_cancel(self._poll_id)
            self._poll_id = None
        return True
