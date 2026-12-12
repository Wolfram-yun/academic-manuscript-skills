---
name: para-nlm-sync
description: >-
  Convert local or fetched fulltext PDFs, PMC XMLs, and TXTs to clean academic Markdown
  (pymupdf4llm with PyMuPDF and JATS XML structured parser) and automatically upload ONLY
  converted Markdown (plus audit/analysis reports) into a single locked per-project Google
  NotebookLM notebook via nlm CLI with strict Google account locking (researcher@example.com)
  and SHA-256 deduplication. Never uploads PDFs by default; skips papers without full text and
  outputs their complete bibliographic citations so the user can supply the PDFs for later MD
  conversion and import. Mandatory auto-sync after any new literature retrieval or ref audit
  unless the user explicitly opts out.
  Triggers: "PDF转Markdown并上传NotebookLM", "同步文献到NotebookLM",
  "pdf转md上传", "para-nlm-sync", "upload pdfs to notebooklm".
---

# para-nlm-sync — 文献原文转 Markdown 强制同步至 NotebookLM（仅传 MD，缺全文报完整题注）

> 核心原则：**凡通过核验、检索或下载获取到新文献原文，默认必须自动转为干净学术 Markdown 并上传至项目专属 NotebookLM 笔记本（仅传 MD，不传 PDF）**；仅当用户明确声明「不传 NLM」时跳过。**未找到原文的文献不上传摘要占位卡，必须在回复中列出完整题注**，待用户找来原文 PDF 后再转为 MD 补导入。

## 一、 四条硬红线

1. **全链路强制自动触发（默认必做）**：
   - 凡经 `para-ref-audit`、`scansci-pdf`、`nature-downloader`、`fulltext-retrieval` 或任意单篇 OA/PMC 检索获取到新文献原文（PDF / PMC XML / TXT）或核验分析报告，收尾阶段**默认自动执行** `pdf_nlm_sync.py --upload` 同步入库；
   - 仅当用户当轮明确指示「不传 NLM / 跳过 NotebookLM」时才跳过。
2. **默认仅上传转化后的 Markdown（不传 PDF）**：
   - 无论本地原始文件是 PDF、PMC JATS XML 还是 TXT，一律在本地转换为干净学术 `.md`（保存至 `_library/md/`）后**只上传 `.md`** 至项目唯一的固定 NotebookLM 笔记本（`<项目名>（MD）`），**不上传 PDF**、不另建 PDF 笔记本（仅在用户明确要求传 PDF 时才加 `--include-pdf`）；
   - Zotero 原 PDF 与原始缓存文件保持绝对只读，绝不覆盖或修改。
3. **未找到原文必须展示完整题注 + 补交全文必触发补核闭环**：
   - 遇到付费墙、PMC 禁运期或仅拿到摘要的文献，默认**跳过上传**，不往 NotebookLM 塞摘要占位卡；
   - 脚本输出 `MISSING_FULLTEXT_CITATIONS` 且 Agent **必须在回复中向用户展示每篇缺全文文献的完整题注**（含作者、完整标题、期刊、年份、卷期页码、PMID、DOI 及缺文原因），待用户找来 PDF 交给 Agent 后，先立刻转 MD 去重补传；
   - **拿到全文必补充核验**：凡补交或新获取到全文的文献此前曾在任何审计报告中标为「仅摘要核验」，在转 MD 导入 NotebookLM 后**必须自动触发 `para-ref-audit` 针对该文献涉及的句子/段落补跑一次全文校核**，将原报告升级为 100% 全文核验，并把更新后的审计报告 MD 同步刷新至 NotebookLM（同时清理旧版报告或旧占位卡，保持零重复）。
4. **账号强锁定 + 单本复用 + SHA-256 防重传**：
   - 上传前强制校验 `nlm login profile list`（注意不是 `nlm profile list`）有效邮箱为 **`researcher@example.com`**（`--expected-email researcher@example.com`），并与 `nlm_state.json` 已绑定邮箱一致；不匹配即报 `E_ACCOUNT_LOCK`（退出码 `2`）停手；
   - 同一项目固定复用 `nlm_state.json` 中绑定的 1 个 MD 笔记本（按 SHA-256 防重传，支持每上传 1 个文件即时落盘的断点续传）。

## 二、 两种使用模式

