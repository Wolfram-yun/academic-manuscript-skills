---
name: para-ref-audit
description: >-
  Single-paragraph reference attribution audit workflow that splits one paragraph at a time
  into falsifiable claims, retrieves 4-tier full texts (local Zotero PDF, Europe PMC XML,
  free OA, abstract fallback), extracts compact keyword/dose evidence packets (<=150 lines/paper)
  with Python to prevent context blowup, and outputs structured four-verdict judgments,
  document-type tags, and verbatim English quotes without rewriting or giving edit advice.
  In Antigravity, runs 0-token local script extraction directly first and dispatches swarm on demand (Hydrogen M fetcher only for synonym expansion or PDF figure-page reading; blank-context Neon High verifier).
  Triggers: "核验这一段引用", "查这一段文献", "逐句拆断言四判", "抽证据包",
  "para-ref-audit", "audit this paragraph's citations", "verify paragraph references".
  Not for metadata-only verification (use nature-ref-verifier or verify-refs) or batch
  manuscript/report rewriting (use ref-claim-attribution-audit).
---

# para-ref-audit — 单段引用断言核验（含证据包与 Swarm 防爆上下文流）

> 本技能只做**事实核验与判定**，**不做润色、不改稿、不给改法**。
> 完整判据表、四判示例、文型表与输出模板见 [references/output-and-rules.md](./references/output-and-rules.md)。

## 一、 核心红线（开工先读）

1. **一次只核一段**：用户给哪一段就核哪一段，核完停下等下一段，不主动往后翻。
2. **只读原稿**：禁止修改、覆盖、重命名用户的原始 `.docx` 或规则文件；不改动上标与正文。
3. **只报判定，不给建议（§7）**：严禁出现「建议改为」「应该删掉」「可以换成」「建议重写」等改写意见；除非用户明确要求，否则不主动检索替代文献。但须在判定中把`偏移`明确拆标为 **`[硬边界偏移]`**（漏写会说谎的实验/统计/分期条件）与 **`[台账局限]`**（原研常规方法学遗憾），并附客观证据上限标签（`T1`–`T5`），供下游改稿参考。
4. **全文底线与锚点安全（§4）**：优先 Zotero 本地 PDF → Europe PMC `fullTextXML` / NCBI PMC `efetch` XML（须同时覆盖无 `<sec>` 直挂 `<body>` 正文及 `<floats-group>` 图注）→ 公开免费 OA → 摘要兜底；**禁止只读摘要就下「不支持」或「0 次」**，禁止凭标题下结论；定位文献时优先用**标题作安全锚点**，防范 DOI/PMID 错位污染。
5. **逐字引语零省略**：`原文命中句` 必须是原文字面连续摘录（禁止使用 `...` / `…` 拼接）。
6. **防爆上下文铁律（§12）**：**严禁把整篇论文 PDF/TXT 直接 `read_file` 塞进主对话**。必须先跑脚本抽 `evidence_packet.txt`（单篇 ≤ 150 行），脚本终端输出 ≤ 30 行，不重复 `read_file` 同一文件。

## 二、 工作区规则与联动台账自动发现（按需挂载）

开始核验前，先用轻量化侦察检查当前工作区是否存在项目级核验规则（如 `REF_CHECK_RULES.md` 或 `output/structure_1101/REF_CHECK_RULES.md`）以及三方联动台账（`_manuscript_sync/<doc_slug>/state.json`）：
- 若存在项目规则：读取其中的只读稿件路径、段号正则（如 `^\s*〈(\d+)〉`）、进度登记区（确认待核段号与已核排除列表），但**不要改动该规则文件本身**。
- 若存在联动台账（可通过 `python ../para-docx-edit/scripts/manuscript_sync.py status --para <N>` 查看，或由 `extract_paragraph_refs.py` 自动读取）：
  - 若终端打印 `[联动提醒]`（表明本段刚被 `para-docx-edit` 改写落盘、旧核验已标为过期），先向用户简报改过的句子、新增/移出引文与旧核验报告路径，默认建议走 **`--incremental` 增量复核**（仅精查改动句与新增引文，同时保留全段上下文），并保留用户拍板改走整段重核的选项。
  - **核验完并落盘 `ref_checks/para_<id>.md` 后**，运行 `python ../para-docx-edit/scripts/manuscript_sync.py record-audit --para <N> --report <report_path> --docx <docx_path> --scope <incremental|full> --summary "..."` 消除过期红标并同步刷新本地 `HISTORY.md` 与 Obsidian `Figures-Manuscript` 看板（全程不改动 `.docx` 原稿与 `REF_CHECK_RULES.md`）。
  - **默认强制收尾（交由 `para-nlm-sync` 技能仅转 MD 同步至 Google NotebookLM，缺全文报完整题注）**：核验落盘且 `verifier` 已结束之后，**默认必须自动调用 `para-nlm-sync`**（`scripts/pdf_nlm_sync.py --manifest ... --report ... --upload --expected-email researcher@example.com`，或本地兼容入口 `scripts/prepare_nlm_bundle.py`），经 `nlm.exe` CLI 将全部已取得原文的文献（PDF/XML/TXT 统一转为干净学术 `.md`）与核验报告去重上传至锁定账号 **`researcher@example.com`** 的项目 MD 笔记本（**不传 PDF**；仅用户明说「不传 NLM」时跳过）。**未找到原文的文献跳过上传，必须在回复中展示完整题注**待用户补交 PDF 后再转 MD 导入。详见 §3.5。
