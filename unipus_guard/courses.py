"""选书：从「我的课程」里挑一门，然后进到课页。

三级策略（越前面越稳）：
1. 用户直接给课页 URL（`--url`）= 已经选好书，本模块不介入；
2. `--book 2` / `--book 新视野`：抓「我的课程」卡片列表，点第 N 张 / 标题匹配的那张；
3. 抓不到卡片：把页面结构 dump 到 `state/courses.json`，让用户手动填 URL（不静默失败）。

课程卡片的选择器在不同版本里换过：`.my_course_box`（旧）、`[class*='course-card']`、
`[class*='courseItem']`、`.slick-slide`（轮播）。所以按候选列表逐个试，全都试不到再报。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DISCOVER_JS = r"""
(args) => {
  const mark = args.mark;
  const selectors = [
    ".my_course_box",
    "[class*='course-card']",
    "[class*='courseCard']",
    "[class*='courseItem']",
    "[class*='course-item']",
    ".slick-slide",
  ];
  const seen = new Set();
  const out = [];
  selectors.forEach((sel) => {
    document.querySelectorAll(sel).forEach((el) => {
      if (seen.has(el)) return;
      seen.add(el);
      // 卡片还包含学习进度、教师等动态信息，只把稳定课程名称用于下次选课。
      const nameEl = el.querySelector(
        ".course-name, .course_name, .course-title, [class*='courseName'], " +
        "[class*='courseTitle'], [class*='course-name'], [class*='course-title'], h3, h4"
      );
      const raw = nameEl ? (nameEl.getAttribute("title") || nameEl.innerText) :
        (el.getAttribute("title") || (el.innerText || "").split(/\r?\n/).find(s => s.trim()) || "");
      const text = raw.replace(/\s+/g, " ").trim();
      if (!text) return;
      const r = el.getBoundingClientRect();
      if (r.width < 40 || r.height < 30) return;
      el.setAttribute(mark, String(out.length));
      out.push({i: out.length, title: text.slice(0, 120), tag: el.tagName.toLowerCase()});
    });
  });
  return out;
}
"""

ENTER_JS = r"""
(args) => {
  const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
  const words = new Set(args.words.map(norm));
  const nodes = document.querySelectorAll("button, a, [role='button'], .ant-btn, [class*='btn']");
  for (const el of nodes) {
    const t = norm(el.innerText || el.textContent);
    if (!t) continue;
    for (const w of words) {
      if (t === w || t.includes(w)) {
        const r = el.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) continue;
        el.scrollIntoView({block: "center"});
        el.click();
        return t;
      }
    }
  }
  return "";
}
"""

COURSE_MARK = "data-ug-course"
ENTER_WORDS = ("开始学习", "继续学习", "进入学习", "必修", "进入课程", "去学习")


@dataclass
class Course:
    index: int
    title: str
    tag: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "title": self.title, "tag": self.tag}


@dataclass
class CourseBook:
    page: Any
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("unipus_guard.courses"))

    # ------------------------------------------------------------------ 发现
    def discover(self) -> list[Course]:
        for frame in _frames(self.page):
            try:
                raw = frame.evaluate(DISCOVER_JS, {"mark": COURSE_MARK}) or []
            except Exception:
                continue
            if raw:
                return [Course(int(c["i"]), str(c["title"]), str(c.get("tag") or "")) for c in raw]
        return []

    # ------------------------------------------------------------------ 选择
    def pick(self, spec: str) -> Course | None:
        courses = self.discover()
        if not courses:
            return None
        spec = (spec or "").strip()
        if not spec:
            return courses[0]
        if spec.isdigit():
            index = int(spec) - 1
            return courses[index] if 0 <= index < len(courses) else None
        needle = spec.lower()
        exact = [c for c in courses if c.title.lower() == needle]
        matches = exact or [c for c in courses if needle in c.title.lower()]
        return matches[0] if len(matches) == 1 else None

    def wait_courses(self, timeout: float = 20, stop_event=None) -> list[Course]:
        """等待 SPA 课程卡片出现，避免刚到我的课程就误判为空。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                return []
            courses = self.discover()
            if courses:
                return courses
            if self.page.is_closed():
                return []
            self.page.wait_for_timeout(500)
        return []

    def click(self, course: Course) -> bool:
        for frame in _frames(self.page):
            try:
                locator = frame.locator(f"[{COURSE_MARK}='{course.index}']").first
                if locator.count() == 0:
                    continue
                locator.scroll_into_view_if_needed(timeout=3000)
                locator.click(timeout=5000, no_wait_after=True)
                return True
            except Exception:
                continue
        return False

    def enter_course(self) -> str:
        """进了课程详情页后再点一次「开始/继续学习」，返回点到的文案。"""
        for frame in _frames(self.page):
            try:
                hit = frame.evaluate(ENTER_JS, {"words": list(ENTER_WORDS)})
            except Exception:
                continue
            if hit:
                return str(hit)
        return ""

    # ------------------------------------------------------------------ 落盘
    def dump(self, state_dir: str | Path) -> Path:
        path = Path(state_dir) / "courses.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"courses": [c.to_dict() for c in self.discover()], "url": getattr(self.page, "url", "")}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


def _frames(page):
    try:
        return list(page.frames)
    except Exception:
        return [page]
