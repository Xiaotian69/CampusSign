"""事件协议：与刷课脚本（CampusSign 风格）对齐的 `@@EVT {json}` 行协议。

主进程只需要读 stdout 的每一行：
    @@EVT {"event":"state","state":"running",...}
    @@EVT {"event":"log","level":"info","message":"..."}
    @@EVT {"event":"node","index":3,"title":"Unit 1 > Reading","elapsed":301}
    @@EVT {"event":"answer","ok":true,"filled":5,"kind":"choosing"}
    @@EVT {"event":"results","items":[...]}
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TextIO

EVT_PREFIX = "@@EVT "

STATES = (
    "idle",
    "starting",
    "browser",
    "waiting_login",
    "loading_course",
    "planning",
    "running",
    "stopping",
    "done",
    "error",
)


@dataclass
class EventBus:
    """轻量事件总线：既可回调，也可输出行协议。"""

    stdout: TextIO | None = None
    echo: bool = False
    subscribers: list[Callable[[dict[str, Any]], None]] = field(default_factory=list)
    state: str = "idle"
    _started_at: float = field(default_factory=time.time)

    def subscribe(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self.subscribers.append(callback)

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"event": event, "ts": round(time.time(), 3)}
        if event != "state":
            payload["state"] = self.state
        payload.update(fields)
        for callback in list(self.subscribers):
            try:
                callback(payload)
            except Exception:  # 订阅方出错不能拖垮主流程
                pass
        if self.echo:
            printable = {k: v for k, v in payload.items() if k != "ts"}
            print(f"[{self.state}] {event}: {json.dumps(printable, ensure_ascii=False)}", file=sys.stderr)
        if self.stdout is not None:
            try:
                self.stdout.write(EVT_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
                self.stdout.flush()
            except Exception:
                pass
        return payload

    def set_state(self, state: str, **fields: Any) -> None:
        assert state in STATES, f"未知状态 {state}"
        self.state = state
        self.emit("state", state=state, **fields)

    def log(self, level: str, message: str, **fields: Any) -> None:
        self.emit("log", level=level, message=message, **fields)

    @property
    def elapsed(self) -> float:
        return time.time() - self._started_at
