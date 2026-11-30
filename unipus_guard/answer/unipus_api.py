"""U校园答案 API 客户端（纯协议层，不依赖浏览器）。

协议（逆向自 `ucontent.unipus.cn` 前端）：

    GET {base}/course/api/v3/answer/{courseInstanceId}/{taskId}/default
    header  x-annotator-auth-token: <自签 HS256 JWT>

    → {"code":0,"data":"unipus.<hex>","k":"<8位密钥后缀>"}
    → AES-128-ECB(key="1a2b3c4d"+k, 无填充) 解出 JSON

JWT 的 payload 里 `open_id` 是当前账号的 openId，`iss`/`aud` 固定，
签名密钥是前端硬编码的那一个。也就是说**答案接口可以用自己的 token 直接读**，
不需要模拟页面交互——只要能拿到 openId。

两条取数通道：
- `transport="page"`：在已登录的页面里 `fetch`，Cookie 自动带上（**推荐**，同源、免 CORS）；
- `transport="http"`：拿 Cookie 头直接 requests/urllib 请求（无浏览器、可批量、可并发）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable

from .aes import decrypt_unipus_payload

JWT_SECRET = "a824b379f126b8b7aa5e33dee83fb0a05aa7462c"
JWT_ISS = "c4f772063dcfa98e9c50"
JWT_AUD = "edx.unipus.cn"
ANSWER_PATH = "/course/api/v3/answer/{cid}/{tid}/default"

HEX_ID = re.compile(r"^[a-f0-9]{12,40}$", re.I)
COURSE_TOKEN = re.compile(r"course-v2:[^/?#]+")


@dataclass
class AnswerItem:
    index: int
    answers: list[str] = field(default_factory=list)
    analysis: list[str] = field(default_factory=list)

    @property
    def primary(self) -> str:
        return self.answers[0] if self.answers else ""


@dataclass
class AnswerPayload:
    course_instance_id: str = ""
    task_id: str = ""
    items: list[AnswerItem] = field(default_factory=list)
    raw: Any = None
    decrypted: str = ""
    error: str = ""

    def __bool__(self) -> bool:
        return bool(self.items)


# --------------------------------------------------------------------- 工具


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def build_token(open_id: str, ttl_ms: int = 365 * 24 * 3600 * 1000) -> str:
    """按前端同一套规则自签 JWT。"""
    import time

    header = {"typ": "JWT", "alg": "HS256"}
    payload = {
        "open_id": open_id or "",
        "name": "",
        "email": "",
        "administrator": False,
        "exp": int(time.time() * 1000) + ttl_ms,
        "iss": JWT_ISS,
        "aud": JWT_AUD,
    }
    head = b64url(json.dumps(header, separators=(",", ":")).encode())
    body = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{head}.{body}".encode()
    signature = hmac.new(JWT_SECRET.encode(), signing_input, hashlib.sha256).digest()
    return f"{head}.{body}.{b64url(signature)}"


def extract_ids(url: str) -> tuple[str, str]:
    """从课页 URL 里取 (courseInstanceId, taskId)。

    形如 `#/course-v2:xxx+nhce_v4_rw_2+20230116/courseware/a/b/c/d`：
    - courseInstanceId = `course-v2:...` 整段
    - taskId = 最后一段 24 位 hex（节点 id）
    """
    cid = ""
    match = COURSE_TOKEN.search(url or "")
    if match:
        cid = match.group(0)
    hash_part = (url or "").split("#", 1)[-1]
    parts = [p for p in re.split(r"[/?#]", hash_part) if p]
    hex_ids = [p for p in parts if HEX_ID.match(p)]
    tid = hex_ids[-1] if hex_ids else ""
    if not tid:
        query = (url or "").split("?", 1)[-1]
        pairs = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        tid = pairs.get("taskId") or pairs.get("nodeId") or pairs.get("task_id") or ""
    return cid, tid


def open_id_from_cookies(cookies: Iterable[dict[str, Any]]) -> str:
    """从 cookie 里的 jwt 取 openId。"""
    for cookie in cookies or []:
        if cookie.get("name", "").lower() not in ("jwt", "token", "__token"):
            continue
        value = cookie.get("value") or ""
        payload = _decode_jwt_payload(value)
        for key in ("openId", "open_id", "appUserId", "userId", "sub"):
            if payload.get(key):
                return str(payload[key])
    return ""


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return {}
        body = parts[1] + "=" * (-len(parts[1]) % 4)
        return json.loads(base64.urlsafe_b64decode(body.encode()).decode("utf-8", "replace"))
    except Exception:
        return {}


# --------------------------------------------------------------------- 解析


def parse_answers(decrypted: str) -> list[AnswerItem]:
    """把解密后的 JSON 摊平成"每题一条"。"""
    try:
        data = json.loads(decrypted)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(data, dict):
        data = data.get("questions") or data.get("list") or [data]
    if not isinstance(data, list):
        return []
    items: list[AnswerItem] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        for text in _answers_of(entry.get("answer")):
            items.append(AnswerItem(index=len(items), answers=[text]))
        for note in _analysis_of(entry.get("analysis")):
            if items and not items[-1].analysis:
                items[-1].analysis.append(note)
    return items


def _answers_of(value: Any) -> list[str]:
    node = _as_json(value)
    out: list[str] = []
    if isinstance(node, dict):
        children = node.get("children")
        if isinstance(children, list):
            for child in children:
                answers = child.get("answers") if isinstance(child, dict) else None
                if isinstance(answers, list) and answers:
                    out.append(str(answers[0]))
        elif node.get("answers"):
            out.extend(str(a) for a in node["answers"])
        elif node.get("text"):
            out.append(_strip_html(str(node["text"])))
    elif isinstance(node, list):
        for item in node:
            out.extend(_answers_of(item))
    elif isinstance(node, str) and node.strip():
        out.append(_strip_html(node))
    return [a for a in out if a.strip()]


def _analysis_of(value: Any) -> list[str]:
    node = _as_json(value)
    out: list[str] = []
    if isinstance(node, dict):
        children = node.get("children")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict) and child.get("analysis"):
                    out.append(_strip_html(str(child["analysis"])))
        elif node.get("analysis"):
            out.append(_strip_html(str(node["analysis"])))
    elif isinstance(node, str) and node.strip():
        out.append(_strip_html(node))
    return out


def _as_json(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("{", "[")):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
        return text
    return value


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).replace("&nbsp;", " ").strip()


# --------------------------------------------------------------------- 取数


class UnipusAnswerClient:
    def __init__(self, base_url: str = "https://ucontent.unipus.cn", open_id: str = "", timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.open_id = open_id
        self.timeout = timeout
        self.last_error = ""

    # -- 通道 1：页面内 fetch（最稳）
    def fetch_via_page(self, page, course_instance_id: str, task_id: str) -> AnswerPayload:
        token = build_token(self.open_id)
        url = ANSWER_PATH.format(cid=course_instance_id, tid=task_id)
        result = page.evaluate(
            """async ([url, token]) => {
                try {
                    const resp = await fetch(url, {
                        method: "GET",
                        headers: {"x-annotator-auth-token": token},
                        credentials: "same-origin",
                    });
                    const text = await resp.text();
                    let json = null;
                    try { json = JSON.parse(text); } catch (e) {}
                    return {status: resp.status, json, text: text.slice(0, 2000)};
                } catch (e) {
                    return {status: -1, json: null, text: String(e)};
                }
            }""",
            [url, token],
        )
        return self._interpret(result or {}, course_instance_id, task_id)

    # -- 通道 2：纯 HTTP（无浏览器）
    def fetch_via_http(self, course_instance_id: str, task_id: str, cookie_header: str) -> AnswerPayload:
        url = self.base_url + ANSWER_PATH.format(cid=course_instance_id, tid=task_id)
        request = urllib.request.Request(
            url,
            headers={
                "x-annotator-auth-token": build_token(self.open_id),
                "Cookie": cookie_header,
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0",
                "Accept": "application/json, text/plain, */*",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
                status = resp.status
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            status = exc.code
        except Exception as exc:
            return AnswerPayload(course_instance_id, task_id, error=f"请求失败：{exc}")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"_raw": text[:500]}
        return self._interpret({"status": status, "json": payload, "text": text[:2000]}, course_instance_id, task_id)

    # -- 统一解释
    def _interpret(self, result: dict[str, Any], cid: str, tid: str) -> AnswerPayload:
        payload = AnswerPayload(course_instance_id=cid, task_id=tid)
        body = result.get("json")
        status = result.get("status")
        if not isinstance(body, dict):
            payload.error = f"接口返回非 JSON（HTTP {status}）：{str(result.get('text'))[:200]}"
            self.last_error = payload.error
            return payload
        code = body.get("code")
        if code not in (0, 200, "0", "200"):
            payload.error = f"接口 code={code} message={body.get('message') or body.get('msg') or ''}"
            self.last_error = payload.error
            return payload
        data = body.get("data")
        key_suffix = body.get("k") or ""
        if not isinstance(data, str) or not data:
            payload.error = "接口没有 data 字段"
            self.last_error = payload.error
            return payload
        try:
            decrypted = decrypt_unipus_payload(data, str(key_suffix))
        except Exception as exc:
            payload.error = f"解密失败：{exc}"
            self.last_error = payload.error
            return payload
        payload.decrypted = decrypted
        payload.raw = body
        payload.items = parse_answers(decrypted)
        if not payload.items:
            payload.error = "解密成功但没有可用答案（可能这道题没有收录）"
        return payload
