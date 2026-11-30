# U校园挂课（CxSign 新功能说明）

> **入口**：打开「学习通签到」→ 左侧导航 **U校园挂课**
> 桌面另有快捷方式 **`U校园挂课.lnk`**，直接落到这一页。
>
> **它干什么**：给 ucontent.unipus.cn 的课程（新视野/新应用等教材）自动挂学习时长、
> 点掉弹窗、按单元轮转、对"平台有答案"的题自动作答。支持多账号同时挂。
>
> **它不碰什么**：学习通签到、课程学习、地点、资料等既有功能，一行未改。

---

## 0. 速查

| 我想… | 怎么做 |
|---|---|
| 先能用起来 | 点账号卡上的「登录」→ 登完点「开始」（或「全部开始」） |
| 只挂某个单元 | 高级设置里「单元」填 `1`，或右键该账号单独设 |
| 半小时换个单元 | 高级里「每单元最多待」= 25（默认） |
| 只挂时长、不碰题 | 「答题」选 **不答题（只挂时长）** |
| 同一台电脑挂两个号 | 添加第二个账号 → 各自登录 → 并发 2 |
| 跑到一半想换单元 | 另开终端：`control next_unit` |
| 页面点不动了 | `probe` 导出结构，看 `unipus-data/state/probe.json` |

---

## 1. 文件在哪

### 代码（项目根目录）

| 文件 / 目录 | 作用 |
|---|---|
| `unipus_ui.py` | 「U校园挂课」页面（tkinter）。只做界面与调度，不做浏览器操作 |
| `unipus_guard/` | 挂课引擎（纯 Python，可脱离界面单独用），见第 8 节 |
| `desktop_ui.py` | 改了 4 处：导入、导航加一项、注册页面、支持 `--page` 启动参数 |
| `CxSign.spec` | 打包时带上 `unipus_guard` / `playwright` / `fixtures` |
| `requirements-unipus.txt` | 这一页额外依赖（`playwright>=1.44`） |
| `fixtures/` | 引擎离线自检用的假站点（不影响运行，打包时要带） |

`unipus_guard/` 里几个关键模块：

| 模块 | 职责 |
|---|---|
| `runner.py` | 单账号状态机：进课页 → 读目录 → 逐节点挂 → 断点/结果 |
| `multi.py` | 多账号并发编排（一个账号一个线程 + 一个浏览器） |
| `accounts.py` | 账号清单与「每账号独立目录」的映射 |
| `outline.py` / `navigator.py` | 目录解析、选单元、换节、判完成 |
| `popups.py` | 弹窗识别与点击（含危险框黑名单） |
| `player.py` | 视频守卫（暂停恢复 / 倍速 / 秒过） |
| `dwell.py` | 挂时长主循环（计时 + 活动模拟 + 巡检） |
| `answer/` | 答案接口（JWT + AES）、题型填充、大模型兜底 |
| `session.py` / `cookies.py` | 进课页统一流程 + 登录态持久化 |
| `control.py` | 运行中指令信箱（换单元/停止） |
| `worker.py` | 子进程 JSON 行协议（给别的程序调用） |

### 运行数据（`unipus-data/`，可整个删掉重来）

```
unipus-data/
├─ accounts.json            账号清单：名字 / 专属 URL / 单元 / 并发数
├─ ui-config.json           界面参数（每节秒数、总时长、答题模式…）
├─ browser-profile/         「默认账号」的浏览器 profile（登录态在这里）
├─ state/
│  ├─ cookies.json          默认账号登录 Cookie 备份（含 TGC/sessionid/jwt）
│  ├─ checkpoint.json       断点：哪些节点跑过
│  ├─ results.json          本次结果：每个节点耗时、是否判定完成
│  ├─ login.json           最近一次登录时抓到的目录结构
│  └─ control.json          运行中指令（读一次即删）
├─ logs/unipus_guard.log    滚动日志（5MB×5，已脱敏）
└─ accounts/<slug>/         第 2、3… 个账号：各自的 browser-profile / state / logs
```

