#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
0-Token Automated QA Gate, Substring Quote Verifier, Shard Merger & Handoff Pack Builder
for para-ref-audit.

Replaces manual LLM self-check turns (saving 2-3 min of Neon High time per batch) with
a <1s deterministic check:
  1. §7 zero-rewrite-advice gate (forbidden edit-instruction phrases = 0)
  2. Zero-ellipsis verbatim English quote gate (no '...' or '…' inside quoted spans)
  3. Residual active '仅摘要核验' / 'ABSTRACT_ONLY' check (unless --allow-abstract-only)
  4. Optional verbatim substring verification against local cached MD/TXT/XML fulltexts
  5. Automated shard merging + condensed revision-handoff pack generation.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

FORBIDDEN_ADVICE_RE = re.compile(
    r"(建议改为|应该删掉|可以换成|建议重写|建议补充|可将.{0,15}改为|推荐改为|"
    r"建议删除|建议改写|应当改为|宜改为|可改写为|建议替换为|应该改为|建议修改|建议删去|建议拆分)"
)
META_NEG_WORDS = ("严禁", "绝不", "禁止", "零改", "不给", "不写", "QA", "自检", "0 命中", "违禁")
ELLIPSIS_RE = re.compile(r"(\.\.\.|…)")


def norm_for_match(s: str) -> str:
    s = s.lower()
    s = s.replace("\u00ad", "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def qa_file(
    path: Path,
    allow_abstract_only: bool,
    fulltext_corpus: Optional[str] = None,
    strict_quotes: bool = False,
) -> Dict[str, object]:
    lines = path.read_text(encoding="utf-8").splitlines()
    text = "\n".join(lines)
    advice_hits = []
    ellipsis_hits = []
    abstract_hits = []
    unmatched_quotes = []
    total_quotes = 0

    for idx, line in enumerate(lines, 1):
        m = FORBIDDEN_ADVICE_RE.search(line)
        if m and not any(k in line for k in META_NEG_WORDS):
            advice_hits.append((idx, m.group(0), line.strip()[:100]))

        for q in re.findall(r'"([^"]{25,})"', line):
            total_quotes += 1
            if ELLIPSIS_RE.search(q):
                ellipsis_hits.append((idx, q[:90]))
            elif fulltext_corpus is not None and len(q) >= 40:
                nq = norm_for_match(q)
                if len(nq) >= 30:
                    needle = nq if strict_quotes else nq[:60]
                    if needle not in fulltext_corpus:
                        unmatched_quotes.append((idx, q[:80]))

        if not allow_abstract_only:
            if ("仅摘要核验" in line or "ABSTRACT_ONLY" in line) and not any(
                k in line for k in ("旧仅摘要", "其中仅摘要", "零仅摘要", "仅摘要条目", "仅摘要→", "仅摘要」", "旧判（仅摘要")
            ):
                abstract_hits.append((idx, line.strip()[:110]))

    passed = len(advice_hits) == 0 and len(ellipsis_hits) == 0 and len(abstract_hits) == 0
    if strict_quotes:
        passed = passed and len(unmatched_quotes) == 0

    return {
        "file": str(path),
        "lines": len(lines),
        "hard_offsets": text.count("[硬边界偏移]"),
        "ledger_limits": text.count("[台账局限]"),
        "total_quotes": total_quotes,
        "advice_hits": advice_hits,
        "ellipsis_hits": ellipsis_hits,
        "abstract_hits": abstract_hits,
        "unmatched_quotes": unmatched_quotes,
        "passed": passed,
    }


def split_shard_sections(path: Path) -> Tuple[str, str, str]:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    m1 = re.search(r"^## 一、[^\n]*\n", text, re.M)
    m2 = re.search(r"^## 二、[^\n]*\n", text, re.M)
    m3 = re.search(r"^## 三、[^\n]*\n", text, re.M)
    if not (m1 and m2 and m3):
        raise ValueError(f"Standard 3-section headers (## 一、 / ## 二、 / ## 三、) not found in {path}")
    return text[m1.end():m2.start()].strip(), text[m2.end():m3.start()].strip(), text[m3.end():].strip()


