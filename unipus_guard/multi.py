"""多账号并发编排：一个账号一个线程、一套浏览器 profile。

约束来自平台侧而不是代码：同一 wifi 下开太多浏览器、同一账号多开，
都可能被判定异常。所以默认并发 2，上限 6，界面上也会提示。

每个账号的事件都会带 ``account`` 字段，父进程/界面按账号分栏显示。
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .accounts import Account, config_for
from .config import AppConfig
from .events import EventBus
from .runner import Runner


@dataclass
class AccountRun:
    account: Account
    status: str = "等待"
    started_at: float = 0.0
    finished_at: float = 0.0
    attempted: int = 0
    done: int = 0
    last_message: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account.name,
            "status": self.status,
            "attempted": self.attempted,
            "done": self.done,
            "seconds": round(self.finished_at - self.started_at, 1) if self.started_at else 0,
            "last_message": self.last_message,
            "error": self.error,
        }


class TaggedBus(EventBus):
    """把某个账号的事件打上名字再转发到主总线。"""

    def __init__(self, parent: EventBus, account: str):
        super().__init__()
        self.parent = parent
        self.account = account

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:  # type: ignore[override]
        payload = super().emit(event, **fields)
        self.parent.emit(event, account=self.account, **fields)
        return payload

    def set_state(self, state: str, **fields: Any) -> None:  # type: ignore[override]
        self.state = state
        super().set_state(state, **fields)


@dataclass
class MultiRunner:
    base_cfg: AppConfig
    accounts: list[Account]
    concurrency: int = 2
    bus: EventBus | None = None
    logger: logging.Logger | None = None
    stop_event: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        self.bus = self.bus or EventBus()
        self.logger = self.logger or logging.getLogger("unipus_guard.multi")
        self.concurrency = max(1, min(6, int(self.concurrency or 1)))
        self.runs: dict[str, AccountRun] = {a.name: AccountRun(a) for a in self.accounts}

    # ------------------------------------------------------------------ 执行
    def run(self) -> dict[str, Any]:
        started = time.time()
        self.logger.info(
            "多账号开始：%d 个账号，并发 %d", len(self.accounts), self.concurrency
        )
        self.bus.emit("multi_start", accounts=[a.name for a in self.accounts], concurrency=self.concurrency)

        pending: queue.Queue[Account] = queue.Queue()
        for account in self.accounts:
            pending.put(account)

        workers: list[threading.Thread] = []
        for index in range(min(self.concurrency, max(1, len(self.accounts)))):
            thread = threading.Thread(target=self._worker, args=(pending,), name=f"unipus-acc-{index}", daemon=True)
            thread.start()
            workers.append(thread)
        for thread in workers:
            thread.join()

        payload = {
            "elapsed": round(time.time() - started, 1),
            "accounts": [run.to_dict() for run in self.runs.values()],
        }
        self.bus.emit("multi_results", **payload)
        self.logger.info(
            "多账号结束：%d 个账号，用时 %.1f 分钟",
            len(self.accounts),
            payload["elapsed"] / 60,
        )
        return payload

    def stop(self) -> None:
        self.stop_event.set()

    # ------------------------------------------------------------------ 单个
    def _worker(self, pending: "queue.Queue[Account]") -> None:
        while not self.stop_event.is_set():
            try:
                account = pending.get_nowait()
            except queue.Empty:
                return
            self._run_one(account)

    def _run_one(self, account: Account) -> None:
        run = self.runs[account.name]
        if self.stop_event.is_set():
            run.status = "已取消"
            return
        cfg = config_for(account, self.base_cfg)
        errors = cfg.validate()
        if errors:
            run.status = "配置错误"
            run.error = "；".join(errors)
            self.logger.error("账号 %s 配置有问题：%s", account.name, run.error)
            self.bus.emit("account_error", account=account.name, message=run.error)
            return

        run.status = "运行中"
        run.started_at = time.time()
        self.bus.emit("account_start", account=account.name, url=cfg.target.url, units=cfg.target.units)
        logger = self.logger.getChild(account.slug if hasattr(self.logger, "getChild") else "acc")
        try:
            runner = Runner(cfg, TaggedBus(self.bus, account.name), logger, stop_event=self.stop_event)
            summary = runner.run()
            run.attempted = int(summary.get("attempted") or 0)
            run.done = int(summary.get("done") or 0)
            run.status = "已完成" if not self.stop_event.is_set() else "已停止"
        except Exception as exc:
            run.status = "出错"
            run.error = str(exc)
            self.logger.error("账号 %s 出错：%s", account.name, exc)
            self.bus.emit("account_error", account=account.name, message=str(exc))
        finally:
            run.finished_at = time.time()
            self.bus.emit("account_done", account=account.name, status=run.status, attempted=run.attempted, done=run.done)


def run_accounts(
    base_cfg: AppConfig,
    accounts: Iterable[Account],
    concurrency: int = 2,
    bus: EventBus | None = None,
    logger: logging.Logger | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """便捷入口：给定账号列表，跑完返回汇总。"""
    runner = MultiRunner(base_cfg, list(accounts), concurrency, bus, logger)
    if on_progress is not None and bus is not None:
        bus.subscribe(on_progress)
    return runner.run()
