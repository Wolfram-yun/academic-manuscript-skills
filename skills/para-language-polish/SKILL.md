---
name: para-language-polish
description: >-
  General-purpose top-tier narrative-review single-paragraph iterative revision and
  attribution-safe language polishing workflow (Mode A: 6-step single-paragraph closed
  loop from structural diagnosis, verification/search prompt drafting, 5-field bilingual
  rewriting, rule-free journal-editor language audit, pre-sealing 6-class raw-fulltext
  attribution check, to XML-verified ordered sealing bibliography; Mode B: batch 6-class
  attribution reverse-audit and 5-field correction for already-revised paragraphs).
  Defaults to dual-window physical isolation (main editing window + independent verifier
  window); supports optional Antigravity Swarm dispatch invoking para-ref-audit on
  explicit user request. Triggers: "单段精修", "综述改稿", "五栏改写", "脱规则语言体检",
  "归因反核", "封箱出题注", "para-language-polish", "narrative review paragraph polish".
  Not for standalone citation-only verification without editing (use para-ref-audit)
  or original-research IMRaD drafting.
---

# para-language-polish — 顶刊叙事综述单段精修与归因安全润色工作流

> 本技能采用**「轻量总路由 + 按需子手册」**结构，专用于高水平叙事性综述（narrative review）的逐段结构重构、语言打磨与归因反核，**与课题领域解耦**（不硬编码具体学科或项目名称）。
> 开工前**先做工作区规则侦察，再按需只读对应子手册**，不要一次性加载全部手册浪费上下文。

---

## 一、 模式路由表（按需只读对应子手册）

| 用户需求特征 | 路由模式 | 必读子手册（按需读取） |
| :--- | :--- | :--- |
| 贴入待改段落、单段结构诊断、按全文核验报告执行五栏改写、脱规则纯顶刊语言体检、封箱前归因反核、或「封箱段 N」按顺位出题注 | **Mode A：单段六步精修闭环** | [references/mode-a-single-para.md](./references/mode-a-single-para.md) |
| 对已经修改过或已封箱的若干段落执行「六类归因错位与因果越界」批量反核、排查文献串号，并输出五栏纠偏卡与更新双语稿 | **Mode B：已改段批量 6 类归因反核与纠偏** | [references/mode-b-attribution-audit.md](./references/mode-b-attribution-audit.md) |
| 需要向独立查文献窗口输出标准化的单段核验+窄口补搜 Prompt、专题四池深挖 Prompt、或已改段落 6 类归因反核 Prompt | **Prompt 模板库** | [references/prompt-templates.md](./references/prompt-templates.md) |

---

## 二、 工作区规则与联动台账自动发现（开局 30 秒侦察）

每次在新项目或新会话触发时，先轻量化检查当前工作区（及其 `output/*/` 目录）是否存在项目级规范、交接文档与三方联动台账（`_manuscript_sync/<doc_slug>/state.json`）：
1. 若存在项目级 `RULES.md`（或 `REF_CHECK_RULES.md`、`HANDOVER*.md`）：**自动读取并在本轮全程优先继承**其只读稿件路径、期刊体裁/拼写要求、上标格式（如 `<sup>...</sup>`）、缩写纪律、跨章裁定及当前进度断点；项目明确规定优先于本技能通用默认值。
2. 若当前工作区存在 `_manuscript_sync/`（运行 `python ../para-docx-edit/scripts/manuscript_sync.py status`）：自动查看 `para-docx-edit` 最近改了哪几段（含改句明细与文献增删）、哪些方案仍在待落盘队列、以及 `para-ref-audit` 哪些段落被标为「已改待复核（stale）」，在开局即向用户精准报盘。
3. 若当前工作区无上述文件：仅向用户一次性确认 **3 项通用基准参数**（① 目标期刊与拼写体系：英式 `-ise` 还是美式 `-ize`；② 只读原稿或文献映射路径；③ 本轮按 Mode A 精修新段还是 Mode B 反核已改段）。

---

## 三、 跨模式共享硬红线（9 条不可逾越）

1. **叙事综述体裁锁定**：默认按 narrative review 口径工作；若本地已安装 `nature-writing` 技能，段落与章节结构判据白名单仅限其 `paper_type/review.md` 与 `paragraph-flow.md`，严禁套用原创研究 IMRaD 或 `Results-first` 模板。
2. **原稿绝对只读与 EndNote 指纹安全**：严禁移动、重命名、覆写或删除用户桌面或个人目录下的只读 `.docx` 原稿；对齐文献编号时**必须按「第一作者 + 年份 + 标题指纹」核对**，严禁靠算术加减推算位移后的编号。
3. **五栏逐句交付、改动加粗与文末文献变动红线**：
   - 正文改动**必须**按「原句 / 原译 / 改句 / 改译 / 改因」五栏逐句分块呈现（**严禁将多句浓缩进一张汇总表**）；每句均附中文译文；
   - **修改词语对照必须加粗**：在「原句 / 原译」与「改句 / 改译」对照中，**用 Markdown 加粗（`**...**`）标出被替换、删除或新增的对应词句**（因此对照句不要整句套用反引号代码格式，以确保加粗正常渲染）；文末「完整可复制双语定稿」则保持干净无加粗，便于直接复制到 Word；
   - **每次改稿回复末尾必附「参考文献删改变动」栏**：清晰标明本轮是否存在文献**新增、删除、替换或仅调整上标位置**（即使无删改也必须明确写明「无删改（0 新增 / 0 删除 / 0 替换）」；此栏仅报变动状态，严禁提前越界输出封箱顺位完整题注）；
   - 文中引用与带电荷/表型上标统一使用标准 HTML `<sup>...</sup>`（严禁出现 Unicode 伪上标字符如 `⁺`、`ʰⁱ`）。
