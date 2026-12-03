"""答题编排：拿答案 → 填 → （可选）提交 → 下一题。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from ..config import AnswerConfig
from ..popups import dismiss_blockers
from .fill import FillReport, Layout, QuestionFiller
from .llm import LLMAnswerProvider
from .unipus_api import AnswerPayload, UnipusAnswerClient, extract_ids, open_id_from_cookies

OPENID_JS = r"""
async () => {
  const out = {};
  try {
    out.cookie = document.cookie;
  } catch (e) {}
  try {
    out.token = localStorage.getItem("__token") || localStorage.getItem("token") || "";
  } catch (e) {}
  try {
    const resp = await fetch("/auth/api/user", {credentials: "same-origin"});
    if (resp.ok) out.user = await resp.json();
  } catch (e) {}
  return out;
}
"""


@dataclass
class SolveResult:
    handled: bool = False
    filled: int = 0
    submitted: bool = False
    rounds: int = 0
    source: str = ""
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "handled": self.handled,
            "filled": self.filled,
            "submitted": self.submitted,
            "rounds": self.rounds,
            "source": self.source,
            "notes": self.notes,
        }


class AnswerEngine:
    def __init__(self, page, cfg: AnswerConfig, logger: logging.Logger | None = None, bus: Any | None = None, node_guard=None):
        self.page = page
        self.cfg = cfg
        self.logger = logger or logging.getLogger("unipus_guard.answer")
        self.bus = bus
        self.node_guard = node_guard
        self.filler = QuestionFiller(page, self.logger, bus)
        self.llm = LLMAnswerProvider(
            base_url=cfg.llm_base_url,
            model=cfg.llm_model,
            api_keys=[cfg.llm_api_key] if cfg.llm_api_key else [],
            timeout=cfg.llm_timeout,
            logger=self.logger,
        )
        self.client = UnipusAnswerClient(base_url=cfg.api_base, open_id=cfg.open_id)
        self._open_id = cfg.open_id

    # ------------------------------------------------------------------ 对外
    def solve(self) -> SolveResult:
        result = SolveResult()
        if self.cfg.mode == "off":
            result.notes.append("答题模块关闭（answer.mode=off）")
            return result
        self._check_current()
        if self.cfg.mode in ('api', 'api_then_llm') and not self._ensure_open_id():
            result.notes.append("拿不到 openId，答案接口用不了")

        # 进节点后常见两种挡路：单元信息弹窗（"我知道了"）和站内引导层
        dismiss_blockers(self.page, self.logger)
        self._check_current()
        if not self._wait_question(self.cfg.question_timeout):
            result.notes.append("等不到题目区（可能不是答题页，或内容还没加载完）")
            return result

        for round_index in range(max(1, self.cfg.max_per_node)):
            self._check_current()
            layout = self.filler.detect()
            if layout.kind in ("unknown", "media") or layout.answer_slots == 0:
                if round_index == 0:
                    result.notes.append(f"当前页不是可作答页面（{layout.kind}）")
                break
            answers, source = self._answers_for(layout)
            self._check_current()
            if not answers:
                result.notes.append(f"第 {round_index + 1} 题没有拿到答案")
                if self.llm.last_error:
                    result.notes.append(f'DeepSeek 请求失败：{self.llm.last_error}')
                break
            if layout.answer_slots and len(answers) != layout.answer_slots:
                result.notes.append(
                    f"答案 {len(answers)} 个 ≠ 题目 {layout.answer_slots} 个，为避免填错整页跳过"
                )
                self.logger.warning("答案与题目数量不符，跳过本页（宁可空着也不乱填）")
                break
            report: FillReport = self.filler.fill(answers)
            result.handled = result.handled or report.ok
            result.filled += report.filled
            result.source = source
            result.rounds += 1
            result.notes.extend(report.notes)
            if not report.ok or report.filled != layout.answer_slots:
                result.notes.append(f'本页未填完整（{report.filled}/{layout.answer_slots}），未提交')
                break
            if not self.cfg.submit:
                break
            self._check_current()
            submitted, info = self.filler.submit(allow=True)
            self._check_current()
            result.submitted = result.submitted or submitted
            if info and info not in ("skipped",):
                result.notes.append(f"提交：{info}")
            if not submitted or not self.filler.next_question():
                break
            self.page.wait_for_timeout(1200)
            self._check_current()
        return result

    def _check_current(self) -> None:
        if self.node_guard is not None and not self.node_guard():
            raise RuntimeError('页面已离开当前必修内容，或官网必修标记已改变，已停止答题。')

    # ------------------------------------------------------------------ 取答案
    def _has_question(self) -> bool:
        js = "() => !!document.querySelector('.question-wrap, [class*=\"question-container\"]')"
        for frame in getattr(self.page, "frames", [self.page]):
            try:
                if frame.evaluate(js):
                    return True
            except Exception:
                continue
        return False

    def _wait_question(self, timeout: float) -> bool:
        waited = 0.0
        while waited < timeout:
            self._check_current()
            if self._has_question():
                return True
            self.page.wait_for_timeout(500)
            waited += 0.5
        return False

    def _answers_for(self, layout: Layout) -> tuple[list[str], str]:
        count = layout.answer_slots
        if self.cfg.mode in ("api", "api_then_llm"):
            payload = self._fetch_api()
            values = [item.primary for item in payload.items if item.primary]
            if values:
                if len(values) == count or self.cfg.mode == 'api':
                    return values, "api"
                self.logger.info('平台答案数量与题目不符，改用 DeepSeek 兜底')
            if payload.error:
                self.logger.info("答案接口没结果：%s", payload.error)
        if self.cfg.mode in ("llm", "api_then_llm") and self.llm.available:
            values = self.llm.answer(layout.text, layout.kind, count)
            if values:
                return values, "llm"
        return [], ""

    def _fetch_api(self, attempts: int = 3) -> AnswerPayload:
        """拉答案。节点刚打开时 URL/hash 可能还没稳定，接口会回"参数无效"，所以重试几次。"""
        cid, tid = extract_ids(self.page.url)
        if not cid or not tid:
            return AnswerPayload(error="URL 里认不出 courseInstanceId / taskId")
        last: AnswerPayload | None = None
        for attempt in range(attempts):
            self._check_current()
            try:
                payload = self.client.fetch_via_page(self.page, cid, tid)
            except Exception as exc:
                payload = AnswerPayload(cid, tid, error=f"请求异常：{exc}")
            if payload.items:
                self._answer_cache[tid] = payload
                return payload
            last = payload
            if attempt + 1 < attempts:
                # URL 可能刚变，重新取一次 id 再试
                new_cid, new_tid = extract_ids(self.page.url)
                if new_tid and new_tid != tid:
                    cid, tid = new_cid, new_tid
                self.page.wait_for_timeout(1500)
        cached = self._answer_cache.get(tid)
        return last or cached or AnswerPayload(cid, tid, error="接口没有返回答案")

    _answer_cache: dict[str, AnswerPayload] = {}

    # ------------------------------------------------------------------ openId
    def _ensure_open_id(self) -> bool:
        if self._open_id:
            self.client.open_id = self._open_id
            return True
        try:
            cookies = self.page.context.cookies()
        except Exception:
            cookies = []
        self._open_id = open_id_from_cookies(cookies)
        if not self._open_id:
            self._open_id = self._open_id_from_page()
        if self._open_id:
            self.client.open_id = self._open_id
            self.logger.info("已取到 openId（%s…）", self._open_id[:6])
            return True
        return False

    def _open_id_from_page(self) -> str:
        try:
            data = self.page.evaluate(OPENID_JS) or {}
        except Exception:
            return ""
        token = data.get("token") or ""
        if token:
            payload = _jwt_payload(token)
            for key in ("openId", "open_id", "appUserId"):
                if payload.get(key):
                    return str(payload[key])
        user = data.get("user") or {}
        blob = json.dumps(user, ensure_ascii=False)
        for key in ("appUserId", "openId", "open_id"):
            marker = f'"{key}":"'
            idx = blob.find(marker)
            if idx >= 0:
                tail = blob[idx + len(marker) :]
                return tail.split('"', 1)[0]
        return ""


def _jwt_payload(token: str) -> dict[str, Any]:
    import base64

    try:
        parts = token.split(".")
        if len(parts) < 2:
            return {}
        body = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(body.encode()).decode("utf-8", "replace"))
    except Exception:
        return {}
