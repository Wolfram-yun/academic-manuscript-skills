#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic structure harness for the paper-structure skill.

Extracts the argument spine mechanically — section map, per-paragraph topic
sentences, word budget, figure citations — and diffs two versions of the same
manuscript. It never edits anything. Standard library only.

Usage:
    python spine.py init  <manuscript.md>
    python spine.py check <revised.md> [--run <dir>] [--strict]
    python spine.py show  [--run <dir>]

Layout next to the manuscript:
    _structure/<stem>/original<ext>
    _structure/<stem>/outline-before.md|json
    _structure/<stem>/outline-after.md|json
    _structure/<stem>/structure-diff.md
"""

import argparse
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

WORD_DROP_WARN = 0.20
SHARE_SHIFT_WARN = 10.0   # percentage points
KEEP_RATIO_WARN = 0.50    # share of topic sentences surviving a restructure
MIN_WORDS_FOR_SHARE = 800  # below this, section-share bands are noise
THEME_OVERLAP_WARN = 0.35  # containment overlap between two theme sections

# Ported from Academic Research Skills structure_architect_agent (v3.24.1),
# "Literature Review Default Allocation (8,000 words)":
#   Introduction 10% | Thematic 1-3 20% each | Synthesis & Gaps 15% | Conclusion 10% | Future 5%
# Applied to the review canon, aggregated per canon so N theme sections still work.
REVIEW_BANDS = {
    "introduction": (0.05, 0.15),
    "themes": (0.50, 0.70),
    "discussion": (0.10, 0.20),
    "outlook": (0.02, 0.10),
    "conclusion": (0.05, 0.15),
}

CITE_RE = re.compile(r"\(\d{1,3}(?:[,–-]\s?\d{1,3})*\)|\[@[A-Za-z0-9_:\-]+\]|\((?:[A-Z][A-Za-z\-']+(?: et al\.?)?,? \d{4}[a-z]?)\)")
INFERENCE_RE = re.compile(r"\b(?:suggest(?:s|ing)?|indicat(?:e|es|ing)|impl(?:y|ies)|consistent with|"
                          r"support(?:s|ing)? the|therefore|thus|hence|argue[sd]?|propos(?:e|es|ed)|"
                          r"we conclude|this (?:implies|means)|taken together)\b", re.I)

HEAD_RE = re.compile(r"^(#{1,4})\s+(.*)$", re.M)
ABBREV = {"e.g", "i.e", "et al", "vs", "cf", "fig", "figs", "eq", "eqs", "ref", "refs",
          "no", "nos", "dr", "prof", "mr", "mrs", "ms", "st", "approx", "ca", "resp",
          "inc", "ltd", "co", "jr", "sr", "vol", "pp", "p", "al", "etc", "viz", "suppl"}
CONNECTIVES = ("moreover", "furthermore", "however", "in addition", "thus", "therefore",
               "notably", "here", "to this end", "accordingly", "consequently",
               "in contrast", "similarly", "finally", "first", "second", "third")

FIG_RE = re.compile(r"\b(Fig(?:ure)?s?\.?\s*\d+[A-Za-z]?|Table\s*\d+[A-Za-z]?)", re.I)

CANON = [
    ("abstract", ("abstract", "summary")),
    ("introduction", ("introduction", "background")),
    ("methods", ("method", "materials", "experimental")),
    ("results", ("result", "finding")),
    ("discussion", ("discussion",)),
    ("conclusion", ("conclusion", "concluding", "perspective")),
]

# generous share bands for a research article; reported as heuristics, not rules
SHARE_BANDS = {
    "introduction": (0.06, 0.22),
    "methods": (0.10, 0.28),
    "results": (0.25, 0.48),
    "discussion": (0.18, 0.40),
}

AUTHOR_RE = re.compile(r"[A-Z][a-zA-Z\-']+ (?:et al|and (?:colleagues|coworkers)|and co-workers)")
SCOPE_RE = re.compile(r"\b(we (?:focus|restrict|limit|cover|review)|this review (?:covers|focuses|summari[sz]es|discusses)|"
                      r"scope of (?:this|the) review|inclusion criteria|we consider (?:only|studies))\b", re.I)
STANCE_RE = re.compile(r"\b(we (?:argue|contend|propose|suggest that|believe|hypothesi[sz]e)|"
                       r"our (?:view|reading|framework|position)|it is our view)\b", re.I)

PROFILES = {
    "research": {
        "canon": CANON,
        "bands": SHARE_BANDS,
        "order": ["introduction", "methods", "results", "discussion"],
        "required": [],
        "checks": [],
    },
    "systematic-review": {
        "canon": CANON,
        "bands": {},
        "order": ["introduction", "methods", "results", "discussion"],
        "required": [
            ("search strategy", r"search (?:strategy|string|term)|databases? (?:were|was) searched|\bpubmed\b.{0,40}\bembase\b"),
            ("eligibility criteria", r"eligibility|inclusion criteria|exclusion criteria"),
            ("risk of bias", r"risk of bias|quality assessment|quadas|newcastle"),
            ("synthesis method", r"\bpooled\b|meta-analys|heterogeneity|narrative synthesis"),
        ],
        "checks": [],
    },
    "narrative-review": {
        "canon": [
            ("abstract", ("abstract", "summary")),
            ("introduction", ("introduction", "background")),
            ("themes", ("theme", "mechanism", "approach", "landscape", "evidence", "emerging", "biology")),
            ("discussion", ("discussion", "synthesis", "debate", "controvers", "open question", "unresolved", "gap")),
            ("outlook", ("outlook", "perspective", "future", "challenge", "next step")),
            ("conclusion", ("conclusion", "concluding", "closing")),
        ],
        "bands": {},
        "order": None,
        "required": [
            ("disagreements and gaps", r"disagree|controvers|debate|conflicting|unresolved|remains? (?:unclear|unknown|open)|knowledge gap|inconsisten"),
            ("outlook", r"outlook|future direction|open question|remains to be|next step|perspective"),
        ],
        "checks": ["list-mode", "scope", "stance"],
    },
}


def wc(text):
    en = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-]*", text))
    if en == 0:
        return len(re.findall(r"[\u4e00-\u9fff]", text))
    return en


def first_sentence(par):
    flat = re.sub(r"\s+", " ", par).strip()
    if not flat:
        return ""
    end = None
    for m in re.finditer(r"[.!?](?=\s+[A-Z0-9(\[]|\s*$)", flat):
        tail = flat[:m.start()]
        last = tail.split()[-1].lower() if tail.split() else ""
        last = last.strip("()[]{}.,;:")   # "(Fig" -> "fig", "et al." -> "al"
        if last in ABBREV:
            continue
        end = m.end()
        break
    return (flat[:end] if end else flat)[:400]


def tokens(s):
    stop = {"the", "a", "an", "of", "in", "and", "to", "for", "with", "on", "by", "is",
            "are", "was", "were", "we", "our", "that", "this", "as", "at", "from", "be",
            "it", "its", "these", "those", "than", "which", "but", "not", "has", "have"}
    return {w for w in re.findall(r"[a-z][a-z\-]+", s.lower()) if w not in stop and len(w) > 2}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def normalize_fig(raw):
    """'Figures 2A' / 'figure 2a' / 'Fig. 2A' -> 'Fig 2A'; 'Table 1' -> 'Table 1'."""
    s = re.sub(r"\s+", " ", raw).strip().rstrip(".")
    m = re.match(r"(?i)(fig(?:ure)?|table)s?\.?\s*(\d+[A-Za-z]?)", s)
    if not m:
        return s
    kind = "Table" if m.group(1).lower() == "table" else "Fig"
    return "%s %s" % (kind, m.group(2))


def parse_sections(text):
    hits = list(HEAD_RE.finditer(text))
    if not hits:
        return [{"level": 0, "title": "(no headings detected)", "body": text, "index": 0}]
    secs = []
    pre = text[:hits[0].start()].strip()
    if pre:
        secs.append({"level": 0, "title": "(front matter)", "body": pre})
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        body = text[m.end():end]
        # a level-2 heading inside a level-1 keeps its own entry; nesting is reported, not enforced
        secs.append({"level": len(m.group(1)), "title": m.group(2).strip(), "body": body})
    for i, s in enumerate(secs):
        s["index"] = i
    return secs


def canon_of(title, prof):
    low = title.lower()
    for name, keys in prof["canon"]:
        if any(k in low for k in keys):
            return name
    return None


def build(text, ptype="research", bands=False):
    prof = PROFILES.get(ptype) or PROFILES["research"]
    secs = parse_sections(text)
    total = wc(text) or 1
    out = {"captured": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "profile": ptype,
           "words": wc(text), "sections": [], "figures": {}, "flags": [], "review": {}}
    prev_topic = []
    list_runs = []
    body_tok = {}
    body_txt = {}
    for s in secs:
        paras = [p.strip() for p in re.split(r"\n\s*\n", s["body"]) if p.strip()]
        pdata = []
        for p in paras:
            if p.startswith(("|", "```", ">")):
                continue
            pw = wc(p)
            ts = first_sentence(p)
            pdata.append({"words": pw, "topic": ts})
        sw = sum(p["words"] for p in pdata)
        topics = [p["topic"] for p in pdata if p["topic"]]
        entry = {
            "index": s["index"],
            "level": s["level"],
            "title": s["title"],
            "canon": canon_of(s["title"], prof),
            "words": sw,
            "share": round(sw / float(total), 4),
            "paragraphs": len(pdata),
            "mean_paragraph_words": round(sw / float(len(pdata)), 1) if pdata else 0,
            "topic_sentences": topics,
            "flags": [],
        }
        for p in pdata:
            if p["words"] > 220:
                entry["flags"].append("overlong paragraph (%dw)" % p["words"])
            if 0 < p["words"] < 25:
                entry["flags"].append("thin paragraph (%dw)" % p["words"])
            low = (p["topic"] or "").lower()
            if any(low.startswith(c + " ") or low.startswith(c + ",") for c in CONNECTIVES):
                entry["flags"].append("opening is a connective, not a claim")
        figs = sorted({normalize_fig(f.group(1)) for f in FIG_RE.finditer(s["body"])})
        body_tok[s["index"]] = tokens(s["body"])
        body_txt[s["index"]] = s["body"]
        entry["figures"] = figs
        for f in figs:
            out["figures"].setdefault(f, []).append(s["title"])
        # survey-list detection: consecutive paragraphs that open with a study reference
        is_study = [bool(AUTHOR_RE.search((p["topic"] or "")[:90])) for p in pdata]
        run = 0
        for k, flag in enumerate(is_study):
            run = run + 1 if flag else 0
            if run >= 3 and (k == len(is_study) - 1 or not is_study[k + 1]):
                entry["flags"].append("%d consecutive paragraphs open with a study reference (list mode)" % run)
                list_runs.append(run)
        # repeated claim across sections
        for t in topics:
            tk = tokens(t)
            for pt in prev_topic:
                if jaccard(tk, tokens(pt)) > 0.55:
                    entry["flags"].append("topic sentence echoes an earlier section")
                    break
        prev_topic.extend(topics)
        entry["flags"] = sorted(set(entry["flags"]))
        out["sections"].append(entry)

    # document-level checks
    canon_present = [s["canon"] for s in out["sections"] if s["canon"]]
    req_names = {n for n, _ in prof["required"]}
    for name, _ in prof["canon"]:
        if name in ("abstract", "conclusion"):
            continue
        if name in req_names:
            continue  # the required-element check reports this one more usefully
        if name not in canon_present:
            out["flags"].append("canonical section not found: %s" % name)
    if prof["order"]:
        order = [c for c in canon_present if c in prof["order"]]
        canon_order = [c for c in prof["order"] if c in order]
        if order != canon_order:
            out["flags"].append("section order deviates from %s: %s"
                                % ("IMRD", " -> ".join(order)))
    for s in out["sections"]:
        c = s["canon"]
        pbands = prof["bands"] or {}
        if c in pbands and s["words"] and out["words"] >= MIN_WORDS_FOR_SHARE:
            lo, hi = pbands[c]
            if not (lo <= s["share"] <= hi):
                out["flags"].append("%s share %.1f%% outside heuristic band %.0f-%.0f%%"
                                    % (c, s["share"] * 100, lo * 100, hi * 100))
    numbered = sorted({int(re.search(r"(\d+)", f).group(1)) for f in out["figures"] if re.search(r"(\d+)", f)})
    if numbered:
        gaps = [n for n in range(1, max(numbered) + 1) if n not in numbered]
        if gaps:
            out["flags"].append("figure/table numbering gaps: %s" % ", ".join(map(str, gaps)))

    low_all = text.lower()
    for name, pat in prof["required"]:
        if not re.search(pat, low_all):
            out["flags"].append("required element not detected: %s" % name)
    if "scope" in prof["checks"]:
        okay = bool(SCOPE_RE.search(" ".join(text.split()[:900])))
        out["review"]["scope_statement"] = okay
        if not okay:
            out["flags"].append("no explicit scope statement in the opening (sub-area / time window / inclusion criteria)")
    if "stance" in prof["checks"]:
        okay = bool(STANCE_RE.search(text))
        out["review"]["author_stance"] = okay
        if not okay:
            out["flags"].append("no explicit author stance detected (we argue / our view / it is our view)")
    if "list-mode" in prof["checks"]:
        out["review"]["list_runs"] = list_runs
        # Review theme sections are named freely ("Myeloid barriers", "Spatial architecture"),
        # so a keyword list catches only a few. Anything that is not a known structural
        # section is a theme by definition.
        themes = [s for s in out["sections"]
                  if s["words"] and (s["canon"] == "themes" or s["canon"] is None)
                  and not s["title"].startswith("(")]
        out["review"]["themes_sections"] = len(themes)
        # topical overlap between theme sections: containment, not Jaccard, so an
        # unequal pair is still caught when one section's vocabulary swallows the other
        overlaps = []
        for i in range(len(themes)):
            for j in range(i + 1, len(themes)):
                a = body_tok.get(themes[i]["index"], set())
                b = body_tok.get(themes[j]["index"], set())
                if not a or not b:
                    continue
                score = len(a & b) / float(min(len(a), len(b)))
                if score >= THEME_OVERLAP_WARN:
                    overlaps.append({"a": themes[i]["title"], "b": themes[j]["title"],
                                     "score": round(score, 2)})
                    out["flags"].append("theme sections overlap (%.2f): %s / %s — merge or redraw the boundary"
                                        % (score, themes[i]["title"][:30], themes[j]["title"][:30]))
        out["review"]["theme_overlap"] = overlaps

        # evidence without inference: a theme section that cites studies but never draws a
        # conclusion from them is the list-mode defect at sentence scale
        naked = []
        for s in themes:
            t = body_txt.get(s["index"], "")
            cites = len(CITE_RE.findall(t))
            infer = len(INFERENCE_RE.findall(t))
            if cites >= 3 and infer == 0:
                naked.append({"section": s["title"], "citations": cites})
                out["flags"].append("citations without an inference verb (%d cites, 0 inferences): %s"
                                    % (cites, s["title"][:40]))
        out["review"]["citations_without_inference"] = naked

        # optional word-budget baseline for reviews (ARS "Literature Review Default Allocation")
        if bands:
            agg = {}
            for s in out["sections"]:
                key = "themes" if (s["canon"] in (None, "themes") and not s["title"].startswith("(")) else s["canon"]
                if key and s["words"]:
                    agg[key] = agg.get(key, 0.0) + s["share"]
            out["review"]["bands"] = {k: round(v, 4) for k, v in agg.items()}
            out["review"]["bands_applied"] = out["words"] >= MIN_WORDS_FOR_SHARE
            if out["review"]["bands_applied"]:
                for key in REVIEW_BANDS:
                    if key in agg:
                        lo, hi = REVIEW_BANDS[key]
                        if not (lo <= agg[key] <= hi):
                            out["flags"].append("%s share %.0f%% outside review band %.0f-%.0f%%"
                                                % (key, agg[key] * 100, lo * 100, hi * 100))
    out["flags"] = sorted(set(out["flags"]))
    return out


def render(o, title):
    L = ["# %s" % title, ""]
    L.append("- captured: %s" % o["captured"])
    L.append("- profile: **%s** | total words: **%s** | sections: %s"
             % (o.get("profile", "research"), o["words"], len(o["sections"])))
    L.append("")
    L.append("## Section map")
    L.append("")
    L.append("| # | level | title | canon | words | share | paras | mean ¶w | flags |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for s in o["sections"]:
        L.append("| %s | h%s | %s | %s | %s | %.1f%% | %s | %s | %s |" % (
            s["index"], s["level"], s["title"][:44], s["canon"] or "-", s["words"],
            s["share"] * 100, s["paragraphs"], s["mean_paragraph_words"],
            "; ".join(s["flags"])[:70] or "-"))
    L.append("")
    L.append("## Argument spine (topic sentence per paragraph)")
    L.append("")
    L.append("Read this as the paper's skeleton. If two consecutive lines do not connect")
    L.append("logically, the paragraph structure is broken at that seam.")
    L.append("")
    for s in o["sections"]:
        if not s["topic_sentences"]:
            continue
        L.append("### %s" % s["title"])
        for i, t in enumerate(s["topic_sentences"], 1):
            L.append("%s. %s" % (i, t))
        L.append("")
    if o["figures"]:
        L.append("## Figure citations by section")
        L.append("")
        L.append("| item | cited in |")
        L.append("|---|---|")
        for f, where in sorted(o["figures"].items(), key=lambda kv: (kv[0][:3], kv[0])):
            L.append("| %s | %s |" % (f, " / ".join(dict.fromkeys(where))[:90]))
        L.append("")
    rv = o.get("review") or {}
    if o.get("profile") == "narrative-review":
        L.append("## Narrative-review checks")
        L.append("")
        L.append("- theme sections detected: %s" % rv.get("themes_sections", 0))
        L.append("- explicit scope statement in the opening: %s"
                 % ("yes" if rv.get("scope_statement") else "**no**"))
        L.append("- explicit author stance: %s" % ("yes" if rv.get("author_stance") else "**no**"))
        runs = rv.get("list_runs") or []
        L.append("- survey-list runs (>=3 consecutive study-opened paragraphs): %s"
                 % (", ".join(map(str, runs)) if runs else "none"))
        ov = rv.get("theme_overlap") or []
        if ov:
            L.append("- theme overlap (containment >= %.2f): %s"
                     % (THEME_OVERLAP_WARN, "; ".join("%s / %s = %.2f" % (o["a"][:22], o["b"][:22], o["score"]) for o in ov)))
        else:
            L.append("- theme overlap: none detected")
        nk = rv.get("citations_without_inference") or []
        L.append("- citations without an inference verb: %s"
                 % (", ".join("%s (%d cites)" % (n["section"][:26], n["citations"]) for n in nk) if nk else "none"))
        if rv.get("bands"):
            if rv.get("bands_applied"):
                L.append("- word budget (ARS 8k literature-review baseline, as bands): %s"
                         % ", ".join("%s %.0f%%" % (k, v * 100) for k, v in sorted(rv["bands"].items())))
            else:
                L.append("- word budget: computed but not checked (< %d words)" % MIN_WORDS_FOR_SHARE)
        else:
            L.append("- word budget: off (pass `--bands` at init to apply the 8k baseline)")
        L.append("")
    L.append("## Document-level flags")
    if o["flags"]:
        for f in o["flags"]:
            L.append("- %s" % f)
    else:
        L.append("- none")
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- #
# run dir
# --------------------------------------------------------------------------- #
def run_root(manuscript):
    return Path(manuscript).resolve().parent / "_structure" / Path(manuscript).stem


def load_run(d):
    p = Path(d) / "run.json"
    if not p.is_file():
        sys.exit("not a structure run dir (no run.json): %s" % d)
    return json.loads(p.read_text(encoding="utf-8"))


def pick_run(anchor, explicit):
    if explicit:
        return Path(explicit)
    cands = []
    a = Path(anchor).resolve()
    for base in [a] + list(a.parents):
        pr = base / "_structure"
        if pr.is_dir():
            cands = [p for p in pr.iterdir() if p.is_dir() and (p / "run.json").is_file()]
            if cands:
                break
    if not cands:
        sys.exit("no _structure run found near %s — run `spine.py init` first" % anchor)
    if len(cands) > 1:
        want = Path(anchor).stem.replace("-restructured", "").replace("-revised", "")
        exact = [c for c in cands if c.name == want]
        if len(exact) == 1:
            return exact[0]
        sys.exit("multiple runs (%s) — pass --run" % ", ".join(c.name for c in cands))
    return cands[0]


def cmd_init(args):
    src = Path(args.manuscript).resolve()
    if not src.is_file():
        sys.exit("manuscript not found: %s" % src)
    d = run_root(src)
    d.mkdir(parents=True, exist_ok=True)
    snap = d / ("original" + src.suffix.lower())
    shutil.copy2(src, snap)
    (d / "run.json").write_text(json.dumps({
        "manuscript": str(src), "original": str(snap), "profile": args.type,
        "bands": bool(args.bands),
        "created": datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    o = build(snap.read_text(encoding="utf-8", errors="replace"), args.type, bool(args.bands))
    (d / "outline-before.json").write_text(json.dumps(o, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render(o, "STRUCTURE BASELINE — reverse outline")
    (d / "outline-before.md").write_text(md, encoding="utf-8")
    print(md)
    print("run dir: %s" % d)
    print("next   : restructure into %s, then `spine.py check <that file>`"
          % (src.parent / (src.stem + "-restructured" + src.suffix)))
    return 0


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def pair_sections(before, after):
    """Pair sections one-to-one: exact title first, canon as a fallback.

    A canon value is not unique — a narrative review can have several theme
    sections — so it must never be used as a dict key, or sections disappear
    from the diff and the survival denominator shrinks.
    """
    bs = [s for s in before["sections"] if s["words"]]
    as_ = [s for s in after["sections"] if s["words"]]
    pairs, used = [], set()
    for b in bs:
        for a in as_:
            if id(a) in used:
                continue
            if norm_title(b["title"]) == norm_title(a["title"]):
                pairs.append((b, a))
                used.add(id(a))
                break
    paired_b = {id(p[0]) for p in pairs}
    for b in [x for x in bs if id(x) not in paired_b]:
        cands = [a for a in as_ if id(a) not in used and b["canon"] and a["canon"] == b["canon"]]
        if len(cands) == 1:
            pairs.append((b, cands[0]))
            used.add(id(cands[0]))
    paired_b = {id(p[0]) for p in pairs}
    removed = [x for x in bs if id(x) not in paired_b]
    added = [x for x in as_ if id(x) not in used]
    return pairs, removed, added


def diff_structures(before, after):
    rows, verdicts = [], []
    prof = PROFILES.get(before.get("profile") or "research") or PROFILES["research"]
    pairs, removed, added = pair_sections(before, after)

    order_b = [norm_title(s["title"]) for s in before["sections"] if s["words"]]
    order_a = [norm_title(s["title"]) for s in after["sections"] if s["words"]]
    if order_b == order_a:
        verdicts.append(("INFO", "section order unchanged"))
    else:
        moved = [k for k in order_a if k in order_b and order_a.index(k) != order_b.index(k)]
        chain = " -> ".join(s["title"][:24] for s in after["sections"] if s["words"])
        verdicts.append(("INFO", "section order changed: %s" % chain))
        if moved:
            verdicts.append(("INFO", "%d section(s) moved" % len(moved)))

    for s in removed:
        verdicts.append(("WARN", "section removed: %s" % s["title"]))
    for s in added:
        verdicts.append(("INFO", "section added: %s" % s["title"]))

    survivors, total_b = 0, 0
    for b, a in pairs:
        bts = [tokens(t) for t in b["topic_sentences"]]
        ats = a["topic_sentences"]
        total_b += len(bts)
        kept = 0
        for t in ats:
            tk = tokens(t)
            if any(jaccard(tk, x) >= 0.55 for x in bts):
                kept += 1
        survivors += kept
        shift = (a["share"] - b["share"]) * 100
        rows.append({
            "section": b["title"][:40], "words_b": b["words"], "words_a": a["words"],
            "share_b": b["share"], "share_a": a["share"], "shift_pp": shift,
            "paras_b": b["paragraphs"], "paras_a": a["paragraphs"],
            "kept": kept, "of": len(ats),
        })
        if abs(shift) > SHARE_SHIFT_WARN:
            verdicts.append(("WARN", "%s share moved %+.0f pp" % (b["title"][:30], shift)))

    keep_ratio = (survivors / float(total_b)) if total_b else 1.0
    if (before.get("profile") or "research") == "narrative-review":
        # In a review, merging theme paragraphs legitimately rewrites their topic
        # sentences, so survival is informational. Theme coverage is the real guard.
        tb = [s for s in before["sections"] if s["words"] and (s["canon"] == "themes" or s["canon"] is None)]
        lost = [s for s in removed if s["canon"] in (None, "themes")]
        coverage = (len(tb) - len(lost)) / float(len(tb)) if tb else 1.0
        verdicts.append(("INFO", "topic-sentence survival is informational for reviews "
                                 "(merged theme paragraphs count as rewritten)"))
        if lost:
            verdicts.append(("WARN", "theme section no longer present: %s — confirm it was merged by decision"
                             % ", ".join(s["title"][:34] for s in lost)))
    else:
        coverage = None
        if keep_ratio < KEEP_RATIO_WARN:
            verdicts.append(("WARN", "only %.0f%% of topic sentences survived — this is a rewrite, not a restructure"
                             % (keep_ratio * 100)))
    if before["words"] and after["words"] and (after["words"] - before["words"]) / float(before["words"]) < -WORD_DROP_WARN:
        verdicts.append(("WARN", "total words dropped %.0f%%" % (100.0 * (before["words"] - after["words"]) / before["words"])))

    canon_a = [s["canon"] for s in after["sections"] if s["canon"]]
    for name, _ in prof["canon"]:
        if name in ("abstract", "conclusion"):
            continue
        if name not in canon_a and name in [s["canon"] for s in before["sections"] if s["canon"]]:
            verdicts.append(("FAIL", "canonical section lost: %s" % name))
    for s in after["sections"]:
        if s["flags"]:
            verdicts.append(("WARN", "%s: %s" % (s["title"][:26], "; ".join(s["flags"])[:80])))

    L = ["# structure diff", "",
         "| section | words | share | shift | paras | topic sentences kept |",
         "|---|---|---|---|---|---|"]
    for r in rows:
        L.append("| %s | %s → %s | %.1f%% → %.1f%% | %+.0f pp | %s → %s | %s/%s |" % (
            r["section"], r["words_b"], r["words_a"], r["share_b"] * 100, r["share_a"] * 100,
            r["shift_pp"], r["paras_b"], r["paras_a"], r["kept"], r["of"]))
    L.append("")
    L.append("- topic-sentence survival: **%.0f%%** (%s / %s)" % (keep_ratio * 100, survivors, total_b))
    if coverage is not None:
        L.append("- theme coverage: **%.0f%%** (the guard that applies to reviews)" % (coverage * 100))
    L.append("- total words: %s → %s" % (before["words"], after["words"]))
    L.append("")
    L.append("## verdict")
    if not verdicts:
        L.append("- **PASS** — structure changed with no red line.")
    for level, msg in verdicts:
        L.append("- **%s** — %s" % (level, msg))
    return "\n".join(L) + "\n", verdicts


def cmd_check(args):
    rev = Path(args.revised).resolve()
    if not rev.is_file():
        sys.exit("revised file not found: %s" % rev)
    d = pick_run(rev, args.run)
    meta = load_run(d)
    before = json.loads((d / "outline-before.json").read_text(encoding="utf-8"))
    o = build(rev.read_text(encoding="utf-8", errors="replace"), meta.get("profile") or "research",
              bool(meta.get("bands")))
    (d / "outline-after.json").write_text(json.dumps(o, ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "outline-after.md").write_text(render(o, "STRUCTURE AFTER — reverse outline"), encoding="utf-8")
    md, verdicts = diff_structures(before, o)
    (d / "structure-diff.md").write_text(md, encoding="utf-8")
    print(md)
    print("diff file: %s" % (d / "structure-diff.md"))
    if args.strict and any(v[0] == "FAIL" for v in verdicts):
        return 1
    return 0


def cmd_show(args):
    d = pick_run(Path("."), args.run)
    for name in ("outline-before.md", "structure-diff.md", "outline-after.md"):
        p = d / name
        if p.is_file():
            print(p.read_text(encoding="utf-8"))
    return 0


def main():
    ap = argparse.ArgumentParser(prog="spine.py", description="paper-structure deterministic harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("init", help="snapshot the manuscript and build the reverse outline")
    a.add_argument("manuscript")
    a.add_argument("--type", default="research",
                   choices=["research", "narrative-review", "systematic-review"],
                   help="structure profile: decides canonical sections, order check, and extra review checks")
    a.add_argument("--bands", action="store_true",
                   help="apply the 8k literature-review word-budget baseline (narrative-review only)")
    a.set_defaults(func=cmd_init)
    b = sub.add_parser("check", help="rebuild the outline after restructuring and diff")
    b.add_argument("revised")
    b.add_argument("--run")
    b.add_argument("--strict", action="store_true")
    b.set_defaults(func=cmd_check)
    c = sub.add_parser("show", help="reprint a run's reports")
    c.add_argument("--run")
    c.set_defaults(func=cmd_show)
    args = ap.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
