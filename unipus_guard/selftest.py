"""自检：用仓库内置的本地假站点把整条链路跑一遍（不需要登录、不发外网请求）。

跑通说明这几件事是好的：
- 目录能被解析成计划；
- 节点能被点开（SPA 内容变化被识别）；
- 弹窗（ant-modal-confirm / iKnow）能被点掉；
- 计时循环、事件、断点、结果文件都正常。
"""

from __future__ import annotations

import functools
import http.server
import json
import socketserver
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from .config import AppConfig
from .events import EventBus

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures"


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_fixture_server(directory: Path | None = None) -> tuple[_Server, str]:
    directory = directory or FIXTURE_DIR
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    server = _Server(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}/platform.html"


def run_selftest(seconds: float = 6.0, keep_state: bool = False) -> int:
    from .runner import Runner

    if not FIXTURE_DIR.exists():
        print(f"找不到夹具目录：{FIXTURE_DIR}", file=sys.stderr)
        return 2

    server, url = start_fixture_server()
    tmp = Path(tempfile.mkdtemp(prefix="unipus-selftest-"))
    cfg = AppConfig()
    cfg.target.url = url
    cfg.target.book = ""
    cfg.target.units = "all"
    cfg.target.skip_login_wait = True
    cfg.browser.headless = True
    cfg.browser.profile_dir = str(tmp / "profile")
    cfg.dwell.seconds = max(3.0, seconds)
    cfg.dwell.minutes = 2
    cfg.dwell.poll_seconds = 1
    cfg.dwell.keep_alive_seconds = 5
    cfg.log_dir = str(tmp / "logs")
    cfg.state_dir = str(tmp / "state")
    cfg.answer.mode = "off"

    events: list[dict[str, Any]] = []
    bus = EventBus()
    bus.subscribe(events.append)

    print(f"假站点：{url}")
    print(f"临时目录：{tmp}")
    summary = Runner(cfg, bus).run()

    popups = sum(1 for e in events if e.get("event") == "popup")
    nodes = summary.get("attempted", 0)
    print("\n===== 自检结果 =====")
    print(f"跑过的节点：{nodes}（判定完成 {summary.get('done', 0)} 个）")
    print(f"点掉的弹窗：{popups} 次")
    for item in summary.get("nodes", []):
        print(f"  - {item['path']}｜{item['seconds']}s｜{item['reason']}｜完成={item['done']}")
    results_file = Path(cfg.state_dir) / "results.json"
    print(f"结果文件：{results_file}（存在={results_file.exists()}）")
    if not keep_state:
        print("（临时目录可手动删除）")

    ok = nodes >= 3 and popups >= 1
    print("\n结论：" + ("通过" if ok else "不通过 —— 至少要有 3 个节点 + 1 次弹窗点击"))
    server.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run_selftest())
