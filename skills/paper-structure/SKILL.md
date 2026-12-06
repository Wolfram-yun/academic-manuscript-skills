---
name: paper-structure
description: >-
  Restructure a whole manuscript before touching its language. Runs a fixed
  four-stage chain — mechanical reverse outline, nature-writing structural
  diagnosis, anti-defensive-writing story decision (only when the headline is
  wrong), nature-writing rebuild, then a structure-only self-review — with three
  mandated artifacts so the discussion cannot drift into opinion. Triggers —
  论文结构审查, 结构诊断, 重构论文骨架, 调整章节顺序, paper structure, reverse outline.
---

# Paper Structure — four-stage conductor

Polish changes sentences; this skill changes **what the paper argues and in what order**. The two must not
run together: fixing prose before the structure is settled wastes every edit.

`<skills>` = `<skills_dir>` (on this machine: `<skills_dir>`).

## What it is not

- Not a language pass. It does not polish sentences; that is `en-polish` and it runs **after** this.
- Not a compliance audit. Reporting-guideline items are `check-reporting`.
- Not a rewrite from scratch. If the diagnosis says the story is wrong, only the story changes; untouched
  paragraphs stay byte-identical.

## Stage 1 — mechanical reverse outline (deterministic)

```bash
python "<skills>/paper-structure/scripts/spine.py" init <manuscript> --type narrative-review
```

`--type` is fixed at init and stored in `run.json`; `check` reuses it. Three profiles:

| `--type` | canonical sections | order check | extra checks |
|---|---|---|---|
| `research` (default) | IMRD | IMRD | share bands |
| `systematic-review` | IMRD | IMRD | requires search strategy / eligibility / risk of bias / synthesis |
| `narrative-review` | abstract, introduction, **themes**, discussion, outlook, conclusion | none | survey-list runs, scope statement, author stance |

Snapshots the original into `_structure/<stem>/original<ext>` and prints:

- **section map** — words, share, paragraphs, mean paragraph words, per-section flags
- **argument spine** — the first sentence of every paragraph, in order. This is the objective basis for
  every later judgement, and it is not written by a model.
- **figure citations by section** — which figure is carried by which section
- **document flags** — missing canonical sections, IMRD order deviation, share outside band (>800 words only),
  figure numbering gaps, paragraphs that open with a connective instead of a claim

For `--type narrative-review` it adds a **narrative-review checks** block:

- **survey-list runs** — 3+ consecutive paragraphs whose topic sentence opens with a study reference
  (`Smith et al.`, `Jones and colleagues`). This is the review's signature defect: the argument chain
  requires synthesis grouped by mechanism, not a list of who reported what. Zero runs is the target.
- **scope statement** — the opening 900 words must say which sub-area, which time window, which criteria.
  A vague scope is the single most reliable reviewer objection to a narrative review.
- **author stance** — whether the text explicitly takes a position (`we argue`, `our view`).
- **theme sections detected** — how many canonical theme blocks exist; a review with one theme section
  is a report, not a synthesis.
- **theme overlap** — vocabulary containment between theme sections. Two sections repeating the same
  evidence is the defect; two facets of one mechanism tripping the number is not.
- **citations without an inference verb** — a theme section that cites 3+ studies but never draws a
  conclusion from them is the list-mode defect at sentence scale.
- **word budget** — off by default. `--bands` applies a review-specific allocation ported from
  Academic Research Skills `structure_architect_agent` ("Literature Review Default Allocation",
  8,000 words: intro 10%, three theme sections 20% each, synthesis & gaps 15%, conclusion 10%,
  future directions 5%), aggregated per canon so N theme sections still work. Suppressed below 800 words.

None of these are verdicts. They are the three questions a reviewer asks first, made checkable.

Then read `<skills>/nature-skills/nature-writing/references/article-architecture.md` (full-paper argument and
per-section architecture) and `<skills>/nature-skills/nature-writing/references/paragraph-flow.md` (reverse
outlining, reader test, repair moves). Judge the spine against those two, not against taste.

## Stage 2 — diagnosis artifact

Write `structure-diagnosis.md` using the template in `references/templates.md`. It must end with exactly one
of three verdicts:

| Verdict | Meaning | Next |
|---|---|---|
| **A** | structure is sound; local fixes only | list the fixes, go to Stage 4 |
| **B** | order or section ownership is wrong; the thesis holds | go to Stage 4 with a reorder plan |
| **C** | the headline cannot carry the paper | go to Stage 3, then Stage 4 |

