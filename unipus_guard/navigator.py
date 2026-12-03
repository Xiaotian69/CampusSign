"""选章、换章、判完成。

三件事：
1. 计划：把目录树按「哪本书 → 哪些单元 → 哪些小节 → 从哪开始」筛成一条有序节点队列；
2. 进入：点节点 + 等页面真的换过去（不能只 sleep）；
3. 前进：优先点页面自带的「下一节/下一步」，没有就点目录里的下一个未锁定节点。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from .config import TargetConfig, parse_index_spec
from .outline import Node, Outline, active_title, click_node, extract_outline

NEXT_TEXTS: tuple[str, ...] = ("下一节", "下一章", "下一页", "下一步", "下一个", "继续学习", "继续")


@dataclass
class Plan:
    nodes: list[Node] = field(default_factory=list)
    skipped_locked: int = 0
    skipped_done: int = 0
    skipped_optional: int = 0
    notes: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.nodes)

    def describe(self) -> str:
        if not self.nodes:
            return "计划为空"
        head = f"共 {len(self.nodes)} 个节点"
        if self.skipped_locked:
            head += f"，跳过 {self.skipped_locked} 个锁定"
        if self.skipped_done:
            head += f"，跳过 {self.skipped_done} 个已完成"
        if self.skipped_optional:
            head += f'，跳过 {self.skipped_optional} 个非必修'
        return head


def build_plan(outline: Outline, cfg: TargetConfig) -> Plan:
    plan = Plan()
    if not outline.nodes:
        plan.notes.append("页面里没读到目录（可能还在加载，或版本结构变了）")
        return plan

    units = parse_index_spec(cfg.units)
    sections = parse_index_spec(cfg.sections)
    candidates: list[Node] = []
    for node in outline.nodes:
        if units is not None and node.unit_idx not in units:
            continue
        if sections is not None and node.section_idx not in sections:
            continue
        if cfg.only_required and node.required is not True:
            if node.required is False:
                plan.skipped_optional += 1
            else:
                raise RuntimeError(f'无法确认“{node.path}”的官网必修标记，已停止。')
            continue
        if node.locked:
            plan.skipped_locked += 1
            continue
        if cfg.only_unfinished and node.done and not cfg.time_only:
            plan.skipped_done += 1
            continue
        candidates.append(node)

    if cfg.only_required and not candidates:
        plan.notes.append('选定范围内没有可学习的必修内容，请核对官网标记、锁定状态和未完成筛选。')

    start_index = _resolve_start(candidates, cfg.start)
    if start_index:
        plan.notes.append(
            f"从第 {start_index + 1} 个节点开始：{candidates[start_index].path}"
        )
        candidates = candidates[start_index:]

    if cfg.max_nodes:
        # 注意：这里不截断计划。轮转（换单元）要在完整队列里找下一个单元，
        # 截断后"下一个单元"可能根本不在计划里；节点数上限由 runner 计数控制。
        plan.notes.append(f"最多跑 {cfg.max_nodes} 个节点")
    plan.nodes = candidates
    return plan


def _resolve_start(nodes: Sequence[Node], spec: str) -> int:
    spec = (spec or "").strip()
    if not spec:
        return 0
    if spec.isdigit():
        return max(0, min(len(nodes) - 1, int(spec) - 1))
    needle = spec.lower()
    for i, node in enumerate(nodes):
        if needle in node.path.lower():
            return i
    return 0


def next_unit_index(nodes: Sequence[Node], index: int) -> int:
    """下一个「换了单元」的节点下标；跑完一圈回到开头找。找不到返回 -1。"""
    if not nodes:
        return -1
    current = nodes[index].unit_idx
    for j in range(index + 1, len(nodes)):
        if nodes[j].unit_idx != current:
            return j
    for j in range(0, index):
        if nodes[j].unit_idx != current:
            return j
    return -1


def next_section_index(nodes: Sequence[Node], index: int) -> int:
    """下一个「换了小节」的节点下标（同单元内换 section，再不行就换单元）。"""
    if not nodes:
        return -1
    current = (nodes[index].unit_idx, nodes[index].section_idx)
    for j in range(index + 1, len(nodes)):
        if (nodes[j].unit_idx, nodes[j].section_idx) != current:
            return j
    for j in range(0, index):
        if (nodes[j].unit_idx, nodes[j].section_idx) != current:
            return j
    return -1


TEXT_CONTENT_JS = r"""
() => {
  const root = document.querySelector("#root") || document.body;
  const text = (root.innerText || "").replace(/\s+/g, " ").trim();
  return {
    len: text.length,
    head: text.slice(0, 160),
    hasQuestion: !!document.querySelector(".question-wrap, [class*='question-container'], [class*='reply-wrap']"),
    hasVideo: !!document.querySelector("video"),
    loading: /加载中|loading/i.test(text.slice(0, 200)),
  };
}
"""


@dataclass
class Navigator:
    page: Any
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("unipus_guard.nav"))

    # ---------------------------------------------------------------- 进入节点
    def open(self, node: Node, timeout: float = 30.0, fallback_hash: str | None = None) -> bool:
        """点进一个节点，并等到内容真的换了。"""
        if node.leaf_id:
            from .requirements import open_required_leaf
            return open_required_leaf(self.page,node,timeout)
        before = self.content_signature()
        if not click_node(self.page, node):
            self.logger.warning("点击节点失败：%s", node.path)
            return False
        ok = self.wait_content_change(before, timeout=timeout)
        if not ok and fallback_hash:
            self.logger.info("点击没反应，尝试直接改地址栏")
            try:
                self.page.goto(fallback_hash, wait_until="domcontentloaded", timeout=30_000)
                ok = self.wait_content_change(before, timeout=timeout)
            except Exception as exc:
                self.logger.warning("地址栏跳转失败：%s", exc)
        if ok:
            self.logger.info("已进入：%s", node.path)
        return ok

    def content_signature(self) -> str:
        try:
            data = self.page.evaluate(TEXT_CONTENT_JS)
        except Exception:
            return ""
        return f"{data.get('len')}|{str(data.get('head'))[:60]}"

    def wait_content_change(self, before: str, timeout: float = 30.0, interval: float = 0.6) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            current = self.content_signature()
            if current and current != before:
                # 内容变了还要等它稳定一下（SPA 会先渲染骨架屏）
                time.sleep(1.2)
                self._wait_url_stable()
                return True
            time.sleep(interval)
        return False

    def _wait_url_stable(self, timeout: float = 6.0, quiet: float = 0.8) -> str:
        """等 hash 里的节点 id 定下来。

        平台是"内容先换、hash 后改"：急着读 URL 会拿到上一个节点的 id，
        于是答案接口返回的是别的题的答案（实测会把选词填空的单词填进选择题）。
        """
        import time as _time

        deadline = _time.time() + timeout
        last = self.current_url()
        stable_since = _time.time()
        while _time.time() < deadline:
            _time.sleep(0.25)
            now = self.current_url()
            if now != last:
                last = now
                stable_since = _time.time()
            elif _time.time() - stable_since >= quiet:
                return last
        return last

    def current_url(self) -> str:
        try:
            return str(self.page.url)
        except Exception:
            return ""

    # ---------------------------------------------------------------- 前进
    def click_next(self) -> str:
        """点页面自带的“下一节/下一步”，返回点到的文案。"""
        js = r"""
        (texts) => {
          const norm = (s) => (s || "").replace(/[\s\u00a0\u3000]+/g, "");
          const want = new Set(texts.map(norm));
          const nodes = document.querySelectorAll("button, a, [role='button'], .ant-btn, .next");
          for (const el of nodes) {
            const t = norm(el.innerText || el.textContent);
            if (!t || !want.has(t)) continue;
            if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
            if (el.classList && el.classList.contains("ant-btn-disabled")) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 4 || r.height < 4) continue;
            const st = getComputedStyle(el);
            if (st.visibility === "hidden" || st.display === "none") continue;
            el.scrollIntoView({block: "center"});
            el.click();
            return t;
          }
          return "";
        }
        """
        for frame in getattr(self.page, "frames", [self.page]):
            try:
                hit = frame.evaluate(js, list(NEXT_TEXTS))
            except Exception:
                continue
            if hit:
                return str(hit)
        return ""

    def advance(self, plan: Plan, index: int) -> tuple[bool, int, str]:
        """从当前下标前进到下一个节点。返回 (是否还有, 新下标, 方式)。"""
        before = self.content_signature()
        hit = self.click_next()
        if hit and self.wait_content_change(before, timeout=25):
            return True, index, f"页面按钮「{hit}」"
        if index + 1 < len(plan.nodes):
            nxt = plan.nodes[index + 1]
            if self.open(nxt):
                return True, index + 1, "目录下一节"
        return False, index, ""

    # ---------------------------------------------------------------- 判完成
    def node_done(self, node: Node) -> bool:
        if node.leaf_id:
            from .requirements import leaf_state
            return bool(leaf_state(self.page,node).get('done'))
        fresh = extract_outline(self.page)
        for item in fresh.nodes:
            if item.title == node.title and item.unit_idx == node.unit_idx:
                return item.done
        return False

    def is_current_required(self, node: Node) -> bool:
        from .requirements import leaf_state
        state=leaf_state(self.page,node)
        return bool(state.get('current') and state.get('required') and state.get('allowed'))

    def current_active_title(self) -> str:
        return active_title(self.page)

    def progress_text(self) -> str:
        js = r"""
        () => {
          const el = document.querySelector("[class*='layout-progress'], [class*='progress-text'], .ant-progress-text");
          return el ? (el.innerText || "").trim() : "";
        }
        """
        for frame in getattr(self.page, "frames", [self.page]):
            try:
                text = frame.evaluate(js)
            except Exception:
                continue
            if text:
                return str(text)
        return ""
