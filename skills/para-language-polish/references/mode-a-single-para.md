# Mode A：顶刊叙事综述单段六步精修闭环手册

> 本手册服务于“从原稿贴入一段开始，到定稿封箱并输出顺位题注为止”的全流程单段编辑。所有判断严格锁定 **narrative review（叙事性综述）** 口径。

---

## 一、 单段六步闭环工作流

```text
Step 1 [贴段对号与叙事综述结构诊断]
  ├─ 按「第一作者 + 年份 + 标题指纹」对齐最新文献编号（禁算术推算）
  ├─ 按 paper_type/review.md + paragraph-flow.md 做结构诊断（明确引述来源）
  └─ 列出高危/可疑引用清单，与用户对齐 1–2 个结构拍板点
        │
        ▼
Step 2 [输出精准核验 / 窄口补搜 Prompt]
  └─ 从 prompt-templates.md 选用模板 1 或模板 2 填实占位符，交由独立查文献窗口执行
        │
        ▼
Step 3 [依据全文核验报告执行五栏逐句重构]
  ├─ 严格按「原句 / 原译 / 改句 / 改译 / 改因」逐句分块呈现（禁汇总表）
  ├─ 对照句中用 **加粗** 标出被替换、删除或新增的词句（不套反引号）
  ├─ 显式列出每条被删句子与被删文献的内容层/证据层淘汰理由
  ├─ 输出干净无加粗的完整可复制双语成稿（规范 HTML <sup>...</sup> 上标，禁 Unicode 伪上标）
  └─ 回复末尾必附「参考文献删改变动」栏（明示有无新增/删除/替换/仅调位）
        │
        ▼
Step 4 [脱规则纯顶刊语言体检 + @Quote 逐句微调]
  ├─ 暂时跳出内部条框，以目标顶刊资深文字编辑与挑剔审稿人视角逐词挑刺
  └─ 响应用户对特定片段的 @Quote 微调，给出带改动加粗的五栏卡、更新双语稿及文末「参考文献删改变动」栏
        │
        ▼
Step 4.5 [封箱前强制：原始全文归因反核闸门]
  └─ 对照本地原始全文（Zotero PDF / PMC XML，非二手摘要表）复查六类归因错位
     与时间动力学边界，确认零越界后等待用户指令
        │
        ▼
Step 5 [用户显式下令「封箱段 N」→ 输出 XML 实核顺位题注 + 自动入队 edit 方案]
  ├─ 按正文首次出现顺序排列全段引文，每条必核原始 XML/PubMed 卷期页号与 DOI
  ├─ 分三类列清：库内已有直接复用 / 需新导入 EndNote / 本段淘汰待删孤儿清单
  └─ 自动调用 `manuscript_sync.py stage-plan` 把带 `[[...]]` 标记、`ref_fingerprints`
     与三类文献分类的 `plan.json` 写入 `_manuscript_sync/<doc_slug>/pending_plans/`
     （平时草稿微调不入队，仅在封箱或用户明确要求「导出给 edit」时入队）
```

---

## 二、 叙事综述双层观点架构与零重复测试

为避免综述沦为“文献流水账”或“每节结尾与篇末 Conclusion 写重”，全稿采用双层落点分工：

| 落点位置 | 角色定位 | 应当写什么 | 严禁写什么 |
| :--- | :--- | :--- | :--- |
| **各节末尾（局部裁决段，4–6 句）** | 趁热断案 + 承上启下 | 1. 本节核心共识；<br>2. 就近裁决刚出现的文献矛盾（模型/宿主状态/单用 vs 联用/时间窗）；<br>3. 本节具体实验空白与下一节的自然物理/生物学钩子 | 禁止空泛全局口号；禁止写“见后文”“将在第 X 章讨论”等元引导语 |
| **篇末 Conclusion / Outlook（2–4 段）** | 跨章升维 + 画出路 | 1. 跨章统一概念模型；<br>2. 全领域共性死穴；<br>3. 3–5 年可验证科学路线图；<br>4. 临床转化落点 | 严禁写成前文各章摘要复读机；严禁换词重抄各节末已讲过的局部细节 |