> 第一个账号标记为 `legacy`，沿用上面这套根目录路径——**升级前的登录态不会丢**。

---

## 2. 第一次使用

1. 打开「学习通签到」→ 左侧 **U校园挂课**；
2. 页面上一张卡片就是「默认账号」，点它右边的 **「登录」**：会弹出一个独立浏览器窗口；
3. 在窗口里登录（扫码/密码都行），进到课程页；
4. 卡片上的灰点变绿、显示 **已登录（N 条 Cookie）**，就可以点「开始」了。

> 没有卡片？点「+ 添加账号」先建一个，再点它的「登录」。

> U校园走 CAS 单点登录，进课页前会先跳 `sso.unipus.cn` 再跳回来，约 10 秒，
> 这段时间 **请不要关窗口**。登录态是会话 Cookie，程序会把它转成持久 Cookie 备份，
> 以后启动自动注入——不用每次重登。

依赖（换机器时各跑一次）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-unipus.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

---

## 3. 多账号（同时挂几个号）

一个账号 = **一套完全独立的运行环境**：独立浏览器 profile、独立 Cookie、独立日志与结果。
互不干扰，可以同时跑。

界面是**一账号一张卡片**，每张卡上三个按钮，互不影响：

- **「登录」**：只登录这个号（会单开一个浏览器窗口）；
- **「开始」**：只挂这个号；**「停止」**：只停这个号；
- 卡片显示状态点与实时进度，例如 `Unit 1 > Section A > Reading the text（3/16） · 本节剩 210s`；
- **右键卡片** → 设置这个号专属的「单元 / 课页」，或删除账号。

顶部按钮：**「全部开始」**（会跳过未登录的号并给出提示）、**「全部停止」**。
并发数在「高级设置」里（默认 2，最多 6）：超出的账号显示 **排队中**，前面的跑完自动接上。

日志行都带 `[账号名]` 前缀。

命令行等价：

```powershell
.\.venv\Scripts\python.exe -m unipus_guard.cli accounts list
.\.venv\Scripts\python.exe -m unipus_guard.cli accounts add 室友 --units 1,2
.\.venv\Scripts\python.exe -m unipus_guard.cli accounts concurrency 2

.\.venv\Scripts\python.exe -m unipus_guard.cli login --accounts 主号,室友
.\.venv\Scripts\python.exe -m unipus_guard.cli guard --all-accounts --concurrency 2 --answer-mode api
```

⚠️ 平台侧注意（不是软件限制）：
- **同一个账号不要开两个浏览器**，会被判多端同时学习；
- 同一 wifi / 同一 IP 并发建议 **≤ 2–3**，再多人容易触发风控；
- 想给某个号挂另一门课，右键该卡片填它自己的课页 URL 与单元（留空则跟随公共设置）。

---

## 4. 参数说明

常用参数只有三个（页面上一行就够）：

| 参数 | 含义 | 默认 |
|---|---|---|
| 每节挂 | 单个任务点待多少分钟 | 5 |
| 共挂 | 本次总预算（分钟），到点收工 | 120 |
| 答题 | 不答题 / 平台答案接口（默认）/ 接口+大模型兜底 / 只用大模型 | 平台答案接口 |
| 自动提交 | 勾选才会点「提交」 | 关（单元测试可能计次，先别勾） |

点「▼ 高级设置」才展开：

| 参数 | 含义 | 默认 |
|---|---|---|
| 每单元最多待（分钟，0=不换） | 一个单元挂够多久就换下一个 | 25（卡在平台 30 分钟提醒前） |
| 同时开几个浏览器 | 多账号并发上限 | 2（最多 6） |
| 视频倍速 | 有视频节点的播放倍速 0.5–4 | 1.0 |
| 单元 | `all` / `1` / `1,3` / `2-4` | all |
| 公共课页 URL | 留空 = 引擎内置那门《新视野（第四版）读写教程2》 | 空 |

参数对所有账号生效；账号自己设了 URL / 单元的，以账号为准。