- 若上述文件均不存在：直接处理用户提供的 `.docx`、`.md`、纯文本段落与文献列表。

## 三、 入口模式（默认单窗 `/swarm` 两档接力，兼容跨端双窗）

在长窗口中途切换模型会清空提示缓存，因此严禁原地切模型；按当前客户端能力选择以下模式：

### 首选模式：0-Token 本地抽包 + 按需 `swarm` 精判（Antigravity 默认省额流）
**明确执行指令**：在具备 `swarm` 工具的客户端（如 Antigravity）中，只要触发本技能且用户未明确要求「不用 swarm」，即按以下省额门禁执行（无需用户每次手打 `/swarm`）：
1. **协调者（Coordinator，主对话窗口）**：推荐优先选 **Flash / Hydrogen** 轻量模型做纯派活、跑脚本与汇总（避免用 `Neon High` 额度在主窗充当传话筒；把 `Neon High` 额度 100% 留给 `verifier` 精判）。若需要开 `swarm`，先调用 `swarm(action="models")` 确认可用的 **Hydrogen M** 与 **Neon High** 确切模型名称，**不亲自读论文原文或下载日志**。
2. **阶段 A — 默认直跑 0-Token 本地抽包，仅缺词/读图时按需派 `fetcher`**：
   - **首选由协调者直接运行 1 条 0-Token 命令（[scripts/fetch_audit_packet.py](./scripts/fetch_audit_packet.py)）**，零额外模型起步价：
     - 定位为「**一步拉全文 + 单篇句频自适应粗切**」（`build_delta_packet.py` 自动按单篇句频将 >25% 空气词降权至 `1.0`、将 <5% 稀有靶点/剂量词提权至 `4.5`，短文 <20 句豁免，零误伤旁证论文）：`python <skills_dir>\para-ref-audit\scripts\fetch_audit_packet.py --docx <docx> --para <N> --out <out>`（已配好 `queries.json` 时加 `--queries queries.json`；增量复核加 `--incremental`；单篇重切支持 `--refs <id>`）。
   - **仅当出现以下两类情况之一时，才按需调用 `swarm(action="add", name="fetcher", model="<Hydrogen M 模型名>")`（空白上下文起步，干完即 `kill`）**：
     1. 遇到**中文段落**（`[CHINESE_PARA_WARN]`）、0 命中/低关键词命中（`[ZERO_HIT_REFS]` / `[LOW_KW_HIT_REFS]`），或段落涉及抑制剂代号/细胞系/缩写同义语义，`Hydrogen M` 读极小的 `paragraph_input.json` 补出英文同义词 `queries.json`，随后加 **`--from-cache`** 秒级重切（**严禁跳过同义词导致下游漏证据，也严禁重新联网抓全文**）：`python <skills_dir>\para-ref-audit\scripts\fetch_audit_packet.py --out <out> --queries <out>/queries.json --from-cache`。
        - **广谱词/隐含代号漏切 3 步速修**：当稿件只写泛称药物/瘤种/俗称（如 `CSF-1R blockade`、`colorectal tumours`），或下游 `Neon High` 准备判「不支持/未提及」却发现包内缺对应 `[RESULTS]`/`[FIG_LEGEND]` 时：① 从该篇已切出的 `[ABSTRACT]`/`[METHODS]` 首段抄出论文原装代号（如 `BLZ945`、`MC38`、`γH2AX`）；② 只为该 1–2 篇写 `queries.json` 并删去广谱泛词；③ 运行 `fetch_audit_packet.py --out <out> --queries <out>/queries.json --refs <id> --from-cache` 1 秒单篇重切。
     2. **PDF 关键图页预渲染 + `Hydrogen M` 预读星号**：局部 PDF 正文缺失具体剂量星号或存在 PDF 符号畸变（如吞掉 `★`）时，跑 [scripts/render_fig_pages.py](./scripts/render_fig_pages.py) 自动导出目标 `Fig.` PNG，由 **`Hydrogen M` 直接看图把柱状图星号（`* / ** / *** / ns`）与分组名整理为 ≤10 行 `[FIG_VISUAL_TABLE]` 附入证据包**，避免下游 `Neon High` 消耗昂贵视觉轮次。
   - （原有拆分脚本 [scripts/extract_paragraph_refs.py](./scripts/extract_paragraph_refs.py)、[scripts/build_evidence_packet.py](./scripts/build_evidence_packet.py)、[scripts/build_delta_packet.py](./scripts/build_delta_packet.py) 与 `../para-nlm-sync/scripts/match_local_pdfs.py` 仍完整保留供单篇定向补跑。）
   - 若派出了 `fetcher`，在公告板只回报 **≤ 30 行**状态简表（各篇来源层级、行数/KB、命中数、0 命中警告）及产物绝对路径，落盘后协调者立即调用 `swarm(action="kill", name="fetcher")` 结束该工人。
