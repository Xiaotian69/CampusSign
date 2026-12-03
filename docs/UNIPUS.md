# U校园学习

打开桌面「学习通签到」后，点击左侧 **U校园学习**。界面与“课程学习”保持一致，按 **登录 → 选择课程 → 开始学习** 操作。

![U校园学习：登录、选择课程、设置时长并开始](../screenshots/unipus_generic.png)

## 0. 速查

| 我想… | 怎么做 |
|---|---|
| 第一次使用 | 登录 U校园 → 点击课程 → 设置时长 → 开始学习 |
| 找不到课程 | 刷新课程；仍读不到时点「粘贴课程链接…」 |
| 下次继续使用 | 已保存账号和课程时直接点击「开始学习」，登录失效再重新登录 |
| 只学时长，题已经做过 | 主页面点「只学时长」再开始：不答题不提交，已完成课项也继续停留，直到设定时长或手动停止 |
| 只学某个单元 | 高级设置的单元范围填 `1`；`all` 表示全部 |
| 只学一本书的必修内容 | 选择该书，保留第 ③ 步默认勾选的「仅学习必修内容」；单元范围同时生效 |
| 使用多个账号 | 「账号管理…」添加账号，每个账号分别登录和选课 |
| 同时开始多个账号 | 账号管理中点「开始全部已配置账号」 |
| 停止或取消登录 | 主页面点「停止」；账号管理可「全部停止」 |
| 看详细进度 | 点「运行详情 ▸」，展开日志和数据目录入口 |

## 1. 文件在哪

### 代码（项目根目录）

| 文件 / 目录 | 作用 |
|---|---|
| `unipus_ui.py` | 三步界面、设置、账号管理与课程选择 |
| `unipus_runner.py` | 后台登录与课程发现、配置快照、排队和停止；不调用 Tk |
| `unipus_guard/` | 挂课引擎（纯 Python，可脱离界面单独用），见第 8 节 |
| `desktop_ui.py` | 注册页面、导航、启动参数，以及关闭前停止后台任务 |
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
| `requirements.py` | 读取官网必修策略，定位具体课项并核对页面切换 |
| `popups.py` | 弹窗识别与点击（含危险框黑名单） |
| `player.py` | 视频守卫（暂停恢复 / 倍速 / 秒过） |
| `dwell.py` | 本地等待、播放器维护和计时连接巡检 |
| `timing.py` | 观察官方 SDK 状态，离开节点前等待正常结束确认 |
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
│  ├─ desktop-course.json  该账号的课程列表及选择（新增）
│  ├─ login.json           命令行登录时抓到的目录结构
│  └─ control.json          运行中指令（读一次即删）
├─ logs/unipus_guard.log    滚动日志（5MB×5，已脱敏）
└─ accounts/<slug>/         第 2、3… 个账号：各自的 browser-profile / state / logs
```

> 第一个账号标记为 `legacy`，沿用上面这套根目录路径——**升级前的登录态不会丢**。

---

## 2. 第一次使用

1. 进入左侧 **U校园学习**。已有「默认账号」，不必先添加账号或保存密码。
2. 第 ① 步点 **登录 U校园**，在弹出的官方浏览器中完成扫码或密码登录。
3. 程序自动读取「我的课程」。读取完成后登录窗口会关闭；这是正常行为，登录数据已保存在本机。
4. 第 ② 步点击要学习的一门课程；只有一门时自动选中。
5. 第 ③ 步填写 **本次学习** 的分钟数，保留默认勾选的 **仅学习必修内容**，点 **开始学习**。程序会打开所选课程，状态行显示章节和本节剩余时间。
6. 点 **停止** 可结束本次操作；登录时也能取消。再次开始会沿用已有的断点。

课程列表读不出来时，先点「刷新课程」。也可在浏览器打开目标课程内容页，复制地址栏完整链接，点 **粘贴课程链接…**。链接须来自 `ucontent.unipus.cn`，不能使用登录页或“我的课程”页。

课程选择失败会明确报错，不会改学另一门内置课程。账号、登录数据和所选课程分别保存在本机，下次打开会恢复；提示登录失效时请重新登录。

**必修范围**：使用官网为每个具体课项设置的必修标记，不因父章节包含必修就处理其全部内容。例如同一节里 Learning 为非必修、Practicing 为必修时，只进入 Practicing。单元和小节筛选仍生效，锁定内容跳过；已完成的必修内容仍遵循「仅未完成」设置。没有可学习的必修内容时显示空计划，所选范围内标记读取不完整时停止。中途切换教材、进入其他课项或必修标记改变时停止处理。

取消勾选可恢复学习全部内容，选择会保存。命令行保留旧配置行为，需要时加 `--only-required`，例如 `python -m unipus_guard.cli guard --book "书名" --units 2-4 --only-required`。只处理必修内容不等同于平台已记录时长，实际入账仍以官网学习记录为准。

**题目已经做完，只需要时长**：点主页面「只学时长」，确认摘要显示「只学时长」后开始。该模式不会调用答题接口或模型，不填写、不提交；已完成状态和旧完成断点不会缩短停留，也不会在约 30 秒后因题目完成提前换节。多个课项按每节时长轮转，遍历完所选范围后继续；只有一个可用课项时，保持该课项直到本次预算结束。旧答题断点保留。仍会响应停止、课项数量上限和官网计时异常；停止或换节时仍等待官网正常结束确认。

高级设置里选择「只学时长（不答题）」效果相同；选择答题方式可恢复答题流程。CLI 使用 `--time-only --only-required`，其中 `--time-only` 优先关闭答题和自动提交。

依赖（换机器时各跑一次）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-unipus.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

## 3. 多账号

主页面选择账号后，登录、课程列表、开始和停止都作用于当前账号。每个账号有独立的浏览器资料、登录数据、课程选择、日志和学习断点。

打开 **账号管理…** 可以：

- 添加、删除账号；删除只移除列表记录，保留数据目录。
- 选中账号后登录、刷新课程，或开始、停止。
- 点 **课程与单元…** 选择该账号已读取的课程、设置独立单元范围。
- 点 **开始全部已配置账号**，安排已登录且已选课的账号；其他账号会跳过。
- 点 **全部停止**，取消排队并停止所有运行或登录。

超过「高级设置…」中同时运行账号数的任务会排队，空闲后自动开始。同一账号正在登录或运行时不能重复开启浏览器。运行中的任务保留开始时的设置，调整公共设置只影响下次开始。

原有默认账号继续沿用 `unipus-data/browser-profile` 和 `state`，已有登录数据不会搬迁。

## 4. 参数说明

主页面只需设置 **本次学习时长**，默认 120 分钟，到时结束；课程目录提前处理完也会结束。

其他参数放在 **高级设置…**：

| 参数 | 含义 | 新配置默认值 |
|---|---|---|
| 每节停留 | 单个任务点的时长，完成后可以提前进入下一节 | 5 分钟 |
| 切换单元间隔 | 一个单元学习多久后切换；0 表示按顺序学习 | 25 分钟 |
| 视频倍速 | 视频播放速度 | 1.0 |
| 单元范围 | `all` 全部，或 `1` / `1,3` / `2-4` | all |
| 同时运行账号数 | 其余账号排队，范围 1–6 | 2 |
| 答题方式 | 不答题 / 平台答案接口 / 接口与大模型 / 只用大模型 | 不答题 |
| 自动提交 | 是否正式提交答案；不答题时不生效 | 关闭 |

旧版本保存的有效设置继续沿用，主页面摘要会显示当前答题方式和提交状态。账号的独立单元范围优先于公共范围；所学课程始终以第 ② 步的选择为准。

### DeepSeek 怎么设置

打开 **U校园学习 → 高级设置…**，最上方就是答题与 DeepSeek 设置：

![DeepSeek API Key、接口地址与模型输入位置](../screenshots/unipus_deepseek_settings.png)

1. 「答题方式」选择 **平台接口 + DeepSeek 兜底** 或 **DeepSeek 答题**。
2. 在 **DeepSeek API Key** 输入框粘贴自己的 Key。
3. 「接口地址」已预填 `https://api.deepseek.com/v1`，模型已预填 `deepseek-chat`，通常无需修改。
4. 点 **保存设置**，再开始学习。

