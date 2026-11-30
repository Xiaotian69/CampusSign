"""U校园挂课页面（CxSign 侧边栏「U校园挂课」）。

交互原则（按"少想一步"来做）：
1. **一个账号一张卡片**，卡片上直接有 [登录] [开始] [停止]，不用"先选中再操作"；
2. **未登录的账号一眼能看出来**（灰点 + 未登录），点开始会提示先登录，
   而不是开个浏览器干等 10 分钟登录页；
3. **常用参数只留三个**（每节几分钟 / 总共几分钟 / 答不答题），
   单元、课页 URL、并发、倍速、换单元间隔都收进「高级」里；
4. **每个账号独立开始/停止**，也能一键全部开始；未登录的账号会被跳过并说明原因；
5. 每张卡片实时显示「Unit 1 · 3/16 · 本节剩 120s」这种进度，日志带 [账号名]。

界面层只做展示与调度，挂机逻辑在 ``unipus_guard`` 里。
"""

from __future__ import annotations

import json
import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

# 与 desktop_ui.py 一致的浅色主题
BG = '#f5f6f8'
CARD = '#ffffff'
ACCENT = '#2f6bff'
ACCENT_DARK = '#2356d1'
TEXT = '#1f2430'
MUTED = '#8a919f'
BORDER = '#e6e8ee'
FONT = 'Microsoft YaHei UI'
OK_GREEN = '#00a870'
WARN_RED = '#d54941'
WARN_AMBER = '#d48806'

DATA_DIR = Path(__file__).resolve().parent / 'unipus-data'
CONFIG_PATH = DATA_DIR / 'ui-config.json'
STATE_DIR = DATA_DIR / 'state'

DEFAULTS = {
    'url': '',
    'units': 'all',
    'minutes_per_node': 5,     # 每节挂多久（分钟）
    'minutes_total': 120,      # 本次总共挂多久（分钟）
    'rotate_minutes': 25,      # 每单元最多待多久后换单元（0 = 不换）
    'answer_mode': 'api',      # 默认开接口答题（只填不交）
    'submit': False,
    'rate': 1.0,
    'concurrency': 2,
}

ANSWER_LABELS = {
    '不答题（只挂时长）': 'off',
    '平台答案接口（推荐）': 'api',
    '接口 + 大模型兜底': 'api_then_llm',
    '只用大模型': 'llm',
}

STATUS_COLORS = {
    '未登录': MUTED,
    '就绪': OK_GREEN,
    '运行中': ACCENT,
    '排队中': WARN_AMBER,
    '已完成': OK_GREEN,
    '已停止': MUTED,
    '出错': WARN_RED,
    '登录中': WARN_AMBER,
}


