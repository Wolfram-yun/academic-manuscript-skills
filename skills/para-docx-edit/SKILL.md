---
name: para-docx-edit
description: >-
  Use when the author hands over a revision plan for a Word manuscript and wants it applied in place
  or written to a safe copy: 逐句成对改写（原句→新句）或整段替换（支持单段与批量 edits），
  同时把引用挂点落到稿内已有的 EndNote 记录上。保留 w:fldChar 域、行内格式与段号、
  绝不重编号、绝不伪造文献记录；原位改写桌面稿前强制先把改前原件备份到工作区 _backup/ 目录，
  并拦截含批注/书签的结构风险段落。
  Triggers — 按我的方案改稿, 落盘到 word, 改 docx 别破坏引用, 引用挂点, EndNote 域,
  段落替换, apply revision plan, edit manuscript keeping citations.
---

# DOCX 改稿落盘器（EndNote 域安全）

只做一件事：**把已谈定的修改方案，原样写进 .docx，且不破坏引用域与既有排版边界**。
不判断文字好坏、不发明改写、不动文献编号。

## 不适用

- 需要先讨论怎么改（那是改稿轮，走工作区 `RULES.md` 或 `para-language-polish`）。
- 目标段落含显示文字的 Zotero 域（`ADDIN ZOTERO_ITEM`）——引擎会报 `E_FIELD` 拒绝改动。
- 纯排版/样式调整，或直接在参考文献题录段（`EndNote Bibliography`）上修改。

## 三条铁律

1. **不伪造引用**。编号必须能解析到稿内已存在的 EndNote `<Cite>` 记录（克隆其 XML）。
   解析不出来就停手报告，绝不插纯文本上标、绝不用题录凭空造记录。
2. **不重编号**。方案里写几号就落几号。出现「小编号排在大编号之后」只报告，不自动改。
3. **不重建段落**。保留 `pPr` 与段号 run（`〈n〉`，兼容独立/合并/拆分三种 run 形态），
   只重发正文 run；域按 EndNote 原生 10-run 结构重新生成
   （`begin/EN.CITE/begin/EN.CITE.DATA/空/end/空/separate/结果/end`）。

## 输入契约

支持单段（`anchor` + `pairs` 或 `replace`，二选一）以及批量多段（`edits: [...]`）；引用一律用 `[[17,104]]` 标记（**不要**让数字裸露在正文里），新改写文本支持配对内联标签 `<i>...</i>`、`<b>...</b>`、`<sup>...</sup>`、`<sub>...</sub>`（裸比较符如 `p < 0.05` 保持原文）。

```json
{
  "docx": "C:\\Users\\demo\\Desktop\\manuscript.docx",
  "backup_dir": "D:\\project\\output\\_backup",
  "anchor": {"marker": "〈32〉"},
  "pairs": [
    {"old": "acts primarily through immunomodulation", "new": "acts through immunomodulation"},
    {"old": "in <i>Spp1</i>+ macrophages[[17,104]]", "new": "in <i>Spp1</i><sup>+</sup> macrophages[[17,104,47]]"}
  ]
}
```

- `anchor`：`{"marker": "〈32〉"}` / `{"contains": "首句指纹"}` / `{"index": 29, "expect": "…"}`。
- `replace`：整段新文本（**不含**段号，段号由保留的 run 承担）。
- `pairs`：在「带 `[[...]]` 标记的整段字符串」上逐组替换，`old` **可以**包含 `[[17,104]]` 标记，且必须段内唯一命中；**未改动部分保留原始字符格式**（斜体、上标、粗体等）。
- `allow_unnumbered`：目标段无 `〈n〉` 前缀时默认报 `E_ANCHOR` 停手；确需改写无段号正文段时设 `"allow_unnumbered": true`。
- `allow_hazards`：目标段含批注、书签、脚注、图片、`w:br` 换行、修订或超链接时，dry-run 报 `[结构风险]` 且 `--write` 默认拦停（`E_HAZARD`）；确认后可在 JSON 设 `"allow_hazards": true` 或命令行加 `--allow-hazards` 放行。
- `backup_dir` / `--backup-dir`：改前备份目录。未指定时，非桌面工作区下自动探测 `<cwd>/_backup` 或唯一的 `<cwd>/output/*/_backup`（兜底 `<cwd>/_backup`）；**桌面原位改写时，备份目录绝不允许落在桌面**，必须位于非桌面工作区。
- `out` / `--out`：可选，用于需要额外写到独立副本路径的场景。

细则与失败码见 `references/plan_schema.md`。

## 六步流程

1. **读规则与查队列**：若当前工作区存在 `RULES.md` 或 `HANDOVER*.md`，先读工作区规范与备份路径约定；若存在 `_manuscript_sync/`，先运行 `python scripts/apply_plan.py --queue` 查看由 `para-language-polish` 封箱导出的待落盘队列（含红牌待导入 EndNote 文献清单）。
2. **建索引**：`python scripts/apply_plan.py plan.json --index` —— 确认目标编号都能解析（使用队列时可直接用 `--apply-queue` 进行指纹预检）。
3. **dry-run**：不加 `--write`（单方案 `python scripts/apply_plan.py plan.json` 或队列合并 `python scripts/apply_plan.py --apply-queue all`），把「改后文本 / 引用挂点→记录 / `[自动对号]` 指纹重排 / 红牌缺文献清单 / 结构风险 / 目标路径与改前备份目录 / 统计 / 编号位次」给用户看。
4. **等确认**。用户没点头不落盘（默认行为即 dry-run）。
5. **落盘**：`--write`。默认在用户确认后原位改写目标稿件（含桌面稿），但**写盘前强制先把改前原件备份到非桌面工作区 `_backup/` 目录并校验副本字节数一致**，再经 `.stage` → 校验包 → `os.replace` 原子替换 → 写后全量复检。（如仅需另存副本，可加 `--out copy.docx`。）
6. **自动联动留痕**：`--write` 复检通过后自动调用 `manuscript_sync.py record_edit`，将消费的队列方案归档至 `applied_plans/`，把逐句改动、`refs_added`/`refs_removed` 与改前备份路径记入 `_manuscript_sync/<doc_slug>/state.json`，把受影响段落的旧核验标为过期（供 `para-ref-audit` 识别），并同步刷新本地 `HISTORY.md` 与 Obsidian `Figures-Manuscript` 专库看板 `00 改稿与引文联动总控台.md`（若工作区另有交接日志也可按需追加）。

