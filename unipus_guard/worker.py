"""子进程模式：给刷课脚本（Start.exe 那套）当后端用。

协议（一行一条 JSON，UTF-8）：

    stdin  ← {"cmd":"run","config":{...}}   开始跑（config 可覆盖任意字段）
           ← {"cmd":"stop"}                 停（当前节点跑完就停）
           ← {"cmd":"probe"}                导出目录结构
           ← {"cmd":"quit"}                 退出
    stdout → @@EVT {"event":"state","state":"running",...}
             @@EVT {"event":"node_done","title":"Unit 1 > ...","seconds":301}
             @@EVT {"event":"results","attempted":6,"done":5}

凭据（Cookie / openId）只在浏览器上下文里，不走 argv，也不落到日志。
所有人类可读日志写到 stderr 与 logs/，stdout 只留协议行，避免把父进程的解析搞乱。
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from typing import Any

from .config import AppConfig
from .events import EventBus
from .logging_setup import configure_logging


def serve(cfg: AppConfig) -> int:
    bus = EventBus(stdout=sys.stdout)
    logger = configure_logging(cfg.log_dir, console=False)
    bus.subscribe(_stderr_mirror)
    bus.set_state("idle")
    logger.info("worker 已就绪，等待命令（stdin JSON 行）")

    stop_event = threading.Event()
    worker: threading.Thread | None = None
    exit_code = 0

    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                bus.emit("error", message=f"不是合法 JSON：{line[:120]}")
                continue
            cmd = str(message.get("cmd") or message.get("command") or "").lower()

            if cmd == "run":
                if worker and worker.is_alive():
                    bus.emit("error", message="已经在跑，先 stop")
                    continue
                try:
                    run_cfg = _merge_config(cfg, message.get("config") or {})
                except Exception as exc:
                    bus.emit("error", message=f"配置无法解析：{exc}")
                    continue
                errors = run_cfg.validate()
                if errors:
                    bus.emit("error", message="配置不合法：" + "；".join(errors))
                    continue
                stop_event.clear()
                accounts = [str(n).strip() for n in (message.get("accounts") or []) if str(n).strip()]
                concurrency = int(message.get("concurrency") or 0)
                worker = threading.Thread(
                    target=_run_once,
                    args=(run_cfg, bus, logger, stop_event, accounts, concurrency),
                    daemon=True,
                )
                worker.start()
                bus.emit("ack", cmd="run", accounts=accounts or "single")
            elif cmd == "stop":
                stop_event.set()
                bus.emit("ack", cmd="stop")
            elif cmd == "probe":
                _probe(cfg, bus, logger)
            elif cmd in ("quit", "exit"):
                stop_event.set()
                bus.emit("ack", cmd="quit")
                break
            else:
                bus.emit("error", message=f"未知命令：{cmd}")
    except KeyboardInterrupt:
        stop_event.set()
        exit_code = 130
    finally:
        if worker and worker.is_alive():
            worker.join(timeout=20)
        bus.set_state("idle")
    return exit_code


def _run_once(
    cfg: AppConfig,
    bus: EventBus,
    logger: logging.Logger,
    stop_event: threading.Event,
    accounts: list[str] | None = None,
    concurrency: int = 0,
) -> None:
    from .accounts import AccountStore
    from .multi import MultiRunner
    from .runner import Runner

    try:
        if accounts:
            store = AccountStore.load(cfg.state_dir)
            selected = [a for a in store.accounts if a.name in accounts]
            if not selected:
                bus.emit("error", message=f"accounts.json 里没有：{', '.join(accounts)}")
                return
            MultiRunner(cfg, selected, concurrency or store.concurrency, bus, logger, stop_event).run()
        else:
            Runner(cfg, bus, logger, stop_event=stop_event).run()
    except Exception as exc:  # 子线程里的异常必须回传，否则父进程只会看到"没动静"
        logger.error("worker 运行异常：%s", exc, exc_info=True)
        bus.emit("error", message=str(exc))


def _probe(cfg: AppConfig, bus: EventBus, logger: logging.Logger) -> None:
    from .outline import extract_outline
    from .browser import goto, launch, wait_for_login

    launched = launch(cfg.browser, logger)
    try:
        page = launched.page
        goto(page, cfg.target.url)
        wait_for_login(page, ("ucontent.unipus.cn",), timeout=180, logger=logger)
        outline = extract_outline(page)
        bus.emit("outline", **outline.to_dict())
    finally:
        launched.close()


def _merge_config(base: AppConfig, patch: dict[str, Any]) -> AppConfig:
    data = base.to_dict()
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value
    return AppConfig.from_dict(data)


def _stderr_mirror(payload: dict[str, Any]) -> None:
    """把事件里的人类可读部分同步到 stderr，方便在父进程日志里看到。"""
    event = payload.get("event")
    if event == "log":
        print(f"[{payload.get('level', 'info')}] {payload.get('message', '')}", file=sys.stderr, flush=True)
    elif event == "state":
        print(f"[state] {payload.get('state')}", file=sys.stderr, flush=True)
