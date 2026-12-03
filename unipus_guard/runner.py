"""全流程编排（状态机 + 断点 + 结果汇总）。

状态：idle → starting → browser → waiting_login → loading_course → planning → running → done
任何一步出异常都进 error，但**已经把哪个节点跑完写进 checkpoint**，
下次启动接着跑，不会把两小时的进度丢掉。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from urllib.parse import urlsplit
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from .answer import AnswerEngine
from .browser import Launched, goto, launch, wait_for_login, wait_ready
from .config import AppConfig, atomic_write_json, read_json
from .control import ControlChannel
from .cookies import restore_cookies, save_cookies
from .courses import CourseBook
from .dwell import Dweller
from .events import EventBus
from .logging_setup import configure_logging
from .navigator import Navigator, build_plan, next_section_index, next_unit_index
from .outline import Outline, extract_outline
from .player import PlayerGuard
from .timing import StudyTiming
from .popups import PopupGuard, attach_native_dialog_handler


@dataclass
class NodeResult:
    index: int
    path: str
    seconds: float
    done: bool
    reason: str
    answered: int = 0
    submitted: bool = False
    notes: list[str] = field(default_factory=list)
    timing_flushed: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Runner:
    def __init__(
        self,
        cfg: AppConfig,
        bus: EventBus | None = None,
        logger: logging.Logger | None = None,
        stop_event: Any | None = None,
    ):
        self.cfg = cfg
        self.stop_event = stop_event
        self.bus = bus or EventBus()
        self.logger = logger or configure_logging(cfg.log_dir, level=logging.DEBUG if cfg.debug else logging.INFO)
        self.state_dir = Path(cfg.state_dir)
        self.checkpoint_path = self.state_dir / "checkpoint.json"
        self.results: list[NodeResult] = []
        self.launched: Launched | None = None
        self._deadline: float | None = None
        self.timing = None

    # ------------------------------------------------------------------ 主流程
    def run(self) -> dict[str, Any]:
        started = time.time()
        self.bus.subscribe(self._log_event)
        self.bus.set_state("starting")
        try:
            self._deadline = started + self.cfg.dwell.minutes * 60
            if self.stop_event is not None and self.stop_event.is_set():
                self.logger.info("启动前已收到停止指令，直接退出")
                self.bus.set_state("done", cancelled=True)
                return self._summary(started)
            self.launched = launch(self.cfg.browser, self.logger)
            self.bus.set_state("browser")
            page = self.launched.page
            restore_cookies(page.context, self.state_dir, self.logger)
            attach_native_dialog_handler(page, self.logger)

            popups = PopupGuard(self.cfg.button_texts, self.logger, self.bus)
            player = PlayerGuard(self.logger, self.bus)
            if not self._enter_course(page):
                raise RuntimeError("未能打开所选课程，请重新登录、刷新课程或粘贴课程链接后重试。")

            page = self._course_page
            self.timing = StudyTiming(page, self.logger, self.bus)
            nav = Navigator(page, self.logger)
            attach_native_dialog_handler(page, self.logger)

            self.bus.set_state("loading_course", url=page.url)
            outline = self._wait_outline(nav)
            if not outline:
                raise RuntimeError("页面里读不到课程目录（结构可能变了，用 probe 子命令导出看一下）")

            self.bus.set_state("planning")
            plan = build_plan(outline, self.cfg.target)
            self.logger.info("计划：%s", plan.describe())
            self.bus.emit("outline", plan=[n.to_dict() for n in plan.nodes], note=plan.describe())
            if not plan:
                self.logger.warning("没有要跑的节点：%s", "；".join(plan.notes) or "请检查 units/start 参数")
                self.bus.set_state("done", nodes=0)
                return self._summary(started)

            atomic_write_json(self.state_dir / "plan.json", [n.to_dict() for n in plan.nodes])
            completed = self._load_checkpoint(plan)

            self.bus.set_state("running", nodes=len(plan), completed=len(completed))
            self._run_nodes(page, nav, popups, player, plan, completed)
            self.bus.set_state("done", nodes=len(self.results))
        except KeyboardInterrupt:
            self.logger.warning("用户中断（Ctrl+C）")
            self.bus.set_state("stopping")
        except Exception as exc:
            self.logger.error("运行失败：%s", exc, exc_info=self.cfg.debug)
            self.bus.set_state("error", error=str(exc))
        finally:
            if self.timing is not None:
                self.timing.flush()
            if self.launched is not None:
                try:
                    self.launched.close()
                except Exception:
                    pass
        return self._summary(started)

    # ------------------------------------------------------------------ 节点循环
    def _run_nodes(self, page, nav: Navigator, popups: PopupGuard, player: PlayerGuard, plan, completed: set[str]) -> None:
        if self.timing is None:
            self.timing = StudyTiming(page, self.logger, self.bus)
        engine = (AnswerEngine(page, self.cfg.answer, self.logger, self.bus)
                  if not self.cfg.target.time_only and self.cfg.answer.mode != 'off' else None)
        control = ControlChannel(self.state_dir, self.logger)
        control.clear()  # 上一轮遗留的指令作废
        nodes = plan.nodes
        current = nav.current_active_title()
        index = 0
        current_unit = nodes[0].unit_idx if nodes else 0
        unit_started = time.time()
        rotate_seconds = max(0.0, self.cfg.target.rotate_minutes) * 60
        visited = 0
        max_nodes = self.cfg.target.max_nodes
        round_entered = False
        last_studied_key = None

        while nodes:
            if max_nodes and visited >= max_nodes:
                self.logger.info("已跑满 %d 个节点，收工", max_nodes)
                break
            if self.stop_event is not None and self.stop_event.is_set():
                self.logger.info("收到停止命令，收工")
                break
            if self._deadline is not None and time.time() >= self._deadline:
                self.logger.info("到达总时长预算，收工")
                break
            if index >= len(nodes):
                if not self.cfg.target.time_only or not round_entered or self._deadline is None:
                    break
                index = 0
                round_entered = False
                self.logger.info('必修内容已轮转一遍，继续学习至设定总时长。')

            node = nodes[index]
            if self.cfg.target.only_required and (node.required is not True or not node.leaf_id):
                raise RuntimeError('当前任务缺少可验证的必修内容标记，已停止。')
            if node.unit_idx != current_unit:
                current_unit = node.unit_idx
                unit_started = time.time()

            self.bus.emit("node_start", index=index + 1, total=len(nodes), title=node.path)
            if (not self.cfg.target.time_only and node.title == current and node.done
                    and (not node.leaf_id or self.cfg.target.only_unfinished)):
                self.logger.info("跳过（已完成）：%s", node.path)
                index += 1
                continue
            if not self.cfg.target.time_only and node.key in completed and not self.cfg.target.only_unfinished:
                self.logger.info("跳过（断点记录里已完成）：%s", node.path)
                index += 1
                continue

            if (self.cfg.target.time_only and self.timing.required
                    and node.key == last_studied_key):
                # 同一课项的上一会话已正常结束，原地菜单点击不会重启官网计时。
                self.logger.info('重新打开当前课项，等待新的官网计时会话。')
                page.reload(wait_until='domcontentloaded', timeout=30000)
                if not self._wait_outline(nav):
                    if self.stop_event is not None and self.stop_event.is_set():
                        break
                    raise RuntimeError('重新打开课项后无法读取目录，已停止本次学习。')
            entered = node.title == current and not node.leaf_id
            if not entered:
                entered = nav.open(node)
            if not entered and not self.cfg.target.only_required:
                # 目录点不动时（节点被模板替换/在 iframe 里），退一步用页面自带的"下一节"
                before = nav.content_signature()
                hit = nav.click_next()
                if hit and nav.wait_content_change(before, timeout=20):
                    entered = True
                    self.logger.info("用页面按钮「%s」前进到下一节", hit)
            if not entered:
                self.logger.warning("进不去，跳过：%s", node.path)
                self.results.append(NodeResult(index + 1, node.path, 0.0, False, "进入失败"))
                index += 1
                continue

            round_entered = True
            node_guard = (lambda node=node: nav.is_current_required(node)) if self.cfg.target.only_required else None
            def check_current():
                if node_guard is not None and not node_guard():
                    raise RuntimeError('页面已离开当前必修内容，或官网必修标记已改变，已停止本次任务。')

            check_current()
            popups.sweep([page])
            check_current()
            if self.timing.required and not self.timing.wait_started(stop_event=self.stop_event):
                break
            check_current()

            if engine is not None:
                engine.node_guard = node_guard
                solved = engine.solve()
                self.logger.info(
                    "答题：填 %d 个、提交=%s、来源=%s%s",
                    solved.filled,
                    solved.submitted,
                    solved.source or "-",
                    "；" + "；".join(solved.notes) if solved.notes else "",
                )
                self.bus.emit('answer_summary', **solved.as_dict())
            else:
                solved = None

            check_current()
            dwell_cfg = self.cfg.dwell
            if self.cfg.target.time_only:
                dwell_cfg = replace(dwell_cfg, advance_when_done=False)
                # 只有一个可用课项时保持同一个官网计时会话，直到本次预算结束。
                if len(nodes) == 1 and self._deadline is not None:
                    dwell_cfg = replace(dwell_cfg, seconds=max(0, self._deadline - time.time()))
            dweller = Dweller(
                page,
                dwell_cfg,
                popups,
                player,
                self.logger,
                self.bus,
                deadline=self._deadline,
                stop_event=self.stop_event,
                timing=self.timing,
                node_guard=node_guard,
            )
            result = dweller.run(
                done_probe=lambda: nav.node_done(node),
                advance_now=lambda: self._poll_control(control),
            )
            cmd = self._pending_cmd
            self._pending_cmd = ""
            timing_flushed = self.timing.flush()
            done = nav.node_done(node)
            self.results.append(
                NodeResult(
                    index=index + 1,
                    path=node.path,
                    seconds=round(result.seconds, 1),
                    done=done,
                    reason=result.reason,
                    answered=solved.filled if solved else 0,
                    submitted=solved.submitted if solved else False,
                    notes=solved.notes if solved else [],
                    timing_flushed=timing_flushed if self.timing.required else None,
                )
            )
            if result.seconds >= 5 and (not self.timing.required or timing_flushed):
                self._save_checkpoint(node.key)
            self.bus.emit(
                "node_done",
                index=index + 1,
                title=node.path,
                seconds=round(result.seconds, 1),
                done=done,
                reason=result.reason,
            )
            self.logger.info(
                "处理 %s：%s，本地停留 %d 秒，节点%s",
                node.path,
                result.reason,
                int(result.seconds),
                "已判定完成" if done else "未判定完成",
            )
            if self.timing.required and not timing_flushed:
                raise RuntimeError('未收到平台计时会话结束确认，已停止，未将该节点写入断点；请在 U校园学习记录中核对。')
            last_studied_key = node.key
            current = nav.current_active_title()
            visited += 1

            # ---------------- 下一步去哪 ----------------
            if cmd == "stop":
                if self.stop_event is not None:
                    self.stop_event.set()
                break
            if cmd == "next_unit":
                target = next_unit_index(nodes, index)
                if target >= 0:
                    self.logger.info("按指令换单元 → %s", nodes[target].path)
                    index = target
                    continue
            if cmd == "next_section":
                target = next_section_index(nodes, index)
                if target >= 0:
                    self.logger.info("按指令换小节 → %s", nodes[target].path)
                    index = target
                    continue
            if rotate_seconds > 0 and time.time() - unit_started >= rotate_seconds:
                target = next_unit_index(nodes, index)
                if target >= 0:
                    self.logger.info(
                        "本单元已挂 %.0f 分钟，自动换单元 → %s",
                        (time.time() - unit_started) / 60,
                        nodes[target].path,
                    )
                    index = target
                    continue
            index += 1

    # ------------------------------------------------------------------ 控制通道
    _pending_cmd: str = ""

    def _poll_control(self, control: "ControlChannel") -> bool:
        """挂机循环里轮询控制文件；有换节/停止指令就立刻结束当前节点。"""
        cmd = control.poll()
        if not cmd:
            return False
        self._pending_cmd = cmd
        if cmd == "stop" and self.stop_event is not None:
            self.stop_event.set()
        return True

    # ------------------------------------------------------------------ 进课程
    def _enter_course(self, page) -> bool:
        target = self.cfg.target
        self._course_page = page
        clicked_url = ""
        if target.book and target.course_page:
            self.bus.set_state("waiting_login", url=target.course_page)
            if not goto(page, target.course_page, timeout=20000):
                self.logger.error("打开「我的课程」失败，请检查网络后刷新课程")
                return False
            elif not wait_for_login(page, (urlsplit(target.course_page).hostname or "ucloud.unipus.cn",),
                                    timeout=target.login_timeout, logger=self.logger, stop_event=self.stop_event):
                return False
            book = CourseBook(page, self.logger)
            courses = book.wait_courses(stop_event=self.stop_event)
            if courses:
                self.logger.info("我的课程：%s", "；".join(f"{c.index + 1}.{c.title[:24]}" for c in courses[:8]))
                book.dump(self.state_dir)
                picked = book.pick(target.book)
                if picked is None:
                    self.logger.error("没有匹配的课程：%s，请刷新课程或粘贴课程链接", target.book)
                    return False
                existing_pages = {id(p) for p in page.context.pages if p is not page}
                if book.click(picked):
                    # 有的课程在新标签页打开，有的先进入详情页再点“开始学习”。
                    deadline = time.monotonic() + 25
                    entered_pages = set()
                    course_host = urlsplit(target.url).hostname
                    while time.monotonic() < deadline:
                        if self.stop_event is not None and self.stop_event.is_set():
                            return False
                        pages = [p for p in page.context.pages if not p.is_closed() and id(p) not in existing_pages]
                        for candidate in reversed(pages):
                            host = urlsplit(candidate.url).hostname
                            if host == 'ucontent.unipus.cn' or (
                                    host == course_host and '/courseware/' in candidate.url):
                                page = self._course_page = candidate
                                clicked_url = candidate.url
                                break
                            if id(candidate) not in entered_pages:
                                entered = CourseBook(candidate, self.logger).enter_course()
                                if entered:
                                    entered_pages.add(id(candidate))
                        if clicked_url:
                            break
                        page.wait_for_timeout(500)
            else:
                self.logger.error("「我的课程」页没读到课程，请刷新课程或粘贴课程链接")
                book.dump(self.state_dir)
                return False

            if not clicked_url:
                self.logger.error("所选课程未能打开，请刷新课程或粘贴课程链接")
                return False

        # 选课后只使用这门课程；未指定书名时直接使用显式 URL。
        if clicked_url:
            self.bus.set_state("loading_course", url=clicked_url)
        else:
            self.bus.set_state("loading_course", url=target.url)
            if not goto(page, target.url, timeout=20000):
                self.logger.error("打开课页失败：%s", target.url)
                return False

        if not target.skip_login_wait:
            state, info = wait_ready(
                page, timeout=target.login_timeout, logger=self.logger, stop_event=self.stop_event
            )
            if state == "stopped":
                self.logger.info("等待登录时收到停止指令，收工")
                return False
            if state == "needs_login":
                self.logger.warning("仍然是登录页，等不到登录完成")
                return False
            if state != "ready":
                self.logger.error("等了 %.0f 秒页面还没加载出来（当前：%s）", target.login_timeout, info.get("url"))
                return False
            self.logger.info("页面就绪：目录节点 %s 个，标题「%s」", info.get("nodes"), info.get("title"))
            save_cookies(page.context, self.state_dir, self.logger)
        try:
            page.bring_to_front()
        except Exception:
            pass
        return True

    # ------------------------------------------------------------------ 目录
    def _wait_outline(self, nav: Navigator, attempts: int = 10) -> Outline:
        if self.cfg.target.only_required:
            from .requirements import extract_required_outline
            return extract_required_outline(nav.page,stop_event=self.stop_event,target=self.cfg.target)
        for attempt in range(attempts):
            if self.stop_event is not None and self.stop_event.is_set():
                return Outline()
            outline = extract_outline(nav.page)
            if outline:
                self.logger.info(
                    "读到目录：%d 个单元 / %d 个节点（来源 %s）",
                    len(outline.units),
                    len(outline.nodes),
                    outline.source,
                )
                return outline
            nav.page.wait_for_timeout(1500)
            self.logger.debug("目录还没出来（第 %d 次）", attempt + 1)
        return Outline()

    # ------------------------------------------------------------------ 断点
    def _plan_hash(self, plan) -> str:
        raw = "|".join(n.key for n in plan.nodes).encode()
        return hashlib.sha256(raw).hexdigest()[:16]

    def _load_checkpoint(self, plan) -> set[str]:
        self._current_plan_hash = self._plan_hash(plan)
        if self.cfg.target.time_only:
            self.logger.info('只学时长：保留旧断点，已完成课项仍继续学习。')
            return set()
        if self.cfg.target.start:
            # 明确指定了起点，就不要被断点记录挡住
            self.logger.info("指定了起点，忽略断点记录")
            return set()
        data = read_json(self.checkpoint_path, {}) or {}
        if (self.timing is not None and self.timing.required
                and data.get('timing_protocol') != 'official-sdk-stop-v1'):
            self.logger.info('旧断点未验证平台计时，本轮重新核对这些节点，旧记录仍保留。')
            return set()
        if data.get("plan_hash") != self._current_plan_hash:
            if data.get("completed"):
                self.logger.info("计划变了，旧断点记录不再复用")
            atomic_write_json(
                self.checkpoint_path,
                {"plan_hash": self._current_plan_hash, "completed": [], "updated": time.time()},
            )
            return set()
        keys = data.get("completed") or []
        if keys:
            self.logger.info("断点续跑：已完成 %d 个节点", len(keys))
        return set(keys)

    def _save_checkpoint(self, key: str) -> None:
        if self.cfg.target.time_only:
            return
        data = read_json(self.checkpoint_path, {}) or {}
        if self.timing is not None and self.timing.required:
            if data.get('timing_protocol') != 'official-sdk-stop-v1':
                data['legacy_completed'] = data.get('completed') or []
                data['completed'] = []
            data['timing_protocol'] = 'official-sdk-stop-v1'
        keys = set(data.get("completed") or [])
        keys.add(key)
        data.update({"plan_hash": self._current_plan_hash, "completed": sorted(keys)})
        data["updated"] = time.time()
        atomic_write_json(self.checkpoint_path, data)

    _current_plan_hash: str = ""

    # ------------------------------------------------------------------ 汇总
    def _summary(self, started: float) -> dict[str, Any]:
        total = round(time.time() - started, 1)
        payload = {
            "elapsed": total,
            "nodes": [r.to_dict() for r in self.results],
            "done": sum(1 for r in self.results if r.done),
            "attempted": len(self.results),
        }
        atomic_write_json(self.state_dir / "results.json", payload)
        self.bus.emit("results", **payload)
        self.logger.info(
            "本次跑完 %d 个节点（判定完成 %d 个），用时 %.1f 分钟",
            payload["attempted"],
            payload["done"],
            total / 60,
        )
        return payload

    def _log_event(self, payload: dict[str, Any]) -> None:
        if payload.get("event") == "log":
            level = getattr(logging, str(payload.get("level", "info")).upper(), logging.INFO)
            self.logger.log(level, payload.get("message", ""))


def run(cfg: AppConfig) -> dict[str, Any]:
    return Runner(cfg).run()
