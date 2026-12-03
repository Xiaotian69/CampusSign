"""弹窗引擎：把“确定 / 我知道了 / 继续”这类提示点掉。

平台上的弹窗至少有三类，之前只处理了第一类的第一种：
1. Ant Design 确认框  `.ant-modal-confirm`（有"确定/取消"两个按钮，缓存里按钮文字带空格）
2. 组件弹层        `.ant-modal`（自定义内容，按钮在 `.ant-modal-footer`）
3. 站内引导/遮罩    `.iKnow` / `.know-box` / `.bfg-mask`，以及 iframe 里的同款

另外还有：
- 危险确认框（提交试卷、交卷、删除）必须**点“取消”或者不点**，否则脚本会替你把卷交了；
- 同一个弹窗每 2 秒被点一次会死循环，所以要按"元素 + 文案"做冷却。

实现思路：用一段 JS 在页面里做可见性/文案筛选并打上 `data-ug-click` 标记，
再用 Playwright 的 locator 点这个标记元素——是真实点击事件，不是 dispatchEvent。
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from .config import CONFIRM_BUTTON_TEXTS

MARKER_ATTR = "data-ug-click"

# 这些文案的对话框一律不点（点下去等于替用户交卷/删除）
RISKY_PATTERNS = (
    re.compile(r"提交(试卷|作业|答案|考试)?"),
    re.compile(r"交卷"),
    re.compile(r"开始考试"),
    re.compile(r"删除"),
    re.compile(r"退出(考试|学习|课程)?"),
    re.compile(r"放弃"),
)

SCAN_JS = r"""
(args) => {
  const {texts, risky, marker, scope} = args;
  const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
  const want = new Set(texts.map(norm));
  const riskyRes = risky.map((p) => new RegExp(p));
  const isVisible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none") return false;
    if (parseFloat(st.opacity) < 0.05) return false;
    if (el.closest("[aria-hidden='true']")) return false;
    return true;
  };
  const usable = (el) => {
    if (!el || el.disabled || el.getAttribute("aria-disabled") === "true") return false;
    if (el.classList && el.classList.contains("ant-btn-disabled")) return false;
    return true;
  };
  const containers = [
    ".ant-modal-confirm-btns",
    ".ant-modal-footer",
    "[role='dialog']",
    ".ant-modal-body",
    ".modal-footer",
  ];
  const out = [];
  const seen = new Set();

  const collect = (root, priority) => {
    if (!root) return;
    const nodes = root.querySelectorAll("button, a, [role='button'], .iKnow, .know-box, span.ant-btn");
    nodes.forEach((el) => {
      if (seen.has(el)) return;
      seen.add(el);
      if (!isVisible(el) || !usable(el)) return;
      const text = norm(el.innerText || el.textContent);
      if (!text) return;
      const hit = want.has(text);
      const guide = el.classList && (el.classList.contains("iKnow") || el.classList.contains("know-box"));
      if (!hit && !guide) return;
      // 危险确认：整段对话框文本命中危险词就不点
      const dialog = el.closest(".ant-modal, [role='dialog'], .ant-modal-confirm, .modal");
      const ctxText = dialog ? (dialog.innerText || dialog.textContent || "") : "";
      // 未答完的告知框只需关闭，“我知道了”不会提交；提交确认仍保留。
      const incomplete = /(?:还有|尚有|仍有)\d+(?:道)?题.*(?:没有作答|未作答|未完成|未答)/.test(norm(ctxText));
      const acknowledgement = incomplete && ["我知道了", "知道了", "关闭", "OK"].includes(text);
      const danger = riskyRes.some((re) => re.test(ctxText)) && !acknowledgement;
      out.push({text: el.innerText ? el.innerText.trim() : text, danger, priority, tag: el.tagName.toLowerCase()});
      el.setAttribute(marker, String(out.length - 1));
    });
  };

  if (scope === "dialog") {
    containers.forEach((sel) => collect(document.querySelector(sel), 0));
    // 全页兜底的"确定"只在对话框容器都不存在时才启用，避免误点正文里的同名字样
    if (out.length === 0 && document.querySelector(".ant-modal-wrap, .ant-modal-root")) {
      collect(document.querySelector(".ant-modal-wrap"), 1);
    }
  } else {
    collect(document.body, 2);
  }
  return out;
}
"""


@dataclass
class ClickRecord:
    signature: str
    at: float


@dataclass
class PopupGuard:
    """跨页面 / 跨 iframe 的弹窗巡检器。"""

    texts: Iterable[str] = CONFIRM_BUTTON_TEXTS
    logger: logging.Logger | None = None
    bus: Any | None = None
    cooldown: float = 6.0
    max_per_sweep: int = 4
    risky_texts: tuple[str, ...] = tuple(p.pattern for p in RISKY_PATTERNS)
    history: list[ClickRecord] = field(default_factory=list)
    total_clicks: int = 0

    def __post_init__(self) -> None:
        self.texts = list(dict.fromkeys(self.texts))
        if self.logger is None:
            self.logger = logging.getLogger("unipus_guard.popups")

    # ------------------------------------------------------------------ 内部
    def _recently_clicked(self, signature: str) -> bool:
        now = time.time()
        self.history = [r for r in self.history if now - r.at < 120]
        return any(r.signature == signature and now - r.at < self.cooldown for r in self.history)

    def _remember(self, signature: str) -> None:
        self.history.append(ClickRecord(signature, time.time()))

    def _click_marker(self, frame, index: int) -> bool:
        try:
            locator = frame.locator(f"[{MARKER_ATTR}='{index}']").first
            if locator.count() == 0:
                return False
            locator.click(timeout=2000, no_wait_after=True)
            return True
        except Exception as exc:  # Playwright 的错误类型在测试里可能是 mock
            self.logger.debug("点击弹窗失败：%s", exc)
            return False
        finally:
            try:
                frame.evaluate(
                    "(args) => { const el = document.querySelector(`[${args.attr}='${args.i}']`);"
                    " if (el) el.removeAttribute(args.attr); }",
                    {"attr": MARKER_ATTR, "i": index},
                )
            except Exception:
                pass

    # ------------------------------------------------------------------ 对外
    def sweep_page(self, page) -> int:
        """扫描一个标签页及其全部 iframe，返回成功点击次数。"""
        clicked = 0
        for scope in ("dialog", "bare"):
            try:
                frames = list(page.frames)
            except Exception:
                return clicked
            for frame in frames:
                if clicked >= self.max_per_sweep:
                    return clicked
                try:
                    found = frame.evaluate(
                        SCAN_JS,
                        {"texts": self.texts, "risky": list(self.risky_texts), "marker": MARKER_ATTR, "scope": scope},
                    )
                except Exception:
                    continue
                for order, item in enumerate(found or []):
                    if clicked >= self.max_per_sweep:
                        return clicked
                    text = item.get("text") or ""
                    signature = f"{frame.url}|{text}"
                    if item.get("danger"):
                        if not self._recently_clicked(signature):
                            self.logger.info("跳过危险确认框：%s", text)
                        self._remember(signature)
                        continue
                    if self._recently_clicked(signature):
                        continue
                    if self._click_marker(frame, order):
                        clicked += 1
                        self.total_clicks += 1
                        self._remember(signature)
                        self.logger.info('已点击弹窗按钮「%s」', text)
                        if self.bus is not None:
                            self.bus.emit("popup", text=text, frame=frame.url)
        return clicked

    def sweep(self, pages: Iterable[Any]) -> int:
        total = 0
        for page in list(pages):
            try:
                if page.is_closed():
                    continue
                total += self.sweep_page(page)
            except Exception as exc:
                self.logger.debug("弹窗巡检异常：%s", exc)
        return total

    def reset(self) -> None:
        self.history.clear()


def attach_native_dialog_handler(page, logger: logging.Logger | None = None) -> None:
    """JS alert/confirm 直接接受，否则 Playwright 会把页面卡住。"""

    def _on_dialog(dialog) -> None:
        try:
            if logger:
                logger.info("原生对话框（%s）：%s", dialog.type, dialog.message[:80])
            dialog.accept()
        except Exception:
            pass

    try:
        page.on("dialog", _on_dialog)
    except Exception:
        pass


BLOCKER_JS = r"""
() => {
  const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
  const SAFE = new Set(["我知道了", "确定", "关闭", "知道了", "OK", "继续", "好"]);
  const RISKY = [/提交/, /交卷/, /删除/, /开始考试/];
  let actions = 0;

  // 1) 模态框里的"我知道了/确定"（比如进单元测试时的"本单元学习时间：无限制"提示）
  document.querySelectorAll(".ant-modal-wrap, .ant-modal, [role='dialog'], .modal").forEach((box) => {
    const boxText = box.innerText || "";
    const incomplete = /(?:还有|尚有|仍有)\d+(?:道)?题.*(?:没有作答|未作答|未完成|未答)/.test(norm(boxText));
    const risky = RISKY.some((re) => re.test(boxText));
    box.querySelectorAll("button, .ant-btn, [role='button']").forEach((btn) => {
      const t = norm(btn.innerText || btn.textContent);
      if (!SAFE.has(t)) return;
      if (risky && !(incomplete && ["我知道了", "知道了", "关闭", "OK"].includes(t))) return;
      const r = btn.getBoundingClientRect();
      if (r.width < 4 || r.height < 4) return;
      try { btn.click(); actions += 1; } catch (e) {}
    });
  });

  // 2) 站内引导层
  document.querySelectorAll(".iKnow, .know-box button, .know-box .iKnow, [class*='guide'] button").forEach((btn) => {
    try { btn.click(); actions += 1; } catch (e) {}
  });

  // 3) 遮罩类：即便没有按钮，也不能让它挡住点击
  const masks = [".bfg-mask", "[class*='guide-mask']", "[class*='bubbleMask']", ".vjs-modal-dialog:not(.vjs-hidden)"];
  masks.forEach((sel) => {
    document.querySelectorAll(sel).forEach((el) => {
      const st = getComputedStyle(el);
      if (st.display === "none") return;
      el.style.pointerEvents = "none";
      el.style.display = "none";
      actions += 1;
    });
  });

  // 4) 全屏 fixed 遮罩（不带按钮那种），只处理 pointer-events 仍在的
  document.querySelectorAll("div[class*='mask'], div[id*='mask']").forEach((el) => {
    const st = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    const full = r.width >= window.innerWidth * 0.9 && r.height >= window.innerHeight * 0.9;
    if (st.position === "fixed" && full && st.pointerEvents !== "none" && st.display !== "none") {
      el.style.pointerEvents = "none";
      actions += 1;
    }
  });
  return actions;
}
"""


def dismiss_blockers(page, logger: logging.Logger | None = None) -> int:
    """把挡住点击的引导层/遮罩清掉（点按钮优先，其次置为 pointer-events:none）。"""
    total = 0
    for frame in _frames(page):
        try:
            total += int(frame.evaluate(BLOCKER_JS) or 0)
        except Exception:
            continue
    if total and logger:
        logger.debug("清理了 %d 个遮挡层", total)
    return total


def _frames(page):
    try:
        return list(page.frames)
    except Exception:
        return [page]
