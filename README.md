# 明日方舟陪玩插件（内置 MAA 引擎 · 默认只读 / 实验性白名单刷关）

为 [N.E.K.O](https://project-neko.cn/)（猫娘计划）开发的**默认只读、按需开启实验性白名单刷关**的明日方舟陪玩插件。
插件进程内通过 `ctypes` 加载 [MaaAssistantArknights (MAA)](https://github.com/MaaAssistantArknights/MaaAssistantArknights)
的 `MaaCore` 动态库，提供当前画面截图、引擎状态、关卡分析、肉鸽建议、陪玩记忆、国服双层知识库，以及受多重门禁保护的实验性白名单刷关能力。

> ⚠️ **安全边界：默认只读，实验性操控受多道门禁保护。**
> 不改客户端、不注入、不修改内存，**也不调用** `LinkStart` / `Infrast` /
> `Recruit` / `Mall` / `Copilot` 等未放行任务。
> 只读白名单仍是四项：`Screencap` / `OperBox` / `Depot` / `Debug`（`Recruit` 仍被显式排除）；
> 独立成档的操控入口默认关闭，且执行/确认类入口均**未注册为** `llm_tool`（对话主模型不可见），并在 `@plugin_entry` 上设 `metadata={"agent_hidden": True}`（不参与宿主 Agent 的按需派发，官方文档 `zh-CN/plugins/entries`「Agent 能看到哪些入口」；仍可从插件管理器「入口点」手动触发、被其他插件调用，或由 Hosted UI 面板/确认卡片回调调用）。实际执行边界同时由 `control_enabled` + `fight_enabled` / `award_enabled` / `roguelike_enabled` 双开关、白名单/药量/源石/肉鸽 `mode=1` 与 `starts_count=5` 硬护栏与 `session_id` 防过期会话守卫：
> 1. `arknights_task_probe`（受 `control_enabled = false` 门禁保护，非 `llm_tool`）：仅放行 `StartUp`（不启动游戏、不换账号，仅回到主界面）与 `CloseDown`（仅 ADB 模式且须 `confirm=true`）；
> 2. `arknights_fight_probe` / `arknights_fight_ui_submit` / `arknights_fight_ui_stop` / `arknights_fight_confirm`（受 `control_enabled` 与 `fight_enabled` 双门禁保护，均非 `llm_tool`）：仅放行白名单关卡（`1-7` / `CE-5` / `LS-5` / `CA-5` / `SK-5` / `AP-5`）串行刷关，仅 ADB 模式、固定 `stone=0` / `expiring_medicine=0`、理智药上限 3、支持 `status` / `cancel` 与运行期熔断；
> 3. `arknights_request_fight`（`@llm_tool`，受双门禁保护）：对话模型**只能发起确认申请并弹出确认卡片**，不直接入队也不消耗理智；只有玩家点击卡片或面板确认按钮调用 `arknights_fight_confirm` 后才会进入串行刷关队列；
> 4. `arknights_request_award`（`@llm_tool`，受 `control_enabled` 与 `award_enabled` 双门禁保护）与 `arknights_award_confirm` / `arknights_award_ui_submit` / `arknights_award_ui_stop`（非 `llm_tool`）：仅放行白名单领奖选项（`award` / `mail` / `orundum` / `mining` / `specialaccess`，**v1 不放行限定池免费单抽 `recruit`**），单任务无队列、仅 ADB 模式、须玩家确认后执行。
> 5. `arknights_request_roguelike`（`@llm_tool`，受 `control_enabled` 与 `roguelike_enabled` 双门禁保护）与 `arknights_roguelike_confirm` / `arknights_roguelike_ui_submit` / `arknights_roguelike_ui_stop`（非 `llm_tool`）：仅放行集成战略自动投资刷源石锭（**固定 `mode=1`、`starts_count=5`**，5 个主题白名单），单任务无队列、仅 ADB 模式、与刷关/领奖/试金石三向互斥、须玩家确认后执行。
>
> **关于"点击"的准确说明**：`OperBox`（干员列表）与 `Depot`（仓库）的任务链由 MAA 在
> 游戏内**点击或滑动**，用来打开对应页面并翻页识别。它们只做页面浏览与识别，不进入
> 战斗、不消耗理智、不改动账号数据。如果你要求"零触摸"，只用截图 / 肉鸽建议即可
> （本轮 OCR 尚未接线，见「已知限制」）。

## 插件身份

| 项 | 值 |
|---|---|
| plugin_id | `arknights_plugin` |
| 名称 | 明日方舟陪玩插件 |
| version | `0.2.6` |
| SDK recommended | `>=0.1.0,<0.2.0` |
| SDK supported | `>=0.1.0,<0.3.0` |
| 入口 | `plugin.plugins.arknights_plugin:ArknightsNekoCompanion` |

三个身份串必须完全一致，任一处不一致宿主就会拒载：

```
目录名                            = arknights_plugin
[plugin].id                       = arknights_plugin
[plugin].entry 的模块路径          = plugin.plugins.arknights_plugin
```

`id` 必须匹配 `^[a-z][a-z0-9_]*$`——不能用连字符。

## 从旧版升级：五处会踩到的行为变化

0.2.0 是**重写**，不是增量更新。装过旧版的用户请先看这张表：

| # | 变化 | 旧版 | 新版 | 你要做什么 |
|---|---|---|---|---|
| 1 | **引擎改为自动下载** | 引擎库放 `native/`、资源放 `resource/`，随仓库分发 | 两者都已删除；首次启动从官方 Release 下载并按 SHA256 校验 | 不用再手动准备 `native/`、`resource/`；网络受限请按 Q2 手动放置 |
| 2 | **配置键变了** | `adb_path` / `adb_address` / `resource_dir` / `maa_log_dir` | `adb_address` / `adb_path` / `verbose_diagnostics` / `max_inline_image_mb` | 删掉旧配置里的 `resource_dir`、`maa_log_dir`（现在不生效）；引擎路径不再可配置 |
| 3 | **入口 ID 全换，且没有 `sync_*` 了** | `arknights_engine_status` / `arknights_sync_operators` / `arknights_sync_depot` / … | `arknights_status` / `arknights_memory` / 知识库与操控入口等共 30 个（见下文「入口一览」与「知识库」） | 引用旧入口 ID 的提示词、快捷指令、Agent 配置都要改；**干员/仓库同步这一轮没有实现**，别指望它们还能调 |
| 4 | **`auto_start` 必须为 `true`** | 旧清单是 `false`，需手动启动 | 新清单是 `true`，且这是**功能正确性要求** | 不要改回 `false`：宿主不会给"未启动"的插件跑命令循环，也就不会调 `_on_command_loop_start`、不会派发入口，改回 `false` 会让每个入口恒回"引擎还没准备好"。另外**首次安装**即使写了 `true` 也要在插件中心手动打开一次自动启动（宿主安装安全闸，见下文「首次安装请手动打开自动启动」） |
| 5 | **目录结构回到扁平** | 插件目录 = 仓库根 | 插件**就在仓库根**（`plugin.toml`、`__init__.py`、`maa/`、`companion/` 全部在根，`docs/`、`tests/` 同层） | 「加载源码目录」要选**目录名等于 `arknights_plugin` 的目录**；默认 clone 出来的 `neko-plugin` 会被宿主拒绝（见下文「源码目录加载的两个限制」）。仓库里没有 `plugin/plugins/arknights_plugin/` 这一层了 |

一处**没变**：`store` 的三个键名仍然是 `operators_cache` / `depot_cache` / `last_stage`，
所以升级后老用户的干员/仓库记忆不会被清空。

## 仓库结构

**仓库根的内容就是插件内容**：`plugin.toml`、`__init__.py`、`maa/`、`companion/` 都在根，没有中间层。
但**宿主要求的目录名**是 `arknights_plugin`（= `plugin_id`），而仓库默认 clone 下来叫 `neko-plugin`
——名字不等就会被拒，处理方式见下文「源码目录加载的两个限制」：

```
neko-plugin/                                  # ← 仓库根 = 插件内容（默认目录名 ≠ plugin_id）
├── plugin.toml                               # 插件清单
├── config.schema.json                        # 插件配置页 Schema（19 个配置键）
├── config.example.toml                       # 配置模板（[arknights] 十九键，随插件一起分发）
├── __init__.py                               # 宿主接线层：30 个入口纯路由 + 3 个 lifecycle 钩子 + UI context/actions
├── maa/                                      # 引擎侧（纯标准库，可脱离宿主单测）
│   ├── errors.py                             # 稳定错误码 + 异常族 + 脱敏渲染
│   ├── wrapper.py                            # 纯 ctypes 绑定（不含业务判断）
│   ├── adapter.py                            # 只读与实验性任务白名单 + 队列/回调桥接
│   ├── fight.py                              # 白名单刷关请求校验、运行期护栏与串行 FIFO 队列
│   ├── award.py                              # 白名单领奖请求校验、6 键精确构造与单槽状态追踪
│   ├── roguelike.py                          # 白名单肉鸽自动投资（mode=1）参数校验、15 键构造与单槽追踪
│   ├── provision.py                          # 下载 → 校验 → 解压 → 定位核心库
│   ├── win32.py                              # Windows PC 端窗口探测、权限预检与 Win32 附着参数
│   └── runtime.py                            # 七态状态机 + 引导/装载/连接（ADB & Win32）与任务互斥
├── companion/                                # 业务层
│   ├── service.py                            # 业务编排、刷关队列调度与推送入口
│   ├── copy.py                               # 错误文案表、状态词表与异常渲染（纯函数）
│   ├── sanitize.py                           # 文本消毒、路径折叠与 trace 脱敏折叠
│   ├── cards.py                              # 刷关确认卡片 HTML/CSS 渲染与 action:call 回调生成
│   ├── fight_intent.py                       # 单槽刷关确认意图存储（120s TTL、会话绑定）
│   ├── logic.py                              # 自动化请求占位（只读三类，绝不执行写任务）
│   ├── knowledge.py                          # 静态决策知识（关卡 / 肉鸽规则，零 I/O）
│   └── kb/                                   # 国服双层知识库（GameData SQLite + PRTS 设定库 + MAA 作业站）
├── ui/                                       # Hosted UI 面板与离线静态预览页
│   ├── panel.tsx                             # Hosted UI 陪玩面板（含刷关表单、确认卡、进度与队列）
│   └── standalone/                           # 脱离宿主的离线静态预览页（file:// 双击即开）
├── i18n/                                     # 中英文界面文案（zh-CN.json / en.json）
├── tests/                                    # 零依赖测试（test_contract / test_service / test_lifecycle / test_task / test_kb / test_win32 / test_smoke）
├── scripts/                                  # 运维与构建脚本（prepare-plugin-dir.ps1、build_standalone.py）
├── docs/                                     # 设计定版、测试计划、供应链方案、进度快照
├── README.md
├── ruff.toml                                 # 仓库级 lint 配置（沿用 Market 模板生成）
├── audit-reports/                            # 本轮审计留档
└── .github/workflows/                        # 必须在仓库根，GitHub 才识别
    ├── verify.yml                            # 复用 N.E.K.O 官方 Verify 工作流
    └── release.yml                           # 打 tag 时发布 Release
```

安装方式三选一：

1. N.E.K.O「插件开发」里**加载源码目录**：必须选择**目录名等于 `arknights_plugin`** 的目录，
   仓库默认的 `neko-plugin` 会被宿主直接拒绝，报
   `Project directory must be named after its plugin ID 'arknights_plugin'`。
   做法：**把仓库目录改名**，或按正确名字 clone：
   ```powershell
   Rename-Item -LiteralPath '<你的路径>\neko-plugin' -NewName 'arknights_plugin'
   ```
   ```bash
   git clone <远程地址> arknights_plugin
   ```
   想先确认当前目录到底能不能装，跑一次**只读预检**（不改名、不删任何东西）：
   ```powershell
   powershell -NoProfile -File scripts/prepare-plugin-dir.ps1
   ```
   它只打印目录名、`plugin.toml` 里的 id、判定结果，以及可直接复制的改名命令；
   确认要它代为改名时加 `-Rename`；
2. 「打包」成 `.neko-plugin` 后导入；
3. `git clone` 后把仓库根直接指向宿主（克隆出来的目录名如果是 `neko-plugin`
   之类，重命名成 `arknights_plugin` —— 宿主按目录名判包名，
   **本机宿主是严格字符串相等，不认连字符**：`n.e.k.o_plugin_arknights_plugin` 一样会被拒）。

> 宿主会把 `plugin.toml` 的 `entry` 归一化成 `plugins.<插件目录名>` 再加载，
> 所以 `entry = "plugin.plugins.arknights_plugin:ArknightsNekoCompanion"`
> **不用改**；仓库根的内容就是插件内容（不是"仓库里再套一层"），
> 只是那个目录名必须等于插件 id。

### 首次安装请手动打开自动启动

宿主的安装安全闸决定了**新装的插件第一次不会自己启动**，这不是插件缺陷：

- 即使 `plugin.toml` 里写了 `auto_start = true`，**首次本地安装保存下来的是"关"**，
  并记一条"待批准"。宿主源码原文（`autostart_approvals.py`）：
  "A first local installation saves auto-start as off and keeps approval pending
  until the user enables the independent switch."
  必须由你在插件中心把「自动启动」开关**手动打开一次**，之后的每次启动才会自动拉起。
  这是宿主的安装安全策略（防止刚装上的代码自行启动），任何清单配置都改不动它。
- 用「加载源码目录」方式装的插件**根本不会自动启动**，每次都要手动点启动（见下一节限制 ②）。
- 两种情况不启动时 `on_startup` 都不跑，表现都是「加进去了但没反应」。

### 源码目录加载的两个限制

1. **目录名必须等于插件 id。** 宿主的判据是严格字符串相等
   （`project_sources.py:78`：`if source_dir.name != source.plugin_id`），
   本机宿主**没有**把 `-` 归一化成 `_` 的逻辑，所以 `neko-plugin`、`n.e.k.o_plugin_arknights_plugin`
   都会被拒，只有 `arknights_plugin` 通过。
   用 junction 绕过命名检查**不行**：宿主添加入口先做 `Path.resolve(strict=True)`
   （`plugin_projects.py:153`），Windows 上 resolve 会穿透 junction，名字又变回真实目录名
   （本机实测：名字正确的 junction 被拒，真实同名目录直接通过）。
   所以**改目录名是唯一确定可行的做法**。
2. **这类项目宿主不会自动启动。** `project_sources.py` 顶部文档注释原文：
   "…except that they never start automatically and they are imported from their own
   directory."（第 7 行）。因此 `plugin.toml` 里的 `auto_start = true` 对源码目录**不生效**，
   加载完必须到插件中心**手动点启动**；不点的话 `on_startup` 不会跑，
   表现就是"加载了、点了没反应"。

> 以上引用的宿主文件与行号（`project_sources.py` / `plugin_projects.py` 等）基于
> **2026-11 的宿主快照**，宿主升级后行号可能移位；判断机理以文件内容为准，不要只认行号。

## 首次启动：引擎不随插件分发，自动下载

从 0.2.0 起，**MaaCore 引擎不进版本库、不随插件分发，也没有 `resource/` 目录**。
插件里只有代码；引擎由首次启动时自动获取。

| 项 | 值 |
|---|---|
| 上游版本 | MAA `v6.22.0`（在常量表里 pin 死，不用 `latest`） |
| 资产 | `MAA-v6.22.0-win-x64.zip` |
| 体积 | `294,969,951` 字节（≈ 295 MB / 281 MiB） |
| 校验 | SHA256 `197e3b4c35f56ca75e3fc7cf0a6dfd5467f8aace613bd44626448cf6f8b4756c`（硬编码在 `maa/provision.py` 的 `KNOWN_RELEASES`） |
| 落点 | `data_path("maa")`——**唯一的权威位置**，没有第二处可配置 |
| 允许的主机 | `github.com` / `objects.githubusercontent.com` / `release-assets.githubusercontent.com`（https，仅此三家） |
| 峰值磁盘预算 | ≈ 1.5 GiB（`PROVISION_PEAK_BYTES = 1536 MiB`；下载包 + 解压树 + 旧版本共存 + 临时层叠加） |

**启动不会被下载阻塞。** `on_startup` **只读配置**，不构造运行时、不发网络请求。
真正的引导发起在宿主的**常驻命令循环启动钩子**里（`_on_command_loop_start`，宿主
`host.py:1571-1592`）：宿主的插件 startup 跑在一次性的 `asyncio.run()` 里（`host.py:1327`），
钩子一返回就取消剩余任务并关循环，`asyncio.run` 收尾还会 join 默认执行器线程，
所以放在 `on_startup` 里的下载任务活不下来——首次下载只有在常驻循环里才活得下去。
进度统一从 `arknights_status` 的 `data.download_progress` 读。
（`host.py` 的行号基于 2026-11 的宿主快照，宿主升级后可能移位。）

**耗时预期**：按带宽粗算，100 Mbps 约 25 秒、20 Mbps 约 2 分钟、5 Mbps 约 8 分钟；
解压另需数十秒。实际耗时受网络与磁盘影响——慢网请以 `arknights_status` 的实际百分比为准。

**下载过程的安全约束**（写在实现里，不是写在文档里）：

- 先落 `.part`，算完 SHA256 再 `os.replace` 成正式文件名——不存在"只写了一半"的中间态；
- 哈希不符**必删**（`.part` 与可疑的旧文件都删），不会把可疑样本留在你机器上缓存；
- 解压是"路径校验 + 白名单"两件事：`externals/`（.NET/WPF 运行时，只有 GUI 需要）、
  `MAA.exe`、`*.pdb` 被硬排除，所以落盘比整包小；
- 核心库只允许在 `engine_root/`、`engine_root/bin/`、`engine_root/lib/` 三处命中**一份**，
  命中两份即判歧义失败——不会"挑第一个"。

### 下载失败了怎么自救

先记住三条，其余都是细节：

1. **失败不是永久失败。** 下载 / 校验 / 解压任一步失败，状态都只回 `absent`（可重试），
   不会把插件困在 `failed`。下次启动会自动重试；也可以立刻点 `arknights_engine_repair`。
   `failed` 只留给"装载失败 / 核心库命中多份"这类必须有人动手的情况。
2. **要手动放置，路径看插件日志里的 `arknights engine root: …` 那一行。** 不要照抄任何
   文档里写死的路径——那个位置取决于宿主的用户数据目录。**它不在任何入口的 `data` 里**
   （绝对路径会带出用户名与目录结构，而 `data` 是模型读得到的地方）；引擎报
   `engine.layout_invalid` / `engine.load_failed` 时，错误文案会把该目录直接写给你。
3. **别放两份同名 `MaaCore.dll`。** 这是新版真正的坑（旧版是"只放单个文件会失败"，
   这条在新版已经不成立了）：`engine_root/`、`engine_root/bin/`、`engine_root/lib/`
   三处只允许命中**一份**，命中两份直接判 `engine.layout_invalid`——
   不会"挑第一个"。

`arknights_status` 返回的 `data.error.code` 是稳定错误码（快照是逐键白名单重建的，
不含绝对路径），另有 `data.missing_pieces` 说明缺哪几件（`library` / `resource` /
`engine.json`）。逐码处置：

| 错误码 | 含义 | 你要做什么 |
|---|---|---|
| `engine.download_failed` | 网络/超时/HTTP 错误 | 检查网络后点一次 `arknights_engine_repair` |
| `engine.download_failed` (`no_space`) | 磁盘放不下 | 清出 ≈1.5 GB，再点修复 |
| `engine.hash_mismatch` | 下到的内容与 pin 住的哈希不符 | 点 `arknights_engine_repair`（带上 `clean=true` 会先清盘再重下） |
| `engine.unpack_failed` | 解压失败（压缩包异常） | 同上，清盘重下 |
| `engine.layout_invalid` | 同一个核心库在三个候选目录里命中多份 | 删掉多余的那一份，只留一份，再点修复 |

`arknights_engine_repair` 只 kick 一次并回报快照，**不接受 URL、不接受路径**——
换源必须改常量表并发版，这是刻意的安全约束。

## 配置

配置有十八个键（`plugin.toml` 的 `[arknights]` 段，或插件设置页）：

```toml
[arknights]
connect_mode = "adb"          # "adb"（模拟器/手机）或 "win32"（Windows PC 端，实验性，切换后需重载）
control_enabled = false       # 实验性操控总开关（默认 false=纯只读；开启后允许 arknights_task_probe，也是 fight_enabled / award_enabled / roguelike_enabled 前置总开关）
fight_enabled = false         # 实验性白名单刷关开关（默认 false；需同时开启 control_enabled，管对话确认卡 arknights_request_fight、Hosted UI 刷关面板与 arknights_fight_probe，仅 ADB 模式、固定 stone=0）
award_enabled = false         # 实验性自动领奖开关（默认 false；需同时开启 control_enabled，管对话确认卡 arknights_request_award 与 Hosted UI 领奖面板，仅 ADB 模式、不含 recruit）
roguelike_enabled = false     # 实验性肉鸽自动投资开关（默认 false；需同时开启 control_enabled，仅 mode=1 刷源石锭、最多 5 局、仅 ADB 模式）
adb_address = ""              # 模拟器地址，如 "127.0.0.1:5555"
adb_path = ""                 # adb 可执行文件；留空用 MAA 内置的 adb
adb_connect_config = "General"  # 连接配置名：General / MuMuEmulator12 / LDPlayer / …
adb_connect_extras = ""       # 连接配置的额外参数，见下面 MuMu12 的例子
win32_window_title = "明日方舟" # Win32 PC 端目标窗口标题（精确匹配）
win32_hwnd = 0                # Win32 显式窗口句柄（0 = 按标题自动查找，绝不跨重连缓存）
win32_screencap_method = "printwindow"  # printwindow / framepool / gdi / dxgi_window
win32_mouse_method = "post_window_pos"  # 仅允许后台消息模式（post_window_pos / anchored_touch，不含 seize）
win32_keyboard_method = "post_message"  # 仅允许 post_message
verbose_diagnostics = false    # true 时 status 的 data 里多一组 instance_option_keys（只有选项名）
debug_trace = false            # 全链路 DEBUG trace；默认关闭，设置页热更新立即生效
use_env_proxy = true          # 是否沿用系统的 HTTP(S)_PROXY / ALL_PROXY（下载引擎与知识库用；ADB 不受影响）
max_inline_image_mb = 2       # 内联图片上限（MB），超过则先上传、失败降级落盘
kb_mirror_urls = ""           # 知识库可选镜像根地址（逗号分隔，仅 https；优先于 GitHub 直连）
```

### Windows PC 端支持（Win32 附着 · 实验性）

将 `connect_mode = "win32"` 并重载插件后，插件会按需叠加加载 `resource/platform_diff/PC` 差分资源，并通过 MAA 的 `AsstAsyncAttachWindow` + `MaaWin32ControlUnit.dll` 附着到国服官方 PC 端窗口（默认精确匹配标题 `明日方舟`）：

- **客户端范围**：PC 端目前只确认国服官服，其它渠道未验证。
- **不缓存 HWND**：每次连接或重连都会重新查找窗口（除非显式填 `win32_hwnd`），避免游戏重启后句柄失效或复用到其它窗口。
- **窗口与权限约束**：窗口不能最小化（可放后台/被遮挡，不要最小化到任务栏）；游戏与 N.E.K.O 需同权限级别（若游戏以管理员权限运行，普通权限插件会被 UIPI 拦截并报 `win32.elevation_mismatch`）。
- **只读安全红线**：`win32_mouse_method` 白名单仅允许后台消息模式（`post_window_pos` / `anchored_touch`），绝不放行前台抢鼠标的 `seize`。
- **模式切换需重载**：`adb` 与 `win32` 之间切换会改变是否叠加 `platform_diff/PC` 资源，热更新后会明确提示 `win32.mode_requires_reload`，重载插件即可生效。

五个必须知道的语义：

- **`adb_address` 留空就是不连。** 不会回落到 `5555`——各家模拟器、同一家不同版本的端口
  都不一样，写死一个数字只会让用户"照抄了还是连不上"。此时会明确告诉你"还没告诉我地址，
  所以我根本没去连"（错误码 `adb.address_missing`）。
- **`adb_connect_config` 决定走哪条连接路径。** 不同模拟器的连接参数完全不同；留空或空串
  回落 `General`。**不做白名单校验**（MAA 上游会新增模拟器，锁清单只会把"上游支持了"
  变成"我们拒了"）。填错的表现不一定"连不上"：按上游配置的差异，可能是"能用但不稳"
  （截图慢、偶发失败），也可能是直接连不上 —— 所以它和 `link_state` 一起出现在
  `arknights_status` 的 `data` 里，方便当场核对是不是填错了。
- **`adb_connect_extras` 只给需要的配置用。** 两种写法等价：
  - 纯路径（MuMu12 的典型写法，等价于 `{"path": <它>}`）：
    `adb_connect_extras = "D:/Program Files/Netease/MuMuPlayer-12.0"`
  - JSON 对象（上游要多个键时）：`adb_connect_extras = '{"path": "D:/…/MuMuPlayer-12.0"}'`

  MuMu12 的完整例子：

  ```toml
  adb_address = "127.0.0.1:16384"        # MuMu12 常见端口（以模拟器里显示的为准）
  adb_connect_config = "MuMuEmulator12"
  adb_connect_extras = "D:/Program Files/Netease/MuMuPlayer-12.0"
  ```

  **填坏了不会让插件起不来**：半截 JSON / 数组这类形态会被丢弃（降级为"不传 extras"）
  并记一条 warning；以 `{` 开头却解析失败的串**不会**被当成路径硬塞给 MAA——
  那会表现成"连上了但截图很怪"，比"没配 extras"难查得多。
- **引擎路径不可配置。** 没有 `resource_dir` / `maa_root` 这类键（旧版有，已删除）。
  引擎只有 `data_path("maa")` 一个位置。这个**绝对路径不会出现在任何入口的 `data` 里**
  （`data` 是模型读得到的地方，路径会带出用户名与目录结构）：插件启动时会把它记进日志
  （`arknights engine root: …`），而"包该放哪"这句话由引擎报错时的文案说出来
  （`engine.layout_invalid` / `engine.load_failed` 那两条会直接给出位置）。
- **`debug_trace` 只用于排查。** 它通过独立 logger `arknights_plugin.trace` 记录入口入参/返回、
  图片路由（只记长度）、存储与推送结果，设置页热更新后立即生效；默认 `false` 时不产生这些 trace。
  **隐私提醒：日志可能含对话与账号信息，默认关闭，排查完就关。** 图片字节永不写入日志，路径按既有口径脱敏。

**资源加载范围：只支持国服官服。** MaaCore 没有任何 C API 能查询"当前连的是哪个客户端"
（客户端类型是识别阶段模板匹配出来的内部状态），所以插件把范围写成**声明**：
`arknights_status` 的 `data.client_scope` 恒为 `cn-official`，而 `resource.missing` /
`resource.load_rejected` / `instance.create_failed` 这三条资源族失败的文案里会直接写明
"只支持国服官服"。外服/渠道服的客户端资源与官服不是同一套，在资源加载这一关一定过不去。

**改配置什么时候生效？** 取决于你从哪儿改：

| 改法 | 生效时机 | 说明 |
|---|---|---|
| 插件设置页的配置项 | **立即**（无需重载） | 宿主发 `CONFIG_UPDATE` → 插件 `config_change` 钩子直接用宿主递进来的**深合并后配置**（不再自己去读一次，省一次 IPC，也避免"读失败就把配置清空"）；`adb_*` 与三个派生项（`verbose_diagnostics` / `debug_trace` / `max_inline_image_mb`）都是**现读**的，下一次入口调用就用新值 |
| 直接编辑 `plugin.toml` | **需要重载插件**（重载会重启插件进程） | 手动改文件不会触发 `config_change`，`startup` 只在进程启动时读一次 |
| **删掉**某个配置项 | **需要重载插件** | 热更新传过来的是"深合并"结果：被删的键仍带着上一份值，钩子看不到"它没了"。想让默认值回来，只能重载（或重载后在设置页显式填默认值） |

一个边角：宿主当前的"永久保存"模式还没实现（会返回 `permanent_not_implemented`），
所以设置页的改动只保证**当前进程内**生效；重启进程后以 `plugin.toml` 为准。
另外**读配置失败不再等于"配置全空"**：读不到时插件保留上一份值并记一条 warning，
第一次入口调用还会再试一次 —— 用户不会因为一次 IPC 抖动就丢掉所有设置。

## 入口一览（共 30 个）

核心陪玩与引擎控制入口（7 个）：

| 入口 ID | 功能 | 超时预算 | 说明 |
|---|---|---|---|
| `arknights_capture` | 截图 | 30 s | 小图内联进聊天窗，大图先上传（上传超时 10 s）；上传不可用时落盘并只说"已存到缓存目录"。**只有图真的进了聊天窗才算成功**：推送被拒（`backpressure` / `transport_error` / `payload_too_large`）时入口返回失败并区分"没图可发"与"发了没上线"，后者会告诉你"过一会儿再发一次"或"只能把图变小"。`save=true` 另存一份，**此时才**在 `data.path` 里给绝对路径（不进聊天窗） |
| `arknights_status` | 引擎状态 | SDK 默认 | 七态 / 下载进度 / 设备连接 / 最近故障码。**恒成功**——查状态本身不会失败。同时注册了 `llm_tool`，模型可直接查进度 |
| `arknights_analyze_stage` | 关卡分析 | 60 s | 给了 `stage`（如 `1-7` / `第1章 1-7` / `CE-5`）就做纯文本分析，不依赖设备；**不给不会截图**（OCR 未接线），只回通用建议 + `ocr_error_code="ocr.not_wired"` |
| `arknights_roguelike_advice` | 肉鸽建议 | 30 s | 集成战略的启发式建议，最多三条。**纯静态知识，不联网、不读设备** |
| `arknights_memory` | 陪玩记忆 | SDK 默认 | 只汇总**最近分析过的关卡**（`last_stage`）；干员 / 仓库识别本轮未接，那两个字段恒为 `null`。读失败一律回落 `null`，不报错 |
| `arknights_reconnect` | 重新连接 | 45 s | 按 `adb_address` + `adb_connect_config` 重连；地址为空会明确说"没去连"，绝不回落 5555。**永远真重连**（`force=True`，不复用旧会话）—— 设备"假活"时点它才有意义；幂等短路只发生在启动期那次连接 |
| `arknights_engine_repair` | 修复引擎 | 280 s | 重试 / 强制重下 / 卡住时恢复；`clean=true` 先 `purge()` 清盘再下 |

宿主对单个入口的上限是 300 s，所以最贵的修复入口取 280 s 留余量。
入口既可以在插件详情「入口点」手动触发，也可以由宿主 Agent（喵能力）按需派发。
以下 12 个入口同时注册了 `llm_tool`，对话主模型可直接调用：核心 4 个
（`arknights_capture` / `arknights_status` / `arknights_analyze_stage` /
`arknights_roguelike_advice`）+ 刷关申请 `arknights_request_fight` + 知识库查询 7 个
（见下节）。`arknights_reconnect` / `arknights_engine_repair` 及实验性操控/刷关与
知识库同步入口（共 10 个）**故意不注册** `llm_tool`，并在 `@plugin_entry` 上设
`metadata={"agent_hidden": True}`：这些有副作用的入口不参与 Agent（喵能力）筛选，
但仍可从插件详情「入口点」手动触发、被其他插件调用，或被 Hosted UI 面板 / 确认卡片
回调调用（官方文档 `zh-CN/plugins/entries`「Agent 能看到哪些入口」；该开关只影响
Agent）。`arknights_request_fight` 的入口同样设了 `agent_hidden`，它的 `@llm_tool`
注册不受影响（只弹确认卡、不直接执行，供主对话模型调用）。

实验性操控、刷关、领奖与肉鸽投资入口（14 个，默认受 `control_enabled` / `fight_enabled` / `award_enabled` / `roguelike_enabled` 门禁关闭）：

| 入口 ID | 注册形态 | 超时预算 | 说明 |
|---|---|---|---|
| `arknights_task_probe` | `@plugin_entry`（`agent_hidden`） | 120 s | 下发 `StartUp`（回到主界面）或需 `confirm=true` 的 `CloseDown`（仅 ADB）；刷关队列、领奖或肉鸽投资忙碌时直接拒绝 |
| `arknights_fight_probe` | `@plugin_entry`（`agent_hidden`） | 30 s | 白名单刷关队列手动入口（`action=submit/status/cancel`）；`submit` 需 `confirm=true`、仅 ADB、固定 `stone=0`、理智药上限 3 |
| `arknights_request_fight` | `@plugin_entry`（`agent_hidden`）+ `@llm_tool` | 30 s | 对话主模型唯一可见的刷关入口：**只发确认卡片，不入队、不耗理智**；120 秒内由玩家确认后才执行 |
| `arknights_fight_confirm` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供确认卡片 `action:call` 与 Hosted UI 面板按钮回调使用（`decision=approve/reject`），校验 `intent_id`、会话与双门禁后原子入队 |
| `arknights_fight_ui_submit` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供 Hosted UI 刷关面板表单提交（面板确认弹窗即玩家确认），必须附带当前 `session_id` 以防过期会话误提交 |
| `arknights_fight_ui_stop` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供 Hosted UI 刷关面板停止当前任务（`scope=current`）或停止并清空队列（`scope=all`）；**不受刷关开关限制**，随时可急停 |
| `arknights_request_award` | `@plugin_entry`（`agent_hidden`）+ `@llm_tool` | 30 s | 对话主模型唯一可见的领奖入口：**只发领奖确认卡片，不直接执行**；仅放行 5 个布尔选项（不含 `recruit`） |
| `arknights_award_confirm` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供领奖确认卡片与 Hosted UI 领奖面板确认/取消使用（`decision=approve/reject`），原子复查门禁、会话与互斥后启动单槽领奖 |
| `arknights_award_ui_submit` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供 Hosted UI 领奖面板勾选项目提交（面板弹窗即确认），必须附带当前 `session_id` |
| `arknights_award_ui_stop` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供 Hosted UI 领奖面板停止当前领奖任务（**不受领奖开关限制，不碰刷关队列与肉鸽**） |
| `arknights_request_roguelike` | `@plugin_entry`（`agent_hidden`）+ `@llm_tool` | 30 s | 对话主模型唯一可见的肉鸽投资入口：**只发确认卡片，不直接执行**；仅支持 `mode=1`（刷源石锭），5 主题白名单，不与 `arknights_roguelike_advice` 混淆 |
| `arknights_roguelike_confirm` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供肉鸽投资确认卡片与 Hosted UI 面板确认/取消使用（`decision=approve/reject`），原子复查门禁、会话与三向互斥后启动单槽任务 |
| `arknights_roguelike_ui_submit` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供 Hosted UI 肉鸽投资面板提交（面板弹窗即确认），必须附带当前 `session_id` |
| `arknights_roguelike_ui_stop` | `@plugin_entry`（`agent_hidden`）+ `@ui.action` | 30 s | 供 Hosted UI 肉鸽投资面板停止当前肉鸽投资任务（**不受肉鸽开关限制，不碰刷关队列与领奖**） |

### 刷关怎么用（实验性 · 确认卡 / Hosted UI 面板 / 护栏与限制）

1. **开启前提**：在插件设置页依次打开 `control_enabled = true` 与 `fight_enabled = true`，并确保以 **ADB 模式**连接就绪（Win32 PC 端暂不支持刷关）。
2. **两条玩家触发路径**：
   - **对话确认卡路径**：在对话中告诉模型想刷哪一关 → 模型调用 `arknights_request_fight` 弹出确认卡片（卡片按钮绑定宿主 `action:call` 回调到 `arknights_fight_confirm`）→ 玩家在 120 秒内点击「确认开始刷关」才会进入串行队列；若卡片通道不可用则降级为不含 `intent_id` 的文字提示，可去 Hosted UI 面板确认。
   - **Hosted UI 面板路径**：在插件面板的「刷关」区选择白名单关卡（`1-7` / `CE-5` / `LS-5` / `CA-5` / `SK-5` / `AP-5`）、次数（1–10）与理智药上限（0–3，源石恒为 0）→ 经弹窗确认后调用 `arknights_fight_ui_submit` 直接入队，实时查看进度、队列与事件流，并可随时点击停止。
3. **必须知道的运行限制与安全边界**：
   - **刷关期间拒绝截图**：运行期默认 `ALLOW_CAPTURE_DURING_TASK = False`，正在执行刷关或试金石任务时 `arknights_capture` 会被拒绝，避免与 MAA 任务争抢截图通道。
   - **队列与确认意图仅驻留内存**：重启插件进程或重载插件后，排队中的任务和待确认卡片会直接清空，不会持久化自动续跑。
   - **「只停当前任务」不阻断后续排队**：在面板点击「只停当前任务」（`scope=current`）只会叫停当前运行中的任务，队列里剩余排队任务会继续依次执行；要全部停掉请点「停止并清空队列」（`scope=all`）。
   - **会话绑定边界**：`arknights_fight_ui_submit` 绑定的 `session_id` 是从 0 递增的小整数，仅用于防止重连/换设备后的过期面板误提交，不是密码学凭据。
   - **`@plugin_entry` 与 `@llm_tool` 边界**：`arknights_fight_probe` / `arknights_fight_ui_submit` / `arknights_fight_ui_stop` / `arknights_fight_confirm` 均未注册为 `llm_tool`（对话主模型不可见），并在 `@plugin_entry` 上设了 `metadata={"agent_hidden": True}`（宿主 Agent 的插件筛选也看不到）；它们仍可由 Hosted UI 面板按钮、确认卡片 `action:call` 回调、插件管理器「入口点」或其他插件调用。`arknights_request_fight` 是唯一注册为 `@llm_tool` 的刷关入口（只发确认卡、不直接入队），其入口同样设了 `agent_hidden`，`@llm_tool` 注册不受影响。实操边界由 `control_enabled` + `fight_enabled` 双开关与白名单/药量/源石硬护栏共同守住。

### 领奖怎么用（实验性 · 单槽无队列 / 选项白名单 / 限制）

1. **开启前提**：在插件设置页打开 `control_enabled = true` 与 `award_enabled = true`（不依赖 `fight_enabled`），并确保以 **ADB 模式**连接就绪。
2. **两条触发路径**：
   - **对话确认卡**：对话中请求帮忙领奖 → 模型调用 `arknights_request_award` 发确认卡 → 玩家 120 秒内点确认调用 `arknights_award_confirm` 后执行；
   - **Hosted UI 领奖面板**：在面板「自动领奖」卡勾选项目（默认仅勾选日常/周常任务奖励 `award`，可选 `mail` / `orundum` / `mining` / `specialaccess`）→ 弹窗确认后调用 `arknights_award_ui_submit`（强制绑定 `session_id`）。
3. **关键限制与边界**：
   - **单任务无队列，双向互斥**：同一时刻最多运行一个领奖任务，且与刷关队列、`arknights_task_probe` 双向互斥（撞上即拒 `task.busy`）；重启插件后内存中的状态与待确认意图会清空。
   - **不含 `recruit` 与信用购买**：v1 刻意不放行限定池免费单抽 `recruit`（不可逆，下发参数恒写 `recruit=false`）；信用领取属于 `Mall` 任务，本版不做。
   - **结果不虚报明细**：本版暂不解析逐项领取明细，完成后只会回报「领奖流程走完了喵（具体以游戏内为准）」。
   - **调用边界同刷关**：`arknights_award_confirm` / `arknights_award_ui_submit` / `arknights_award_ui_stop` 均未注册为 `llm_tool`（对话主模型不可见）且设置了 `metadata={"agent_hidden": True}`（不参与宿主 Agent 按需派发），仍可从插件管理器、面板/卡片回调或其他插件调用。

### 肉鸽投资怎么用（实验性 · 仅 `mode=1` 刷源石锭 / 最多 5 局 / 限制）

1. **开启前提**：在插件设置页打开 `control_enabled = true` 与 `roguelike_enabled = true`（独立于 `fight_enabled` 与 `award_enabled`），并确保以 **ADB 模式**连接就绪。
2. **两条触发路径**：
   - **对话确认卡**：对话中明确要求自动刷源石锭/肉鸽投资 → 模型调用 `arknights_request_roguelike` 发确认卡 → 玩家 120 秒内点确认调用 `arknights_roguelike_confirm` 后执行；
   - **Hosted UI 肉鸽投资面板**：在面板「肉鸽自动投资（刷源石锭）」卡选择主题（傀影与猩红孤钻 `Phantom` / 水月与深蓝之树 `Mizuki` / 探索者的银凇止境 `Sami` / 萨卡兹的无终奇语 `Sarkaz` / 岁的界园志异 `JieGarden`）、单次投资次数上限（1–100，默认 20，*未实机验证的估计初值*）、投资满停止（默认开启）与顺手刷分（默认关闭）→ 弹窗确认后调用 `arknights_roguelike_ui_submit`（强制绑定 `session_id`）。
3. **关键限制与安全边界**：
   - **固定 `mode=1` 与最多 5 局**：只做第一层投资完即退出（不推高层/不选分队/不借助战），底层写死 `starts_count=5`，且超时上限 `deadline=3300s`、`stall=600s`（均为未实机验证的估计初值，待实测校准）。
   - **单任务无队列，三向互斥**：与刷关队列、自动领奖、`arknights_task_probe` 三向互斥，运行期间拒绝截图；只推开始与终态消息（不刷屏）。
   - **已有未完成探索提醒**：插件不会自动探测当前主题是否存在进行中的手动肉鸽存档；启动前请确认游戏内没有需要保留的肉鸽进度，以免被自动流程退出覆盖。
   - **结果不虚报投资数**：本版不解析实际投入的源石锭数量，完成后只回报流程结束，以游戏内为准。

## 知识库（国服双层知识库 · 9 个入口）

插件内置国服明日方舟双层知识库，落盘在 `data_path("kb")`（两张独立 SQLite：`arknights_kb.sqlite` 存确定性结构化数据，`arknights_lore.sqlite` 存 PRTS 设定/档案分块，重建互不干扰）：

- **首次同步**：调用 `arknights_kb_sync` 拉取 GameData（主源 `Kengxxiao/ArknightsGameData`，失败自动回退热备 `ArknightsAssets/ArknightsGamedata`），下载体积约 100 MB；如直连 GitHub 较慢，可在 `[arknights].kb_mirror_urls` 配置 HTTPS 镜像前缀。
- **确定性数值查询（注册为 `llm_tool`）**：`arknights_kb_status`、`arknights_find_operator`、`arknights_get_operator`（默认 `detail="brief"` 省 token，需要全量技能等级/卡片时传 `detail="full"`）、`arknights_stage_enemies`、`arknights_material_stages`。
- **设定与社区作业查询（注册为 `llm_tool`，返回内容标有 `untrusted_content: true`）**：`arknights_search_lore`（检索 PRTS 设定分块）、`arknights_stage_copilots`（实时查 MAA 作业站并带本地缓存）。
- **人工同步入口（不注册为 `llm_tool`，并设 `metadata={"agent_hidden": True}`）**：`arknights_kb_sync`（同步 GameData 并重建 SQLite）、`arknights_prts_sync`（礼貌限速抓取 PRTS 干员档案/语音或世界观条目，支持 `offset` / `mode` / `force`）。Agent（喵能力）筛选看不到这两条，仍可从插件管理器「入口点」手动触发或由其他插件调用。
- **数据来源与署名**：GameData 版权归上海鹰角网络科技有限公司；PRTS 设定遵循 CC BY-NC-SA 4.0；MAA 作业站内容为社区参考、不代表官方最优配队。

## 引擎七态

`arknights_status` 返回的 `state` 是下面七个值之一：

| 状态 | 含义 | 下一步 |
|---|---|---|
| `absent` | 本地没有可用引擎（首次运行 / 用户清空 / **下载或校验或解压失败后回退到这里**） | 下次启动会自动重试；也可直接点 `arknights_engine_repair` |
| `downloading` | 正在后台下载归档 | 等；`data.download_progress` 是百分比 |
| `verified` | 归档已落盘且 SHA256 匹配 | 自动继续解压 |
| `unpacked` | 解压完成，核心库 + `resource/` 齐备 | 自动继续装载 |
| `loaded` | 动态库加载 + 符号绑定 + `AsstLoadResource` + 实例创建全部成功 | 还没连设备 |
| `ready` | 以上全部 + ADB 已连接 | 可正常使用 |
| `failed` | 需要人工干预的终态（`last_error` 非空）：装载失败，或核心库在多处命中 | 按错误码处置；手动放置后点修复即可恢复 |

关键区别：**下载类失败回 `absent`（可重试、不会把插件困在 `failed`）**，
`failed` 只留给"装载失败 / 布局歧义"这类必须有人动手的情况。

## 常见问题

**Q1：首次启动后一直显示 `downloading`，进度不动。**
先检查到 `github.com` 的网络。插件**默认沿用**系统的 `HTTPS_PROXY` / `HTTP_PROXY` /
`ALL_PROXY`（`use_env_proxy = true`）—— 国内网络下没有代理基本拉不到 Release；
设成 `false` 才会显式挂空 `ProxyHandler` 只走直连。

> 这个开关走"能力探测"：只有当 runtime 的构造签名支持 `use_env_proxy` 时才会下发
> （旧版 runtime 上这个键不生效、行为等于直连），插件不会因此启动失败。
> 连代理也救不了时，按 Q2 手动放置引擎。

**Q2：我想手动放置引擎（或下载一直失败）。**

1. 找路径：插件启动时会往日志里写一行 `arknights engine root: <绝对路径>`；若之前已经报过
   `engine.layout_invalid` / `engine.load_failed`，那条错误文案里也直接给了这个目录。
   （它**不会**出现在任何入口的 `data` 里——`data` 是模型读得到的地方，绝对路径会带出用户名。）
2. 从 MAA 官方 Release 下载 `MAA-v6.22.0-win-x64.zip` 并**解压到那个目录**，
   也就是让目录里直接出现 `MaaCore.dll` 和 `resource/`（`MaaCore.dll` 放在
   `engine_root/`、`engine_root/bin/` 或 `engine_root/lib/` 都可以，但**只能有一份**）；
3. 调一次 `arknights_engine_repair`，运行时发现"核心库 + `resource/` 齐备"就会补写标记进 `unpacked`，
   不需要任何"导入路径"入口。

注意资源与引擎**必须同版本**：旧版 `resource/` 配新版核心库会以 `resource.load_rejected`
或 `engine.load_failed` 报错。

**Q3：ADB 连不上。**

1. 先确认 `adb_address` 不是空的——空值表示"没去连"，不是"连不上"；
2. 自己跑一次 `adb connect <host:port>` 看是否通；模拟器重启后端口常常会变；
3. 按错误码区分：`adb.connect_timeout`（连接超时，运行时默认 10 秒）/ `adb.disconnected`
   （曾经连上，掉了）/ `adb.address_missing`（没配地址）；
4. 改用 `adb_path` 指定你自己的 adb（留空则用 MAA 内置的那一份）；
5. **MuMu12 / LDPlayer 这类模拟器建议填连接配置**：`adb_connect_config = "MuMuEmulator12"`
   （MuMu12 常见端口 `16384`，以模拟器里显示的为准）+ `adb_connect_extras` 指向模拟器
   安装目录，见上面「ADB 配置」。只填 `General` 也可能连上，但这时走的是通用推断
   （部分模拟器要求指定安装目录才能用自带 adb）；
6. 断线之后 `arknights_status` 会显示 `state=loaded` + `link_state=disconnected`，
   最近故障码是 `adb.disconnected` —— 这时才需要重连；`state` 显示 `ready` 就说明链路是好的。

**Q4：`MaaCore.dll` 手动放进去了还是 `failed`。**
大概率是"命中多份"：同一个核心库同时出现在 `engine_root/` 和 `bin/` 里，运行时会判歧义
（`engine.layout_invalid`）而不是随便挑一个。删到只剩一份再点修复。

**Q5：连拍三张截图都失败，只收到一条提示？**
这是刻意的节流：截图失败路径带 `dedupe_key`（`capture:fail:<错误码>`），同一个故障码
在同一个消息窗里只推一次，避免同一句话刷三屏。成功截图**不做**去重——连拍就是要连拍。
另外只有推送真正成功（`submitted=true`）才会记住 key，所以一次失败的推送不会把后续同类
消息永久节流掉。

## 数据说明

- 引擎本体、MAA 日志与调试图片都落在 `data_path("maa")`（MAA 的 `user_dir` 也指向它），
  不写系统临时目录、不写源码目录。
- `arknights_capture(save=true)` 的另存副本写到 `cache_path("maa")`，可随时整体清理。
- 记忆只有三个键值：`operators_cache` / `depot_cache` / `last_stage`，由宿主 `store` 持久化
  （`plugin.toml` 里 `[plugin.store] enabled = true` 已开启）。**本轮只有 `last_stage` 有
  写入方**（关卡分析且**该关卡真的在内置表里**时；库外的代号不记），另外两个要等干员 /
  仓库识别接上，现在恒为 `null`。读写失败一律回落 `None`，不影响入口成败。
- 仓库里**不含**任何引擎二进制或 `resource/`（见 `.gitignore`）；`data/` / `cache/` /
  `resource/` / `*.zip` / `*.dll` 全部不入库。

### 权限需求

真实能力清单（就这几条，不写"需要网络"这种笼统说法）：

1. **外网下载引擎与知识库**：`urllib` 访问 7 个声明主机——引擎 3 家（`github.com` / `objects.githubusercontent.com` / `release-assets.githubusercontent.com`，白名单写死在 `maa/provision.py:ALLOWED_HOSTS`）与知识库 4 家（`raw.githubusercontent.com` / `ak-conf.hypergryph.com` / `prts.wiki` / `prts.maa.plus`，白名单在 `companion/kb/sync.py:KB_ALLOWED_HOSTS`；用户通过 `kb_mirror_urls` 额外配置的镜像也会在运行时加入白名单）。默认沿用系统代理，因此会读 `HTTP(S)_PROXY` / `ALL_PROXY`（`use_env_proxy = false` 可关掉）。
   声明的 7 个 `hosts` 是**插件自己要访问的 URL 主机**，仅供面板展示，宿主今天不据此校验
   任何连接（门禁未开启）。开启系统代理时，真正建立 TCP 连接的是**代理主机**，因此隐私面板 /
   审计里记录的网络目标可能显示为代理地址而非 `github.com` —— 这不代表连接到了别的服务。
2. **`ctypes` 加载 DLL**：从 `data_path("maa")` 加载 `MaaCore.dll` 及其随包依赖。
   静态扫描把它记为 `native_loader` 盲点——**宿主词表里没有"加载本机库"这个权限 id，声明不了**，
   这一条只能靠盘外手段约束（见下）。
3. **写插件自己的数据目录**：`data_path("maa")`（引擎本体、MAA 日志）与 `cache_path("maa")`
   （截图 / 校验归档）。这两处都在宿主的插件存储目录内，属免声明范围
   （`system.fs:write` 的语义是"写插件数据目录**以外**的文件"，本插件不写那里）。
4. **读用户配置**：走宿主 `config.dump()` 读 `[arknights]` 段的 19 个白名单键（不整包透传），
   不是文件读，同样不需要 `system.fs:read`。

清单里声明了三项（`system.network:connect`、`system.env:read`、
`plugin_sdk.main_agent.messages:push`，均写清 reason；网络带七个 hosts）。
**这套声明今天不拦截任何调用**：宿主的两道执行开关（`capability_gate.REFUSES_CALLS`、
`system_audit.REFUSES_SYSTEM_USES`）都还是 `False`。当前的实际效力只有三条：
`neko-plugin check` / 市场 CI 的"声明 vs 扫描"比对（明确用到却没声明是 error）、
隐私面板里"声明了没用到 / 用了没声明"的比对与 `system_use` 审计留痕、
以及将来门禁打开时"未声明 = 拒绝"。**声明是为了可审计、为了门禁一开就正确，不是今天就挡住了谁。**

**真正的兜底是另外两件事，而且它们今天就在生效**：下载包的 `sha256` 固定值校验
（哈希不符当场删包）与 `https + 主机白名单`（表外主机直接 `REJECTED_SCHEME`，
不降级、不重试、不跟随到白名单外）。

它不需要管理员权限、不注册服务、不监听端口。

## 已知限制

如实列出，不含"计划中"的乐观表述：

- **只支持国服官服**（`client_scope = "cn-official"`）。MaaCore 没有查询客户端类型的 C API，
  所以这条是**声明**而不是检测：外服/渠道服的表现是资源加载失败
  （`resource.missing` / `resource.load_rejected` / `instance.create_failed`），
  那三条文案里会直接写明范围。本版暂不做多服资源分发（体积翻倍）。
- **OCR 链路未接线。** `arknights_analyze_stage` 在不给 `stage` 时会返回
  `ocr_ok=false` + `ocr_error_code="ocr.not_wired"`，**不会假装识别成功**，也**不会截图**
  （截了也没有识别出口，只是白跑一次 ADB 往返）。想分析关卡请显式传 `stage`
  ——这条路径是纯静态知识，不依赖设备。
- **只有 `windows-x64` 走自动安装。** `KNOWN_RELEASES` 里目前只 pin 了这一个平台；
  Linux / macOS 会落到 `engine.platform_unsupported`，只能按 Q2 手动放置
  （语义是"没有自动安装通道"，不是"这机器绝对跑不了"）。
- **进度不主动上报。** 没有接 `report_status`，进度只能通过 `arknights_status` 查询。
- **静态知识里的数值一律留空**（`sanity` / `drops` / `bonus`），宁可少给也不给错；
  文件里用 `TODO_VERIFY` 标了待核实位置。

## 开发与测试

测试**零第三方依赖**，不需要 pytest，在**仓库根**直接跑：

```bash
python tests/test_smoke.py           # 冒烟测试（清单自洽 + 独立静态页 --check）
python tests/test_contract.py        # 契约测试
python tests/test_contract.py --list # 列出全部用例
python tests/test_service.py         # 业务层文案 / 推送 / 面板 Schema 测试
python tests/test_lifecycle.py       # 宿主生命周期（L 组）
python tests/test_task.py            # 操控试金石、白名单刷关、自动领奖与肉鸽投资（TK01–TK72）
python tests/test_kb.py              # 国服双层知识库测试（K01–K15）
python tests/test_win32.py           # Win32 PC 端附着预检与冒烟测试（U01–U06）
```

7 套测试合计 **283** 条（136 + 29 + 24 + 72 + 15 + 6 + 1）：
- 契约测试 **136** 条（全量清单用 `--list` 看）：覆盖供应链下载 / 校验 / 解压 / 并发锁 / 取消 / 脱敏、实例选项、连接配置透传、会话幂等、断线事件、销毁生命周期与 `debug_trace` 隐私红线，以及全部 30 个入口 / 14 个 `@llm_tool` 的注册表、`agent_hidden` 边界与入口→service 参数转发（X05/X07）；
- 业务层 **29** 条（S01–S33）：覆盖文案分档、推送判据、双通道去重、`data` 出口消毒与配置 Schema / Hosted UI 面板；
- 宿主生命周期 **24** 条（L01–L24）：覆盖 startup 不引导、常驻循环钩子引导、跨循环取消降级、配置热更新、关停预算与 `dashboard` 上下文装饰器；
- 操控、刷关、领奖与肉鸽投资 **72** 条（TK01–TK72）：覆盖 `StartUp` / `CloseDown` 探针、白名单刷关队列、运行期熔断、自动领奖与肉鸽自动投资（`mode=1`）单槽追踪及三向互斥、对话确认卡与 Hosted UI 面板闭环、防旁路扫描与过期/取消清理；
- 国服知识库 **15** 条（K01–K15）与 Win32 附着 **6** 条（U01–U06），外加 **1** 条冒烟测试（含独立静态页一致性校验）。

> **发布条件**：上面测试命令的退出码都必须为 0。未实现的用例会被记成"未实现"
> 而不是"通过"——收集器刻意不让新增用例静默跳过，所以只要"未实现"非 0 就不算通过。
>
> **静态检查（`ruff`）由 CI 守**（`verify.yml` 复用官方 Verify，锁定 `ruff==0.12.4`）。
> 本地 `ruff check .` 与 CI **不等价**：CI 带 `--ignore-noqa --isolated`，会报出本地被
> `# noqa` 和 `ruff.toml` 吞掉的告警。等价复验命令与两个 cwd 的坑见
> `docs/STATUS.md` §七；判定标准只有一条——CI 同参命令输出 `All checks passed!`。

lint（本地快查，**不能**代替上面的 CI 同参复验）：

```bash
python -m ruff check .
```

设计文档以 `docs/01-architecture.md` 为准；
供应链安全方案见 `docs/03-engine-provisioning.md`；用例计划见 `docs/02-test-plan.md`。

## 许可证与致谢

- 本仓库采用 MIT 许可证（详见根目录 `LICENSE`）。
- 引擎来自 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)，
  版权归 MAA 项目及其贡献者所有，具体条款以其仓库内的 `LICENSE` 为准。
- 本仓库**不分发** `MaaCore` 二进制、`resource/`、原始 GameData JSON 或游戏图片（见 `.gitignore`）：
  引擎与知识库数据均在运行期按需下载并缓存在插件数据目录中。
- **知识库数据来源与合规声明（仅供非商业、内部学习交流）**：
  - 干员/技能/关卡/材料/敌人结构化数据来自 `Kengxxiao/ArknightsGameData`（热备 `ArknightsAssets/ArknightsGamedata`），
    底层游戏数据与文本版权归**上海鹰角网络科技有限公司**所有；
  - 干员档案、语音、世界观与术语设定文本来自 [PRTS Wiki](https://prts.wiki)，
    遵循 **CC BY-NC-SA 4.0** 协议（非商业、署名、同协议共享；「泰拉大典」「黑话」「衍生作品」等特殊版块以页面创作者单独授权为准）；
  - 关卡自动作战打法参考来自 [MAA 作业站](https://prts.maa.plus) 社区上传作业，回答中标注作者与出处，仅作社区参考、不代表官方最优配队。
- 感谢 N.E.K.O 猫娘计划提供的插件运行时与 Marketplace 工作流。
