# 本机目录重整后的路径同步审计（D 盘搬家 / 换盘 / 目录改名通用）

> 适用：用户说「我整理了 D 盘 / 路径更新一下 / 软件搬家了」，或任何一端（agent-hub 技能、Hermes 配置、项目手册、脚本）可能还硬编码着旧绝对路径时。
> 原则：**不凭记忆改路径，先扫出全量清单再动手；只改活代码，死备份列清单等人拍板。**

---

## 1. 先侦察：旧路径还在不在，新路径到底在哪

不假设映射方向（`<workspace>` 可能是 `<workspace>/project-tools`，也可能被彻底删除）。整理方通常留了一份迁移手册（`<archive_root>\disk_migration_*.md`），**先读它**再扫盘，里面就是完整的 old → new 表。

```bash
ls -la /d/
for p in /d/agent-hub /d/hermes /d/python /d/project-a /d/project-b; do
  [ -e "$p" ] && echo "OK   $p" || echo "MISS $p"; done
find /d -maxdepth 4 -type d -iname "*zotero*"   # 改名后的目录用关键字定位
```

## 2. 扫清单：用 Python os.walk，不要 `grep -r`

在整盘上跑 `grep -r` 会撞上 venv、Steam 库、日志与二进制，默认超时（exit 124）、白等一分钟。改用 os.walk + 扩展名白名单 + 目录排除名单，输出「文件 → 命中行」。

```python
import os, re
old = re.compile(r"D:[\\/]+(?:PersonalVault|StudyNotes|(?<!workspace[\\/])OldWorkspace|project-a|analysis)", re.I)
SKIP = {".git","node_modules","__pycache__","venv",".venv","output","_manuscript_sync"}
TEXT = {".md",".py",".yaml",".yml",".json",".txt",".ps1",".bat",".cmd",".js",".toml",".ini"}
for dp, dns, fns in os.walk(root):
    dns[:] = [d for d in dns if d not in SKIP]
```

扫描范围只要四类「会被读/被执行」的：两个 skills 目录（`<skills_dir>`、`<hermes_home>\skills`）、`<hermes_home>\config.yaml` 与 `cron\`、项目根的交接手册 / `AGENTS.md`、`scripts\` 下的活脚本。项目 `output\`、`<agent_memory>\`、日志里的大量命中是历史记录，不必改。

## 3. 改：三种转义写法都要覆盖，按字节替换

同一路径在文本里有三种长相，只换一种必漏：

| 写法 | 典型位置 |
| :-- | :-- |
| `<workspace>\net-fix` | Markdown 正文、`.cmd/.bat` |
| `<workspace>\\net-fix` | Python 字符串字面量、JSON、CMD 双引号内 |
| `<workspace>/net-fix` | YAML、跨平台脚本 |

替换器写成 `open(fp,'rb').read()` + `bytes.replace` + `open(fp,'wb')`：文本模式写入会把 LF 翻成 CRLF，改完的 `.md`/`.py` 整篇假 diff；字节替换同时保住 BOM 与行尾。

**构建替换串的坑**：`r"<workspace>\"` 在 Python 里直接 SyntaxError（raw string 不能以反斜杠结尾）。用 `chr(92)` 拼分隔符，或用普通字符串 `"<workspace>\\"`。

**动手前先备份**：`<archive_root>\Backups\pathfix_<timestamp>\` 逐个 `shutil.copy2` 原文件，回报里给出该目录（用户可一键回滚）。

## 4. 分类：只改活文件，死备份列清单

- **改**：技能 SKILL.md / references / scripts、`config.yaml`（MCP 的 `OBSIDIAN_VAULT_PATH`、`ZOTERO_DB_PATH`）、cron、项目交接手册、仍在用的 `.cmd` 包装器、MCP server 脚本。
- **不改**：`_desktop-backup-*` / `_qoder-backup-*` / `scripts\_backup_*`、`_tmp\*.py` 一次性探针、`output\**\process.log`、`<agent_memory>\*.md` 历史日记。它们是历史快照，改了反而模糊「当时做了什么」。
- **已就绪不必动**：MCP 配置、技能正文往往整理者已经同步过；单独 grep 目标文件确认，别重复劳动。

- 剩余旧路径一律**列清单 + 问要不要清**，不擅自删（个人目录只读红线）。
- **会话历史不在上面的豁免里**：`_tmp` / `_backup` 那些是死快照，而用户的旧会话是还要继续用的活资产 —— 处理方式单独见 §6。

## 5. 验收：让系统自己跑一次，而不是再 grep 一遍

1. 项目流水线跑一次只读状态命令（例：`python -X utf8 <项目>\scripts\project_ctl.py status`）：输出里应出现新的台账 / 镜像目录，`RC=0`。
2. MCP 端点调一次轻量只读工具（Obsidian `vault_stats`、Zotero 读库）：返回的 `Vault:` / 库路径必须是新路径。
3. 关键成品文件（基准稿 docx、看板 md、`zotero.sqlite`）逐个 `os.path.exists` 打 OK/MISS。
4. 复扫同一批根目录，确认剩余命中只剩第 4 步分类里的死备份。

## 6. 旧会话也要重定位：Hermes 会话库（`$HERMES_HOME\state.db`、`projects.db`）

触发：用户说「我之前的会话我还要继续用」「会话路径重新定位」。**先诊断再动手** —— 桌面端常常已经把 `sessions.cwd` 迁到新目录，真正坏的是会话正文里写着旧路径：在这类会话里接着说一句「继续」，模型会照历史里的旧路径去开文件，直接 no such file。

```python
import sqlite3, os
cur = sqlite3.connect(r"<hermes_home>\state.db").cursor()
for sid, title, cwd in cur.execute("select id,title,cwd from sessions"):
    print("OK  " if cwd and os.path.exists(cwd) else "MISS", cwd, title)