- **零重复测试法**：草拟 Conclusion 后与所有分节末尾裁决段拼接通读，凡篇末句子已在分节末表达过者一律删重。
- **6 档证据强度 × 英文选词梯度速查表**（对齐 `para-ref-audit` 的 `T1`–`T5` 标签；按项目英式 `-ise` 口径示例，美式项目按 `-ize` 对应）：

| 证据档位 | 适用情景 | 推荐精准动词 / 表达 | 禁用左端越界词 | 禁用右端防御律师腔 |
| :--- | :--- | :--- | :--- | :--- |
| **T1 相关观察** | 回顾性关联、共现、组学预测 | `correlate with` / `associate with` / `link X to Y` / `is identified as a correlate of` | `drives` / `depresses` / `causes` / `establishes` | `correlates with (though causality cannot be inferred from retrospective data)` |
| **T2 单体系/体外** | *in vitro* / *ex vivo* / 单模型定性 | `suggests` / `indicates` / `can [verb] ... in vitro` / `promotes ... ex vivo` | 漏写 `in vitro`/`ex vivo` 泛化为体内普遍规律 | `observed in a small in vitro assay (which may not recapitulate human TME)` |
| **T3 跨研究推演** | 多线索拼接假说或领域张力 | `collectively suggest` / `support a model in which` / `implicate X in` / `we propose` | `confirm` / `prove` / `unequivocally demonstrate` | `a speculative hypothesis completely unproven in physiological settings` |
| **T4 阻断敲除反证** | 中和抗体/敲除后救回或逆转 | `blockade of X restores/enhances` / `genetic deletion of X abrogates` / `is required for` | 把救回实验偷换成单用主干预直接下调 X | `restored function (although off-target antibody effects cannot be excluded)` |
| **T5 多体内因果** | 多独立实验室体内交叉证实 | `collectively establish` / `demonstrate` / `is essential for` / `drives` / `instructs` | 无故加 `always` / `solely` 等全称绝对副词 | 在已确立结论前叠加 `might potentially appear to play a possible role` |
| **排雷专档：时间/联用** | 单时间点或含伴随用药/化疗 | `at baseline` / `at recurrence` / `regardless of concurrent [X]` / `only in univariable analysis` | 无连续采样用 `progressively`/`cumulatively`；无对照用 `after RT alone` | 句末拖长括号解释为何患者联用了化疗 |

---

## 三、 正文写作核心准星与引用转译尺度

1. **精准而不防御（五大平衡铁律，守住中位 ~26 词、>90% ≤45 词且极少 ≥4 词长括号）**：
   - **论点优先、内化边界（反四判报账式平铺）**：坚持**“一条文献 = 一个鲜明观点”**，严禁把核验简表中的所有对照基线、与主论点弱相关的次要基因及具体细胞系编号逐条平铺成实验流水账；能合并就不机械拆碎句；四判边界用 1–4 词短修饰语或精准主谓结构内化（如 `not irradiation itself`、`depends on the tumour line`）；
   - **词级内化替代打补丁**：直接选用上述 `T1`–`T5` 精准动词锁死上限，严禁先放强动词再拖长括号免责；
   - **收窄主语替代旁支科普**：并列亚群存在例外时直接收窄主语（如只写 `differentiated macrophages`），不顺手展开无关科普；已嵌入模型条件即止，绝不在句末补“尽管作者未做条件敲除”类自贬尾注；
   - **硬边界 1–3 词微嵌（兼顾生物学前提护栏）**：`in vitro`、`ex vivo`、`immunodeficient`、`monotherapy`、`at recurrence` 等决定成立的边界自然嵌入主干（砍非承重细节的同时必保模型/分次/分化前提）；原研常规方法遗憾（细胞系、样本量等）只留台账不进正文；
   - **反“无端自我拆台（防御性自曝）”**：仅在确实动摇结论范围时平实交代一次边界；严禁未经作者要求替审稿人写自我贬低式免责套话，也不擅自把沿用成熟文献的方法降格成“初步尝试”；
   - **「删后不撒谎」与「去连接词桥接测试（Bridge Test）」**：每改完一句捂住限定语反问“删掉它后，剩下的句子有没有说出原文没证实的谎话？”——删了会说谎则留（压进 1–3 词），依然属实则果断砍掉；成段后遮住 `However`/`Therefore`/`Thus` 等连接词通读相邻两句，确认底层科学关系本身成立而非靠连接词硬糊。
