"""大模型兜底答题（API 里没收录这道题时用）。

接口按 OpenAI 兼容格式写（DeepSeek / 硅基流动 / 火山方舟 / 本地 ollama 都能直接填 base_url），
不引第三方 SDK。带一个很朴素的 Key 池 + 熔断：
- 支持环境变量 `UNIPUS_LLM_KEY` 里用逗号放多个 key（`key1,key2`）；
- 某个 key 连续失败 3 次就冷藏 10 分钟，换下一个；
- 全部失败返回空，让上层降级到"只填不交"或跳过。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

SYSTEM_PROMPT = (
    "你是英语教材习题的答题助手。只输出 JSON，不要解释。"
    '格式：{"answers": ["第一空的答案", "第二空的答案"]}。'
    "选择题只输出大写字母（如 \"A\"）；填空题输出要填的单词或短语，不带序号和引号；"
    "翻译/简答输出完整句子。答案个数必须与题目空数一致。"
)


@dataclass
class KeyState:
    key: str
    failures: int = 0
    blocked_until: float = 0.0


@dataclass
class LLMAnswerProvider:
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_keys: list[str] = field(default_factory=list)
    timeout: float = 60.0
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("unipus_guard.llm"))
    _states: list[KeyState] = field(default_factory=list, init=False)
    last_error: str = field(default='', init=False)

    def __post_init__(self) -> None:
        keys = list(self.api_keys)
        env = os.environ.get("UNIPUS_LLM_KEY", "")
        keys += [k.strip() for k in env.split(",") if k.strip()]
        seen: list[str] = []
        for key in keys:
            if key and key not in seen:
                seen.append(key)
        self._states = [KeyState(k) for k in seen]

    @property
    def available(self) -> bool:
        return bool(self._states)

    # ------------------------------------------------------------------ 对外
    def answer(self, question: str, kind: str, count: int) -> list[str]:
        self.last_error = ''
        if not self._states:
            self.last_error = '请在高级设置中填写 DeepSeek API Key。'
            self.logger.warning("没有配置大模型 Key，跳过兜底")
            return []
        prompt = self._build_prompt(question, kind, count)
        for _ in range(len(self._states)):
            state = self._next_key()
            if state is None:
                break
            try:
                raw = self._chat(state.key, prompt)
                answers = self._parse(raw, count)
                if answers:
                    state.failures = 0
                    return answers
                raise ValueError("模型返回的答案数量/格式不对")
            except Exception as exc:
                from ..logging_setup import redact
                message = str(exc)
                for key in (s.key for s in self._states):
                    if key:
                        message = message.replace(key, '[API Key 已隐藏]')
                self.last_error = redact(message)
                state.failures += 1
                if state.failures >= 3:
                    state.blocked_until = time.time() + 600
                self.logger.warning("模型请求失败（第 %d 次）：%s", state.failures, self.last_error)
        self.logger.warning("所有模型 Key 都失败，本题放弃兜底")
        return []

    # ------------------------------------------------------------------ 内部
    def _next_key(self) -> KeyState | None:
        now = time.time()
        for state in self._states:
            if state.blocked_until <= now:
                return state
        return None

    def _build_prompt(self, question: str, kind: str, count: int) -> str:
        hint = {
            "choice": "这是选择题，按顺序给出每题正确选项的字母。",
            "blank": "这是填空题，按顺序给出每个空的答案。",
            "text": "这是翻译/简答题，按顺序给出每题的完整答案。",
        }.get(kind, "按顺序给出每题答案。")
        return f"{hint}\n共 {count} 个空。\n\n题目原文：\n{question}"

    def _chat(self, api_key: str, prompt: str) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.2,
                "max_tokens": 1200,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        return payload["choices"][0]["message"]["content"]

    @staticmethod
    def _parse(raw: str, count: int) -> list[str]:
        text = (raw or "").strip()
        text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            text = match.group(0)
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
        answers = data.get("answers") if isinstance(data, dict) else data
        if not isinstance(answers, list):
            return []
        cleaned = [str(a).strip() for a in answers if str(a).strip()]
        if count and len(cleaned) != count:
            return []
        return cleaned