class AccountCard(tk.Frame):
    """单个账号一行卡片：状态灯 + 进度 + 三个按钮。"""

    def __init__(self, parent, name: str, on_login, on_start, on_stop, on_edit, on_delete):
        super().__init__(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
        self.name = name
        self.on_login = on_login
        self.on_start = on_start
        self.on_stop = on_stop
        self.on_edit = on_edit
        self.on_delete = on_delete

        left = tk.Frame(self, bg=CARD)
        left.pack(side='left', fill='x', expand=True, padx=(14, 0), pady=9)

        top = tk.Frame(left, bg=CARD)
        top.pack(anchor='w', fill='x')
        self.dot = tk.Label(top, text='●', bg=CARD, fg=MUTED, font=(FONT, 10))
        self.dot.pack(side='left')
        self.title = tk.Label(top, text=name, bg=CARD, fg=TEXT, font=(FONT, 11, 'bold'))
        self.title.pack(side='left', padx=(6, 8))
        self.badge = tk.Label(top, text='未登录', bg=CARD, fg=MUTED, font=(FONT, 9))
        self.badge.pack(side='left')

        self.detail = tk.Label(left, text='点「登录」用这个号登录一次', bg=CARD, fg=MUTED,
                               font=(FONT, 9), anchor='w')
        self.detail.pack(anchor='w', pady=(2, 0))

        right = tk.Frame(self, bg=CARD)
        right.pack(side='right', padx=12, pady=9)
        self.btn_login = ttk.Button(right, text='登录', width=6, command=lambda: self.on_login(self.name))
        self.btn_login.pack(side='left', padx=3)
        self.btn_start = ttk.Button(right, text='开始', width=6, style='Accent.TButton',
                                    command=lambda: self.on_start(self.name))
        self.btn_start.pack(side='left', padx=3)
        self.btn_stop = ttk.Button(right, text='停止', width=6, state='disabled',
                                   command=lambda: self.on_stop(self.name))
        self.btn_stop.pack(side='left', padx=3)

        for widget in (self, left, top, self.title, self.badge, self.detail):
            widget.bind('<Button-3>', self._popup_menu)

    def _popup_menu(self, event) -> None:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label='设置这个号的单元 / 课页', command=lambda: self.on_edit(self.name))
        menu.add_separator()
        menu.add_command(label='删除账号', command=lambda: self.on_delete(self.name))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def set(self, status: str, detail: str | None = None) -> None:
        color = STATUS_COLORS.get(status, MUTED)
        self.dot.configure(fg=color)
        self.badge.configure(text=status, fg=color)
        if detail is not None:
            self.detail.configure(text=detail)
        running = status in ('运行中', '排队中', '登录中')
        self.btn_start.configure(state='disabled' if running else 'normal')
        self.btn_stop.configure(state='normal' if status in ('运行中', '排队中') else 'disabled')
        self.btn_login.configure(state='disabled' if running else 'normal')