## 引擎与常用参数

```
python scripts/apply_plan.py --queue                                   # 查看 polish 队列与待导入 EndNote 红牌清单
python scripts/apply_plan.py --apply-queue all                         # dry-run 合并预演队列中全部就绪方案
python scripts/apply_plan.py --apply-queue "〈32〉,〈45〉" --write     # 合并指定段落并原位落盘+联动记账
python scripts/apply_plan.py plan.json                                 # dry-run（展示目标路径与改前备份目录）
python scripts/apply_plan.py plan.json --index                         # 只打印「编号→记录」表
python scripts/apply_plan.py plan.json --write                         # 先备份原件至工作区 _backup/，再原位安全写盘
python scripts/apply_plan.py plan.json --write --backup-dir ./_backup  # 显式指定工作区备份目录后原位写盘
python scripts/apply_plan.py plan.json --write --allow-hazards         # 放行含批注/书签/换行的段落
python scripts/apply_plan.py plan.json --write --out copy.docx         # 可选：改写并另存到独立副本
```

退出码：`0` 成功 / `2` 引用无法落地或标记非法（`E_CITE`） / `3` 锚点失败（`E_ANCHOR`） / `4` 文件被占用（`E_LOCK`） / `5` 方案非法、域不可重建、命中结构风险或包校验失败 / `6` 备份目录校验失败或位于桌面（`E_BACKUP`）。

## 失败处置

| 码 | 含义 | 动作 |
|---|---|---|
| `E_CITE` | 编号在题录里有、稿内无 EndNote 记录；或区间倒写（如 `117-115`）/ 非法片段 | 停手；核对编号写法，或让用户决定先在 Word 用 EndNote 插入还是换编号 |
| `E_CITE` | 编号题录与域里都没有 | 停手；大概率号码写错，回问用户 |
| `E_FIELD` | 目标段含**有文字**的 Zotero/其它域，或 fldChar 不配对 | 停手；该段改由 Word 内手工处理 |
| `E_PAIR` | 原句找不到 / 命中多处 | 停手；要求给更长或更精确的原句 |
| `E_ANCHOR` | 段号或指纹定位失败、无段号未设 `allow_unnumbered`、或命中题录段 | 停手；核对段号（**段号≠段落索引**）或补充标记 |
| `E_HAZARD` | 目标段含批注/书签/换行等锚点且未授权放行 | 核对结构影响后决定是否加 `--allow-hazards` 或手工处理 |
| `E_LOCK` | 文件被 Word 占用 | 请用户关掉这份文档后重跑（未改动磁盘且不留 `.stage` 残留） |
| `E_BACKUP` | 改写桌面稿时未提供非桌面工作区备份目录，或备份检验失败 | 在工作区目录运行或传 `--backup-dir <工作区/_backup>` 后重跑 |

## 输出解读

- `[目标路径]` / `[改前备份目录]`：预演阶段即确认写盘目标与工作区副本位置。
- `[统计] 域 236→236`：域数量守恒；新增/删除引用会同步变化，变化值必须等于预期。
- `[编号] 本次涉及 ...；全文首现位次 ...`：涉及编号在全文的首次出现序；若「小编号排在大编号之后」，引擎只报不修。
- `[组内升序重排]` / `[标记规范化]`：组内乱序自动按号升序重排，重复编号去重，空格与 en-dash `–` 规范为紧凑 ASCII `-`，连续 3 个及以上编号自动压缩为区间（如 `42,115-117`）。
- `[结构风险]`：目标段含批注、书签、脚注、图片、`w:br` 换行、修订或超链接；`--write` 默认拦截，防止静默破坏锚点。
- `[提醒] 该段落存在多种字符格式`：`pairs` 模式会保留未改动部分的原格式，替换片段按正文基准格式（按最大字符数选取）及内联标签重建。

## 项目适配原则

- 动手前自动检查工作区是否存在 `RULES.md`、`HANDOVER*.md` 等规则与交接文件，并优先遵循其排版、引文核验和备份路径要求。
- 桌面原稿未经用户明确确认严禁私自改动；用户确认 dry-run 方案后，可通过 `--write` 原位改写桌面稿，引擎会强制先把改前原件副本落入工作区 `_backup/`。

## 已知边界

- 只能克隆**稿内已有**的 EndNote 记录（正文与表格内域均可索引）；EndNote 桌面库里有但稿内从未插过的文献不可用。
- **空域残留**（显示为空的 Zotero/失效域）会被自动清除，报告里打印 `[清理空域]`；有文字的外来域则拒绝改动。
- 旧式 EndNote 域把 Cite XML 直接写在 `instrText` 里（无 `fldData`），引擎可读；重建后统一写成现代 `fldData` 布局。
- 域内 `DisplayText` 与结果 run 同步写；在确认全稿编号顺序与手写状态一致前，不要对全稿执行 EndNote `Update Citations`。