```

`cwd` 全 OK 就不要改 `cwd`，直接进正文替换；有 MISS 才按 old → new 表修 `sessions.cwd`。`projects.db` 的 `projects.primary_path` / `project_folders.path`（桌面端 Project 的工作目录）同理。

**备份**：用 `sqlite3` 的 `con.backup(dst)` 做一致性快照 —— 活库是 WAL 模式，直接 `shutil.copy2` 可能拿到半截；顺手把 `state.db-wal` / `-shm` 一起复制。回报里给出备份目录与「关掉客户端 → 覆盖回去」的回滚法。

**要扫的列**（只扫 `content` 会漏）：

| 列 | 为什么必须扫 |
| :-- | :-- |
| `content` | user / assistant 正文与工具结果 |
| `tool_calls` | JSON 里的 `cd /d/Old`、`--file D:/Old/...`，下次照抄就报错 |
| `reasoning` / `reasoning_content` | 推理痕迹里常写「去 D:\Old 找」 |
| `_compressed_summary` | 压缩过的旧轮次摘要，恢复会话时真正喂给模型的就是它 |

`api_content` 一般全空，扫一遍确认为 0 行即可。

**替换串要生成多档转义**：同一路径在库里会以 1 / 2 / 4 / 8 层反斜杠、正斜杠、MSYS `/d/` 形式出现（2 层来自 JSON 字面量，4 层来自「引用了 JSON 的报告」，8 层来自报告又被转义一次）。四档全生成，用 `BS = chr(92)` 拼串（`r"D:\Old\"` 直接 SyntaxError）。顺序**具体的先于泛化的**（`PersonalVault\Archive` 先于 `PersonalVault`；`StudyNotes\Zotero` 先于 `StudyNotes`）；新串不含旧前缀，所以循环替换幂等，不必防二次命中。

**FTS 不用手工重建**：`messages_fts` 是 `content='messages_fts_src'` 的外部内容表，库里有 `AFTER UPDATE OF content, tool_name, tool_calls` 的触发器，普通 `UPDATE messages SET content=?` 会自动同步索引。改完核对 `select count(*) from messages_fts` 与 `select count(*) from messages` 相等即可。

**验收三件套**：
1. `pragma quick_check` 返回 `ok`；
2. 抽一条已知消息（`select content from messages where id=<id>`）确认已是新路径；
3. 用 `session_search` 重查同一句话，返回的 snippet 里必须是新路径 —— 顺带证明库还能正常检索。

**残留检查的假阳性坑**：`like '%OldProject%'` 永远非零，因为新路径 `<workspace>/review-project` 本身就含项目名。用带后视的正则排除新前缀：`(?<!workspace[\\/])(?<!Data[\\/])(?:D:[\\/]{1,8}|/d/)(OldProject|OldWorkspace|…)`；剩下的命中若只出现在本轮分析自己写下的文字里，就算干净。

**只换路径字符串**：别的字一个不动（用户原话、结论、证据数字都保留），并在回报里写明「除路径外未改一字 + 备份路径」。

## 7. 回报形状

一张 old → new 映射表 + 「改了什么（文件: 处数 / 会话: 行数）」+ 「已经是新路径、无需动」+ 「验证证据（RC=0 / vault 路径 / exists 结果 / quick_check / session_search 回读）」+ 「剩余死备份清单（待确认）」。用户要「继续用旧会话」时，再给一份关键会话清单，每条写成 `@session:<profile>/<id>` 的可点击链接（后面跟标题与日期），让用户点开就能续；不要只给裸 id。不要叙述扫描过程，直接给数字与结论。
