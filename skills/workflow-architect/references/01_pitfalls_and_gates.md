# 跨端实战避坑清单与机械硬门禁详规

> 本手册沉淀自 `<workspace>/review-project` 跨端流水线的实战排雷。凡机器脚本能卡死的防线，绝不靠提示词“叮嘱大模型自觉遵守”。

---

## 1. Gemini 网页端桥接协议与 Skill 规范

- **纯文本暗号替代 HTML 注释**：Gemini 网页端解析器会静默吞掉 `<!-- ... -->` HTML 注释。机器可读回传边界必须使用纯文本暗号（例如 `===TASK_RESULT_START:<mode>:<TASK_ID>===` / `===TASK_RESULT_END===` / `===DETAILS_SPLIT===`）。
- **防剪贴板监听器“自己抓自己”**：发给用户粘贴进网页端的启动提示词中，**严禁出现真实起止暗号的字面量**（只写自然语言占位提示或让网页端 Skill 内置输出模板），否则用户复制提示词时后台剪贴板守护会立刻误触发入库。
- **Win32 `ctypes` 剪贴板守护**：在本机共用环境 `<python_venv>` 中，`tkinter` 读剪贴板会异常退出（exit code 1），后台 Runner 调 PowerShell 剪贴板命令也易挂起。后台剪贴板守护进程须直接使用 Win32 API `ctypes`（`CF_UNICODETEXT = 13`，显式声明 64 位 `argtypes` / `restype`），并由调度命令自动静默拉起单例。
- **Gemini 原生 Skill 硬格式**：上传给 Gemini 网页端的每个 Skill 文件夹内必须包含精确命名的 `SKILL.md`，且 YAML frontmatter 中 `name:` 必须为小写连字符格式（`kebab-case`）。
- **无菌盲审隔离**：承担客观核验/四判职责的 Gemini Skill 严禁关联 Drive 稿件全文库或 NotebookLM，确保只面对当前单份证据包，不被其他段落上下文污染。

---

## 2. 本地盘 SSOT 与云盘 / 双仓隔离

- **禁止直读 `.gdoc`**：本地 Google Drive 同步盘中的 `.gdoc` 仅为极小 JSON 指针文件，Python 不可直接读取正文；网页端结果回流统一走剪贴板守护或手工导出，不走本地 `.gdoc` 解析。
- **唯一基准文件单点定义**：桌面或项目目录若可能出现历史存档副本（如子文件夹旧稿 vs 根目录最新稿），全项目所有脚本必须从同一基础模块（如 `bridge_core.py`）读取唯一基准文件路径，禁止各脚本私自拼接路径。
- **实时台账落本地盘，云盘只做单向镜像**：实时 `state.json`、PID 锁（`.locks/`）与活跃任务目录应优先落在本地高速盘；Google Drive、Obsidian 看板与 NotebookLM 只在关键节点做单向镜像刷新，不以云盘或 NotebookLM 充当实时精确交接总线。
- **Obsidian 双仓物理隔离**：个人档案库（`<personal_obsidian_vault>`）只存个人档案、导师课题组、协作规范与建流架构文档；科研项目工作台、配图提示词与台账看板一律写入独立科研专库（`<figures_obsidian_vault>`）。

---

## 3. 跨客户端沙箱与文件系统差异

| 客户端 / 机制 | 关键特性与限制 | 工程应对规范 |
| :--- | :--- | :--- |
| **Antigravity Swarm** | 工人沙箱**不开放 `call_mcp_tool`** | 凡需调用本地 MCP（如 `chrome-devtools-local`、NotebookLM MCP）的步骤，禁派 Swarm 工人，改用 `define_subagent(EnableMCPTools=True, Model="flash")` |
| **Antigravity 插件加载器** | **不穿透技能根目录 Junction** | 严禁把插件的 `skills\<name>` 设为指向 `<skills_dir>\<name>` 的 Junction；必须把源实体写在 `<skills_dir>\<name>`，再运行对应插件的 `sync_plugin.ps1` 复制为实体目录 |
| **IDE Agent** | `<skills_dir>` 本身是指向 `<skills_dir>` 的 Junction | 编辑 `<skills_dir>\<name>` 即自动生效；**严禁对 `<skills_dir>\<name>` 执行删除重拷**（会穿透联接误删原件） |
| **Hermes** | 直接挂载共享技能目录并读取 `<workspace>/review-project` 手册与 `state.json` | 静态交接手册写清状态来源，Hermes 只读/更新共享 `state.json`，不在 `<hermes_home>\memories\MEMORY.md` 重复维护易过期的动态段落进度 |