3. **阶段 B — 调用 `swarm(action="add", name="verifier", model="<Neon High 模型名>", ...)`（如 `gemini-4-neon-high`；常规不开 XHigh，空白上下文起步）**：
   - **不继承** `fetcher` 的上下文（禁止设 `fork`）；只读本技能规则、段落原文、`paragraph_input.json` 与精简证据包（含 `[FIG_VISUAL_TABLE]`，零图片 token 直判；仅遇矛盾原图时才按需复查）。
   - 对 0 命中且准备判「不支持」或「方向相反」的条目，先核对证据包中的 `[OUTLINE_FALLBACK]`；确需扩词时仅针对该单篇补跑 `build_evidence_packet.py --only <N>` 或 `build_delta_packet.py --refs <N>`。
   - 按 [references/output-and-rules.md](./references/output-and-rules.md) §6 三段式格式输出判定落盘后，**直接调用 0 Token 脚本 [scripts/audit_qa_merge.py](./scripts/audit_qa_merge.py) `qa` 完成 §7 禁语、引语零省略号、残留仅摘要与全文子串自动门禁（<1 秒）**，严禁耗费数分钟模型轮次做手工逐条自检；多片合稿与交接速查包统一由协调者运行 `audit_qa_merge.py merge` 一键生成。
4. **工人数与分片止损**：
   - **全新空白 Neon High 单窗豁免**：若当前 Antigravity 主窗口**本身就是全新开启、无改稿/聊天污染的空白 `Neon High` 会话**，且待核 `≤ 5` 篇纯文本证据包，可直接在本窗执行阶段 B 精判并省去额外 `swarm` 起步价；
   - 常规 XML/纯文本核验：`≤ 5` 篇文献只派 `1` 个 `verifier`（避免每名工人 ~3 万 token 底噪拆过碎）；
   - **PDF 原图重度小批次提速**：若待核 `3–5` 篇中包含 **≥ 3 篇非标准出版商 PDF 或需密集核查原图**，拆成 **2 名并行 `verifier`（每人 2 篇）**以砍半墙钟时间；
   - **≥ 6 篇文献**时，使用 `swarm(action="add", name="verifier", tasks=[...])` 按每批 **4–5 篇**分片并行派发；所有产物落盘后及时 `kill` 工人。

### 兼容模式 A：单窗直跑（用户明确说「不用 swarm」或客户端无 `swarm` 工具且文献 ≤ 5 篇）
依次执行上述阶段 A 的 1–3 步与阶段 B 的核验步骤，全程不中途切模型；≥ 6 篇时改按每批 4–5 篇派发只读子代理隔离上下文。

### 兼容模式 B / C：手动双窗接力（IDE Agent / Hermes 等无 `/swarm` 环境）
- **模式 B（Hydrogen M 抽证据包）**：执行 `extract_paragraph_refs.py` + `queries.json` + `build_evidence_packet.py`，核对文件落盘后输出 ≤ 30 行状态简表即**停止**，提示用户新开高阶模型空白窗口跑模式 C。
- **模式 C（Neon High 精判）**：跳过下载，直接读段落原文、`paragraph_input.json` 与 `delta_evidence_packet.txt`（兼容旧版 `evidence_packet.txt`），按 §6 输出并落盘 `<workspace>/ref_checks/para_<id>.md`。