2. **「单篇实证句」vs「综合判断句」的尺度切换与局限披露四门槛**：
   - **尺度切换**：单篇实证句采用**过去时 + 具体实体主语 + 1–3 词模型边界**；跨文献综合判断句采用**现在时 + `These studies`/`Collectively` + 跨研究规律或一句话场景裁决**（如 `likely reflects context-dependent differences in ... rather than ...`）。
   - **局限披露四门槛**：仅当满足以下 4 条之一时才把局限写进正文（否则留台账）：① 领域证据天花板仍停留在相关性；② 临床基线或供体混杂直接动摇对照基准（如“正常”供体含癌前病变、ECOG 失衡）；③ 跨物种断层（如 4 词让步 `while observed in mouse models`）；④ 领域工具缺失卡脖子。
3. **多篇合引安全打包四步法（并严禁二手 Discussion 转述冒充一手结论）**：
   - ① **找共同上位主干**：抽提各篇共享的机制方向或临床趋势；
   - ② **并列短语罩全最大场域**：如一篇体内一篇体外，显式写成 `in vivo and in vitro` 或 `pharmacologically and genetically`，绝不把 A 文条件暗渡给 B 文；
   - ③ **分句接力锚定编号**：A 文提供来源、B 文提供预后时，把编号分别锚定在各自对应的分句末尾，不混堆句末；
   - ④ **不可通约立刻拆句**：一旦临床分期（Phase I vs II）、治疗臂（`anti-CTLA4` vs `anti-PD1`）或定量分母无法兼容，宁可拆成两句 18 词短句，绝不强行打包；且严禁拿原研 Discussion 中顺口转引的别药结果撑本句主结论。
4. **核心干预始终做语法主语/主角**：写联合方案或对比实验时，句子主语与动词围绕研究主干预（如具体治疗方式或生物学开关）展开，不让配角药物或辅助材料抢占主位。
5. **砍非承重细枝末节，死守生物学边界**：删去一次性常规品系代号、偏僻工具药代号、测序平台与繁琐实验步骤；但凡决定结论成立边界的条件（如 `immunodeficient` / `lacking intact adaptive immunity`、`monotherapy`、`in vitro`、`ex vivo`、`systemic`、`orthotopic`、`qualitative staining`、`small paired cohort`）必须保留。
6. **缺口句只点科学方向，不强塞技术手段**：指出“哪对因果关系或体内动力学尚待验证”，不替读者规定“未来必须用某特定组学技术来测”。
7. **分子与细胞亚群锁定“免疫功能方向”，禁裸列、禁教科书生化分类**：
   - 分子/基因/细胞亚群前必须带**免疫学方向标签**（如 `surface activation markers`、`pro-inflammatory transcripts`、`anti-inflammatory macrophage transcripts`、`immunoregulatory transcripts`），不孤零零抛出一串符号；避免只靠癌种/研究名平铺罗列（survey-listing）；
   - **双侧护栏（禁生化结构注释 + 对齐原文口径）**：禁止矫枉过正写成教科书式受体结构/生化属性注释（如“清道夫受体/甘露糖受体/MHC II 类分子/基质重塑酶”），除非该生化机制本身是本段核心论点；注意受体与细胞因子的生物学区分（如写 `anti-inflammatory macrophage transcripts (CD163, MRC1)` 而非把受体基因误称为抗炎细胞因子）；优先沿用原文实际极化/表型术语口径（如原文用 `anti-inflammatory` 则不擅改为 `M2-associated`；原文未做 T 细胞抗原提呈功能实验则不泛化为 `immune activation`）。
