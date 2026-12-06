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
| [`para-nlm-sync`](./skills/para-nlm-sync/SKILL.md) | Markdown-only NotebookLM sync | `pdf_nlm_sync.py`, `match_local_pdfs.py` — converts PDF/JATS XML/TXT to clean Markdown, SHA-256 deduplication, optional account-email lock |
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
   - **Claude Code / Codex / Open-Standard Agents**: Copy the six folders under `skills/` into your agent's `skills/` directory (keep `para-ref-audit`, `para-docx-edit`, and `para-nlm-sync` as siblings so cross-skill imports resolve).
3. **Optional environment variables**:
   - `ZOTERO_DATA_DIR`: Path to your local Zotero data directory (defaults to `~/Zotero`).
   - `UNPAYWALL_EMAIL`: Contact email passed to Unpaywall/OpenAlex polite pools.
   - `NLM_EXPECTED_EMAIL`: Expected Google account email enforced by `pdf_nlm_sync.py` when syncing NotebookLM.
   - `OBSIDIAN_FIGURES_VAULT`: Optional Obsidian vault path for mirroring the human-readable sync dashboard.
   - `OBSIDIAN_PERSONAL_VAULT_TOKENS`: Comma-separated path tokens guarded against accidental writes (defaults to `personal-vault`).

### Running the Synthetic Unit Tests

```bash
python -m unittest discover -s skills/para-docx-edit/scripts -p "test_synthetic_smoke.py"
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
| [`para-nlm-sync`](./skills/para-nlm-sync/SKILL.md) | 文献转干净 MD 同步 NotebookLM | `pdf_nlm_sync.py`、`match_local_pdfs.py` — PDF/XML/TXT 转学术 Markdown，SHA-256 去重上传并支持账号邮箱强锁定 |
| [`workflow-architect`](./skills/workflow-architect/SKILL.md) | 跨端六角色工作流架构师 | 沉淀质量优先、0-Token 确定性脚本与强模型隔离盲审的建流方法论与门禁清单 |

### 安装与配置

1. **安装依赖**：
   ```bash
   pip install -r requirements.txt
   ```
2. **挂载至客户端**：
   - **Antigravity**：整仓放入插件目录即可通过 `plugin.json` 自动挂载。
   - **Claude Code / Codex / 其他 Agent**：将 `skills/` 下的 6 个技能文件夹以同级目录放入客户端 `skills/` 中（保持同级以确保跨技能脚本联动）。
3. **可选环境变量**：
   - `ZOTERO_DATA_DIR`：本地 Zotero 数据目录（默认为 `~/Zotero`）。
   - `UNPAYWALL_EMAIL`：Unpaywall / OpenAlex OA 检索礼貌池联系邮箱。
   - `NLM_EXPECTED_EMAIL`：NotebookLM CLI 上传时强制校验的账号邮箱。
   - `OBSIDIAN_FIGURES_VAULT`：用于镜像导出人类可读改稿总控台的 Obsidian 仓库路径（可选）。
   - `OBSIDIAN_PERSONAL_VAULT_TOKENS`：禁止脚本误写的个人库路径关键字（逗号分隔，默认 `personal-vault`）。

### 运行合成回归测试

```bash
python -m unittest discover -s skills/para-docx-edit/scripts -p "test_synthetic_smoke.py"
```

## License

[MIT License](./LICENSE)
