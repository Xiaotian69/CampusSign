"""运行中控制通道：另一个窗口/另一个进程发指令，正在跑的任务立刻响应。

为什么不用 stdin：任务可能跑在两小时的后台窗口里，也可能是 GUI 拉起来的子进程，
没有可交互的终端。所以用一个文件当信箱：

    命令行：unipus-guard.exe control next_unit
    实际写：state/control.json  {"cmd": "next_unit", "ts": ...}
    运行中：每个轮询周期读一次，读到就删，然后执行

支持：
    next / next_node   跳到下一个节点（立刻结束当前节点的挂机）
    next_section       跳到下一个「不同小节」的节点
    next_unit          跳到下一个「不同单元」的节点
    stop               收工（等同 Ctrl+C）
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from .config import atomic_write_json, read_json

COMMANDS = ("next", "next_node", "next_section", "next_unit", "stop")
ADVANCE_COMMANDS = ("next", "next_node", "next_section", "next_unit")


def control_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / "control.json"


def send(state_dir: str | Path, cmd: str) -> Path:
    cmd = (cmd or "").strip().lower()
    if cmd not in COMMANDS:
        raise ValueError(f"不认识的指令：{cmd}（可用：{' / '.join(COMMANDS)}）")
    return atomic_write_json(control_path(state_dir), {"cmd": cmd, "ts": time.time()})


class ControlChannel:
    """一次性指令信箱：读到即消费。"""

    def __init__(self, state_dir: str | Path, logger: logging.Logger | None = None, max_age: float = 120.0) -> None:
        self.path = control_path(state_dir)
        self.logger = logger or logging.getLogger("unipus_guard.control")
        self.max_age = max_age

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass

    def poll(self) -> str:
        data: Any = read_json(self.path, None)
        if not data:
            return ""
        try:
            self.path.unlink()
        except OSError:
            pass
        cmd = str((data or {}).get("cmd") or "").strip().lower()
        # 上一条会话留下的旧指令不能影响这次运行
        stamp = float((data or {}).get("ts") or 0)
        if stamp and time.time() - stamp > self.max_age:
            self.logger.info("忽略过期指令：%s（%.0f 秒前）", cmd, time.time() - stamp)
            return ""
        if cmd:
            self.logger.info("收到控制指令：%s", cmd)
        return cmd if cmd in COMMANDS else ""
