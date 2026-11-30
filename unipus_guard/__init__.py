"""unipus_guard —— U校园（ucontent）挂时长 / 弹窗确认 / 自动换节 / API 答题。

模块分层：
    config          配置 schema（只读快照 + 原子写）
    browser         持久化浏览器、防节流、可见性保持、登录闸门
    popups          弹窗识别与点击（含危险确认框黑名单）
    player          播放器守卫（暂停恢复、倍速、秒过）
    outline         课程目录解析（.pc-slider-menu → 节点树）
    navigator       选单元 / 换节 / 判完成
    dwell           挂时长主循环（巡检 + 活动 + 计时）
    answer.*        答案 API（JWT + AES）、题型填充、大模型兜底
    runner          状态机 + 断点 + 结果汇总
    worker          子进程 JSON 行协议（给刷课脚本调用）
    cli             命令行入口
"""

from __future__ import annotations

__version__ = "2.0.0"

__all__ = ["__version__"]
