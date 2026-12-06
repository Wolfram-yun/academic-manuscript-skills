# plan.json 规格

## 顶层字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `docx` | 是 | 源 `.docx` 文件绝对路径。Windows 下用双反斜杠或正斜杠 |
| `backup_dir` | 否 | 改前备份目录（也可通过 CLI `--backup-dir` 指定）。未指定时自动探测 `<cwd>/_backup` 或唯一的 `<cwd>/output/*/_backup`；改写桌面稿时严禁落在桌面 |
| `out` | 否 | 可选：将改后结果写到独立路径（也可通过 CLI `--out` 指定） |
| `anchor` | 与 `edits` 二选一 | 单段模式：段落定位，见下 |
| `replace` / `pairs` | 单段模式二选一 | 单段新文本或逐句替换数组（不可同时提供） |
| `edits` | 与单段字段互斥 | 批量模式：编辑对象数组，每项含 `anchor` + `replace`/`pairs`（可选 `allow_unnumbered`/`allow_hazards`） |
| `allow_unnumbered` | 否 | 布尔值，允许修改无 `〈n〉` 前缀的正文段（题录段仍强制禁止） |
| `allow_hazards` | 否 | 布尔值，允许 `--write` 修改含批注/书签/换行等锚点的段落 |
| `ref_fingerprints` | 否 | 编号/符号标记（如 `"115"` 或 `"NEW:Kerr2026"`）到 `{author, year, title, doi, citation_full}` 的指纹映射；dry-run 时按标题指纹/DOI 自动对齐 Word 内当前真实编号并输出 `[自动对号]`，找不到则报红牌 `E_CITE` 停手 |
| `refs` | 否 | 联动元数据：`{"in_docx": [...], "need_import": [...], "removed": [...]}`；`need_import` 非空时入队状态标为 `waiting_endnote_import`，用户插进 Word 后 `--apply-queue` 自动按指纹识别放行 |
| `note` | 否 | 备注，只回显不参与运算 |

## 指纹对号与符号标记（联动扩展）

- 当方案附带 `ref_fingerprints` 或 `refs` 时，允许在正文里写符号占位符（如 `[[17,NEW:Kerr2026]]`），或携带发生编号位移的旧编号（如 `[[115]]`）：
  - **自动对号**：`cite_docx.resolve_plan_fingerprints` 先按 DOI、再按标题指纹（+ 第一作者姓氏与年份）匹配当前 `.docx` 内的 EndNote 记录；编号发生位移时自动重映射并打印 `[自动对号]`，且在 `pairs` 模式下兼容匹配已位移的旧句；
  - **红牌拦截**：若 `NEW:` 或指纹文献尚未插入 Word，引擎以 `E_CITE`（退出码 `2`）停手并打印待导入 EndNote 的完整题录清单，等待用户在 Word 插好后再重跑 `--apply-queue`；
  - **多条冲突停手**：若同一指纹命中稿内多条重复 EndNote 记录且无法消歧，直接报 `E_CITE` 停手。
- **向后兼容**：未提供 `ref_fingerprints` 与 `refs` 的传统 `plan.json` 行为完全不变（非数字标记仍立即报 `E_CITE`）。

## anchor

```json
{"marker": "〈32〉"}                      // 段号前缀
{"contains": "Radiotherapy directly"}    // 首句指纹，必须全文唯一
{"index": 29, "expect": "〈32〉"}         // 段落索引 + 期望片段
```

`index` 是 python-docx 的段落序号，**不等于**段号。空段或无段号残段会让两者错位，优先用 `marker` 或 `contains`。

## 引用标记与行内格式标签

正文里引用一律写 `[[17,104]]`：

- 数字可带区间：`[[115-117]]`（连续 >= 3 篇自动压缩为 ASCII `-` 区间；2 篇保持 `91,92`）；
- 组内乱序会自动排序（`[[104,17]]` → `17,104`），记录随之配对；
- 重复编号自动去重（`[[17,17]]` → `17`），空格与 en-dash `–` 自动规范化；
- **非法输入必停**：反向区间（如 `[[117-115]]`）、`0`/负数或非数字片段会直接报 `E_CITE` 停手；
- 一个标记 = 一个 EndNote 域。要分两处就写两个标记，不要用分号硬塞。

**不要**把数字直接贴在词后（`limited17,104`）——引擎无法区分它与剂量数字。

行内格式支持配对标签：

- `<i>...</i>`（斜体，如基因名 *Spp1*、拉丁词 *in vivo*）
- `<b>...</b>`（粗体）
- `<sup>...</sup>`（非引用上标，如 `CD8<sup>+</sup>`、`CD38<sup>hi</sup>`）
- `<sub>...</sub>`（下标，如 `CO<sub>2</sub>`）
- 裸比较符（如 `p < 0.05`、`≤ 2 Gy`）或未闭合标签保留为普通文本，不会被误解析。

## pairs 与 replace 规则

- `replace` 与 `pairs` 不可同时出现，否则报 `E_PLAN`。
- `pairs` 在**带 `[[...]]` 标记的整段字符串**上按顺序执行，`old` **可以**包含 `[[17,104]]` 标记，且必须在当前字符串内**唯一命中**（否则 `E_PAIR`）。
- `pairs` 仅重发被替换片段的格式，**段内未改动字符保留原有 `rPr`（斜体/上标/粗体不丢失）**；新文本中的引用可与同段已有 `<Cite>` XML 优先配对，再回退全局索引。

## 引擎行为

1. 扫描全稿正文及去重后的表格单元格，构建 `编号 -> EndNote <Cite>` 索引（题录行 + 标题指纹优先，再回退域内位置映射）。
2. 解析目标段落 → `text` / `cite` / `foreign` 令牌序列与字符级格式表 `rpr_map`，同时检查结构风险锚点（`comment`/`bookmark`/`footnote`/`drawing`/`line_break`/`track_change`/`hyperlink`）。
3. 分离段号 `〈n〉`（兼容独立 run、与首词合并 run、以及拆分 run），禁止改写参考文献题录段。
4. 执行 `replace` 或 `pairs`，解析 `[[...]]` 标记，规范化编号并构建 10-run 原生 EndNote 域（`DisplayText` 注入首个 `<Cite>` 的 `</RecNum>` 后，双份 `fldData` 保持一致）。
5. 校验：解析工作区备份目录并拦截桌面备份 → 锁检查前置 → 先拷贝改前原件至工作区 `_backup/` 并校验字节数 → 写 `.stage` → zip 包校验 → `os.replace` 原子落盘 → 重新打开校验段落数、字符数、域数、上标 run 数与 `fldData` 负载完整性。

## 失败码与退出码

| 失败码 | 退出码 | 触发 | 磁盘是否被改 |
|---|---|---|---|
| （正常） | `0` | dry-run 或写盘复检通过 | dry-run 否 / `--write` 是 |
| `E_CITE` | `2` | 编号无法在稿内解析、区间倒写或非法标记 | 否 |
| `E_ANCHOR` | `3` | 段号/指纹/index 定位失败、缺段号未授权、或命中题录段 | 否 |
| `E_LOCK` | `4` | 目标被 Word 占用（不留 `.stage`） | 否 |
| `E_PLAN` / `E_FIELD` / `E_PAIR` / `E_HAZARD` / `E_ZIP` | `5` | 方案冲突、含外来有字域、原句不唯一、含未放行结构风险、或包校验失败 | 否 |
| `E_BACKUP` | `6` | 改写桌面稿时备份目录落在桌面或备份校验失败 | 否 |
