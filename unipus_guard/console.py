"""Windows 控制台中文乱码处理：尽量把输出切到 UTF-8。"""

from __future__ import annotations

import os
import sys


def ensure_utf8_console() -> None:
    """在 Windows 上把控制台代码页和 stdio 都切到 UTF-8。

    cmd/PowerShell 默认 GBK，中文日志会变成乱码；这里做一次尽力而为的修正，
    失败不影响主流程（文件日志始终是 UTF-8）。
    """
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