### 3.5 默认强制收尾：联动 `para-nlm-sync` 沉淀共享库并仅传 MD 同步至 NotebookLM
> 定位边界：NotebookLM 仅作为**文献全文 Markdown 与核验报告的精读问答库**，不充当 `polish / edit / ref-audit` 实时状态总线（状态总线仍为 `_manuscript_sync/` + Obsidian）。除非用户当轮明确指示「不传 NLM」，否则每次核验或查找到新文献后**必须默认自动执行本步**。

1. **跨段共享缓存（防重下、防删除）**：`build_evidence_packet.py` 默认将抓到的 OA PDF（`_library/pdfs/`）、PMC XML（`_library/xml/`）与全文块（`_library/blocks/`）持久化写入 `<workspace>/ref_checks/_library/`；后续段落再引用同一篇（按 `PMID` / `DOI` / 标题指纹匹配）时自动复用缓存不再重抓（仅传 `--refresh-cache` 时才强制重抓）。
2. **调用 `para-nlm-sync` 一键转 MD 同步（仅传 MD、不传 PDF、缺全文报完整题注）**：核验落盘后，只需运行 **1 条命令**：
   ```powershell
   python ../para-nlm-sync/scripts/pdf_nlm_sync.py --manifest <out>/packet_manifest.json --report ref_checks/para_<id>.md --upload --expected-email researcher@example.com
   ```
   （本技能目录下的 `scripts/prepare_nlm_bundle.py` 亦作为兼容入口自动转发至 `para-nlm-sync`。）全部已取得原文的文献（PDF/XML/TXT）统一转为干净学术 `.md` 与核验报告一并上传至锁定账号 `researcher@example.com` 的项目 MD 笔记本（**不传 PDF**，SHA-256 防重传）；**未找到原文的文献跳过上传，且必须在回复中向用户展示完整题注**，待用户找来原文 PDF 后再转 MD 补传。详见 [para-nlm-sync/SKILL.md](../para-nlm-sync/SKILL.md)。

### 3.6 补交全文闭环：拿到原文必自动补充核验（强制）
凡此前因付费墙、PMC 禁运等原因在审计报告中标为**「仅摘要核验」**的文献，一旦后续由用户补交 PDF 或经其他渠道获取到完整原文：
1. 先按 §3.5（`para-nlm-sync`）将全文转为干净学术 `.md` 并导入项目 MD 笔记本（若远端存在旧摘要占位卡则同步清除）；
2. **必须自动补跑一次定向全文校核**（本地 0-Token 脚本从新全文抽 `<= 150` 行证据包，仅缺词/读图时按需派 `Hydrogen M` -> 空白上下文 `Neon High` 精判，重点核查 Results / Methods / Figure legends 与 §5.5 全部暗雷），将原报告中所有「仅摘要核验」条目替换为 100% 全文核验判定、零省略号逐字英文原话、`T1–T5` 证据档位与二分偏移（`[硬边界偏移]` / `[台账局限]`）；
3. 回写并更新对应审计报告与交接汇总包，同时将更新后的审计报告 `.md` 同步覆盖至项目 NotebookLM MD 笔记本（清除旧版重复报告）。

## 四、 环境与防卡死规范

- **Python 运行环境**：直接调用 `python`（确认已装 `python-docx`、`pymupdf`、`requests`）；禁止写死特定客户端私有虚拟环境路径。
- **网络与本地接口**：
  - 本地 Zotero 接口（`localhost:23119`）强制 `trust_env = False`；外网请求（Europe PMC / PubMed / OA）优先直连，遇 `ConnectionError`/`Timeout` 自动切换系统代理（`trust_env = True`）重试一次，不再全局锁死 `NO_PROXY=*`。
  - PubMed `esearch` / `esummary` / `efetch` **一律使用 GET**（禁止 POST）。
  - 所有联网及外调命令必须配置单次超时（默认 15s）与外层硬超时兜底（如 `WaitForExit(30000)`）。
  - 在 Windows PowerShell 中直接调用 `python` 运行脚本，避免单条命令串联多个 `Start-Process -RedirectStandardOutput` 导致缓冲静默卡死。
  - 遇到 HTTP 403、CAPTCHA 或 PMC PoW（`window.ncbi.pmc.pow.init`）立即停步记录并自动降级至摘要（标注「仅摘要核验」），绝不绕过访问控制。
