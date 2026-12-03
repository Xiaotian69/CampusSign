"""配置层：dataclass schema + 原子读写 + 校验 + CLI 覆盖。

设计目标（对齐刷课脚本的工程规范）：
- 全部字段有默认值、有取值范围，非法值在启动时就报中文错误，不带到运行期；
- 写盘走临时文件 + os.replace，断电/强杀不会留下半个 JSON；
- 配置对象是只读快照，运行期不再回写，避免"跑着跑着配置被自己改了"。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

DEFAULT_URL = (
    "https://ucontent.unipus.cn/_explorationpc_default/pc.html?"
    "cid=1589613532819833081&theme=3264FA&aitutorialId=25705&"
    "cloudCurriculaId=266531&source=cloud&courseResourceId=20000948094#/"
    "course-v2:7f3402a1f00cf77+nhce_v4_rw_2+20230116/courseware/"
    "6275f64dc00123f/662b4f1c5000d39/662b4f6530010bf/662b47cde000d39"
)

# 我的课程页：选书的入口
MY_COURSE_URL = "https://ucloud.unipus.cn/user/student/mycourse"

CONFIRM_BUTTON_TEXTS: tuple[str, ...] = (
    "确定",
    "确 定",
    "我知道了",
    "我 知道了",
    "知道了",
    "继续",
    "继续学习",
    "关闭",
    "是",
    "OK",
)

ANSWER_MODES = ("off", "api", "llm", "api_then_llm")


@dataclass
class BrowserConfig:
    profile_dir: str = ".browser-profile"
    headless: bool = False
    channel: str = ""  # "" = 自带 chromium；"chrome" / "msedge" 用本机浏览器
    executable_path: str = ""
    keep_foreground: bool = True
    keep_visible: bool = True
    slow_mo_ms: int = 0
    viewport_width: int = 1440
    viewport_height: int = 900

    def validate(self) -> list[str]:
        errs: list[str] = []
        if self.slow_mo_ms < 0:
            errs.append("browser.slow_mo_ms 不能为负")
        if self.headless and self.keep_foreground:
            # headless 下没有"前台"概念，自动降级即可，只提示
            pass
        if self.viewport_width < 800 or self.viewport_height < 600:
            errs.append("browser 视口过小（最少 800x600）")
        return errs


@dataclass
class TargetConfig:
    url: str = DEFAULT_URL
    course_page: str = MY_COURSE_URL
    book: str = ""  # "" 用 --url 这本书；"2" 我的课程第 2 门；"新视野" 书名子串
    units: str = "all"  # "all" | "1" | "1,3" | "2-4"
    sections: str = "all"  # 单元内部再按 section 过滤
    start: str = ""  # "" | 全局序号 | 节点标题子串
    only_unfinished: bool = False
    max_nodes: int = 0  # 0 = 不限制
    skip_login_wait: bool = False  # 已登录/本地假站点时跳过登录等待
    login_timeout: float = 600.0  # 等手动登录的最长时间（秒）
    order: str = "linear"  # linear 顺序跑 | rotate 轮转（每单元待一会儿就换）
    rotate_minutes: float = 25.0  # rotate 模式下单个单元最多待多久（0 = 关闭）
    only_required: bool = False  # 桌面默认开启；CLI 可用 --only-required 开启。
    time_only: bool = False  # 按时长运行，忽略答题完成状态和完成断点。

    def validate(self) -> list[str]:
        errs: list[str] = []
        if not self.url.startswith(("http://", "https://")):
            errs.append("target.url 必须是 http(s) 地址")
        if not self.course_page.startswith(("http://", "https://")):
            errs.append("target.course_page 必须是 http(s) 地址")
        for name, spec in (("units", self.units), ("sections", self.sections)):
            try:
                parse_index_spec(spec)
            except ValueError as exc:
                errs.append(f"target.{name} 无法解析：{exc}")
        if self.max_nodes < 0:
            errs.append("target.max_nodes 不能为负")
        if not isinstance(self.only_required, bool):
            errs.append('target.only_required 必须是 true 或 false')
        if not isinstance(self.time_only, bool):
            errs.append('target.time_only 必须是 true 或 false')
        if self.order not in ("linear", "rotate"):
            errs.append("target.order 只能是 linear / rotate")
        if self.rotate_minutes < 0:
            errs.append("target.rotate_minutes 不能为负")
        if self.rotate_minutes > 180:
            errs.append("target.rotate_minutes 不要超过 180（平台一般半小时弹一次提醒）")
        return errs


@dataclass
class DwellConfig:
    seconds: float = 300.0  # 每个节点的挂机时长（秒）
    minutes: float = 120.0  # 本次总时长预算（分钟）
    poll_seconds: float = 2.0  # 弹窗巡检间隔
    keep_alive_seconds: float = 20.0  # 活动模拟间隔（防空闲判定）
    player_check_seconds: float = 5.0  # 播放器守卫间隔
    rate: float = 1.0  # 播放倍速
    mute: bool = True
    seek_end: bool = False  # 直接拖到片尾（秒过）
    advance_when_done: bool = True  # 节点判定完成后提前进入下一节
    min_seconds: float = 30.0  # 单节点最少挂多久
    max_seconds: float = 3600.0

    def validate(self) -> list[str]:
        errs: list[str] = []
        if self.poll_seconds < 1:
            errs.append("dwell.poll_seconds 最少 1 秒")
        if self.keep_alive_seconds < 5:
            errs.append("dwell.keep_alive_seconds 最少 5 秒")
        if self.player_check_seconds < 2:
            errs.append("dwell.player_check_seconds 最少 2 秒")
        if not (0.5 <= self.rate <= 16):
            errs.append("dwell.rate 必须在 0.5–16 之间")
        if self.seconds < self.min_seconds:
            errs.append(f"dwell.seconds 不能小于 {self.min_seconds:g} 秒")
        if self.seconds > self.max_seconds:
            errs.append(f"dwell.seconds 不能大于 {self.max_seconds:g} 秒")
        if self.minutes <= 0:
            errs.append("dwell.minutes 必须为正数")
        return errs


@dataclass
class AnswerConfig:
    mode: str = "off"  # off / api / llm / api_then_llm
    submit: bool = False  # 是否真的提交（false = 只填不交）
    max_per_node: int = 30
    api_base: str = "https://ucontent.unipus.cn"
    open_id: str = ""  # 留空则从 cookie / 页面自动取
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_api_key: str = ""  # 建议用环境变量 UNIPUS_LLM_KEY
    llm_timeout: float = 60.0
    question_timeout: float = 25.0

    def validate(self) -> list[str]:
        errs: list[str] = []
        if self.mode not in ANSWER_MODES:
            errs.append(f"answer.mode 只能是 {'/'.join(ANSWER_MODES)}")
        if self.max_per_node < 0:
            errs.append("answer.max_per_node 不能为负")
        if self.mode in ("llm", "api_then_llm") and not self.resolved_llm_key():
            errs.append(
                "answer.mode 需要大模型兜底，但没有 api key：设置环境变量 UNIPUS_LLM_KEY 或 answer.llm_api_key"
            )
        return errs

    def resolved_llm_key(self) -> str:
        return self.llm_api_key or os.environ.get("UNIPUS_LLM_KEY", "")


@dataclass
class AppConfig:
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    target: TargetConfig = field(default_factory=TargetConfig)
    dwell: DwellConfig = field(default_factory=DwellConfig)
    answer: AnswerConfig = field(default_factory=AnswerConfig)
    button_texts: list[str] = field(default_factory=lambda: list(CONFIRM_BUTTON_TEXTS))
    log_dir: str = "logs"
    state_dir: str = "state"
    debug: bool = False

    # ---------- 校验 ----------
    def validate(self) -> list[str]:
        errs: list[str] = []
        errs += self.browser.validate()
        errs += self.target.validate()
        errs += self.dwell.validate()
        errs += self.answer.validate()
        if not self.button_texts:
            errs.append("button_texts 不能为空，至少保留“确定”")
        if not self.log_dir or not self.state_dir:
            errs.append("log_dir / state_dir 不能为空")
        return errs

    def require_valid(self) -> None:
        errs = self.validate()
        if errs:
            raise ValueError("配置有问题：\n- " + "\n- ".join(errs))

    # ---------- 序列化 ----------
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        data = dict(data or {})
        known = {f.name for f in fields(cls)}
        nested = {
            "browser": BrowserConfig,
            "target": TargetConfig,
            "dwell": DwellConfig,
            "answer": AnswerConfig,
        }
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if key in nested:
                kwargs[key] = _build_dataclass(nested[key], value)
            elif key in known:
                kwargs[key] = value
            else:
                raise ValueError(f"未知配置项：{key}")
        return cls(**kwargs)

    @classmethod
    def load(cls, path: str | Path) -> "AppConfig":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    def save(self, path: str | Path) -> Path:
        return atomic_write_json(Path(path), self.to_dict())

    def with_overrides(self, **overrides: Any) -> "AppConfig":
        """返回替换了顶层字段的新配置（调用方保证已校验）。"""
        data = self.to_dict()
        data.update(overrides)
        return AppConfig.from_dict(data)


def _build_dataclass(cls: type, value: Any) -> Any:
    if value is None:
        return cls()
    if is_dataclass(value):
        return value
    if not isinstance(value, dict):
        raise ValueError(f"{cls.__name__} 需要对象，收到 {type(value).__name__}")
    known = {f.name for f in fields(cls)}
    unknown = set(value) - known
    if unknown:
        raise ValueError(f"{cls.__name__} 有未知字段：{', '.join(sorted(unknown))}")
    return cls(**value)


def atomic_write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return path


def read_json(path: str | Path, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


# ---------------------------------------------------------------- 索引表达式


def parse_index_spec(spec: str, total: int | None = None) -> list[int] | None:
    """把 "all" / "1" / "1,3" / "2-4" 解析成 1 基序号列表。

    total 为 None 时返回 None 表示"全部"。解析失败抛 ValueError。
    """
    text = (spec or "").strip().lower()
    if text in ("", "all", "*", "全部", "所有"):
        return None
    picked: list[int] = []
    for part in text.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo_s, _, hi_s = part.partition("-")
            try:
                lo, hi = int(lo_s), int(hi_s)
            except ValueError as exc:
                raise ValueError(f"区间写法不对：{part}") from exc
            if lo <= 0 or hi < lo:
                raise ValueError(f"区间不合法：{part}")
            picked.extend(range(lo, hi + 1))
        else:
            try:
                value = int(part)
            except ValueError as exc:
                raise ValueError(f"不是数字：{part}") from exc
            if value <= 0:
                raise ValueError(f"序号从 1 开始：{part}")
            picked.append(value)
    if not picked:
        return None
    if total is not None:
        picked = [i for i in picked if i <= total]
    return sorted(set(picked))
