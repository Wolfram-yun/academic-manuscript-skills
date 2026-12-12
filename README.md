# academic-manuscript-skills

[English](#english) | [简体中文](#简体中文)

---

<a id="english"></a>
## English

A rigorous AI agent skill suite and deterministic Python toolchain for **scientific manuscript restructuring, full-text citation verification, claim-safe paragraph polishing, and EndNote-preserving `.docx` editing**.

### Included Skills

| Skill | Role | Core Scripts & Capabilities |
|---|---|---|
| [`paper-structure`](./skills/paper-structure/SKILL.md) | Whole-manuscript structural harness | `spine.py` — deterministic reverse outline, IMRD / narrative-review checks, survey-list & theme-overlap detection |
| [`para-ref-audit`](./skills/para-ref-audit/SKILL.md) | Full-text retrieval & citation audit | `fetch_audit_packet.py`, `build_evidence_packet.py`, `build_delta_packet.py`, `audit_qa_merge.py` — Zotero/EPMC/NCBI/OA 4-tier retrieval, sentence-frequency delta slicing (`<=140` lines / `<=14 KB`), verbatim quote verification |
| [`para-language-polish`](./skills/para-language-polish/SKILL.md) | Paragraph polishing & attribution guard | Single-paragraph structural polish SOP with claim-strength boundary rules & revision plan staging |
| [`para-docx-edit`](./skills/para-docx-edit/SKILL.md) | EndNote-safe `.docx` editor & sync ledger | `cite_docx.py`, `apply_plan.py`, `manuscript_sync.py` — preserves `w:fldChar` EndNote XML fields & inline formatting, enforces non-Desktop backup (`E_BACKUP`), tracks stale audits |
| [`oa-fulltext-verify`](./skills/oa-fulltext-verify/SKILL.md) | Legal OA XML & PDF integrity guard | `fetch_pmc_fulltext.py`, `verify_pdfs.py` — official NCBI `efetch` + Europe PMC JATS XML full-text retrieval, 4-point PDF integrity check, AM/Preprint flagging, DOI mismatch guard & SHA-256 deduplication |
| [`para-nlm-sync`](./skills/para-nlm-sync/SKILL.md) | Markdown-only NotebookLM sync | `pdf_nlm_sync.py`, `match_local_pdfs.py` — converts PDF/JATS XML/TXT to clean Markdown, blocks scanned/garbled files (`[NLM_TEXT_BLOCKED]`), auto-tags `[Type: Primary]` vs `[Type: Review]`, SHA-256 deduplication & optional account-email lock |
| [`workflow-architect`](./skills/workflow-architect/SKILL.md) | Cross-agent workflow design | 6-role separation blueprint (0-token scripts + lightweight dispatcher + isolated high-reasoning reviewer + local SSOT ledger) |

### Tri-Skill Synchronization Loop

```text
para-language-polish ──(stage plan)──▶ para-docx-edit ──(record edit + mark stale)──▶ para-ref-audit
         ▲                                                                                   │
         └──────────────────────────(record audit + clear stale flag)────────────────────────┘
```

### Installation & Environment Variables

1. **Install Python dependencies**:
   ```bash
   pip install -r requirements.txt
   ```
2. **Mount into your AI agent**:
   - **Antigravity**: Place this repository in your plugins directory (`plugin.json` + `skills/`).
   - **Claude Code / Codex / Open-Standard Agents**: Copy the seven folders under `skills/` into your agent's `skills/` directory (keep `para-ref-audit`, `para-docx-edit`, `para-nlm-sync`, and `oa-fulltext-verify` as siblings so cross-skill imports resolve).
3. **Optional environment variables**:
   - `ZOTERO_DATA_DIR`: Path to your local Zotero data directory (defaults to `~/Zotero`).
   - `NCBI_EMAIL` / `UNPAYWALL_EMAIL`: Contact email passed to NCBI E-utilities / Europe PMC / Unpaywall / OpenAlex polite pools.
   - `NLM_EXPECTED_EMAIL`: Expected Google account email enforced by `pdf_nlm_sync.py` when syncing NotebookLM.
   - `OBSIDIAN_FIGURES_VAULT`: Optional Obsidian vault path for mirroring the human-readable sync dashboard.
   - `OBSIDIAN_PERSONAL_VAULT_TOKENS`: Comma-separated path tokens guarded against accidental writes (defaults to `personal-vault`).

### Running the Synthetic Unit Tests

```bash
python -m unittest discover -s skills/para-docx-edit/scripts -p "test_synthetic_smoke.py"
python -m unittest discover -s skills/oa-fulltext-verify/scripts -p "test_oa_fulltext_verify.py"
```

---

<a id="简体中文"></a>
## 简体中文

面向**英文科研论文重构、引文原文四判核验、科学断言边界润色与保留 Word EndNote 域原位改稿**的 AI Agent 技能套件与确定性 Python 工具链。

### 包含技能

| 技能 | 定位 | 核心脚本与能力 |
|---|---|---|
| [`paper-structure`](./skills/paper-structure/SKILL.md) | 整稿骨架逆向诊断 | `spine.py` — 自动提取段首主张脊柱，检测 IMRD 比例、综述罗列病（survey-list）与主题重叠 |
| [`para-ref-audit`](./skills/para-ref-audit/SKILL.md) | 原文四层抓取与引文四判 | `fetch_audit_packet.py`、`build_evidence_packet.py`、`build_delta_packet.py`、`audit_qa_merge.py` — 0-Token 抓取 Zotero/EPMC/PMC 全文并按句频自适应切片（`<=140` 行），硬拦截无省略号原话引用 |
| [`para-language-polish`](./skills/para-language-polish/SKILL.md) | 单段精修与归因护栏 | 严格对齐原文证据强度的学术改写规范与成对改稿方案入队 |
| [`para-docx-edit`](./skills/para-docx-edit/SKILL.md) | EndNote 域无损改稿与联动台账 | `cite_docx.py`、`apply_plan.py`、`manuscript_sync.py` — 完整保留 Word `w:fldChar` 域与局部格式、强制非桌面备份（`E_BACKUP`）、三技能状态联动与过期消标 |
| [`oa-fulltext-verify`](./skills/oa-fulltext-verify/SKILL.md) | 合规 PMC 官方全文与 PDF 验真 | `fetch_pmc_fulltext.py`、`verify_pdfs.py` — 仅走 NCBI `efetch` + Europe PMC 官方免费 JATS XML，四步 PDF 验真、非正式版（AM/Preprint）标注、DOI 防错拦截与同哈希去重 |
| [`para-nlm-sync`](./skills/para-nlm-sync/SKILL.md) | 文献转干净 MD 同步 NotebookLM | `pdf_nlm_sync.py`、`match_local_pdfs.py` — PDF/XML/TXT 转学术 Markdown、坏文本扫描空壳自动拦截（`[NLM_TEXT_BLOCKED]`）、一手原研/综述自动打标（`[Type: Primary]`/`[Type: Review]`）、SHA-256 去重上传并支持账号邮箱强锁定 |
| [`workflow-architect`](./skills/workflow-architect/SKILL.md) | 跨端六角色工作流架构师 | 沉淀质量优先、0-Token 确定性脚本与强模型隔离盲审的建流方法论与门禁清单 |

### 安装与配置

1. **安装依赖**：
   ```bash
   pip install -r requirements.txt
   ```
2. **挂载至客户端**：
   - **Antigravity**：整仓放入插件目录即可通过 `plugin.json` 自动挂载。
   - **Claude Code / Codex / 其他 Agent**：将 `skills/` 下的 7 个技能文件夹以同级目录放入客户端 `skills/` 中（保持同级以确保跨技能脚本联动）。
3. **可选环境变量**：
   - `ZOTERO_DATA_DIR`：本地 Zotero 数据目录（默认为 `~/Zotero`）。
   - `NCBI_EMAIL` / `UNPAYWALL_EMAIL`：NCBI E-utilities / Europe PMC / Unpaywall / OpenAlex 礼貌池联系邮箱。
   - `NLM_EXPECTED_EMAIL`：NotebookLM CLI 上传时强制校验的账号邮箱。
   - `OBSIDIAN_FIGURES_VAULT`：用于镜像导出人类可读改稿总控台的 Obsidian 仓库路径（可选）。
   - `OBSIDIAN_PERSONAL_VAULT_TOKENS`：禁止脚本误写的个人库路径关键字（逗号分隔，默认 `personal-vault`）。

### 运行合成回归测试

```bash
python -m unittest discover -s skills/para-docx-edit/scripts -p "test_synthetic_smoke.py"
python -m unittest discover -s skills/oa-fulltext-verify/scripts -p "test_oa_fulltext_verify.py"
```

## License

[MIT License](./LICENSE)