8. **严守本节焦距，精简对照组篇幅**：若某节聚焦特定干预方案 A，对照方案 B 仅以简短参照带过即可，不要大段展开方案 B 的下游细节而喧宾夺主（留待方案 B 专节展开）。
9. **顶刊散文质感与机械硬标准**：
   - 按 `paper_type/review.md` 禁用空泛递进词（`furthermore`、`additionally`、`In addition`），改用显性逻辑连接词（`in contrast`、`building on this`、`despite this`、`taken together`）；
   - 破除“冒号疲劳”与 `First/Second/Third` 提纲腔；禁止正文使用分号串联长句、长破折号 `—` 串句、非正式波浪号 `~`（改为 `approximately`/`about`）、行内代码箭头链（`A → B`）与装饰性粗体小标签；单句通常控制在 45 词以内；
   - **先立科学、后洗版面（Gemini 4 防跑偏二遍自检）**：初稿先把科学推理和原文边界写扎实，输出前快速洗一遍版面与 AI 腔——清除 Tier-1 高危词（`delve`/`underscore`/`pivotal`/`tapestry`/`multifaceted`/`nuanced`/`holistic` 等）、空洞句尾分词评论（`, highlighting...` / `, underscoring...`）、同段 ≥3 处短括号聚集、重复的 `consistent with`（同段 ≥2 次时用真实机制动词替代）以及 `ug`/`µg`/`μg` 混用，同时确认改前后数字、否定词与增减方向零漂移；
   - 首现定义一次缩写且严禁定义“僵尸缩写”（后文不再出现则不加括注缩写）；统一采用项目锁定的英式 `-ise`（或美式）拼写、en dash 数值区间与标准 `<sup>...</sup>` 上标。
   - **三段以上小节级节律审计**：完成连续 3 段以上或整章定稿后，除单段体检外须跨段扫描 N-gram 复读、相邻段结尾模板同质化与跨段 `consistent with`/高频风格词扎堆（工作区配有 `manuscript_lint.py` / `project_ctl.py lint` 时直接 0-Token 跑 `--style-audit`，可加 `--ref` 接 2–3 篇目标期刊综述作频率基线对照）。

---

## 四、 Step 4「脱规则纯顶刊语言体检」十二点必查清单

收到用户指令「脱规则纯语言体检」时，暂时忘记内部规则表单，模拟 *Nature Immunology* / 目标顶刊母语文字编辑逐词精读，重点猎杀以下十二类高频硬伤：

