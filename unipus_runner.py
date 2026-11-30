"""U校园桌面调度：工作线程操作浏览器，主线程消费事件及管理队列。"""
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import queue
import threading
import time
from urllib.parse import urlsplit

from unipus_guard.accounts import config_for
from unipus_guard.config import AppConfig

ACTIVE = {'login', 'queued', 'running', 'stopping'}


def run_worker():
    """窗口版 EXE 的 JSON 行协议入口，用于集成与打包验证。"""
    import sys
    from course_worker import restore_worker_streams
    from unipus_guard.worker import serve
    restore_worker_streams()
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    return serve(AppConfig())


@dataclass
class Job:
    name: str
    kind: str
    config: AppConfig
    status: str = 'queued'
    detail: str = ''
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: object = None


def job_logger(cfg):
    """每个账号用独立 logger，避免多账号互相关闭文件句柄。"""
    from unipus_guard.logging_setup import configure_logging
    import hashlib
    tag = hashlib.sha1(str(Path(cfg.state_dir).resolve()).encode()).hexdigest()[:10]
    return configure_logging(cfg.log_dir, name=f'unipus-{tag}', console=False)


def discover_courses(cfg, stop_event, emit, timeout=300):
    """登录到我的课程并读取列表；返回前释放浏览器目录锁。"""
    from unipus_guard.browser import goto, launch, page_state
    from unipus_guard.cookies import restore_cookies, save_cookies
    from unipus_guard.courses import CourseBook

    logger = job_logger(cfg)
    launched = None
    try:
        if stop_event.is_set():
            return {}
        launched = launch(cfg.browser, logger)
        page = launched.page
        page.set_default_timeout(3000)
        restore_cookies(page.context, cfg.state_dir, logger)
        emit({'event': 'state', 'state': 'waiting_login'})
        if not goto(page, cfg.target.course_page, timeout=20000):
            raise ValueError('无法打开 U校园，请检查网络后重新登录。')
        deadline = time.monotonic() + timeout
        empty_since = None
        while time.monotonic() < deadline:
            if stop_event.is_set():
                return {}
            if page.is_closed():
                raise ValueError('登录窗口已关闭，请点击“登录 U校园”重试。')
            pages = [p for p in page.context.pages if not p.is_closed()]
            for candidate in reversed(pages):
                courses = CourseBook(candidate, logger).discover()
                info = page_state(candidate)
                if courses:
                    if not save_cookies(page.context, cfg.state_dir, logger):
                        raise ValueError('未能保存登录状态，请重新登录后再试。')
                    return {'courses': [c.to_dict() for c in courses]}
                host = (urlsplit(candidate.url).hostname or '').lower()
                if host == 'ucontent.unipus.cn' and info.get('nodes', 0) > 0:
                    save_cookies(page.context, cfg.state_dir, logger)
                    return {'courses': [], 'url': candidate.url, 'title': candidate.title()}
                text = str(info.get('head') or '')
                signed_in = (not info.get('hasPassword') and not info.get('loading')
                             and host == urlsplit(cfg.target.course_page).hostname
                             and any(word in text for word in ('我的课程', '退出登录', '暂无课程', '退出')))
                if signed_in:
                    if empty_since is None:
                        empty_since = time.monotonic()
                        emit({'event': 'state', 'state': 'reading_courses'})
                    if time.monotonic() - empty_since >= 15:
                        save_cookies(page.context, cfg.state_dir, logger)
                        return {'courses': []}
            page.wait_for_timeout(500)
        raise ValueError('等待登录超时，请重新登录，并在浏览器中进入“我的课程”。')
    finally:
        if launched is not None:
            launched.close()


class UnipusRunner:
    def __init__(self, concurrency=2):
        self.concurrency = concurrency
        self.jobs = {}
        self._pending = deque()
        self._events = queue.Queue()

    @property
    def busy(self):
        return any(job.status in ACTIVE for job in self.jobs.values())

    def active(self, name):
        job = self.jobs.get(name)
        return bool(job and job.status in ACTIVE)

    def _new_job(self, account, cfg, kind):
        if self.active(account.name):
            raise ValueError('这个账号正在登录或运行，请先停止。')
        # config_for 克隆整个配置，且在主线程中确定账号的目录、课程和单元。
        snapshot = config_for(account, cfg)
        if kind == 'study':
            errors = snapshot.validate()
            if errors:
                raise ValueError('\n'.join(errors))
        job = Job(account.name, kind, snapshot, detail='等待其他账号结束后自动开始')
        self.jobs[account.name] = job
        return job

    def login(self, account, cfg):
        job = self._new_job(account, cfg, 'login')
        job.status, job.detail = 'login', '请在打开的浏览器中登录 U校园'
        self._launch(job)

    def start(self, account, cfg):
        job = self._new_job(account, cfg, 'study')
        self._pending.append(job)
        self._pump()

    def _launch(self, job):
        job.thread = threading.Thread(target=self._worker, args=(job,), daemon=True)
        job.thread.start()

    def _pump(self):
        used = sum(j.status in ('running', 'stopping') and j.kind == 'study'
                   for j in self.jobs.values())
        while self._pending and used < max(1, min(6, self.concurrency)):
            job = self._pending.popleft()
            if job.stop_event.is_set():
                continue
            job.status, job.detail = 'running', '正在打开课程…'
            self._launch(job)
            used += 1

    def _worker(self, job):
        error = ''
        result = {}

        def emit(payload):
            nonlocal error
            if payload.get('event') == 'state' and payload.get('state') == 'error':
                error = str(payload.get('error') or '运行失败，请重新登录或刷新课程后重试。')
            self._events.put((job, payload))

        try:
            if not job.stop_event.is_set():
                if job.kind == 'login':
                    result = discover_courses(job.config, job.stop_event, emit)
                else:
                    from unipus_guard.events import EventBus
                    from unipus_guard.runner import Runner
                    bus = EventBus()
                    bus.subscribe(emit)
                    result = Runner(job.config, bus=bus, logger=job_logger(job.config),
                                    stop_event=job.stop_event).run()
        except Exception as exc:
            from unipus_guard.logging_setup import redact
            error = redact(exc)
        finally:
            status = ('stopped' if job.stop_event.is_set() else 'error' if error
                      else 'ready' if job.kind == 'login' else 'done')
            self._events.put((job, {'event': 'finished', 'status': status,
                                   'error': error, 'result': result, 'kind': job.kind}))

    def stop(self, name):
        job = self.jobs.get(name)
        if job is None or job.status not in ACTIVE:
            return
        job.stop_event.set()
        if job.status == 'queued':
            job.status, job.detail = 'stopped', '已取消排队'
            self._pending = deque(j for j in self._pending if j is not job)
        else:
            job.status, job.detail = 'stopping', '正在停止并关闭浏览器…'

    def stop_all(self):
        for name in list(self.jobs):
            self.stop(name)

    def poll(self):
        events = []
        while True:
            try:
                job, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if self.jobs.get(job.name) is not job:
                continue
            if payload.get('event') == 'finished':
                job.status = payload['status']
                job.detail = payload.get('error') or {
                    'ready': '已登录，请选择课程后开始', 'done': '本次学习已结束',
                    'stopped': '已停止', 'error': '运行失败，请查看详情',
                }[job.status]
            events.append({**payload, 'account': job.name})
        self._pump()
        return events
