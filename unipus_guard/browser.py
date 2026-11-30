"""浏览器：持久化上下文 + 防休眠参数 + 可见性保持 + 登录闸门。

为什么不 headless：
U校园的计时靠页面自己的心跳，后台标签页/最小化会被浏览器节流（甚至直接不计时）。
所以默认开有头浏览器，并把窗口拉到前台。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import BrowserConfig

STABILITY_ARGS = [
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling",
    "--autoplay-policy=no-user-gesture-required",
]

VISIBILITY_SCRIPT = r"""
(() => {
  try {
    Object.defineProperty(document, "hidden", {get: () => false, configurable: true});
    Object.defineProperty(document, "visibilityState", {get: () => "visible", configurable: true});
    Object.defineProperty(document, "webkitHidden", {get: () => false, configurable: true});
    document.addEventListener("visibilitychange", (e) => e.stopImmediatePropagation(), true);
    const noop = () => 0;
    window.requestAnimationFrame = window.requestAnimationFrame || noop;
  } catch (e) {}
})();
"""


@dataclass
class Launched:
    playwright: Any
    context: Any
    page: Any

    def close(self) -> None:
        try:
            self.context.close()
        except Exception:
            pass
        try:
            self.playwright.stop()
        except Exception:
            pass


def launch(cfg: BrowserConfig, logger: logging.Logger | None = None) -> Launched:
    from playwright.sync_api import sync_playwright

    logger = logger or logging.getLogger("unipus_guard.browser")
    profile = Path(cfg.profile_dir).expanduser()
    profile.mkdir(parents=True, exist_ok=True)

    playwright = sync_playwright().start()
    options: dict[str, Any] = {
        "user_data_dir": str(profile.resolve()),
        "headless": bool(cfg.headless),
        "args": list(STABILITY_ARGS) + (["--start-maximized"] if not cfg.headless else []),
        "no_viewport": not cfg.headless,
    }
    if cfg.headless:
        options["viewport"] = {"width": cfg.viewport_width, "height": cfg.viewport_height}
    if cfg.channel:
        options["channel"] = cfg.channel
    if cfg.executable_path:
        options["executable_path"] = cfg.executable_path
    if cfg.slow_mo_ms:
        options["slow_mo"] = cfg.slow_mo_ms

    browser_type = playwright.chromium
    attempts: list[dict[str, Any]] = [dict(options)]
    base = {k: v for k, v in options.items() if k not in ("channel", "executable_path")}
    for channel in ("chrome", "msedge"):
        candidate = dict(base)
        candidate["channel"] = channel
        attempts.append(candidate)

    context = None
    last_error: Exception | None = None
    for index, attempt in enumerate(attempts):
        try:
            context = browser_type.launch_persistent_context(**attempt)
            if index > 0:
                logger.warning(
                    "自带 chromium 起不来，已回退到本机浏览器：%s",
                    attempt.get("channel") or "默认",
                )
            break
        except Exception as exc:
            last_error = exc
            logger.debug("启动尝试 %d 失败：%s", index + 1, exc)
    if context is None:
        try:
            playwright.stop()
        except Exception:
            pass
        raise RuntimeError(
            "浏览器起不来。先执行一次 `python -m playwright install chromium`，"
            f"或用 --channel chrome 指定本机 Chrome。最后一次错误：{last_error}"
        )

    if cfg.keep_visible:
        try:
            context.add_init_script(VISIBILITY_SCRIPT)
        except Exception:
            pass
    context.set_default_timeout(15_000)
    page = context.pages[0] if context.pages else context.new_page()
    logger.info("浏览器已启动：profile=%s headless=%s", profile.resolve(), cfg.headless)
    return Launched(playwright, context, page)


def goto(page, url: str, timeout: float = 60_000) -> bool:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        return True
    except Exception:
        return False


def wait_for_login(
    page,
    markers: tuple[str, ...] = ("ucontent.unipus.cn",),
    timeout: float = 600.0,
    logger: logging.Logger | None = None,
    stop_event=None,
) -> bool:
    """等到页面进到目标域名（说明已经登录/已进入课程）。

    需要手动登录时，这里会一直等到超时，期间用户可以正常操作浏览器。
    """
    logger = logger or logging.getLogger("unipus_guard.browser")
    deadline = time.time() + timeout
    announced = False
    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            if page.is_closed():
                return False
            url = page.url or ""
        except Exception:
            return False
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        if any(host == marker or host.endswith('.' + marker) for marker in markers) and "login" not in parsed.path.lower():
            return True
        if not announced:
            logger.info("等待登录/进入课程……（在打开的浏览器里手动登录即可，最多等 %d 秒）", int(timeout))
            announced = True
        try:
            page.wait_for_timeout(1500)
        except Exception:
            time.sleep(1.5)
    return False


def pick_page(context, preferred=None):
    """拿到一个可用标签页；优先用户当前在看的那个。"""
    try:
        pages = [p for p in context.pages if not p.is_closed()]
    except Exception:
        pages = []
    if preferred is not None and not preferred.is_closed():
        return preferred
    if pages:
        return pages[-1]
    return context.new_page()


READY_JS = r"""
() => {
  const nodes = document.querySelectorAll(".pc-slider-menu-node, .pc-slider-menu-micro, [data-role='node']").length;
  const root = document.querySelector("#root") || document.body;
  const text = (root.innerText || "").replace(/\s+/g, " ").trim();
  const hasPassword = !!document.querySelector("input[type='password']");
  const title = document.title || "";
  return {
    nodes,
    textLen: text.length,
    head: text.slice(0, 80),
    hasPassword,
    title,
    url: location.href,
    loading: /加载中|loading/i.test(text.slice(0, 120)),
  };
}
"""

LOGIN_URL_HINTS = ("login", "passport", "sso", "auth", "signin", "cas.")


def page_state(page) -> dict:
    """取页面状态：有多少目录节点 / 是不是登录页 / 是否还在加载。"""
    for frame in _frames(page):
        try:
            data = frame.evaluate(READY_JS)
        except Exception:
            continue
        if data:
            data["url"] = getattr(page, "url", data.get("url", ""))
            return data
    return {"nodes": 0, "textLen": 0, "head": "", "hasPassword": False, "url": "", "loading": True}


def wait_ready(
    page,
    timeout: float = 600.0,
    logger: logging.Logger | None = None,
    poll: float = 2.0,
    stop_event=None,
) -> tuple[str, dict]:
    """等到"课页真出来了"。

    返回 (state, info)：
      - `"ready"`       目录树或正文已渲染 —— 可以开跑
      - `"needs_login"` 还是登录页 —— 需要在窗口里手动登录（这里会一直等）
      - `"timeout"`     超时
    """
    logger = logger or logging.getLogger("unipus_guard.browser")
    deadline = time.time() + timeout
    announced_login = False
    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            return "stopped", page_state(page)
        info = page_state(page)
        url = str(info.get("url") or "").lower()
        if info.get("nodes", 0) > 0:
            return "ready", info
        if info.get("hasPassword") or any(hint in url for hint in LOGIN_URL_HINTS):
            if not announced_login:
                logger.info("检测到登录页：请在打开的浏览器里手动登录（这里会一直等，最多 %d 秒）", int(timeout))
                announced_login = True
        elif info.get("textLen", 0) > 200 and not info.get("loading"):
            return "ready", info
        try:
            page.wait_for_timeout(int(poll * 1000))
        except Exception:
            time.sleep(poll)
    return "timeout", page_state(page)


def _frames(page):
    try:
        return list(page.frames)
    except Exception:
        return [page]