Key 仅在本次打开程序期间使用，不写入本地设置文件；关闭后需重新填写。原有 `UNIPUS_LLM_KEY` 环境配置仍可使用。模型请求失败时，运行详情会显示原因，例如认证失败或返回答案数量不符。

程序按实际输入框数量识别选词填空，填写后回读确认；填不完整时不提交。出现“还有 N 道题没有作答，请完成后提交”时只关闭告知提示；真正的提交确认不会由普通弹窗巡检代为确认。启用自动提交后，也只在本次出现新的成功提示或成绩结果时记录提交成功。

## 5. 能力与真实边界（本机实测）

在《新视野大学英语（第四版）读写教程2》上跑出来的结果：

| 能力 | 实测情况 |
|---|---|
| **学习计时** | 启动前核对官网计时 SDK 状态，离开节点前等待官网会话结束确认；本地停留秒数不等同于平台入账时长，须在学习记录核对 |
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

**提示未登录或登录失效**
在主页面选择对应账号，点「登录 U校园」重新登录。已保存的登录数据仍可能在平台侧过期。

**浏览器开着但页面不动**
多半在等 SSO 跳转（约 10 秒），或课程页加载慢。看
「运行详情」中的「打开日志目录」 里是否出现「页面就绪：目录节点 N 个」。

**账号一直「排队中」**
并发数被占满（例如高级里设了 2 但有 3 个账号在跑）。前面跑完会自动接上；不想等就点该账号的「停止」。

**提示「答案 N 个 ≠ 题目 M 个，跳过」**
当前节点平台没公开答案，或答案属于别的任务。属预期行为。

**节点一直「未判定完成」**
平台的完成判定不只看时长（还要把内容看完或题做完）。请分别核对章节完成状态与“学习记录”中的时长；程序本地倒计时结束不能证明平台已入账。

**学习记录的分钟数没增加**

确认当前使用的是重开后的新版程序，账号在官方窗口仍已登录，且同一账号没有同时在其他窗口学习。新版会显示官网计时连接状态；计时 SDK 未启动、连接错误或结束未确认时会停止任务，不把本地等待计入已验证断点。旧的未验证断点会保留并在本轮重新检查。请保持网络正常，不要手动关闭运行浏览器；最终入账以官网学习记录为准。

课程链接可以直接粘贴浏览器地址，即使省略 `https://` 或复制内容带引号，也会先规范化后校验。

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
`unipus_ui.py`、`unipus_runner.py`、`unipus_guard/`、`fixtures/`、`requirements-unipus.txt`、本文档。

**改动**
- `desktop_ui.py`：注册「U校园学习」页、支持 `--page`，关闭前停止 U校园后台任务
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