---

## 5. 能力与真实边界（本机实测）

在《新视野大学英语（第四版）读写教程2》上跑出来的结果：

| 能力 | 实测情况 |
|---|---|
| **挂学习时长** | ✅ 6 个节点跨 4 个单元连续跑完；日志逐节点记录「挂了 N 秒」 |
| **点弹窗** | ✅ AntD 确认框、组件弹层、站内引导「我知道了」、进单元测试时的「本单元学习时间：无限制」都会点掉；**提交/交卷/删除类确认框永不点** |
| **换单元 / 换小节** | ✅ 到点自动换（默认 25 分钟）；也支持运行中手动 `next_unit / next_section / next` |
| **视频暂停恢复** | ✅ 三级降级：`video.play()` → 播放按钮 → 页面中心真点一下 |
| **防掉登录** | ✅ 会话 Cookie 转持久备份，重开浏览器自动注入 |
| **答题（Unit test）** | ✅ 15 道选择题 **填 15/15**，答案来自平台答案接口（非猜测） |
| **答题（无答案节点）** | ⚠️ 平台不公开答案 → **整页跳过，不乱填**；需要时可开大模型兜底 |
| **多账号并发** | ✅ 离线夹具双账号并发跑通（各自独立 profile/结果）；真号需各自登录 |
| **自动提交** | 默认关闭 |

### 为什么有的页不填？

答案接口是**按节点**给的，平台只对部分任务（如单元测试）公开答案；
选词填空、阅读问答、翻译这类节点，接口本身返回空。

工具还有两条硬规则，避免"填错比空着更糟"：

1. **答案条数 ≠ 题目数** → 整页不填；
2. **有一道题的选项匹配不上** → 整页不填（不会只填一半）。

日志里会写清楚原因，例如「答案 10 个 ≠ 题目 8 个，为避免填错整页跳过」。

---

## 6. 运行中控制（不用重启）

另开一个 PowerShell（项目根目录）：

```powershell
.\.venv\Scripts\python.exe -m unipus_guard.cli control next_unit      # 立刻换下一个单元
.\.venv\Scripts\python.exe -m unipus_guard.cli control next_section   # 换下一个小节
.\.venv\Scripts\python.exe -m unipus_guard.cli control next           # 只跳下一个节点
.\.venv\Scripts\python.exe -m unipus_guard.cli control stop           # 收工
```

原理：指令写进 `unipus-data/state/control.json`，运行中的任务每 0.5 秒轮询一次并删除；
**超过 2 分钟的旧指令会被忽略**，避免上一次会话的残留指令误触发。

---

## 7. 常见问题

**卡片一直显示「未登录」/ 登录后又变灰**
会话过期。点该账号卡片上的「登录」重登即可，Cookie 备份会自动更新。

**浏览器开着但页面不动**
多半在等 SSO 跳转（约 10 秒），或课程页加载慢。看
`unipus-data/logs/unipus_guard.log` 里是否出现「页面就绪：目录节点 N 个」。

**列表一直「排队中」**
并发数被占满（例如高级里设了 2 但有 3 个账号在跑）。前面跑完会自动接上；不想等就点该账号的「停止」。

**提示「答案 N 个 ≠ 题目 M 个，跳过」**
当前节点平台没公开答案，或答案属于别的任务。属预期行为。

**节点一直「未判定完成」**
平台的完成判定不只看时长（还要把内容看完/题做完）。只挂时长的话不影响，时长照涨。

**页面改版、点不动了**
跑一次 `probe`：

```powershell
.\.venv\Scripts\python.exe -m unipus_guard.cli probe --node "Unit test" --try-answer
```

产出 `unipus-data/state/probe.json`（目录树 + 接口 id + 题型 + 答案接口返回）。
目录类名集中在 `unipus_guard/outline.py` 顶部的 `EXTRACT_JS`，改一处即可。