class UnipusPage(tk.Frame):
    """侧边栏「U校园挂课」页面。"""

    def __init__(self, parent, app):
        super().__init__(parent, bg=CARD)
        self.app = app
        self.events: queue.Queue = queue.Queue()
        self.cards: dict[str, AccountCard] = {}
        self.jobs: dict[str, dict] = {}          # name -> {thread, stop_event, status}
        self.queue: list[str] = []
        self._login_busy: set[str] = set()
        self._advanced_open = False

        self.var_minutes_node = tk.StringVar(value=str(DEFAULTS['minutes_per_node']))
        self.var_minutes_total = tk.StringVar(value=str(DEFAULTS['minutes_total']))
        self.var_answer = tk.StringVar(value='平台答案接口（推荐）')
        self.var_submit = tk.BooleanVar(value=DEFAULTS['submit'])
        self.var_rotate = tk.StringVar(value=str(DEFAULTS['rotate_minutes']))
        self.var_concurrency = tk.StringVar(value=str(DEFAULTS['concurrency']))
        self.var_units = tk.StringVar(value=DEFAULTS['units'])
        self.var_url = tk.StringVar(value='')
        self.var_rate = tk.StringVar(value=str(DEFAULTS['rate']))
        self.var_status = tk.StringVar(value='就绪')

        self._build()
        self._load_config()
        self._refresh_accounts()
        self.after(300, self._drain_events)

    # ------------------------------------------------------------------ 组件
    def _card(self, parent, title: str | None = None, **pack) -> tk.Frame:
        frame = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
        frame.pack(fill='x', pady=(0, 10), **pack)
        if title:
            tk.Label(frame, text=title, bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(
                anchor='w', padx=14, pady=(10, 4)
            )
        return frame

    def _build(self) -> None:
        head = tk.Frame(self, bg=CARD)
        head.pack(fill='x')
        left = tk.Frame(head, bg=CARD)
        left.pack(side='left')
        tk.Label(left, text='U校园挂课', bg=CARD, fg=TEXT, font=(FONT, 20, 'bold')).pack(anchor='w')
        tk.Label(left, text='挂学习时长 · 点弹窗 · 换单元 · 能拿到答案的题自动填',
                 bg=CARD, fg=MUTED, font=(FONT, 10)).pack(anchor='w', pady=(2, 12))
        right = tk.Frame(head, bg=CARD)
        right.pack(side='right', pady=(6, 0))
        ttk.Button(right, text='打开数据目录', command=self.open_data_dir).pack(side='right')
        ttk.Button(right, text='查看日志', command=self.open_log).pack(side='right', padx=6)

        # --- 账号 ---
        acc_head = tk.Frame(self, bg=CARD)
        acc_head.pack(fill='x', pady=(0, 6))
        tk.Label(acc_head, text='账号', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(side='left')
        ttk.Button(acc_head, text='+ 添加账号', command=self.add_account).pack(side='left', padx=10)

        self.accounts_box = tk.Frame(self, bg=CARD)
        self.accounts_box.pack(fill='x')

        # --- 简单参数 ---
        simple = self._card(self, '怎么挂')
        row = tk.Frame(simple, bg=CARD)
        row.pack(fill='x', padx=14, pady=(2, 4))

        tk.Label(row, text='每节挂', bg=CARD, fg=TEXT, font=(FONT, 10)).pack(side='left')
        ttk.Spinbox(row, from_=1, to=60, width=4, textvariable=self.var_minutes_node).pack(side='left', padx=4)
        tk.Label(row, text='分钟　共挂', bg=CARD, fg=TEXT, font=(FONT, 10)).pack(side='left')
        ttk.Spinbox(row, from_=10, to=720, increment=10, width=5,
                    textvariable=self.var_minutes_total).pack(side='left', padx=4)
        tk.Label(row, text='分钟　　答题', bg=CARD, fg=TEXT, font=(FONT, 10)).pack(side='left')
        ttk.Combobox(row, textvariable=self.var_answer, values=list(ANSWER_LABELS), state='readonly',
                     width=18).pack(side='left', padx=4)
        ttk.Checkbutton(row, text='自动提交（慎用）', variable=self.var_submit).pack(side='left', padx=(10, 0))

        self.advanced_toggle = ttk.Button(simple, text='▼ 高级设置', command=self.toggle_advanced)
        self.advanced_toggle.pack(anchor='w', padx=14, pady=(6, 0))

        self.advanced = tk.Frame(simple, bg=CARD)
        grid = tk.Frame(self.advanced, bg=CARD)
        grid.pack(fill='x', padx=14, pady=(8, 2))

        def lab(text, r, c):
            tk.Label(grid, text=text, bg=CARD, fg=MUTED, font=(FONT, 9)).grid(
                row=r, column=c, sticky='w', padx=(0, 6), pady=4)

        lab('每单元最多待（分钟，0=不换）', 0, 0)
        ttk.Spinbox(grid, from_=0, to=120, increment=5, width=6, textvariable=self.var_rotate).grid(row=0, column=1, sticky='w')
        lab('同时开几个浏览器', 0, 2)
        ttk.Spinbox(grid, from_=1, to=6, width=4, textvariable=self.var_concurrency).grid(row=0, column=3, sticky='w')
        lab('视频倍速', 0, 4)
        ttk.Spinbox(grid, from_=0.5, to=4, increment=0.25, width=5, textvariable=self.var_rate).grid(row=0, column=5, sticky='w')

        lab('单元（all / 1 / 1,3 / 2-4）', 1, 0)
        ttk.Entry(grid, textvariable=self.var_units, width=12).grid(row=1, column=1, sticky='w')
        lab('公共课页 URL（留空用内置课程）', 1, 2)
        ttk.Entry(grid, textvariable=self.var_url, width=46).grid(row=1, column=3, columnspan=3, sticky='we')

        # --- 操作 ---
        bar = tk.Frame(self, bg=CARD)
        bar.pack(fill='x', pady=(2, 8))
        self.btn_all = ttk.Button(bar, text='全部开始', style='Accent.TButton', command=self.start_all)
        self.btn_all.pack(side='left')
        self.btn_all_stop = ttk.Button(bar, text='全部停止', command=self.stop_all, state='disabled')
        self.btn_all_stop.pack(side='left', padx=8)
        tk.Label(bar, textvariable=self.var_status, bg=CARD, fg=MUTED, font=(FONT, 9),
                 wraplength=620, justify='left').pack(side='left', padx=10)

        # --- 日志 ---
        log_card = self._card(self, '日志')
        box = tk.Frame(log_card, bg=CARD)
        box.pack(fill='both', expand=True, padx=14, pady=(0, 12))
        self.log = tk.Text(box, height=9, bg='#fbfcfe', fg=TEXT, font=('Consolas', 9),
                           relief='flat', wrap='word')
        scroll = ttk.Scrollbar(box, orient='vertical', command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.log.configure(state='disabled')

    def toggle_advanced(self) -> None:
        self._advanced_open = not self._advanced_open
        if self._advanced_open:
            self.advanced.pack(fill='x')
            self.advanced_toggle.configure(text='▲ 收起高级设置')
        else:
            self.advanced.pack_forget()
            self.advanced_toggle.configure(text='▼ 高级设置')

    # ------------------------------------------------------------------ 状态
    @property
    def store(self):
        from unipus_guard.accounts import AccountStore

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if not hasattr(self, '_store'):
            self._store = AccountStore.load(STATE_DIR)
        return self._store

    def _base_config(self):
        from unipus_guard.config import AppConfig

        cfg = AppConfig()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        url = self.var_url.get().strip()
        if url:
            cfg.target.url = url
        cfg.target.units = self.var_units.get().strip() or 'all'
        cfg.dwell.seconds = max(30.0, self._num(self.var_minutes_node, 5) * 60)
        cfg.dwell.minutes = max(1.0, self._num(self.var_minutes_total, 120))
        cfg.dwell.rate = self._num(self.var_rate, 1.0)
        cfg.target.rotate_minutes = self._num(self.var_rotate, 25)
        cfg.target.order = 'rotate' if cfg.target.rotate_minutes > 0 else 'linear'
        cfg.answer.mode = ANSWER_LABELS.get(self.var_answer.get(), 'api')
        cfg.answer.submit = bool(self.var_submit.get())
        cfg.log_dir = str(DATA_DIR / 'logs')
        cfg.state_dir = str(STATE_DIR)
        cfg.browser.profile_dir = str(DATA_DIR / 'browser-profile')
        return cfg

    def _login_state(self, name: str) -> tuple[bool, str]:
        """看这个账号的 Cookie 备份还在不在、有没有过期。"""
        from unipus_guard.accounts import paths_for
        from unipus_guard.config import read_json

        account = self.store.get(name)
        if account is None:
            return False, '未登录'
        paths = paths_for(account, STATE_DIR)
        data = read_json(paths.state / 'cookies.json', None) or {}
        cookies = data.get('cookies') or []
        now = time.time()
        alive = 0
        for cookie in cookies:
            try:
                if float(cookie.get('expires') or 0) > now:
                    alive += 1
            except (TypeError, ValueError):
                continue
        if alive:
            return True, f'已登录（{alive} 条 Cookie）'
        if cookies:
            return False, '登录已过期'
        # 没有 Cookie 备份，但 profile 里可能有浏览器自己存的登录态：
        # 这种叫「待确认」，允许开始（开始后会自己带上 profile 的 Cookie）。
        profile = paths.profile / 'Default' / 'Cookies'
        try:
            if profile.exists() and profile.stat().st_size > 4096:
                return True, '待确认（profile 里有登录数据，没备份 Cookie）'
        except OSError:
            pass
        return False, '未登录'

    def _refresh_accounts(self) -> None:
        for widget in self.accounts_box.winfo_children():
            widget.destroy()
        self.cards.clear()
        for account in self.store.accounts:
            card = AccountCard(self.accounts_box, account.name, self.login_account,
                               self.start_account, self.stop_account, self.edit_account,
                               self.remove_account)
            card.pack(fill='x', pady=(0, 6))
            self.cards[account.name] = card
            job = self.jobs.get(account.name)
            if job and job.get('status') in ('运行中', '排队中'):
                card.set(job['status'], job.get('detail', ''))
                continue
            ok, text = self._login_state(account.name)
            flags = []
            if account.units:
                flags.append(f'单元 {account.units}')
            if account.url:
                flags.append('自带课页')
            suffix = '　·　' + '，'.join(flags) if flags else ''
            if ok:
                card.set('就绪', text + suffix)
            else:
                card.set('未登录', f'{text}，点「登录」用这个号登录一次' + suffix)

        self._update_buttons()

    def _update_buttons(self) -> None:
        running = [n for n, j in self.jobs.items() if j.get('status') == '运行中']
        self.btn_all_stop.configure(state='normal' if running or self.queue else 'disabled')

    # ------------------------------------------------------------------ 账号维护
    def add_account(self) -> None:
        name = simpledialog.askstring('添加账号', '这个账号叫什么？（例如：主号 / 室友）', parent=self)
        if not name or not name.strip():
            return
        name = name.strip()
        try:
            self.store.add(name)
        except ValueError as exc:
            messagebox.showerror('添加失败', str(exc))
            return
        self._refresh_accounts()
        self.var_status.set(f'已添加「{name}」，先点它那行的「登录」。')
        self._append(f'已添加账号「{name}」')

    def edit_account(self, name: str) -> None:
        account = self.store.get(name)
        if account is None:
            return
        units = simpledialog.askstring('单元（可空）', f'{name} 的单元范围：all / 1 / 1,3 / 2-4（留空 = 公共设置）',
                                       initialvalue=account.units, parent=self)
        if units is None:
            return
        url = simpledialog.askstring('课页 URL（可空）', f'{name} 的课页地址（留空 = 公共设置）',
                                     initialvalue=account.url, parent=self)
        if url is None:
            return
        account.units = units.strip()
        account.url = url.strip()
        self.store.save()
        self._refresh_accounts()
        self._append(f'[{name}] 已更新单元/课页设置')

    def remove_account(self, name: str) -> None:
        if name in self.jobs and self.jobs[name].get('status') == '运行中':
            messagebox.showinfo('正在运行', '先停止这个账号再删。')
            return
        if not messagebox.askyesno('删除账号', f'从清单里删除「{name}」？\n（不删已下载的数据目录）'):
            return
        self.store.remove(name)
        self.jobs.pop(name, None)
        self._refresh_accounts()
        self._append(f'已删除账号「{name}」')

    # ------------------------------------------------------------------ 登录
    def login_account(self, name: str) -> None:
        if name in self._login_busy:
            return
        account = self.store.get(name)
        if account is None:
            return
        self._save_config()
        base = self._base_config()
        self._login_busy.add(name)
        self.cards[name].set('登录中', '正在打开浏览器……请在窗口里登录这个号')
        self.var_status.set(f'「{name}」：登录窗口已打开，登录完回到这里')

        def work():
            try:
                from unipus_guard.accounts import config_for
                from unipus_guard.logging_setup import configure_logging
                from unipus_guard.session import describe, open_course

                cfg = config_for(account, base)
                logger = configure_logging(cfg.log_dir, name='unipus_guard', console=False)
                session = open_course(cfg, logger, timeout=300)
                try:
                    self.events.put(('login_result', (name, session.ok, describe(session))))
                finally:
                    session.close()
            except Exception as exc:
                self.events.put(('login_result', (name, False, f'登录出错：{exc}')))
            finally:
                self._login_busy.discard(name)

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 运行
    def _concurrency(self) -> int:
        return max(1, min(6, int(self._num(self.var_concurrency, 2))))

    def start_all(self) -> None:
        self._save_config()
        ready, need_login = [], []
        for account in self.store.accounts:
            if not account.enabled:
                continue
            ok, _ = self._login_state(account.name)
            (ready if ok else need_login).append(account.name)
        if not ready:
            self.var_status.set('没有已登录的账号：点某一行的「登录」登录一次再开始')
            self._append('全部开始被跳过：当前没有已登录的账号')
            return
        if need_login:
            self._append(f'跳过未登录账号：{"、".join(need_login)}')
            self.var_status.set(f'已跳过未登录：{"、".join(need_login)}')
        for name in ready:
            self.start_account(name)
        self._append(f'全部开始：{len(ready)} 个账号（并发 {self._concurrency()}）')

    def start_account(self, name: str) -> None:
        job = self.jobs.get(name)
        if job and job.get('status') in ('运行中', '排队中'):
            return
        ok, text = self._login_state(name)
        if not ok:
            self.cards[name].set('未登录', f'{text}，点「登录」先用这个号登录一次')
            self.var_status.set(f'「{name}」还没登录：先点它那行的「登录」')
            self._append(f'[{name}] 开始被跳过：未登录')
            return

        self._save_config()
        base = self._base_config()
        errors = base.validate()
        if errors:
            messagebox.showerror('参数有问题', '\n- '.join(errors))
            return

        self.jobs[name] = {'status': '排队中', 'detail': '等待空闲浏览器', 'stop_event': threading.Event()}
        self.queue.append(name)
        self._pump()
        self._update_buttons()

    def _pump(self) -> None:
        """按并发上限把队列里的账号放出去跑。"""
        while self.queue and len([j for j in self.jobs.values() if j.get('status') == '运行中']) < self._concurrency():
            name = self.queue.pop(0)
            job = self.jobs.get(name)
            if job is None:
                continue
            job['status'] = '运行中'
            job['detail'] = '启动浏览器…'
            if name in self.cards:
                self.cards[name].set('运行中', '启动浏览器…')
            self.var_status.set(f'「{name}」运行中')
            threading.Thread(target=self._run_job, args=(name, job), daemon=True).start()

    def _run_job(self, name: str, job: dict) -> None:
        from unipus_guard.accounts import config_for
        from unipus_guard.events import EventBus
        from unipus_guard.logging_setup import configure_logging
        from unipus_guard.multi import TaggedBus
        from unipus_guard.runner import Runner

        account = self.store.get(name)
        if account is None:
            return
        base = self._base_config()
        cfg = config_for(account, base)
        bus = EventBus()
        bus.subscribe(lambda payload, n=name: self.events.put(('event', (n, payload))))
        logger = configure_logging(cfg.log_dir, name='unipus_guard', console=False)
        try:
            Runner(cfg, TaggedBus(bus, name), logger, stop_event=job['stop_event']).run()
            job['status'] = '已停止' if job['stop_event'].is_set() else '已完成'
        except Exception as exc:
            job['status'] = '出错'
            job['detail'] = str(exc)[:120]
            self.events.put(('job_error', (name, str(exc))))
        finally:
            self.events.put(('job_done', (name, job['status'])))
            self._pump()

    def stop_account(self, name: str) -> None:
        job = self.jobs.get(name)
        if not job:
            return
        job['stop_event'].set()
        if job.get('status') == '排队中':
            if name in self.queue:
                self.queue.remove(name)
            job['status'] = '已停止'
            if name in self.cards:
                self.cards[name].set('已停止', '已从队列移除')
        else:
            job['detail'] = '正在停止…'
            if name in self.cards:
                self.cards[name].set('运行中', '正在停止…')
        self._append(f'[{name}] 已请求停止')
        self._update_buttons()

    def stop_all(self) -> None:
        self.queue.clear()
        for name, job in self.jobs.items():
            if job.get('status') in ('运行中', '排队中'):
                job['stop_event'].set()
                if name in self.cards:
                    self.cards[name].set('运行中' if job['status'] == '运行中' else '已停止',
                                         '正在停止…' if job['status'] == '运行中' else '已从队列移除')
        self._append('已请求全部停止')
        self._update_buttons()

    # ------------------------------------------------------------------ 配置
    def _load_config(self) -> None:
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
        except Exception:
            data = {}
        merged = {**DEFAULTS, **data}
        self.var_minutes_node.set(str(merged.get('minutes_per_node', 5)))
        self.var_minutes_total.set(str(merged.get('minutes_total', 120)))
        self.var_rotate.set(str(merged.get('rotate_minutes', 25)))
        self.var_rate.set(str(merged.get('rate', 1.0)))
        self.var_concurrency.set(str(merged.get('concurrency', 2)))
        self.var_units.set(str(merged.get('units', 'all')))
        self.var_url.set(str(merged.get('url', '')))
        mode = merged.get('answer_mode', 'api')
        for label, value in ANSWER_LABELS.items():
            if value == mode:
                self.var_answer.set(label)
                break
        self.var_submit.set(bool(merged.get('submit', False)))

    def _save_config(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            'minutes_per_node': self._num(self.var_minutes_node, 5),
            'minutes_total': self._num(self.var_minutes_total, 120),
            'rotate_minutes': self._num(self.var_rotate, 25),
            'rate': self._num(self.var_rate, 1.0),
            'concurrency': int(self._num(self.var_concurrency, 2)),
            'units': self.var_units.get().strip() or 'all',
            'url': self.var_url.get().strip(),
            'answer_mode': ANSWER_LABELS.get(self.var_answer.get(), 'api'),
            'submit': bool(self.var_submit.get()),
        }
        try:
            CONFIG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            self.store.concurrency = payload['concurrency']
            self.store.save()
        except Exception:
            pass

    @staticmethod
    def _num(var, default: float) -> float:
        try:
            return float(str(var.get()).strip())
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------------ 杂项
    def open_data_dir(self) -> None:
        import os
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(DATA_DIR))  # noqa: S606
        except Exception as exc:
            messagebox.showinfo('数据目录', f'{DATA_DIR}\n\n打开失败：{exc}')

    def open_log(self) -> None:
        import os
        log_file = DATA_DIR / 'logs' / 'unipus_guard.log'
        if not log_file.exists():
            messagebox.showinfo('日志', f'还没有日志：{log_file}')
            return
        try:
            os.startfile(str(log_file))  # noqa: S606
        except Exception:
            self.open_data_dir()

    # ------------------------------------------------------------------ 事件
    def _drain_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == 'event':
                    self._on_event(*payload)
                elif kind == 'login_result':
                    name, ok, text = payload
                    if name in self.cards:
                        self.cards[name].set('就绪' if ok else '未登录',
                                             text if ok else f'{text}，再点一次「登录」')
                    self.var_status.set(f'「{name}」：{text}')
                    self._append(f'[{name}] {text}')
                elif kind == 'job_error':
                    name, text = payload
                    self._append(f'[{name}] 出错：{text}')
                elif kind == 'job_done':
                    name, status = payload
                    job = self.jobs.get(name) or {}
                    detail = job.get('detail') or ('已完成' if status == '已完成' else status)
                    if name in self.cards:
                        self.cards[name].set(status, detail)
                    self._append(f'[{name}] {status}')
                    self._update_buttons()
        except queue.Empty:
            pass
        self.after(300, self._drain_events)

    def _on_event(self, name: str, payload: dict) -> None:
        event = payload.get('event')
        card = self.cards.get(name)
        job = self.jobs.get(name)
        if event == 'state':
            state = payload.get('state')
            if state == 'running' and card:
                card.set('运行中', '运行中…')
            elif state == 'loading_course' and card:
                card.set('运行中', '加载课程…')
        elif event == 'outline':
            if card:
                card.set('运行中', str(payload.get('note', ''))[:60])
        elif event == 'node_start':
            title = str(payload.get('title', ''))
            index = payload.get('index')
            total = payload.get('total')
            if card:
                card.set('运行中', f'{title}（{index}/{total}）')
            if job is not None:
                job['detail'] = f'{title}（{index}/{total}）'
            self._append(f'[{name}] ▶ {title}')
        elif event == 'dwell':
            remain = payload.get('remaining')
            media = payload.get('media') or {}
            if card:
                base_text = job.get('detail', '') if job else ''
                short = base_text.split('（')[0][:28]
                card.set('运行中', f'{short} · 本节剩 {remain}s'
                                   + (f' · 视频 {media.get("playing")}/{media.get("total")}' if media.get('total') else ''))
        elif event == 'answer':
            self._append(f"[{name}] 答题：{payload.get('kind')} 填 "
                         f"{payload.get('filled')}/{payload.get('expected')}")
        elif event == 'node_done':
            self._append(f"[{name}] ✔ {payload.get('title')}（{payload.get('seconds')}s）")
        elif event == 'results':
            if card:
                card.set('已完成', f"{payload.get('attempted')} 个节点，完成 {payload.get('done')} 个")
        elif event == 'error':
            self._append(f"[{name}] 错误：{payload.get('message')}")

    def _append(self, text: str) -> None:
        self.log.configure(state='normal')
        self.log.insert('end', time.strftime('%H:%M:%S ') + text + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')
