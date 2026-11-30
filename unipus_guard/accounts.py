"""多账号：账号清单 + 每个账号独立的数据目录。

一个账号 = 一套独立状态：

    unipus-data/accounts/<slug>/browser-profile/   浏览器 profile（登录态在这里）
    unipus-data/accounts/<slug>/state/cookies.json 登录 Cookie 备份
    unipus-data/accounts/<slug>/state/results.json 该账号本次结果
    unipus-data/accounts/<slug>/logs/              该账号日志

第一个账号（默认账号）继续用老的 ``unipus-data/{browser-profile,state,logs}``，
这样升级前的登录态不会丢。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig, atomic_write_json, read_json

ACCOUNTS_FILE = "accounts.json"
DEFAULT_ACCOUNT_NAME = "默认账号"


@dataclass
class Account:
    name: str
    slug: str = ""
    url: str = ""          # 空 = 用基础配置里的课页
    units: str = ""        # 空 = 用基础配置的单元
    enabled: bool = True
    note: str = ""
    legacy: bool = False   # True = 用 unipus-data 根目录下的老路径

    def __post_init__(self) -> None:
        if not self.slug:
            self.slug = make_slug(self.name)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_slug(name: str) -> str:
    text = (name or "").strip()
    ascii_part = re.sub(r"[^A-Za-z0-9_-]+", "", text)[:12].lower()
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:6]
    return f"{ascii_part or 'acc'}-{digest}"


@dataclass
class AccountPaths:
    profile: Path
    state: Path
    logs: Path


def paths_for(account: Account, base_state_dir: str | Path) -> AccountPaths:
    """账号 → 三套目录。第一个账号沿用老路径。"""
    base = Path(base_state_dir)
    root = base.parent                      # unipus-data/
    if account.legacy:
        return AccountPaths(profile=root / "browser-profile", state=base, logs=root / "logs")
    home = root / "accounts" / account.slug
    return AccountPaths(profile=home / "browser-profile", state=home / "state", logs=home / "logs")


def config_for(account: Account, base: AppConfig) -> AppConfig:
    """按账号克隆一份配置：只换目录、可选的课页/单元，其余沿用界面上的参数。"""
    cfg = AppConfig.from_dict(base.to_dict())
    paths = paths_for(account, base.state_dir)
    cfg.browser.profile_dir = str(paths.profile)
    cfg.state_dir = str(paths.state)
    cfg.log_dir = str(paths.logs)
    if account.url:
        cfg.target.url = account.url
    if account.units:
        cfg.target.units = account.units
    return cfg


@dataclass
class AccountStore:
    path: Path
    accounts: list[Account] = field(default_factory=list)
    concurrency: int = 2

    # ------------------------------------------------------------------ 读写
    @classmethod
    def load(cls, state_dir: str | Path) -> "AccountStore":
        base = Path(state_dir)
        path = base.parent / ACCOUNTS_FILE
        data = read_json(path, None) or {}
        accounts: list[Account] = []
        for raw in data.get("accounts") or []:
            try:
                accounts.append(
                    Account(
                        name=str(raw.get("name") or "").strip() or "账号",
                        slug=str(raw.get("slug") or ""),
                        url=str(raw.get("url") or ""),
                        units=str(raw.get("units") or ""),
                        enabled=bool(raw.get("enabled", True)),
                        note=str(raw.get("note") or ""),
                        legacy=bool(raw.get("legacy", False)),
                    )
                )
            except Exception:
                continue
        if not accounts:
            accounts = [Account(name=DEFAULT_ACCOUNT_NAME, legacy=True)]
        store = cls(path=path, accounts=accounts, concurrency=int(data.get("concurrency") or 2))
        store.concurrency = max(1, min(6, store.concurrency))
        if not path.exists():
            store.save()  # 第一次运行就把清单落盘，界面/命令行看到的是同一个文件
        return store

    def save(self) -> Path:
        payload = {
            "concurrency": self.concurrency,
            "accounts": [a.to_dict() for a in self.accounts],
        }
        return atomic_write_json(self.path, payload)

    # ------------------------------------------------------------------ 维护
    def add(self, name: str, url: str = "", units: str = "", note: str = "") -> Account:
        name = (name or "").strip()
        if not name:
            raise ValueError("账号名不能为空")
        if any(a.name == name for a in self.accounts):
            raise ValueError(f"账号「{name}」已存在")
        account = Account(name=name, url=url, units=units, note=note)
        # slug 撞车时补后缀
        taken = {a.slug for a in self.accounts}
        while account.slug in taken:
            account.slug = make_slug(account.name + str(len(taken)))
        self.accounts.append(account)
        self.save()
        return account

    def remove(self, name: str) -> bool:
        before = len(self.accounts)
        self.accounts = [a for a in self.accounts if a.name != name]
        changed = len(self.accounts) != before
        if changed:
            self.save()
        return changed

    def rename(self, old: str, new: str) -> bool:
        new = (new or "").strip()
        if not new or any(a.name == new for a in self.accounts):
            return False
        for account in self.accounts:
            if account.name == old:
                account.name = new
                self.save()
                return True
        return False

    def get(self, name: str) -> Account | None:
        return next((a for a in self.accounts if a.name == name), None)

    def enabled_accounts(self) -> list[Account]:
        return [a for a in self.accounts if a.enabled]

    def fingerprint(self) -> str:
        raw = "|".join(sorted(f"{a.name}:{a.slug}:{a.url}:{a.units}" for a in self.accounts))
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]

    def summary(self) -> str:
        return json.dumps(
            {"concurrency": self.concurrency, "accounts": [a.name for a in self.accounts]},
            ensure_ascii=False,
        )