---

## 4. 无头 CLI 调用与 Windows PowerShell 5.1 守则

- **直调 `.exe` + 隔离沙箱目录**：绕开 `cmd /c` 包装（受 `cmd.exe` 8,191 字符限制及引号转义坑）。在临时目录建干净隔离沙箱（如 `%LOCALAPPDATA%\<project>_agy_sandbox\<tag>_<ts>\`），把长 `PROMPT.md` 和附件放入沙箱，命令行仅传单行短触发词 + `--add-dir <sandbox>`。
- **保护只读模式的标志位禁忌**：调用无头 `agy.exe` 执行只读审查时，严禁将 `--disable-slash-commands` 与 `--mode plan` 混用（会破坏只读模式）；解析 `--output-format json` 时取最后一条合法 JSON 行。
- **0 重试 + 硬超时 + 结构化退出码**：CLI 调用前先检查本地代理端口（如本地代理端口 `7890`）；超时时使用 `taskkill /T /F` 强杀整棵进程树；划分清晰退出码（如成功 `0`、缺代理/输入错误 `2`、门禁拦截 `3`、JSON/格式错误 `4`、执行失败 `5`、硬超时 `124`），由人类或上层明确拍板后再处理，绝不循环重试烧额度。
- **PowerShell 5.1 避坑**：
  - 不支持 `&&`，须用 `; if ($LASTEXITCODE -eq 0) { ... }`。
  - 禁止向 `python -c` 传多行代码，禁止 here-string 管道 `@' ... '@ | & python -`（易在 Runner 中 0 字节挂起）；复杂逻辑一律写独立 `.py` 再执行，短检仅用纯单行 `python -X utf8 -c "..."`（内部只用单引号）。
  - 执行 `.ps1` 须显式用 `powershell -ExecutionPolicy Bypass -File "<path>"`。
  - 文本检索用 `Select-String`（本机 PowerShell 默认未安装 `rg`）。

---

## 5. 用机械硬门禁替代口头提示

1. **输入指纹缓存复用（`input_fp`）**：对“证据包 + 目标文本”计算哈希；内容未变且已有对应结果时直接复用缓存，防重复跑无头强模型烧额度。
2. **方案指纹防偷梁换柱（`plan_fp`）**：独立终审 PASS 时把审核时的规范化方案指纹写回状态记录；最终写入基准文件前强制比对当前待写方案与 `final_check_plan_fp` 是否完全一致，只要中间多改过一个字就必须重新终审。
3. **未核引文 / 缺项拦截（`E_UNAUDITED_REFS` / `E_CITE`）**：脚本自动抽取待写文本中的所有引用键或关键实体 ID，与证据包及本地库逐一核对，未过核验直接亮红牌停手。
4. **引语子串与省略号校验**：用 Python 脚本校验模型引用的原文片段是否为证据包中真实存在的规范化子串，防止模型把多句话拼在一起或悄悄改词。
5. **写入前四重门禁**：必须依次满足「终审 PASS 且指纹匹配 → `dry-run` 展示改前/改后差异 → 先备份原件至非桌面工作区 `_backup/` → 用户核验后传入一次性 `CONFIRM_TOKEN`」才允许原位写入；结构风险（如 Word 批注、书签）默认拦截，须用户确认后显式加放行参数。

---

## 6. Swarm 经济性与轻重分流红线

- **开 Swarm 前先算一笔账**：若任务本身只需要跑 1–2 条本地 0-Token Python 脚本，或只有 `<= 4` 个样本（1 张拼图即可看清），或属于纯文字小改（不涉及看图诊断与上下文隔离），**开 Swarm 必然导致冷启动 Token 倒挂**，应单窗直跑。
- **必须用 Swarm / 独立窗口的场景**：
  1. 大批量视觉巡检/预处理（按 **4–6 项/工人** 分桶派轻模型，避免单窗撑爆上下文）。
  2. 需要严格隔离的独立盲审/验收（用全新空白上下文的强模型或独立无头 `agy.exe`，仅在出现异常或关键封箱卡点时调用）。
- **协调者轻量化**：当主窗口需要调度多名 Swarm 工人干活时，主窗口自身优先用轻量模型（Flash / Hydrogen）当调度员，把旗舰模型额度留给真正需要深度推理的工人。
