"""课程目录（左/右侧 "slider menu"）解析与节点模型。

平台真实结构（从 index-*.js 的 React 渲染还原）：

    .pc-slider-menu
      .pc-slider-content
        .pc-slider-menu-unit              ← 单元（div，内含 .unit-label-item）
        [data-role=section] .pc-slider-menu-section
        [data-role=node]    .pc-slider-menu-node   ← 可点的任务点，标题在 .pc-menu-node-name
        [data-role=micro]   .pc-slider-menu-micro  ← 微课，标题在 .pc-menu-node-text

状态类名：
      .pc-menu-activity        当前节点
      .pc-menu-default         其它
      .pc-menu-micro-lock      锁定（点了只会 console.log，进不去）
      .pc-slider-menu-status-circle-all    已完成
      .pc-slider-menu-status-circle-half   未完成
      .pc-slider-menu-status-circle-circle1  display!=none 表示已开始

注意类名里带哈希的（如 `submit-bar-pc--btn-1_Xvo`）会随发版变，所以这里只用
稳定语义类名 + data-role，并给每个节点打 `data-ug-node` 标记，点击时按标记点。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

NODE_MARK_ATTR = "data-ug-node"

EXTRACT_JS = r"""
(args) => {
  const mark = args.mark;
  const root = document.querySelector(".pc-slider-menu, .pc-slider-menu-content, [class*='slider-menu']");
  const scope = root || document.body;
  const items = Array.from(scope.querySelectorAll(
    ".pc-slider-menu-unit, .pc-slider-menu-section, .pc-slider-menu-node, .pc-slider-menu-micro, [data-role]"
  ));
  const out = [];
  let unitIdx = 0, sectionIdx = 0, nodeIdx = 0, domIdx = 0;
  let unitTitle = "", sectionTitle = "";

  const textOf = (el, sel) => {
    const node = sel ? el.querySelector(sel) : null;
    const t = (node ? (node.getAttribute("title") || node.innerText) : el.innerText) || "";
    return t.replace(/\s+/g, " ").trim();
  };
  const classOf = (el) => (el.className || "").toString();

  items.forEach((el) => {
    const cls = classOf(el);
    let role = el.getAttribute("data-role") || "";
    if (!role) {
      if (cls.includes("pc-slider-menu-unit")) role = "unit";
      else if (cls.includes("pc-slider-menu-section")) role = "section";
      else if (cls.includes("pc-slider-menu-micro")) role = "micro";
      else if (cls.includes("pc-slider-menu-node")) role = "node";
    }
    if (!role) return;

    if (role === "unit") {
      unitIdx += 1; sectionIdx = 0;
      unitTitle = textOf(el, ".unit-label-item") || textOf(el, "");
      return;
    }
    if (role === "section") {
      sectionIdx += 1;
      sectionTitle = textOf(el, "span") || textOf(el, "");
      return;
    }
    // 任务点
    nodeIdx += 1;
    const title = textOf(el, ".pc-menu-node-name, .pc-menu-node-text") || textOf(el, "");
    const locked = cls.includes("pc-menu-micro-lock") || cls.includes("pc-menu-lock");
    const circle = el.querySelector(".pc-slider-menu-status-circle-circle1");
    let circleVisible = false;
    if (circle) {
      const style = circle.getAttribute("style") || "";
      circleVisible = !/display\s*:\s*none/i.test(style);
    }
    el.setAttribute(mark, String(domIdx));
    out.push({
      idx: nodeIdx,
      dom: domIdx,
      role,
      unit_idx: unitIdx,
      unit_title: unitTitle,
      section_idx: sectionIdx,
      section_title: sectionTitle,
      title,
      locked,
      done: cls.includes("pc-slider-menu-status-circle-all"),
      partial: circleVisible && !cls.includes("pc-slider-menu-status-circle-all"),
      active: cls.includes("pc-menu-activity"),
    });
    domIdx += 1;
  });
  return out;
}
"""

FALLBACK_JS = r"""
(args) => {
  const mark = args.mark;
  const out = [];
  let i = 0;
  const seen = new Set();
  // 兜底 A：任何带 data-role 的可点节点
  document.querySelectorAll("[data-role='node'], [data-role='micro'], [data-role='section']").forEach((el) => {
    if (el.closest(".pc-slider-menu")) return; // 主选择器已经覆盖
    const title = (el.getAttribute("title") || el.innerText || "").replace(/\s+/g, " ").trim();
    if (!title || seen.has(el)) return;
    seen.add(el);
    el.setAttribute(mark, String(i));
    out.push({idx: i + 1, dom: i, role: el.getAttribute("data-role"), unit_idx: 1, unit_title: "",
              section_idx: 1, section_title: "", title, locked: false, done: false, partial: false,
              active: /active|current|selected/i.test(el.className || "")});
    i += 1;
  });
  if (out.length) return out;
  // 兜底 B：SPA 路由链接
  document.querySelectorAll("a[href*='courseware'], a[href*='#/course-v2']").forEach((a) => {
    const title = (a.getAttribute("title") || a.innerText || "").replace(/\s+/g, " ").trim();
    if (!title) return;
    a.setAttribute(mark, String(i));
    out.push({idx: i + 1, dom: i, role: "link", unit_idx: 1, unit_title: "", section_idx: 1,
              section_title: "", title, locked: false, done: false, partial: false,
              active: /active|current|selected/i.test(a.className || "")});
    i += 1;
  });
  return out;
}
"""


@dataclass
class Node:
    idx: int
    dom: int
    role: str
    unit_idx: int
    unit_title: str
    section_idx: int
    section_title: str
    title: str
    locked: bool = False
    done: bool = False
    partial: bool = False
    active: bool = False
    required: bool | None = None
    unit_id: str = ''
    leaf_id: str = ''
    book_id: str = ''
    labels: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        if self.leaf_id:
            return f'{self.book_id}|{self.unit_id}|{self.leaf_id}'
        return f"{self.unit_idx}|{self.section_idx}|{self.idx}|{self.title}"

    @property
    def path(self) -> str:
        if self.labels:
            return ' > '.join([self.unit_title, *self.labels])
        parts = [p for p in (self.unit_title, self.section_title, self.title) if p]
        return " > ".join(parts) or self.title

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Outline:
    nodes: list[Node] = field(default_factory=list)
    source: str = "none"

    def __bool__(self) -> bool:
        return bool(self.nodes)

    @property
    def units(self) -> list[tuple[int, str]]:
        seen: dict[int, str] = {}
        for node in self.nodes:
            seen.setdefault(node.unit_idx, node.unit_title or f"Unit {node.unit_idx}")
        return sorted(seen.items())

    def by_unit(self, unit_idx: int) -> list[Node]:
        return [n for n in self.nodes if n.unit_idx == unit_idx]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "units": [{"index": u, "title": t} for u, t in self.units],
            "nodes": [n.to_dict() for n in self.nodes],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


def extract_outline(page) -> Outline:
    """从页面提取目录；失败时返回空 Outline，由上层决定降级策略。"""
    for frame in _frames(page):
        try:
            items = frame.evaluate(EXTRACT_JS, {"mark": NODE_MARK_ATTR})
        except Exception:
            items = None
        if items:
            return Outline([_to_node(i) for i in items], source="slider-menu")
        try:
            items = frame.evaluate(FALLBACK_JS, {"mark": NODE_MARK_ATTR})
        except Exception:
            items = None
        if items:
            return Outline([_to_node(i) for i in items], source="fallback")
    return Outline([], source="none")


def _to_node(raw: dict[str, Any]) -> Node:
    return Node(
        idx=int(raw.get("idx") or 0),
        dom=int(raw.get("dom") or 0),
        role=str(raw.get("role") or "node"),
        unit_idx=int(raw.get("unit_idx") or 1),
        unit_title=str(raw.get("unit_title") or ""),
        section_idx=int(raw.get("section_idx") or 1),
        section_title=str(raw.get("section_title") or ""),
        title=str(raw.get("title") or ""),
        locked=bool(raw.get("locked")),
        done=bool(raw.get("done")),
        partial=bool(raw.get("partial")),
        active=bool(raw.get("active")),
    )


def _frames(page):
    try:
        return list(page.frames)
    except Exception:
        return [page]


CLICK_JS = r"""
(args) => {
  const el = document.querySelector(`[${args.attr}='${args.dom}']`);
  if (!el) return {ok: false, reason: "节点不在 DOM 里了"};
  el.scrollIntoView({block: "center"});
  el.click();
  return {ok: true, text: (el.innerText || "").trim().slice(0, 80)};
}
"""

CLICK_BY_TEXT_JS = r"""
(args) => {
  const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
  const want = norm(args.title);
  if (!want) return {ok: false, reason: "没有标题"};
  const items = Array.from(document.querySelectorAll(
    ".pc-slider-menu-node, .pc-slider-menu-micro, [data-role='node'], [data-role='micro']"
  ));
  const hits = items.filter((el) => {
    const label = el.querySelector(".pc-menu-node-name, .pc-menu-node-text");
    const text = norm(label ? (label.getAttribute("title") || label.innerText) : el.innerText);
    return text === want;
  });
  if (!hits.length) return {ok: false, reason: "按标题找不到节点"};
  const el = hits[Math.min(args.occurrence, hits.length - 1)];
  if (el.classList.contains("pc-menu-micro-lock")) return {ok: false, reason: "节点被锁定"};
  el.scrollIntoView({block: "center"});
  el.click();
  return {ok: true, text: (el.innerText || "").trim().slice(0, 80), matched: hits.length};
}
"""


def click_node(page, node: Node) -> bool:
    """点开目录节点。

    优先用解析时打的标记；但 SPA 会重渲染（标记会消失/错位），
    所以再按"标题 + 第几次出现"兜底一次——这样即便目录刚刷新过也能点对。
    """
    for frame in _frames(page):
        try:
            result = frame.evaluate(CLICK_JS, {"attr": NODE_MARK_ATTR, "dom": node.dom})
        except Exception:
            continue
        if result and result.get("ok"):
            return True

    occurrence = max(0, node.idx - 1)
    for frame in _frames(page):
        try:
            result = frame.evaluate(
                CLICK_BY_TEXT_JS, {"title": node.title, "occurrence": occurrence}
            )
        except Exception:
            continue
        if result and result.get("ok"):
            return True
    return False


ACTIVE_TITLE_JS = r"""
() => {
  const el = document.querySelector(".pc-menu-activity .pc-menu-node-name, .pc-menu-activity .pc-menu-node-text, .pc-menu-activity");
  return el ? (el.getAttribute("title") || el.innerText || "").replace(/\s+/g, " ").trim() : "";
}
"""


def active_title(page) -> str:
    for frame in _frames(page):
        try:
            title = frame.evaluate(ACTIVE_TITLE_JS)
        except Exception:
            continue
        if title:
            return str(title)
    return ""
