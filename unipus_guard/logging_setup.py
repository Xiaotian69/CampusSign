"""日志：滚动文件 + 控制台 + 脱敏。

刷课脚本的教训（P0-2/P0-3）：日志里带 Cookie / jwt / 手机号 / sk- Key 是硬伤。
这里在 handler 层做统一脱敏，异常栈文本也一起过一遍。
"""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path
from typing import Iterable

REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(sk-[A-Za-z0-9]{6})[A-Za-z0-9_\-]{6,}"), r"\1[已隐藏]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[\w.\-]+"), r"\1[已隐藏]"),
    (re.compile(r"(?i)((?:jwt|cookie|token|token_id|x-annotator-auth-token)\s*[:=]\s*)[^\s;,'\"]{8,}"),
     r"\1[已隐藏]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机号已隐藏]"),
    (re.compile(r"(?i)(password|passwd|pwd|secret)\s*[:=]\s*[^\s,;\"'}]{2,}"), r"\1=[已隐藏]"),
    (re.compile(r"\beyJ[\w\-]{10,}\.[\w\-]{10,}\.[\w\-]{10,}"), "[jwt已隐藏]"),
)


def redact(text: object) -> str:
    out = str(text)
    for pattern, replacement in REDACTION_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - 极端格式化失败
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            exc_text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = redact(exc_text)
        return True


def configure_logging(
    log_dir: str | Path,
    *,
    level: int = logging.INFO,
    name: str = "unipus_guard",
    max_bytes: int = 5 * 1024 * 1024,
    backups: int = 5,
    console: bool = True,
    extra_handlers: Iterable[logging.Handler] = (),
) -> logging.Logger:
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    redaction = RedactionFilter()

    file_handler = logging.handlers.RotatingFileHandler(
        directory / f"{name}.log", maxBytes=max_bytes, backupCount=backups, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redaction)
    logger.addHandler(file_handler)

    if console:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        stream.addFilter(redaction)
        logger.addHandler(stream)

    for handler in extra_handlers:
        handler.addFilter(redaction)
        logger.addHandler(handler)

    return logger
