"""观察官网计时状态，并在离开前正常结束官网计时会话；不生成时长数据。"""
import logging
import time
from urllib.parse import urlsplit

STATUS_JS = """() => ({state: window.timeline ? window.timeline.state : 'MISSING',
    visible: document.visibilityState === 'visible', focused: document.hasFocus()})"""


class StudyTiming:
    def __init__(self, page, logger=None, bus=None, required=None):
        self.page = page
        self.logger = logger or logging.getLogger('unipus_guard.timing')
        self.bus = bus
        self.required = (urlsplit(str(page.url)).hostname == 'ucontent.unipus.cn'
                         if required is None else required)
        self._last_state = None
        self._flush_attempted = False
        self._last_flush_result = False

    def sample(self):
        if not self.required:
            return {'state': 'UNMONITORED'}
        try:
            status = self.page.evaluate(STATUS_JS) or {'state': 'MISSING'}
        except Exception:
            status = {'state': 'UNAVAILABLE'}
        state = status.get('state') or 'MISSING'
        if state != self._last_state:
            self._last_state = state
            self.logger.info('官网计时连接状态：%s', state)
            if self.bus:
                self.bus.emit('timing', **status)
        return status

    def wait_started(self, timeout=30, stop_event=None):
        if not self.required:
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                return False
            status = self.sample()
            state = status.get('state')
            if state == 'STATE_START':
                self._flush_attempted = False
                return True
            if state == 'STATE_ERROR':
                raise RuntimeError('U校园平台计时连接报错，请重新登录，并确认这个账号只在一个窗口学习。')
            self.page.wait_for_timeout(500)
        raise RuntimeError('U校园平台计时未启动，已停止本次任务；请重新登录并检查网络或课程链接。')

    def flush(self, timeout_ms=5000):
        if self._flush_attempted:
            return self._last_flush_result
        if not self.required or self.sample().get('state') != 'STATE_START':
            return False
        self._flush_attempted = True
        script = """(timeout) => new Promise(resolve => {
          const timer = setTimeout(() => resolve({ok:false}), timeout);
          try {
            window.timeline.stop(error => {clearTimeout(timer);resolve({ok:!error});});
          } catch (_) {clearTimeout(timer);resolve({ok:false});}
        })"""
        try:
            ok = bool((self.page.evaluate(script, timeout_ms) or {}).get('ok'))
        except Exception:
            ok = False
        self._last_flush_result = ok
        self.logger.info('官网计时会话正常结束确认：%s（平台入账请以学习记录为准）', ok)
        if self.bus:
            self.bus.emit('timing_flushed', ok=ok)
        return ok