def demote_headings(md: str, levels: int = 1) -> str:
    return re.sub(
        r"^(#{1,6})(\s+.*)$",
        lambda m: "#" * min(6, len(m.group(1)) + levels) + m.group(2),
        md,
        flags=re.M,
    )


def strip_trailing_hr(s: str) -> str:
    return re.sub(r"(\n---\s*)+$", "", s).strip()


def extract_tables_and_risks(md_text: str) -> str:
    lines = md_text.splitlines()
    out: List[str] = []
    start_idx = next((i for i, l in enumerate(lines) if l.startswith("## 三、")), 0)
    keep = False
    for i in range(start_idx, len(lines)):
        l = lines[i]
        if re.match(r"^#{3,4}\s+(Shard|段落|无号残段)", l):
            out.extend(["", l])
            keep = False
            continue
        if re.match(r"^#{4,6}\s+.*(6\.2|3\.2|判定汇总表|6\.3|3\.3|需要注意)", l):
            keep = True
            out.extend(["", l])
            continue
        if re.match(r"^#{4,6}\s+.*(6\.1|3\.1|逐句逐条)", l):
            keep = False
            continue
        if l.strip() == "---":
            continue
        if keep:
            out.append(l)
    return "\n".join(out).strip()


def cmd_qa(args: argparse.Namespace) -> int:
    corpus = None
    if args.fulltext_dir and args.fulltext_dir.exists():
        chunks = []
        for fp in args.fulltext_dir.rglob("*"):
            if fp.is_file() and fp.suffix.lower() in {".md", ".txt", ".xml"}:
                chunks.append(norm_for_match(fp.read_text(encoding="utf-8", errors="replace")))
        corpus = "\n".join(chunks)

    all_ok = True
    for fp in args.files:
        res = qa_file(fp, args.allow_abstract_only, corpus, strict_quotes=args.strict_quotes)
        status = "PASS" if res["passed"] else "FAIL"
        print(
            f"[{status}] {fp.name} | lines={res['lines']} | quotes={res['total_quotes']} | "
            f"[硬边界偏移]={res['hard_offsets']} | [台账局限]={res['ledger_limits']} | "
            f"advice={len(res['advice_hits'])} | ellipsis={len(res['ellipsis_hits'])} | abstract_rem={len(res['abstract_hits'])}"
        )
        for h in res["advice_hits"][:5]:
            print(f"  ! ADVICE L{h[0]} ({h[1]}): {h[2]}")
        for e in res["ellipsis_hits"][:5]:
            print(f"  ! ELLIPSIS L{e[0]}: {e[1]}")
        for a in res["abstract_hits"][:5]:
            print(f"  ! ABSTRACT_ONLY L{a[0]}: {a[1]}")
        if corpus is not None and res["unmatched_quotes"]:
            prefix = "!" if args.strict_quotes else "~"
            label = "UNMATCHED_QUOTE" if args.strict_quotes else "UNMATCHED_QUOTE_WARN"
            print(f"  {prefix} {label} ({len(res['unmatched_quotes'])}): first L{res['unmatched_quotes'][0][0]}")
        if not res["passed"]:
            all_ok = False
    return 0 if all_ok else 2


