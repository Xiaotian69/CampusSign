"""命令行：guard / probe / answer / worker / selftest。"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import ANSWER_MODES, AppConfig
from .events import EventBus
from .logging_setup import configure_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unipus-guard",
        description="U校园（ucontent）挂时长 / 弹窗确认 / 自动换节 / API 答题",
    )
    parser.add_argument("--config", default="", help="配置文件路径（JSON），命令行参数优先")
    parser.add_argument("--profile-dir", default=".browser-profile")
    parser.add_argument("--log-dir", default="")
    parser.add_argument("--state-dir", default="")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--channel", default="", help="chrome / msedge，留空用自带 chromium")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--json-events", action="store_true", help="向 stdout 输出 @@EVT 行协议")

    # 兼容旧版 popup_clicker.py 的参数写法
    parser.add_argument("--url", default="", help=argparse.SUPPRESS)
    parser.add_argument("--button-text", default="", help=argparse.SUPPRESS)
    parser.add_argument("--poll-seconds", type=float, default=None, help=argparse.SUPPRESS)

    # 允许把这些全局参数写在子命令后面（`worker --log-dir ...` 这种写法很常见）
    parent = _global_parent()
    sub = parser.add_subparsers(dest="command")

    guard = sub.add_parser("guard", parents=[parent], help="挂时长（默认行为）")
    _add_target_args(guard)
    _add_dwell_args(guard)
    _add_answer_args(guard)
    _add_multi_args(guard)

    probe = sub.add_parser("probe", parents=[parent], help="导出页面结构 / 目录 / 接口 id，排查选择器失效")
    _add_target_args(probe)
    probe.add_argument("--node", default="", help="先点进这个标题的节点，再导出（标题子串即可）")
    probe.add_argument("--try-answer", action="store_true", help="顺便调一次答案接口看有没有收录")

    login = sub.add_parser("login", parents=[parent], help="打开浏览器手动登录，确认能进课页后保存登录态")
    _add_target_args(login)
    _add_multi_args(login)
    login.add_argument("--login-timeout", type=float, default=600.0, help="等你手动登录的最长秒数")
    login.add_argument("--hold", type=float, default=0.0, help="确认成功后再停留几秒（默认立刻关闭）")

    answer = sub.add_parser("answer", parents=[parent], help="对当前课页拉一次答案并打印")
    _add_target_args(answer)
    _add_answer_args(answer)

    worker = sub.add_parser("worker", parents=[parent], help="子进程模式：stdin 收 JSON 命令，stdout 回 @@EVT 事件")
    _add_target_args(worker)
    _add_dwell_args(worker)
    _add_answer_args(worker)
    _add_multi_args(worker)

    accounts_cmd = sub.add_parser("accounts", parents=[parent], help="管理多账号清单（list/add/remove/rename/concurrency）")
    accounts_cmd.add_argument("action", choices=("list", "add", "remove", "rename", "concurrency"))
    accounts_cmd.add_argument("value", nargs="?", default="", help="账号名 / 新名字 / 并发数")
    accounts_cmd.add_argument("--url", default="", help="该账号专用的课页地址（可空）")
    accounts_cmd.add_argument("--units", default="", help="该账号专用的单元范围（可空）")
    accounts_cmd.add_argument("--new-name", default="", help="rename 时的新名字")
    accounts_cmd.add_argument("--concurrency", type=int, default=None)

    selftest = sub.add_parser("selftest", parents=[parent], help="用仓库内置的本地假站点跑一遍端到端")
    selftest.add_argument("--seconds", type=float, default=6.0, help="每个节点挂多久（测试用，可以很小）")

    ctrl = sub.add_parser(
        "control",
        parents=[parent],
        help="给正在跑的任务发指令：next / next_section / next_unit / stop",
    )
    ctrl.add_argument("action", choices=("next", "next_section", "next_unit", "stop"))

    return parser


def _global_parent() -> argparse.ArgumentParser:
    """子命令也能用的全局参数；默认值用 SUPPRESS，避免覆盖顶层已解析的值。"""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--config", default=argparse.SUPPRESS)
    parent.add_argument("--profile-dir", default=argparse.SUPPRESS)
    parent.add_argument("--log-dir", default=argparse.SUPPRESS)
    parent.add_argument("--state-dir", default=argparse.SUPPRESS)
    parent.add_argument("--headless", action="store_true", default=argparse.SUPPRESS)
    parent.add_argument("--channel", default=argparse.SUPPRESS)
    parent.add_argument("--debug", action="store_true", default=argparse.SUPPRESS)
    parent.add_argument("--json-events", action="store_true", default=argparse.SUPPRESS)
    return parent


def _add_target_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--url", default="", help="课页 URL（默认用内置的那门课）")
    p.add_argument("--book", default="", help="我的课程里选第几本 / 书名子串；留空 = 用 --url")
    p.add_argument("--units", default="all", help='单元：all / 1 / 1,3 / 2-4')
    p.add_argument("--sections", default="all", help="单元内小节过滤，写法同 units")
    p.add_argument("--start", default="", help="从第几个节点开始：序号或标题子串")
    p.add_argument("--only-unfinished", action="store_true")
    p.add_argument('--only-required', action='store_true', help='只学习官网标记必修的具体内容；无法读取标记时停止')
    p.add_argument('--time-only', action='store_true', help='只学时长，不答题不提交；已完成内容继续停留，到达总时长才结束')
    p.add_argument("--max-nodes", type=int, default=0)
    p.add_argument("--no-wait-login", action="store_true", help="不等登录（已经登录过时用）")
    p.add_argument("--order", choices=("linear", "rotate"), default="linear",
                   help="linear 顺序跑；rotate 每个单元挂一会儿就换下一个单元")
    p.add_argument("--rotate-minutes", type=float, default=None,
                   help="rotate 模式下单个单元最多待几分钟（默认 25，别超过平台 30 分钟提醒）")


def _add_dwell_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--seconds", type=float, default=300.0, help="每个节点挂多少秒（默认 300）")
    p.add_argument("--minutes", type=float, default=120.0, help="本次总共挂多少分钟（默认 120）")
    p.add_argument("--poll-seconds", type=float, default=2.0)
    p.add_argument("--keep-alive-seconds", type=float, default=20.0)
    p.add_argument("--rate", type=float, default=1.0, help="视频倍速 0.5–16")
    p.add_argument("--no-mute", action="store_true")
    p.add_argument("--seek-end", action="store_true", help="视频直接拖到片尾（秒过）")
    p.add_argument("--no-advance-when-done", action="store_true")


def _add_answer_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--answer-mode", choices=ANSWER_MODES, default="off")
    p.add_argument("--submit", action="store_true", help="真的点「提交」（默认只填不交）")
    p.add_argument("--open-id", default="")
    p.add_argument("--llm-base-url", default="")
    p.add_argument("--llm-model", default="")
    p.add_argument("--llm-key", default="", help="也可用环境变量 UNIPUS_LLM_KEY")


def _add_multi_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--accounts", default="", help="多账号：逗号分隔的账号名（在 accounts.json 里）")
    p.add_argument("--all-accounts", action="store_true", help="多账号：跑 accounts.json 里全部启用的账号")
    p.add_argument("--concurrency", type=int, default=None, help="同时开几个浏览器（默认取 accounts.json 的值，最大 6）")


def build_config(args: argparse.Namespace) -> AppConfig:
    config_path = getattr(args, "config", "")
    base = AppConfig.load(config_path) if config_path else AppConfig()

    if getattr(args, "url", ""):
        base.target.url = args.url
    if getattr(args, "book", ""):
        base.target.book = args.book
    if getattr(args, "units", "all") != "all":
        base.target.units = args.units
    if getattr(args, "sections", "all") != "all":
        base.target.sections = args.sections
    if getattr(args, "start", ""):
        base.target.start = args.start
    if getattr(args, "only_unfinished", False):
        base.target.only_unfinished = True
    if getattr(args, 'only_required', False):
        base.target.only_required = True
    if getattr(args, 'time_only', False):
        base.target.time_only = True
    if getattr(args, "max_nodes", 0):
        base.target.max_nodes = args.max_nodes
    if getattr(args, "no_wait_login", False):
        base.target.skip_login_wait = True
    if getattr(args, "order", "linear") == "rotate":
        base.target.order = "rotate"
    if getattr(args, "rotate_minutes", None) is not None:
        base.target.rotate_minutes = args.rotate_minutes
        if base.target.order == "linear" and args.rotate_minutes > 0:
            base.target.order = "rotate"

    if getattr(args, "seconds", None) is not None:
        base.dwell.seconds = args.seconds
    if getattr(args, "minutes", None) is not None:
        base.dwell.minutes = args.minutes
    if getattr(args, "poll_seconds", None) is not None:
        base.dwell.poll_seconds = args.poll_seconds
    if getattr(args, "keep_alive_seconds", None) is not None:
        base.dwell.keep_alive_seconds = args.keep_alive_seconds
    if getattr(args, "rate", None) is not None:
        base.dwell.rate = args.rate
    if getattr(args, "no_mute", False):
        base.dwell.mute = False
    if getattr(args, "seek_end", False):
        base.dwell.seek_end = True
    if getattr(args, "no_advance_when_done", False):
        base.dwell.advance_when_done = False

    if getattr(args, "answer_mode", ""):
        base.answer.mode = args.answer_mode
    if getattr(args, "submit", False):
        base.answer.submit = True
    if getattr(args, "open_id", ""):
        base.answer.open_id = args.open_id
    if getattr(args, "llm_base_url", ""):
        base.answer.llm_base_url = args.llm_base_url
    if getattr(args, "llm_model", ""):
        base.answer.llm_model = args.llm_model
    if getattr(args, "llm_key", ""):
        base.answer.llm_api_key = args.llm_key

    base.browser.profile_dir = getattr(args, "profile_dir", base.browser.profile_dir)
    if getattr(args, "headless", False):
        base.browser.headless = True
    if getattr(args, "channel", ""):
        base.browser.channel = args.channel
    base.log_dir = getattr(args, "log_dir", "") or _default_dir("logs", base.log_dir)
    base.state_dir = getattr(args, "state_dir", "") or _default_dir("state", base.state_dir)
    if getattr(args, "debug", False):
        base.debug = True
    if base.target.time_only:
        base.answer.mode = 'off'
        base.answer.submit = False
        base.dwell.advance_when_done = False
    return base


def _default_dir(name: str, fallback: str) -> str:
    """默认目录：如果当前目录有 unipus-data/（CxSign 集成场景），就用它下面的。

    这样在项目根目录敲 `python -m unipus_guard.cli accounts list`，
    读到的和界面用的是同一份数据，而不是在根目录另起一份 state/。
    """
    from pathlib import Path as _Path

    candidate = _Path("unipus-data")
    if candidate.is_dir():
        return str(candidate / name)
    return fallback


# --------------------------------------------------------------------- 子命令


def cmd_guard(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .accounts import AccountStore
    from .events import EventBus
    from .multi import MultiRunner
    from .runner import Runner

    errors = cfg.validate()
    if errors:
        print("配置有问题：\n- " + "\n- ".join(errors), file=sys.stderr)
        return 2
    bus = EventBus(stdout=sys.stdout if getattr(args, "json_events", False) else None)

    store = AccountStore.load(cfg.state_dir)
    wanted = [n.strip() for n in str(getattr(args, "accounts", "") or "").split(",") if n.strip()]
    multi = bool(wanted) or bool(getattr(args, "all_accounts", False))
    if multi:
        if getattr(args, "all_accounts", False):
            selected = store.enabled_accounts()
        else:
            selected = [a for a in store.accounts if a.name in wanted]
            missing = [n for n in wanted if all(a.name != n for a in store.accounts)]
            if missing:
                print(f"accounts.json 里没有这些账号：{', '.join(missing)}；用 `accounts add` 先加。", file=sys.stderr)
                if not selected:
                    return 2
        concurrency = getattr(args, "concurrency", None) or store.concurrency
        print(f"多账号：{len(selected)} 个（{'、'.join(a.name for a in selected)}），并发 {concurrency}")
        summary = MultiRunner(cfg, selected, concurrency, bus).run()
        for item in summary["accounts"]:
            print(f"  {item['account']}：{item['status']}，跑了 {item['attempted']} 个节点"
                  f"（完成 {item['done']}），{item['seconds']:.0f}s"
                  + (f"，错误：{item['error']}" if item.get("error") else ""))
        print(f"总用时 {summary['elapsed'] / 60:.1f} 分钟。各账号明细在各自 state/results.json")
        return 0

    runner = Runner(cfg, bus)
    summary = runner.run()
    print(
        f"结束：跑了 {summary['attempted']} 个节点，判定完成 {summary['done']} 个，"
        f"用时 {summary['elapsed'] / 60:.1f} 分钟。明细见 {Path(cfg.state_dir) / 'results.json'}"
    )
    return 0


def cmd_accounts(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .accounts import AccountStore

    store = AccountStore.load(cfg.state_dir)
    action = args.action
    if action == "list":
        print(f"并发：{store.concurrency}　账号 {len(store.accounts)} 个")
        for account in store.accounts:
            flags = []
            if account.legacy:
                flags.append("老目录")
            if not account.enabled:
                flags.append("已停用")
            if account.url:
                flags.append(f"url={account.url[:40]}")
            if account.units:
                flags.append(f"units={account.units}")
            print(f"  - {account.name}（{account.slug}）" + ("  " + " ".join(flags) if flags else ""))
        print(f"清单文件：{store.path}")
        return 0
    if action == "add":
        try:
            account = store.add(args.value, url=args.url, units=args.units)
        except ValueError as exc:
            print(f"添加失败：{exc}", file=sys.stderr)
            return 2
        print(f"已添加账号「{account.name}」（目录 unipus-data/accounts/{account.slug}/）")
        print("接下来单独登录一次：guard --accounts " + account.name + "  （第一次会打开登录窗口）")
        return 0
    if action == "remove":
        print("已删除" if store.remove(args.value) else "没找到这个账号")
        return 0
    if action == "rename":
        new_name = args.new_name or args.value
        if not new_name:
            print("用法：accounts rename 旧名 --new-name 新名", file=sys.stderr)
            return 2
        ok = store.rename(args.value, new_name)
        print("已改名" if ok else "改名失败（重名或不存在）")
        return 0
    if action == "concurrency":
        try:
            store.concurrency = max(1, min(6, int(args.value or args.concurrency or 2)))
        except (TypeError, ValueError):
            print("并发数必须是 1-6 的整数", file=sys.stderr)
            return 2
        store.save()
        print(f"并发已设为 {store.concurrency}")
        return 0
    return 0


def cmd_login(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .accounts import AccountStore, config_for
    from .outline import extract_outline
    from .session import describe, open_course

    # 多账号批量登录：一个号一个窗口，按顺序来（避免多开互相抢焦点）
    wanted = [n.strip() for n in str(getattr(args, "accounts", "") or "").split(",") if n.strip()]
    if wanted or getattr(args, "all_accounts", False):
        store = AccountStore.load(cfg.state_dir)
        targets = store.enabled_accounts() if getattr(args, "all_accounts", False) else [
            a for a in store.accounts if a.name in wanted
        ]
        if not targets:
            print("accounts.json 里没有这些账号，先用 `accounts add` 添加。", file=sys.stderr)
            return 2
        results: list[tuple[str, bool]] = []
        for account in targets:
            print(f"\n=== 账号：{account.name} ===")
            sub_cfg = config_for(account, cfg)
            logger = configure_logging(sub_cfg.log_dir, name="unipus_guard")
            session = open_course(sub_cfg, logger, timeout=args.login_timeout)
            try:
                print(f"页面状态：{session.state}｜{session.info.get('title') or '(无标题)'}")
                print(describe(session))
                results.append((account.name, session.ok))
            finally:
                session.close()
        print("\n=== 登录结果 ===")
        for name, ok in results:
            print(f"  {name}：{'已登录' if ok else '未登录'}")
        return 0 if all(ok for _, ok in results) else 1

    logger = configure_logging(cfg.log_dir, name="unipus_guard")
    print("正在打开课页……如果弹出登录页，请在浏览器窗口里登录。")
    session = open_course(cfg, logger, timeout=args.login_timeout)
    page = session.page
    try:
        print(f"页面状态：{session.state}｜{session.info.get('title') or '(无标题)'}")
        print(f"当前地址：{page.url}")
        if not session.ok:
            print(describe(session))
            print("（登录态会在下次成功进入课页时自动保存到 state/cookies.json）")
            return 1

        outline = extract_outline(page)
        if not outline.nodes:
            # 登录后常见情况：被送到「我的课程」或首页，而不是课页。回课页再等一次。
            print("当前页没有课程目录（可能被重定向到了首页），回课页再等一次……")
            session = open_course(cfg, logger, timeout=min(300.0, args.login_timeout))
            page = session.page
            if session.ok:
                outline = extract_outline(page)
        units = [f"{i}. {t}" for i, t in outline.units]
        print(f"目录：{len(outline.units)} 个单元 / {len(outline.nodes)} 个节点")
        for line in units[:12]:
            print("  " + line)
        for node in outline.nodes[:8]:
            flag = "（已完成）" if node.done else ("（锁定）" if node.locked else "")
            print(f"  - {node.path}{flag}")

        payload = {
            "url": page.url,
            "title": session.info.get("title"),
            "ready": True,
            "outline": outline.to_dict(),
        }
        out = Path(cfg.state_dir) / "login.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n登录态已保存（浏览器目录：{Path(cfg.browser.profile_dir).resolve()}）")
        print(f"Cookie 备份：{Path(cfg.state_dir) / 'cookies.json'}")
        print(f"页面结构已写入 {out}")
        print("下一步可以直接跑：python -m unipus_guard.cli guard --seconds 300 --minutes 120")
        if args.hold > 0:
            page.wait_for_timeout(int(args.hold * 1000))
        return 0
    finally:
        session.close()


def cmd_control(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .control import send

    path = send(cfg.state_dir, args.action)
    print(f"已发送指令「{args.action}」：{path}")
    print("（任务需要在运行中才会读到；读一次就删）")
    return 0


def cmd_probe(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .answer.fill import QuestionFiller
    from .answer.unipus_api import extract_ids
    from .browser import goto, launch, wait_ready
    from .courses import CourseBook
    from .outline import click_node, extract_outline
    from .session import describe, open_course

    logger = configure_logging(cfg.log_dir, name="unipus_guard")
    timeout = 60.0 if getattr(args, "no_wait_login", False) else 300.0
    session = open_course(cfg, logger, timeout=timeout)
    page = session.page
    try:
        print(f"页面状态：{session.state}｜{session.info.get('title') or '(无标题)'}")
        if not session.ok:
            print(describe(session))
            return 1
        outline = extract_outline(page)

        node_spec = getattr(args, "node", "")
        if node_spec:
            target_node = next(
                (n for n in outline.nodes if node_spec.lower() in n.path.lower()),
                None,
            )
            if target_node is None:
                print(f"目录里没有匹配「{node_spec}」的节点")
            else:
                print(f"点进节点：{target_node.path}")
                nav_before = page.evaluate("() => document.querySelector('#root')?.innerText.length || 0")
                click_node(page, target_node)
                page.wait_for_timeout(3000)
                nav_after = page.evaluate("() => document.querySelector('#root')?.innerText.length || 0")
                print(f"  内容长度 {nav_before} → {nav_after}")

        layout = QuestionFiller(page, logger).detect()
        cid, tid = extract_ids(page.url)
        payload = {
            "url": page.url,
            "course_instance_id": cid,
            "task_id": tid,
            "outline": outline.to_dict(),
            "layout": {
                "kind": layout.kind,
                "groups": layout.groups,
                "group_sizes": layout.group_sizes,
                "inputs": layout.inputs,
                "textareas": layout.textareas,
                "has_submit": layout.has_submit,
                "has_next": layout.has_next,
                "text": layout.text[:600],
            },
        }
        if getattr(args, "try_answer", False):
            try:
                from .answer import AnswerEngine

                engine = AnswerEngine(page, cfg.answer, logger)
                result = engine._fetch_api()  # noqa: SLF001 - 诊断用
                payload["answer_api"] = {
                    "error": result.error,
                    "count": len(result.items),
                    "answers": [item.answers for item in result.items][:20],
                    "decrypted_head": result.decrypted[:600],
                }
            except Exception as exc:
                payload["answer_api"] = {"error": f"调用异常：{exc}"}
        out = Path(cfg.state_dir) / "probe.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in payload.items() if k != "outline"}, ensure_ascii=False, indent=2))
        print(f"\n目录：{len(outline.nodes)} 个节点，明细已写入 {out}")
        if cfg.target.book:
            courses = CourseBook(page, logger)
            cfg_path = courses.dump(cfg.state_dir)
            print(f"我的课程候选已写入 {cfg_path}")
        return 0
    finally:
        session.close()


def cmd_answer(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .answer import AnswerEngine
    from .browser import goto, launch, wait_ready

    logger = configure_logging(cfg.log_dir, name="unipus_guard")
    launched = launch(cfg.browser, logger)
    try:
        page = launched.page
        if not goto(page, cfg.target.url):
            print("进不去课页", file=sys.stderr)
            return 1
        state, info = wait_ready(page, timeout=300, logger=logger)
        if state != "ready":
            print(f"进不去课页（{state}）", file=sys.stderr)
            return 1
        engine = AnswerEngine(page, cfg.answer, logger)
        payload = engine._fetch_api()  # noqa: SLF001 - 诊断用，故意直接调内部
        print(
            json.dumps(
                {
                    "course_instance_id": payload.course_instance_id,
                    "task_id": payload.task_id,
                    "error": payload.error,
                    "count": len(payload.items),
                    "answers": [item.answers for item in payload.items][:20],
                    "decrypted_head": payload.decrypted[:400],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if payload.items else 1
    finally:
        launched.close()


def cmd_worker(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .worker import serve

    return serve(cfg)


def cmd_selftest(cfg: AppConfig, args: argparse.Namespace) -> int:
    from .selftest import run_selftest

    return run_selftest(seconds=args.seconds)


def main(argv: list[str] | None = None) -> int:
    from .console import ensure_utf8_console

    ensure_utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        args.command = "guard"
        defaults = {
            "url": "",
            "book": "",
            "units": "all",
            "sections": "all",
            "start": "",
            "only_unfinished": False,
            "max_nodes": 0,
            "seconds": None,
            "minutes": None,
            "poll_seconds": None,
            "keep_alive_seconds": None,
            "rate": None,
            "no_mute": False,
            "seek_end": False,
            "no_advance_when_done": False,
            "answer_mode": "",
            "submit": False,
            "open_id": "",
            "llm_base_url": "",
            "llm_model": "",
            "llm_key": "",
        }
        for key, value in defaults.items():
            if not hasattr(args, key):
                setattr(args, key, value)

    cfg = build_config(args)
    if getattr(args, "button_text", ""):
        cfg.button_texts = [args.button_text] + [t for t in cfg.button_texts if t != args.button_text]

    handlers = {
        "guard": cmd_guard,
        "login": cmd_login,
        "control": cmd_control,
        "accounts": cmd_accounts,
        "probe": cmd_probe,
        "answer": cmd_answer,
        "worker": cmd_worker,
        "selftest": cmd_selftest,
    }
    return handlers[args.command](cfg, args)


if __name__ == "__main__":
    raise SystemExit(main())
