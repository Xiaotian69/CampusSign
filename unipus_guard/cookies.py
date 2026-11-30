"""登录态持久化：把 Cookie 单独存一份，避免"关掉浏览器就掉登录"。

背景：U校园的会话 Cookie 是**会话级**（没有 Expires）。Chromium 关闭时这类 Cookie
默认是丢的，于是每次重开浏览器都要重新登录。这里做两件事：

1. `save_cookies()` 把 `context.cookies()` 落盘到 `state/cookies.json`；
2. `restore_cookies()` 在启动后注入回去，并把 `expires <= 0`（会话级）改成 30 天后，
   让浏览器把它当持久 Cookie 处理。

注意：这不是"绕过登录"，只是把你自己已经登录得到的 Cookie 存到本地磁盘，
避免重复手输；平台侧 session 过期了照样要重新登录。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from .config import atomic_write_json, read_json

COOKIE_FILE = "cookies.json"
KEEP_SECONDS = 30 * 24 * 3600


def cookie_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / COOKIE_FILE


def _normalize(cookie: dict[str, Any]) -> dict[str, Any] | None:
    name = cookie.get("name")
    value = cookie.get("value")
    domain = cookie.get("domain")
    if not name or value is None or not domain:
        return None
    expires = cookie.get("expires")
    try:
        expires = float(expires if expires is not None else -1)
    except (TypeError, ValueError):
        expires = -1.0
    if expires <= 0:
        expires = time.time() + KEEP_SECONDS
    same_site = cookie.get("sameSite") or None
    if same_site not in (None, "Strict", "Lax", "None"):
        same_site = None
    data: dict[str, Any] = {
        "name": name,
        "value": value,
        "domain": domain,
        "path": cookie.get("path") or "/",
        "expires": expires,
        "httpOnly": bool(cookie.get("httpOnly")),
        "secure": bool(cookie.get("secure")),
    }
    if same_site:
        data["sameSite"] = same_site
    return data


def save_cookies(context, state_dir: str | Path, logger: logging.Logger | None = None) -> int:
    try:
        raw = context.cookies()
    except Exception as exc:
        if logger:
            logger.debug("读取 Cookie 失败：%s", exc)
        return 0
    cookies = [c for c in (_normalize(x) for x in raw) if c]
    if not cookies:
        return 0
    atomic_write_json(cookie_path(state_dir), {"saved": time.time(), "cookies": cookies})
    if logger:
        logger.info("已保存 %d 条 Cookie 到 %s", len(cookies), cookie_path(state_dir))
    return len(cookies)


def restore_cookies(context, state_dir: str | Path, logger: logging.Logger | None = None) -> int:
    data = read_json(cookie_path(state_dir), None) or {}
    cookies = data.get("cookies") or []
    if not cookies:
        return 0
    now = time.time()
    alive = []
    for cookie in cookies:
        item = _normalize(cookie)
        if not item:
            continue
        if item["expires"] < now:
            continue
        alive.append(item)
    if not alive:
        return 0
    try:
        context.add_cookies(alive)
    except Exception as exc:
        if logger:
            logger.debug("注入 Cookie 失败：%s", exc)
        return 0
    if logger:
        logger.info("已从 %s 恢复 %d 条 Cookie", cookie_path(state_dir), len(alive))
    return len(alive)


def dump_preview(state_dir: str | Path) -> str:
    """调试用：只显示 Cookie 名字和域名，不显示值。"""
    data = read_json(cookie_path(state_dir), None) or {}
    names = [f"{c.get('name')}@{c.get('domain')}" for c in data.get("cookies") or []]
    return json.dumps({"count": len(names), "cookies": names}, ensure_ascii=False)
