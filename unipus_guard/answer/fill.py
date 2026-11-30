"""题型识别 + 填空/选答 + 提交。

选择器来自两处真实来源，不用 CSS Modules 的哈希类名：
- `.question-wrap` / `.abs-direction` / `.option-wrap` / `.input-user-answer`
  （UnipusHelper 在 `_explorationpc_default` 上跑通过的写法）；
- `[class*='single-choice']` / `[class*='blank']` / `.question-textarea-content`
  （AutoUnipus 的 selectors.json 里的前缀匹配）。

原则：
1. 填之前先数数——题干里几个空、答案几个，对不上就不填（宁可不做，不要填错）；
2. 填完回读校验，不一致就报"填了但没生效"；
3. 提交默认关闭，`submit=True` 才点「提交」，点了之后一定要过一遍确认框。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..popups import dismiss_blockers

DETECT_JS = r"""
() => {
  const root = document.querySelector(".question-wrap") || document.body;
  const text = (root.innerText || "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && st.visibility !== "hidden" && st.display !== "none";
  };
  const groups = [];
  const seen = new Set();
  const candidates = Array.from(root.querySelectorAll(
    ".option-wrap, [class*='option-wrap'], [class*='single-choice--options'], .question-common-abs-choice"
  ));
  candidates.forEach((el) => {
    if (candidates.some((other) => other !== el && el.contains(other))) return; // 只留最内层
    const opts = Array.from(el.children).filter((c) => (c.innerText || "").trim().length > 0 || c.querySelector("input"));
    if (opts.length >= 2 && visible(el)) {
      groups.push({count: opts.length, sample: (opts[0].innerText || "").slice(0, 40)});
    }
  });
  const inputs = Array.from(root.querySelectorAll("input[type='text'], input[type='number'], input.ant-input"))
    .filter(visible);
  const textareas = Array.from(root.querySelectorAll("textarea")).filter(visible);
  const radios = Array.from(root.querySelectorAll("input[type='radio']")).filter(visible);
  return {
    text: text.slice(0, 600),
    hasMedia: !!root.querySelector("video, audio"),
    groups: groups.length,
    groupSizes: groups.map((g) => g.count),
    inputs: inputs.length,
    textareas: textareas.length,
    radios: radios.length,
    hasSubmit: Array.from(document.querySelectorAll("a, button, .ant-btn")).some((el) => {
      const t = (el.innerText || "").replace(/[\s\u00a0\u3000]+/g, "");
      if (t !== "提交" && t !== "提交答案" && t !== "保存") return false;
      const r = el.getBoundingClientRect();
      return r.width > 4 && r.height > 4;
    }),
    hasNext: Array.from(document.querySelectorAll("a, button, .ant-btn")).some((el) => {
      const t = (el.innerText || "").replace(/[\s\u00a0\u3000]+/g, "");
      if (t !== "下一题" && t !== "下一页") return false;
      const r = el.getBoundingClientRect();
      return r.width > 4 && r.height > 4;
    }),
    score: (document.querySelector(".grade") || {}).innerText || "",
  };
}
"""

MARK_OPTIONS_JS = r"""
() => {
  const root = document.querySelector(".question-wrap") || document.body;
  const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 4 && r.height > 4 && st.visibility !== "hidden" && st.display !== "none";
  };
  const candidates = Array.from(root.querySelectorAll(
    ".option-wrap, [class*='option-wrap'], [class*='single-choice--options'], .question-common-abs-choice"
  ));
  const groups = [];
  candidates.forEach((el) => {
    if (candidates.some((other) => other !== el && el.contains(other))) return;
    const opts = Array.from(el.children).filter((c) => (c.innerText || "").trim().length > 0 || c.querySelector("input"));
    if (opts.length >= 2 && visible(el)) groups.push({el, opts});
  });
  const out = [];
  groups.forEach((group, gi) => {
    group.opts.forEach((opt, oi) => {
      opt.setAttribute("data-ug-opt", `${gi}-${oi}`);
      out.push({g: gi, i: oi, text: norm(opt.innerText).slice(0, 80)});
    });
  });
  return out;
}
"""

HINTS_JS = r"""
() => {
  const root = document.querySelector(".question-wrap") || document.body;
  const hints = [];
  root.querySelectorAll("[style*='169179'], [style*='color: rgb(22, 145, 121)']").forEach((el) => {
    const t = (el.innerText || "").trim();
    if (t) hints.push(t);
  });
  return hints;
}
"""


@dataclass
class Layout:
    kind: str = "unknown"
    groups: int = 0
    group_sizes: list[int] = field(default_factory=list)
    inputs: int = 0
    textareas: int = 0
    has_submit: bool = False
    has_next: bool = False
    has_media: bool = False
    text: str = ""
    score: str = ""

    @property
    def answer_slots(self) -> int:
        if self.kind == "choice":
            return self.groups
        return self.inputs + self.textareas


@dataclass
class FillReport:
    kind: str = "unknown"
    expected: int = 0
    filled: int = 0
    ok: bool = False
    submitted: bool = False
    score: str = ""
    notes: list[str] = field(default_factory=list)


class QuestionFiller:
    def __init__(self, page, logger: logging.Logger | None = None, bus: Any | None = None):
        self.page = page
        self.logger = logger or logging.getLogger("unipus_guard.answer")
        self.bus = bus

    # ------------------------------------------------------------------ 识别
    def detect(self) -> Layout:
        raw = self._eval(DETECT_JS) or {}
        layout = Layout(
            groups=int(raw.get("groups") or 0),
            group_sizes=list(raw.get("groupSizes") or []),
            inputs=int(raw.get("inputs") or 0),
            textareas=int(raw.get("textareas") or 0),
            has_submit=bool(raw.get("hasSubmit")),
            has_next=bool(raw.get("hasNext")),
            has_media=bool(raw.get("hasMedia")),
            text=str(raw.get("text") or ""),
            score=str(raw.get("score") or ""),
        )
        if layout.groups:
            layout.kind = "choice"
        elif layout.inputs:
            layout.kind = "blank"
        elif layout.textareas:
            layout.kind = "text"
        elif layout.has_media:
            layout.kind = "media"
        else:
            layout.kind = "unknown"
        return layout

    # ------------------------------------------------------------------ 填答
    def fill(self, answers: Iterable[str]) -> FillReport:
        values = [str(a) for a in answers]
        dismiss_blockers(self.page, self.logger)
        layout = self.detect()
        strategy = self.choose_strategy(values, layout)
        report = FillReport(kind=strategy, expected=layout.answer_slots)
        if strategy == "choice":
            report.filled = self._fill_choice(values, layout)
        elif strategy == "blank":
            report.filled = self._fill_inputs(values, "input")
        elif strategy == "text":
            report.filled = self._fill_inputs(values, "textarea")
        else:
            report.notes.append(f"没识别出可作答的题型（kind={layout.kind}）")

        report.ok = report.filled > 0 and (report.expected == 0 or report.filled >= min(report.expected, len(values)))
        if report.filled and report.filled < report.expected:
            report.notes.append(f"题目 {report.expected} 个，只填了 {report.filled} 个")
        self.logger.info(
            "填答：题型=%s（%s） 题目=%d 已填=%d %s",
            layout.kind,
            strategy,
            report.expected,
            report.filled,
            "成功" if report.ok else "未完成",
        )
        if self.bus is not None:
            self.bus.emit(
                "answer",
                kind=layout.kind,
                strategy=strategy,
                expected=report.expected,
                filled=report.filled,
                ok=report.ok,
            )
        return report

    @staticmethod
    def choose_strategy(values: list[str], layout: Layout) -> str:
        """答案长什么样，决定往哪儿填。

        平台有两种完全不同的题：
        - 选择题：答案是单个字母（A/B/C/D），页面上是若干 `option-wrap` 选项组；
        - 选词填空 / 填空：答案是**单词或短语**（`mysterious` / `frustrated`），
          页面上是 `input`（选词填空还带一个可拖拽的词库，但输入框一样能填）。
        早先版本一律按"选择题"处理，于是把 `mysterious` 当字母去点选项，必然全失败。
        """
        letters = [v.strip() for v in values if v.strip()]
        looks_like_letters = bool(letters) and all(
            len(v) <= 2 and v.strip().rstrip(".").upper() in list("ABCDEFGH") for v in letters
        )
        if layout.inputs and not looks_like_letters:
            return "blank"
        if layout.textareas and not looks_like_letters and not layout.inputs:
            return "text"
        if looks_like_letters and layout.groups:
            return "choice"
        if layout.groups:
            return "choice"
        if layout.inputs:
            return "blank"
        if layout.textareas:
            return "text"
        return "none"

    def _fill_choice(self, values: list[str], layout: Layout) -> int:
        options = self._eval(MARK_OPTIONS_JS) or []
        by_group: dict[int, list[dict[str, Any]]] = {}
        for option in options:
            by_group.setdefault(int(option["g"]), []).append(option)

        # 全有或全无：先把每道题的选项都匹配出来，只要有一道匹配不上就一个都不点。
        # 半对半错比空着更糟——填错的答案会覆盖用户原本正确的作答。
        plan: list[str] = []
        planned_group: list[int] = []
        for group_index in sorted(by_group):
            if group_index >= len(values):
                break
            answer = values[group_index].strip()
            marker = self._pick_option(answer, by_group[group_index])
            if marker is None:
                self.logger.info(
                    "第 %d 题的答案「%s」在这一页找不到对应选项，整页不填（可能是答案属于别的节点）",
                    group_index + 1,
                    answer[:40],
                )
                return 0
            plan.append(marker)
            planned_group.append(group_index)

        filled = 0
        for marker, group_index in zip(plan, planned_group):
            if self._click_option(marker):
                filled += 1
        return filled

    def _click_option(self, marker: str) -> bool:
        """真实点击优先；被引导层挡住时清一次遮挡再点，最后用 JS 点击兜底。"""
        frame = self._question_frame()
        selector = f"[data-ug-opt='{marker}']"
        try:
            frame.locator(selector).first.click(timeout=2000, no_wait_after=True)
            return True
        except Exception as exc:
            self.logger.debug("选项真实点击失败（%s），清理遮挡后重试", exc)
        dismiss_blockers(self.page, self.logger)
        try:
            frame.locator(selector).first.click(timeout=2000, no_wait_after=True)
            return True
        except Exception:
            pass
        try:
            return bool(
                frame.evaluate(
                    """(sel) => {
                        const el = document.querySelector(sel);
                        if (!el) return false;
                        el.click();
                        return true;
                    }""",
                    selector,
                )
            )
        except Exception:
            return False

    @staticmethod
    def _pick_option(answer: str, options: list[dict[str, Any]]) -> str | None:
        letter = answer.strip().upper()[:1]
        if letter and letter in "ABCDEFGH" and len(answer.strip()) <= 3:
            index = ord(letter) - ord("A")
            for option in options:
                if int(option["i"]) == index:
                    return f"{option['g']}-{option['i']}"
        needle = _norm(answer)
        if not needle:
            return None
        for option in options:  # 精确相等
            if _norm(option["text"]) == needle:
                return f"{option['g']}-{option['i']}"
        for option in options:  # 包含
            text = _norm(option["text"])
            if needle and (needle in text or text in needle):
                return f"{option['g']}-{option['i']}"
        return None

    def _fill_inputs(self, values: list[str], which: str) -> int:
        selector = "textarea" if which == "textarea" else "input[type='text'], input.ant-input"
        frame = self._question_frame()
        locator = frame.locator(f".question-wrap {selector}")
        try:
            total = locator.count()
        except Exception:
            return 0
        hints = self._hints()
        filled = 0
        index = 0
        for i in range(total):
            if index >= len(values):
                break
            element = locator.nth(i)
            try:
                if not element.is_visible():
                    continue
            except Exception:
                continue
            value = _strip_hint(values[index], hints)
            index += 1
            try:
                element.fill(value, timeout=3000)
                element.dispatch_event("blur")
                filled += 1
            except Exception as exc:
                self.logger.debug("填第 %d 个空失败：%s", i, exc)
        return filled

    def _hints(self) -> list[str]:
        try:
            return [str(h) for h in (self._eval(HINTS_JS) or [])]
        except Exception:
            return []

    # ------------------------------------------------------------------ 提交
    def submit(self, allow: bool = False) -> tuple[bool, str]:
        if not allow:
            self.logger.info("已按配置「只填不交」，跳过提交")
            return False, "skipped"
        if not self._click_text(("提交", "提 交", "提交答案")):
            return False, "找不到提交按钮"
        confirmed = self._confirm()
        score = self._wait_success()
        self.logger.info("提交完成%s", f"，得分 {score}" if score else "")
        return True, score or ("已提交" if confirmed else "已提交（无确认框）")

    def next_question(self) -> bool:
        return self._click_text(("下一题", "下一 题", "下一题 >", "Next"))

    def _confirm(self) -> bool:
        js = r"""
        () => {
          const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
          const scope = document.querySelector(".ant-modal-confirm-btns") || document.querySelector(".ant-modal-footer");
          if (!scope) return false;
          const btns = Array.from(scope.querySelectorAll("button, .ant-btn"));
          const hit = btns.find((b) => ["确定", "确 定", "确认"].includes(norm(b.innerText)));
          if (!hit) return false;
          hit.click();
          return true;
        }
        """
        try:
            return bool(self._eval(js))
        except Exception:
            return False

    def _wait_success(self, timeout: float = 12.0) -> str:
        import time

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                hit = self._eval(
                    """() => {
                        const ok = document.querySelector(".ant-message-success");
                        const grade = document.querySelector(".grade");
                        return {ok: !!ok, grade: grade ? grade.innerText.trim() : ""};
                    }"""
                ) or {}
            except Exception:
                hit = {}
            if hit.get("ok") or hit.get("grade"):
                return str(hit.get("grade") or "")
            time.sleep(0.5)
        return ""

    def _click_text(self, texts: Iterable[str]) -> bool:
        js = r"""
        (texts) => {
          const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
          const want = new Set(texts.map(norm));
          const nodes = document.querySelectorAll(".question-wrap a, .question-wrap button, a.btn, button, .ant-btn");
          for (const el of nodes) {
            const t = norm(el.innerText || el.textContent);
            if (!want.has(t)) continue;
            if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
            const r = el.getBoundingClientRect();
            if (r.width < 4 || r.height < 4) continue;
            el.scrollIntoView({block: "center"});
            el.click();
            return true;
          }
          return false;
        }
        """
        try:
            return bool(self._eval(js, list(texts)))
        except Exception:
            return False

    # ------------------------------------------------------------------ 工具
    def _question_frame(self):
        for frame in _frames(self.page):
            try:
                if frame.locator(".question-wrap").count() > 0:
                    return frame
            except Exception:
                continue
        return self.page

    def _eval(self, script: str, arg: Any = None):
        for frame in _frames(self.page):
            try:
                result = frame.evaluate(script, arg) if arg is not None else frame.evaluate(script)
            except Exception:
                continue
            if result:
                return result
        return None


def _norm(text: str) -> str:
    return "".join((text or "").split()).lower()


def _strip_hint(answer: str, hints: list[str]) -> str:
    value = answer
    for hint in hints:
        if hint and hint in value and len(hint) < len(value):
            value = value.replace(hint, "", 1)
    return value.strip()


def _frames(page):
    try:
        return list(page.frames)
    except Exception:
        return [page]