### 模式 1：独立调用（用户补交 PDF / 任意本地 PDF、XML、MD 目录）
```powershell
# 可选前置（0 Token）：只读核验桌面 .docx 一致性，并按首页标题指纹匹配 Zotero 或用户补交目录中的 PDF 到 manifest
python <skill_dir>/scripts/match_local_pdfs.py --manifest <manifest.json> --pdf-dir "<补交PDF目录>" --copy-to "<workspace>/ref_checks/_library/pdfs" --write-manifest

# 转 MD 并锁定上传至项目 MD 笔记本（仅传 MD，不传 PDF，缺全文报完整题注）
python <skill_dir>/scripts/pdf_nlm_sync.py --inputs "<PDF文件或目录>" --notebook-title "<项目名>" --upload --expected-email researcher@example.com
```
* 常用参数：
  * `--recursive`：递归扫描子目录（默认跳过 `_nlm_sync/`、`_library/`、`compressed_pdfs/`、`raw_texts/`）。
  * `--notebook-title "<项目名>"` 或 `--md-notebook-id <uuid>`：绑定/复用项目 MD 笔记本（若空本无标题则自动重命名）。
  * `--report <报告1.md> [<报告2.md> ...]`：附带多份分析/核验报告一并去重上传。

### 模式 2：联动 `para-ref-audit` 与文献检索流程（默认自动收尾）
```powershell
python <skill_dir>/scripts/pdf_nlm_sync.py --manifest <manifest.json> --report <audit_report.md> --notebook-title "<项目名>" --upload --expected-email researcher@example.com
```
* 支持传入多个 `--manifest` 与多个 `--report`；
* 有全文 PDF：经 `pymupdf4llm`（`python` 已预装，双栏与严格网格表友好，忽略图片）转为干净 `.md` 上传；
* 有 PMC JATS XML：经内置结构化解析器提取 Abstract、正文章节与 `<fig>`/`<floats-group>` 图注（剔除 References 噪音）转为 `.md` 上传；
* 有全文 TXT：附加元信息头转为 `.md` 上传；
* 无全文（仅摘要/付费墙/禁运）：跳过上传并在终端及回复中打印**完整题注**，待用户补交原文 PDF 后经模式 1 一键转 MD 补传。

## 三、 文本质检拦截与一手/综述隔离规范

* **自动坏文本质检与拦截（防假上传污染笔记本）**：`pdf_nlm_sync.py` 每次将 PDF/XML/TXT 转为 `.md` 后自动执行质量审计：
  * **严重坏件自动拦截（`[NLM_TEXT_BLOCKED]`）**：扫描版空壳（有效字符 `<600` 或多页 PDF 页均 `<180` 字符）、严重 `U+FFFD` 乱码或 `(cid:N)` 字体映射损坏时，**默认拒绝上传**并自动归入 `MISSING_FULLTEXT_CITATIONS`（提示用户换清晰版 PDF 或 OCR 重排 `.docx` 后补传；仅确需强传时加 `--allow-bad-text`）。
  * **轻度异常预警（`[NLM_TEXT_WARN]`）**：检出少量乱码或疑似区间号被吞粘连（如 `2.5–3.5` 粘成 `2.53.5`）时在终端标出，方便人工核对。
* **一手原研 vs 二手综述自动标注（`[Type: Primary]` vs `[Type: Review]`）**：
  * 转出的 Markdown 头部自动写入 `**Evidence Class**: [Type: Primary]` 或 `[Type: Review]`（基于 JATS XML `article-type`、期刊名、标题与正文首屏识别），终端同步汇报 `EVIDENCE_CLASS: Primary=X | Review=Y`。
  * **NotebookLM 提问与做表铁律**：整理跨篇实验对比表、核对具体数值或检查二次转引时，**务必在来源勾选或 `-s` 参数里排除 `[Type: Review]` 来源，只锁一手原研**，且落盘正文前必须复核区间号（`~`/`–`）与跨行单位一致性。

## 四、 极简上下文原则与无 CLI 兜底

* **释放主窗上下文**：只发 1 条 `--upload` 命令并查看 `<= 30` 行终端汇总（含缺全文完整题注），禁止在主对话中逐个文件调 `notebooklm-mcp` `source_add`。
* **无 CLI 兜底**：仅当环境缺少 `nlm.exe`（退出码 `2`）时，去掉 `--upload` 生成 `nlm_upload_plan.json`，再交由 `define_subagent(EnableMCPTools=True, Model="flash")` 子代理调用 `notebooklm-mcp` 完成上传并运行 `--mark-uploaded <plan.json> --md-notebook-id <uuid>` 记账。
* **定位边界**：NotebookLM 仅作文献全文 Markdown 与核验报告的精读问答库，不替代 `_manuscript_sync/` + Obsidian 实时状态总线。