**For `--type narrative-review`, verdict C takes a different route.** `anti-defensive-writing-en` is built for
a paper with one headline result: whose experiments go in the main text, which arena you decline, what claim you
narrow. A review has none of those. More importantly, its "never volunteer weakness" instinct contradicts a
review's mandatory content — **disagreements and gaps is a required section, and a review that presents a
settled field is rejected as uncritical**. So in review mode: **do not load `anti-defensive-writing-en`**;
write the review's decision artifact from `references/templates.md` (organizing principle, stance, theme
boundaries) instead.

Do not skip the artifact. The three-verdict choice is what stops a structure discussion from becoming a
debate about phrasing.

## Stage 3 — story decision (verdict C, research papers only)

Skip this stage entirely for `--type narrative-review`; use the review decision template instead.

Read `<skills>/anti-defensive-writing-skill/anti-defensive-writing-en/SKILL.md`. Produce
`story-decision.md` per the template: what this paper can actually win, which arena it declines, the headline
figure, what moves to SI, which claims get narrowed, and the new section order.

**Hard boundary for medical papers.** That skill's stance is "never volunteer weakness", which in an ML venue
is safe and in a medical journal is not: a Discussion without a limitations paragraph gets judged as
overclaiming. So it may narrow the *comparisons you pick*, never delete the *limitations of the method itself*.
Record the mandatory limitations in `story-decision.md` §7 before editing anything.

**Hard boundary for narrative reviews.** (Background, in case this stage gets loaded by mistake.) A review has
no "headline result", so §1–§3 do not apply. But its "never volunteer weakness" stance directly contradicts a
review's mandatory content: **disagreements and gaps is a required section, not a weakness** — a review that
presents a settled field gets rejected for being uncritical. So even if you load it: keep the organizing
principle and the stance, never delete the disagreements section, never narrow a claim about the state of the field.

## Stage 4 — rebuild

Read `<skills>/nature-skills/nature-writing/SKILL.md` and route its axes: `task=manuscript`,
`paper_type=research` (or methods/hypothesis/algorithmic/review), `section` = every section in scope,
`language=en` (or `zh-to-en`), `journal` = `nature` / `nat-comms` / `nat-mach-intell` / `generic`.

Write the result as `<stem>-restructured<ext>`. **Never edit the original.** Reuse the original paragraphs
wherever the diagnosis did not demand a change — a restructure that rewrites everything cannot be reviewed,
because nothing is comparable.

## Stage 5 — verify the restructure (deterministic)

```bash
python "<skills>/paper-structure/scripts/spine.py" check <stem>-restructured<ext> --strict
```

Reads `structure-diff.md`:

| Signal | Meaning | Action |
|---|---|---|
| `FAIL` canonical section lost | a section present before is gone | restore it or justify in writing |
| `WARN` topic-sentence survival < 50% | this is a rewrite, not a restructure | explain to the author before delivering |
| `INFO` survival (review mode) | informational only: merging theme paragraphs legitimately rewrites topic sentences | use theme coverage instead |
| `WARN` theme coverage < 100% | a theme section disappeared | confirm it was merged by decision, not dropped |
| `WARN` share moved > 10 pp | a section gained or lost weight unintentionally | check against the diagnosis |
| `WARN` total words −20% | content was cut during a "restructure" | confirm each cut was intended |
| `INFO` section order changed / added | expected | record in the review artifact |

Topic-sentence survival is the honest measure of "how much did I actually change". Quote it when you report.

## Stage 6 — structure-only review

Run `self-review` (`<skills>/self-review/SKILL.md`), then **keep only its structural comments** — numbers,
citations and leakage go in a separate appendix. Write `structure-review.md` per the template, and answer
every Major item: changed, or not changed with a reason.

## Artifacts

- `structure-diagnosis.md` — stage 2
- `story-decision.md` — stage 3, only for verdict C
- `<stem>-restructured<ext>` — the rebuilt manuscript
- `_structure/<stem>/outline-before.md`, `outline-after.md`, `structure-diff.md` — the evidence
- `structure-review.md` — stage 6

## Common wrong ways to run this

1. **Polishing mid-restructure.** `en-polish` first and structure second means every polished sentence
   is at risk. Structure first, always.
2. **Skipping the spine and "just reading" the draft.** The mechanical outline exists because a model reading
   a 6000-word draft reconstructs an argument that is not on the page. The spine is what the paper actually says.
3. **Treating every flag as a defect.** `thin paragraph` can be a deliberate bridge; `share outside band` is
   noise under 800 words. Flags are leads; the diagnosis decides.
4. **Running `self-review` before the restructure.** You will collect comments on paragraphs that are about
   to be deleted.
5. **Rewriting everything.** A full rewrite scores survival < 50% and cannot be reviewed against the original.