def cmd_merge(args: argparse.Namespace) -> int:
    # Run QA first on every shard
    for sp in args.shards:
        res = qa_file(sp, args.allow_abstract_only)
        if not res["passed"]:
            print(f"MERGE_ABORTED: QA failed on {sp.name} (advice={len(res['advice_hits'])}, ellipsis={len(res['ellipsis_hits'])}, abstract={len(res['abstract_hits'])})", file=sys.stderr)
            return 2

    s1_parts, s2_parts, s3_parts = [], [], []
    for idx, sp in enumerate(args.shards, 1):
        lbl = args.labels[idx - 1] if idx - 1 < len(args.labels) else f"Shard {idx}（{sp.stem}）"
        p1, p2, p3 = split_shard_sections(sp)
        s1_parts.append(f"### {lbl}\n\n{demote_headings(strip_trailing_hr(p1), 1)}")
        s2_parts.append(f"### {lbl}\n\n{demote_headings(strip_trailing_hr(p2), 1)}")
        s3_parts.append(f"### {lbl}\n\n{demote_headings(strip_trailing_hr(p3), 1)}")

    header = (
        f"# {args.title}\n\n"
        f"> **合规红线**：严格遵守 `para-ref-audit` §3、§5.5、§6、§7、§8——只报客观判定、零省略号逐字英文原话、`T1–T5` 证据档位与 `[硬边界偏移]` / `[台账局限]` 二分，严禁改写正文或给出任何修改建议。\n\n"
        f"---\n\n"
        f"## 一、旧报告未发现的新增证据对照错误（高优必改）\n\n"
    )
    merged = (
        header
        + "\n\n---\n\n".join(s1_parts)
        + "\n\n---\n\n## 二、旧报告可从正文卸包袱降级为 `[台账局限]` 的条目\n\n"
        + "\n\n---\n\n".join(s2_parts)
        + "\n\n---\n\n## 三、逐段新标准全量复核与汇总表\n\n"
        + "\n\n---\n\n".join(s3_parts)
        + "\n"
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(merged, encoding="utf-8")
    print(f"MERGE_DONE: {args.out} ({len(merged.splitlines())} lines)")

    if args.handoff_out:
        tables = extract_tables_and_risks(merged)
        handoff = (
            f"# {args.title} · 交接速查包\n\n"
            f"> 完整原话版见 `{args.out}`；本速查包保留全部新增高优错误、降级台账局限、§6.2 判定汇总表与 §6.3 隐患。\n\n"
            f"## 一、新增高优错误（`[硬边界偏移]`）\n\n"
            + "\n\n---\n\n".join(s1_parts)
            + "\n\n---\n\n## 二、降级为 `[台账局限]` 的条目\n\n"
            + "\n\n---\n\n".join(s2_parts)
            + "\n\n---\n\n## 三、逐段判定汇总表（§6.2）与隐患（§6.3）\n\n"
            + tables
            + "\n"
        )
        args.handoff_out.write_text(handoff, encoding="utf-8")
        print(f"HANDOFF_DONE: {args.handoff_out} ({len(handoff.splitlines())} lines)")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="0-token QA gate, quote verifier, and shard merger for para-ref-audit.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_qa = sub.add_parser("qa", help="Run automated §7, ellipsis, abstract-only, and optional verbatim quote checks.")
    p_qa.add_argument("--files", nargs="+", type=Path, required=True)
    p_qa.add_argument("--fulltext-dir", type=Path, default=None, help="Optional dir of cached MD/TXT/XML for quote substring check")
    p_qa.add_argument("--allow-abstract-only", action="store_true", help="Do not fail on active 仅摘要核验 markers")
    p_qa.add_argument("--strict-quotes", action="store_true", help="Fail if any >=40-char quote fails full normalized match")
    p_qa.set_defaults(func=cmd_qa)

    p_m = sub.add_parser("merge", help="QA-check and merge verified shard reports into final audit + optional handoff pack.")
    p_m.add_argument("--shards", nargs="+", type=Path, required=True)
    p_m.add_argument("--labels", nargs="*", default=[])
    p_m.add_argument("--title", type=str, required=True)
    p_m.add_argument("--out", type=Path, required=True)
    p_m.add_argument("--handoff-out", type=Path, default=None)
    p_m.add_argument("--allow-abstract-only", action="store_true")
    p_m.set_defaults(func=cmd_merge)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
