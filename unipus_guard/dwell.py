"""挂时长：待在当前节点，不让页面上报"你走了"。

平台计时的判定条件（U校园）：页面保持可见、有交互、不是后台标签页。
所以这里做四件事：
1. 定时巡检弹窗（弹窗挡着页面时，计时往往也停了）；
2. 定时守卫播放器（视频暂停 = 不涨时长）；
3. 定时制造真实输入事件（`page.mouse.move/wheel` 是可信事件，不是 dispatchEvent）；
4. 到点或节点被判完成才离开，并输出可读进度。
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
    ) -> None:
        self.page = page
        self.cfg = cfg
        self.popups = popups
        self.player = player
        self.logger = logger or logging.getLogger("unipus_guard.dwell")
        self.bus = bus
        self.deadline = deadline
        self.stop_event = stop_event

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
                clicked_total += self.popups.sweep([self.page])

            if now >= next_player:
                next_player = now + self.cfg.player_check_seconds
                media = self.player.enforce(
                    self.page, rate=self.cfg.rate, mute=self.cfg.mute, seek_end=self.cfg.seek_end
                )

            if now >= next_alive:
                next_alive = now + self.cfg.keep_alive_seconds * random.uniform(0.8, 1.25)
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
                    "已挂 %d 秒（剩 %d 秒）｜%s｜弹窗累计 %d 次",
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

            time.sleep(0.5)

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
