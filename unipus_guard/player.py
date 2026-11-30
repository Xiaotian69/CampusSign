"""播放器守卫：视频/音频不因失焦、缓冲、弹窗而停下来。

和刷课脚本里 `fix_video_watch.md` 的结论一致——判定要读 `video.paused/currentTime`
这些真状态，而不是播 UI 文本；恢复要三级降级：JS `play()` → 播放按钮 → 用户手势点击。

U校园的课页有两种：`<video>`（视听说/视频课）与纯阅读页（无 video）。
纯阅读页只需要“待着不动 + 不时活动一下”，由 dwell 模块负责。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

PROBE_JS = r"""
() => {
  const list = Array.from(document.querySelectorAll("video, audio")).map((el, i) => {
    let visible = true;
    try {
      const r = el.getBoundingClientRect();
      visible = r.width > 10 && r.height > 10;
    } catch (e) { visible = false; }
    return {
      i,
      tag: el.tagName.toLowerCase(),
      paused: !!el.paused,
      ended: !!el.ended,
      t: Number.isFinite(el.currentTime) ? el.currentTime : 0,
      d: Number.isFinite(el.duration) ? el.duration : 0,
      readyState: el.readyState,
      error: el.error ? el.error.code : 0,
      rate: el.playbackRate,
      muted: el.muted,
      visible,
    };
  });
  return list;
}
"""

ENFORCE_JS = r"""
(args) => {
  const {rate, mute, seekEnd} = args;
  const out = [];
  document.querySelectorAll("video, audio").forEach((el, i) => {
    const rec = {i, played: false, rate: null, seeked: false};
    try {
      if (mute && !el.muted) { el.muted = true; rec.muted = true; }
      if (Number.isFinite(args.rate) && args.rate > 0 && el.playbackRate !== args.rate) {
        el.playbackRate = args.rate;
        rec.rate = el.playbackRate;
      }
      if (seekEnd && Number.isFinite(el.duration) && el.duration > 1 && el.currentTime < el.duration - 2) {
        el.currentTime = Math.max(0, el.duration - 1.2);
        rec.seeked = true;
      }
      if (el.paused) {
        const p = el.play();
        if (p && typeof p.catch === "function") { p.catch(() => {}); }
        rec.played = true;
      }
    } catch (e) { rec.error = String(e); }
    out.push(rec);
  });
  return out;
}
"""

PLAY_BUTTON_SELECTORS: tuple[str, ...] = (
    ".vjs-big-play-button",
    "button.vjs-play-control",
    "[class*='vjs-play-control']",
    "[class*='play-control']",
    "[class*='anticon-play']",
    "[class*='play-btn']",
    "[class*='playBtn']",
    "[aria-label*='播放']",
    "[title*='播放']",
)


@dataclass
class PlayerState:
    total: int = 0
    playing: int = 0
    max_position: float = 0.0
    max_duration: float = 0.0
    stalled: bool = False
    detail: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_media(self) -> bool:
        return self.total > 0


class PlayerGuard:
    def __init__(self, logger: logging.Logger | None = None, bus: Any | None = None):
        self.logger = logger or logging.getLogger("unipus_guard.player")
        self.bus = bus
        self._last_positions: dict[str, float] = {}
        self._stall_hits = 0
        self.recovered = 0

    # ------------------------------------------------------------------ 读取
    def probe(self, page) -> PlayerState:
        state = PlayerState()
        for frame in self._frames(page):
            try:
                items = frame.evaluate(PROBE_JS) or []
            except Exception:
                continue
            for item in items:
                state.total += 1
                state.detail.append(item)
                if not item.get("paused"):
                    state.playing += 1
                state.max_position = max(state.max_position, float(item.get("t") or 0))
                state.max_duration = max(state.max_duration, float(item.get("d") or 0))
        return state

    # ------------------------------------------------------------------ 维持
    def enforce(self, page, rate: float = 1.0, mute: bool = True, seek_end: bool = False) -> PlayerState:
        for frame in self._frames(page):
            try:
                frame.evaluate(ENFORCE_JS, {"rate": float(rate), "mute": bool(mute), "seekEnd": bool(seek_end)})
            except Exception:
                continue
        state = self.probe(page)
        if not state.has_media:
            return state

        signature = self._signature(page)
        previous = self._last_positions.get(signature)
        if previous is not None and state.playing and abs(state.max_position - previous) < 0.4:
            self._stall_hits += 1
        else:
            self._stall_hits = 0
        self._last_positions[signature] = state.max_position
        state.stalled = self._stall_hits >= 2

        if state.stalled:
            self.logger.info(
                "播放器疑似卡住（连续 %d 次采样没有前进），尝试点击播放按钮", self._stall_hits
            )
            if self.click_play(page):
                self.recovered += 1
                self._stall_hits = 0
                state.stalled = False
                if self.bus is not None:
                    self.bus.emit("player_recover", position=state.max_position)
        return state

    def click_play(self, page) -> bool:
        for frame in self._frames(page):
            for selector in PLAY_BUTTON_SELECTORS:
                try:
                    locator = frame.locator(selector).first
                    if locator.count() == 0:
                        continue
                    if not locator.is_visible():
                        continue
                    locator.click(timeout=1500, no_wait_after=True)
                    return True
                except Exception:
                    continue
        # 最后兜底：点视频中心，产生一次真实用户手势，让 play() 被允许
        state = self.probe(page)
        if state.has_media:
            try:
                page.mouse.click(500, 400)
                return True
            except Exception:
                return False
        return False

    # ------------------------------------------------------------------ 辅助
    @staticmethod
    def _frames(page):
        try:
            return list(page.frames)
        except Exception:
            return [page]

    @staticmethod
    def _signature(page) -> str:
        try:
            return page.url.split("#")[0]
        except Exception:
            return "page"

    def describe(self, state: PlayerState) -> str:
        if not state.total:
            return "无媒体（阅读页）"
        return (
            f"{state.playing}/{state.total} 在播，"
            f"进度 {state.max_position:.0f}/{state.max_duration:.0f}s"
            + ("，已卡住" if state.stalled else "")
        )