1. **跨句逻辑打架与空转折**：前句说“具备某耐受能力”，后句收尾却说“跨分次功能尚未验证”（如把离体单次照射写得像多日耐受）；或前句仅是总起、尚未展开对立事实，后句却紧接 `instead` / `by contrast` 造成空转折（并排查 `By itself` + `in monoculture` 类语义重复）。
2. **模型/器官跨句偷渡与跨层级动词混配**：前半分句限定了“在脑胶质瘤中”，后半分句切到另一篇结直肠癌文献却漏写癌种，导致读者误以为后半句也在胶质瘤完成；同时排查单个动词同时支配“细胞功能”与“分子表达量”的混配（功能用 `enhance`/`promote`/`impair`，表达用 `upregulate`/`downregulate`；避免口语词 `boost`），以及 `in a ...-dependent manner` 名词化长尾（改用主谓短句 `... depends on ...`）与同向分子被拆成两套定语引起的拗口/中译笔误。
3. **比较对象不对等（典型 Copyeditor 挑错点）**：把实体名词与生物过程直接作 `more strongly than` 比较（如“囊泡……强于整细胞吞噬”，应补成“摄取囊泡……强于整细胞吞噬”）。
4. **动词体态与时间副词错配**：用渐进副词搭配结果阈值动词（如 `progressively outnumber by recurrence`），或无原文依据用 `progressively`/`cumulatively` 平滑脑补。
5. **重复回声与冗余搭配**：同义叠加（`lytic necroptosis`、`repeated ... fractionation`）、同段同词高频回声（如连续 `Meanwhile / In parallel`、`elevate ... elevates`、`under ... under`）。
6. **空泛/错位修饰词与拼写漏网**：英式文本中混入美式拼写（`tumoral` vs `tumoural` / `tumour-cell`）、无统计背景的 `significantly` / `clearly`、句首无主语直接小写连词起句。
7. **分母与人群暗换**：把病例阳性率当成细胞阳性率、把 scRNA-seq 相对比例与 IHC 绝对密度放在 `whereas` 两侧对立。
8. **指代飘移与分词悬垂**：代词 `this` / `these cells` 指向不明，或句末 `-ing` 分词短语的逻辑主语与主句主语不匹配。
9. **过度因果/代偿滑移**：以流畅连接词（`limiting`、`leading to`、`instead drives`、`as ... are depleted`）悄悄把平行观察写成因果。
10. **排版、标点与 Gemini 4 高频 AI 腔瑕疵**：Unicode 伪上标未改 `<sup>...</sup>`、范围缺 en dash、单句超过 45 词、长破折号 `—` / 非正式 `~` / 代码箭头链、Tier-1 浮夸词、空洞句尾分词尾巴（`, highlighting...`）、以及同段反复用 `consistent with` 代替真实机制链。
11. **过度防御、无端自我拆台与长括号补丁猎杀**：重点排查 ≥4 词括号免责插叙、同段 ≥3 处短括号聚集、先写强动词再拖多层让步从句、未经要求替审稿人写的自我贬低免责套话，以及无关旁支亚群科普；逐句执行「删后不撒谎」自检与「去连接词桥接测试」。
12. **多限定条件四槽压缩**：当单句叠置 3–4 个条件时，按 `[语境/模型前置] + [收窄主语] + [校准动词] + [精准宾语]` 压进 ≤45 词（目标中位 ~26 词），超载即拆为两句 20 词短句。

---

## 五、 Step 4.5 与 Step 5 门禁细则

- **Step 4.5（归因反核不可省）**：凡经过 Step 3 或 Step 4 大幅顺句改写的句子，封箱前必须逐篇回查本地缓存原始全文（PDF / PMC XML）对应的 Results 与 Figure legends 原文，逐一确认因果动词、放疗归属、时间节点和模型边界均未在润色中升级走样。
- **Step 5（封箱输出格式与联动入队）**：仅在用户明确说出「封箱段 N」后，按正文出现顺序列出完整参考文献清单，并强制拆分三栏或三组标记：
  1. **库内已有 · 直接复用**（写明原库内识别号与标题指纹）；
  2. **需新导入文献库**（附完整核实题录 + PMID/PMCID/DOI，确保卷、期、页码/文章号 100% 源自 XML/PubMed 原记录）；
  3. **本段淘汰 · 建议清理清单**（附原因与是否需留意孤儿检查，由用户在文献管理软件中决定最终删除）。
- **封箱自动导出给 `para-docx-edit`**：封箱完成时（或用户明确说「导出给 edit」时），在临时草稿文件构造符合 `para-docx-edit` 契约的 JSON（含 `anchor`、`pairs`/`replace`、使用 `[[编号]]` 或 `[[NEW:AuthorYear]]` 标记、内联 `<i>`/`<b>`/`<sup>`/`<sub>` 标签、`ref_fingerprints` 标题指纹、以及 `refs: {in_docx, need_import, removed}`），执行 `python ../para-docx-edit/scripts/manuscript_sync.py stage-plan <tmp_plan.json> --mode "Mode A Seal" --summary "..."` 入队并同步刷新 Obsidian `00 改稿与引文联动总控台.md`（存在未导入 EndNote 的文献时队列自动标红 `waiting_endnote_import`）。
