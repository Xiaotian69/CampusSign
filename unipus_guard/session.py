"""统一的"打开课页"流程：起浏览器 → 注入备份的 Cookie → 进课页 → 等就绪 → 回写 Cookie。

四件事必须一起做，少一步就会出现"上次明明登录了，这次还是要登"：
1. `restore_cookies`：U校园的会话 Cookie（`TGC` / `sessionid` / `jwt`）没有过期时间，
   Chromium 关掉就丢；所以从 `state/cookies.json` 注入回来。
2. `goto` + `wait_ready`：CAS SSO 会先跳 `sso.unipus.cn` 再跳回课页，
   固定 sleep 会误判成"未登录"。
3. 就绪后 `save_cookies`：把这轮新拿到的 Cookie 再存一遍。
4. 失败时给出明确原因（登录页 / 加载超时 / 打不开）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .browser import goto, launch, page_state, wait_ready
from .config import AppConfig
from .cookies import restore_cookies, save_cookies


@dataclass
class Session:
    launched: Any
    page: Any
    state: str
    info: dict

    @property
    def ok(self) -> bool:
        return self.state == "ready"

    def close(self) -> None:
        try:
            self.launched.close()
        except Exception:
            pass


def open_course(cfg: AppConfig, logger: logging.Logger, timeout: float = 300.0, stop_event=None) -> Session:
    """起浏览器、恢复登录态、进入课页。调用方负责 `session.close()`。"""
    launched = launch(cfg.browser, logger)
    page = launched.page
    restored = restore_cookies(page.context, cfg.state_dir, logger)
    if restored:
        logger.info("已注入 %d 条备份 Cookie", restored)

    if not goto(page, cfg.target.url):
        return Session(launched, page, "goto_failed", page_state(page))

    state, info = wait_ready(page, timeout=timeout, logger=logger, stop_event=stop_event)
    if state == "ready":
        save_cookies(page.context, cfg.state_dir, logger)
    return Session(launched, page, state, info)


def describe(session: Session) -> str:
    if session.ok:
        return f"已进入课页（目录节点 {session.info.get('nodes')} 个）"
    if session.state == "needs_login":
        return "仍然是登录页：需要手动登录一次（窗口已打开）"
    if session.state == "goto_failed":
        return "课页打不开（网络或 URL 问题）"
    return "等页面就绪超时"
