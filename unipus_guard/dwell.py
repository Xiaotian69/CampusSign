"""当前节点的本地等待、播放器维护和官网计时连接监测。

本地停留时间不代表官网已记录时长；平台入账应从学习记录核对。
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import DwellConfig
from .player import PlayerGuard, PlayerState
from .popups import PopupGuard


@dataclass
class DwellResult:
    seconds: float
    advance: bool
    reason: str
    media: PlayerState = field(default_factory=PlayerState)
    popups_clicked: int = 0


class Dweller:
    def __init__(
        self,
        page: Any,
        cfg: DwellConfig,
        popups: PopupGuard,
        player: PlayerGuard,
        logger: logging.Logger | None = None,
        bus: Any | None = None,
        deadline: float | None = None,
        stop_event: Any | None = None,
        timing=None,
        node_guard=None,
    ) -> None:
        self.page = page
        self.cfg = cfg
        self.popups = popups
        self.player = player
        self.logger = logger or logging.getLogger("unipus_guard.dwell")
        self.bus = bus
        self.deadline = deadline
        self.stop_event = stop_event
        self.timing = timing
        self.node_guard = node_guard

    # ------------------------------------------------------------------ 主循环
    def run(
        self,
        done_probe: Callable[[], bool] | None = None,
        advance_now: Callable[[], bool] | None = None,
    ) -> DwellResult:
        started = time.time()
        next_poll = started
        next_player = started
        next_alive = started + random.uniform(3, 8)
        next_report = started + 60
        next_done_check = started + 15
        clicked_total = 0
        media = PlayerState()
        done_hits = 0
        not_recording_since = None

        self.logger.info("开始挂机：本节点目标 %d 秒", int(self.cfg.seconds))
        while True:
            now = time.time()
            elapsed = now - started

            if elapsed >= self.cfg.seconds:
                return DwellResult(elapsed, True, "到达本节点时长", media, clicked_total)
            if advance_now is not None and advance_now():
                return DwellResult(elapsed, True, "收到换节指令", media, clicked_total)
            if self.stop_event is not None and self.stop_event.is_set():
                return DwellResult(elapsed, False, "收到停止命令", media, clicked_total)
            if self.deadline is not None and now >= self.deadline:
                return DwellResult(elapsed, False, "总时长预算用完", media, clicked_total)

            if now >= next_poll:
                next_poll = now + self.cfg.poll_seconds
                self._check_current()
                clicked_total += self.popups.sweep([self.page])
                self._check_current()
                if self.timing is not None and self.timing.required:
                    state = self.timing.sample().get('state')
                    if state in ('STATE_ERROR', 'UNAVAILABLE'):
                        raise RuntimeError('U校园计时连接已中断，已停止，请重新登录后核对学习记录。')
                    if state == 'STATE_START':
                        not_recording_since = None
                    elif not_recording_since is None:
                        not_recording_since = now
                    elif now - not_recording_since >= 15:
                        raise RuntimeError('U校园平台计时持续未运行，已停止本地等待；请重新登录并核对学习记录。')

            if now >= next_player:
                next_player = now + self.cfg.player_check_seconds
                self._check_current()
                media = self.player.enforce(
                    self.page, rate=self.cfg.rate, mute=self.cfg.mute, seek_end=self.cfg.seek_end
                )

            if now >= next_alive:
                next_alive = now + self.cfg.keep_alive_seconds * random.uniform(0.8, 1.25)
                self._check_current()
                self.activity()

            if done_probe is not None and self.cfg.advance_when_done and now >= next_done_check:
                # 每 15 秒看一次是否已完成，连续两次确认才提前走，避免误判
                next_done_check = now + 15
                if done_probe():
                    done_hits += 1
                    if done_hits >= 2:
                        elapsed = time.time() - started
                        self.logger.info("节点判定完成，提前进入下一节（挂了 %d 秒）", int(elapsed))
                        return DwellResult(elapsed, True, "节点已完成", media, clicked_total)
                else:
                    done_hits = 0

            if now >= next_report:
                next_report = now + 60
                left = max(0, int(self.cfg.seconds - elapsed))
                self.logger.info(
                    "本地停留 %d 秒（剩 %d 秒）｜%s｜弹窗累计 %d 次；平台时长以官网记录为准",
                    int(elapsed),
                    left,
                    self.player.describe(media),
                    clicked_total,
                )
                if self.bus is not None:
                    self.bus.emit(
                        "dwell",
                        elapsed=round(elapsed, 1),
                        remaining=left,
                        media={"total": media.total, "playing": media.playing, "position": round(media.max_position, 1)},
                    )

            self.page.wait_for_timeout(500)

    def _check_current(self) -> None:
        if self.node_guard is not None and not self.node_guard():
            raise RuntimeError('页面已离开当前必修内容，或官网必修标记已改变，已停止本次任务。')

    # ------------------------------------------------------------------ 活动
    def activity(self) -> None:
        """制造一点真实输入：鼠标移动 + 轻微滚动 + 把窗口拉回前台。"""
        if self.cfg.keep_alive_seconds <= 0:
            return
        try:
            self.page.bring_to_front()
        except Exception:
            pass
        try:
            size = self.page.viewport_size or {"width": 1440, "height": 900}
            width, height = int(size["width"]), int(size["height"])
            for _ in range(random.randint(1, 3)):
                self.page.mouse.move(
                    random.randint(60, max(80, width - 60)),
                    random.randint(80, max(100, height - 80)),
                    steps=random.randint(3, 9),
                )
            self.page.mouse.wheel(0, random.choice([-60, -30, 30, 60]))
            self.page.mouse.wheel(0, random.choice([-30, 0, 30]))
        except Exception as exc:
            self.logger.debug("活动模拟失败：%s", exc)