**能打包成 CxSign.exe 吗**
`CxSign.spec` 已把 `unipus_guard` / `playwright` / `fixtures` 纳入。
注意 **浏览器本体不打进 exe**：目标机器执行一次 `playwright install chromium`，
或装过 Chrome/Edge（引擎会自动回退到本机浏览器）。

---

## 8. 程序接口（给二次开发 / 别的程序调用）

### 8.1 Python 直接调（单账号）

```python
from unipus_guard.config import AppConfig
from unipus_guard.runner import Runner

cfg = AppConfig()
cfg.target.units = "1"            # all / 1 / 1,3 / 2-4
cfg.dwell.seconds = 300           # 每节秒数
cfg.dwell.minutes = 120           # 总预算
cfg.target.rotate_minutes = 25    # 每单元最多待多久后换单元（0 = 不换）
cfg.answer.mode = "api"           # off / api / llm / api_then_llm
cfg.state_dir = "unipus-data/state"
cfg.log_dir = "unipus-data/logs"
cfg.browser.profile_dir = "unipus-data/browser-profile"

summary = Runner(cfg).run()       # {attempted, done, elapsed, nodes:[...]}
```

### 8.2 Python 直接调（多账号）

```python
from unipus_guard.accounts import AccountStore
from unipus_guard.multi import MultiRunner

store = AccountStore.load("unipus-data/state")   # 与界面同一个 accounts.json
summary = MultiRunner(cfg, store.enabled_accounts(), concurrency=2).run()
```

### 8.3 子进程 JSON 行协议

```powershell
.\.venv\Scripts\python.exe -m unipus_guard.cli worker
```

- **stdin**（一行一条）：`{"cmd":"run","config":{...}}`、`{"cmd":"run","accounts":["主号","室友"],"concurrency":2}`、
  `{"cmd":"stop"}`、`{"cmd":"probe"}`、`{"cmd":"quit"}`
- **stdout**（只有协议行）：

```
@@EVT {"event":"state","state":"running"}
@@EVT {"event":"account_start","account":"主号"}
@@EVT {"event":"node_done","account":"主号","title":"Unit 1 > ...","seconds":300}
@@EVT {"event":"results","attempted":6,"done":0}
@@EVT {"event":"multi_results","accounts":[{"account":"主号","status":"已完成",...}]}
```

- 人类可读日志走 stderr 与 `logs/`，不污染协议。

### 8.4 命令行一览

| 子命令 | 用途 |
|---|---|
| `guard` | 挂课（默认）；加 `--accounts` / `--all-accounts` / `--concurrency` 走多账号 |
| `login` | 登录并保存登录态；配 `--accounts A,B` 批量登录 |
| `accounts` | `list` / `add` / `remove` / `rename` / `concurrency` |
| `control` | `next` / `next_section` / `next_unit` / `stop` |
| `probe` | 导出页面结构、接口 id、题型、答案接口结果 |
| `answer` | 对当前页拉一次答案并打印（调试用） |
| `worker` | 子进程 JSON 行协议 |
| `selftest` | 离线自检（本地假站点，不联网、不登录） |

---

## 9. 变更清单（相对原 CxSign）

**新增**
`unipus_ui.py`、`unipus_guard/`、`fixtures/`、`requirements-unipus.txt`、本文档。

**改动**
- `desktop_ui.py`：`import UnipusPage`、导航加「U校园挂课」、`_build_pages` 注册、`__main__` 支持 `--page`
- `CxSign.spec`：`optional_modules` 加 `unipus_guard`/`playwright`，`datas` 加 `fixtures`
- `.gitignore`：忽略 `unipus-data/`（内含登录 Cookie，**不要提交**）

**未改动**
签到、课程学习、地点、资料、帮助等全部既有功能与网络逻辑。

---

## 10. 使用边界

- 本项目与 Unipus（U校园）无隶属、认可或维护关系；
- 仅用于你有权访问的课程页面，遵守学校与平台规定；
- 长时间挂机请留意日志；答案来自平台公开接口或你自己配置的大模型，**交卷前自己看一眼**；
- `unipus-data/` 里有你的登录态，别打包发给别人。