4. **结构诊断前置与删除必释因**：改句前必须先写明本段结构分块、论证功能与病根；凡删除原句或参考文献，必须写清内容层或证据层淘汰理由，禁止以“别处还有引用/删了变孤儿”反向决定正文去留。
5. **六类归因错位与二手转述零容忍**：严防以下六类隐性越界（详表见 Mode B 手册）：① 平行现象偷渡为因果/代偿；② 非干预固有效应或联用混杂误归因于主干预；③ 时间节点突变脑补成连续渐进；④ 阻断/敲除反证混写成单用直接效应；⑤ 主语/细胞亚群/定量分母（相对占比 vs 绝对密度、病例分母 vs 细胞分母）、实验边界（`in vitro`/`ex vivo`/`immunodeficient`/`monotherapy`）、跨图治疗臂或临床分期错位；⑥ 跨剂量/对照基准或组间直比未达显著的静默滑移；并严禁拿原研 Discussion 中转述的其他试验结果支撑本句主结论。
6. **精准而不防御 + 反“无端自我拆台”（顶刊平衡铁律）**：保持中位约 26 词、>90% 句子 ≤45 词且极少 ≥4 词长括号（同时防同段 ≥3 处短括号堆砌）的顶刊质感——按证据档位（`T1`–`T5`）用精准动词内化边界替代长括号免责；亚群有例外直接收窄主语不展开旁支科普；决定成立的硬边界以 1–3 词自然微嵌，原研常规局限留核验台账（仅纯相关封顶、基线混杂动摇基准、跨物种断层或工具缺失时独立短句点破），**禁止未经要求替审稿人写自我贬低式免责套话或把成熟文献方法降格为“初步尝试”**；单篇实证用过去时锁边界，综合判断用现在时提炼规律；每句收尾执行「删后不撒谎」自检与「去连接词桥接测试（Bridge Test）」，输出前完成一轮版面洗稿（清长破折号 `—`、非正式 `~`、高危 AI 浮夸词、空洞句尾分词评论与重复 `consistent with`）。
7. **封箱门禁与私自推进禁令**：未经用户明确指令（「封箱段 N」），**严禁提前输出封箱题注清单，也严禁擅自跳入下一段**。
8. **封箱题注原文实核铁律**：每当段落封箱「按引用顺序展示题注」时，每一条作者、年份、期刊、卷、期、页码/文章号与 DOI **必须直接核对原始 XML / PubMed 记录或映射 CSV**，严禁凭记忆或二手汇总粘贴。
9. **清晰坦诚协作原则**：面向生物医学与临床研究背景读者，解释结构病根或机制分叉时先用日常比方说清“这在干什么、为什么别扭”，再落专业术语；发现先前判断、编号或归因有误时主动认错并指明原因；全程禁用 emoji。

---

## 四、 双模式协作架构（物理双窗默认 + Swarm 可选一键闭环）

1. **默认模式：物理双窗隔离（防止“既当裁判又当运动员”）**
   - 主编辑窗口**严禁直接发起在线文献检索**；需要核验全文、专题补搜或对已改段落做反核时，主窗从 [references/prompt-templates.md](./references/prompt-templates.md) 抽取对应模板填实后交由用户在**独立查文献窗口**（配合 `para-ref-audit` 或 `REF_CHECK_RULES.md`）运行取证。
   - 用户带回全文核验报告后，主窗据此完成结构重构、五栏改写、语言体检与封箱。
2. **可选模式：Antigravity Swarm 一键闭环（仅在用户明确要求时启用）**
   - 当所在客户端具备 `swarm` 工具且用户明确指令「用 swarm 一键跑完核验与改稿」时，主窗作为协调者先调用 `swarm(action="models")` 确认可用模型，随后派发**空白上下文独立工人**（禁止使用 `fork` 继承主窗上下文）按 `para-ref-audit` 规程（Hydrogen M 抽包 -> Neon High 精判/6 类归因反核）将核验报告落盘后再 `kill` 工人，主窗基于落盘报告执行改稿与封箱。
   - 若无 `swarm` 工具或用户未要求一键闭环，一律维持物理双窗隔离。
