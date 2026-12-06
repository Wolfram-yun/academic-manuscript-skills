# -*- coding: utf-8 -*-
"""EndNote-field-preserving docx paragraph editor.

Core rules encoded here:
  * never fabricate a citation record: a citation number must resolve to a record
    already present in the document, otherwise the run aborts before writing;
  * never renumber: the numbers carried by the plan are written verbatim; an
    ordering inversion is reported, never repaired;
  * never rebuild the paragraph object: pPr and the leading 段号 run are kept,
    only the body runs are re-emitted (preserving untouched formatting in pairs
    mode and rendering explicit <i>/<b>/<sup>/<sub> tags).
"""
import base64
import copy
import difflib
import hashlib
import html
import os
import re
import shutil
import tempfile
import time
import zipfile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

MARK_RE = re.compile(r"\[\[([0-9][0-9,\u2013\u2014\-;\s]*)\]\]")
ANY_MARK_RE = re.compile(r"\[\[([^\[\]]+)\]\]")
SERIAL_RE = re.compile(r"^(〈\d+〉)")
RANGE_RE = re.compile(r"^(\d+)\s*[\-\u2013\u2014]\s*(\d+)$")
TAG_RE = re.compile(r"<(/?)(i|b|sup|sub)>")

_ORIG_NONE = object()
_NEW_TAG = object()


class PlanError(Exception):
    """Plan cannot be executed safely. Carries a user-facing code."""

    def __init__(self, code, message, detail=None):
        super().__init__(message)
        self.code = code
        self.detail = detail or []


def expand_numbers(display, strict=False):
    """Parse '17,104' / '115-117' / '194,198-200' -> [int].

    When strict=True, reversed or non-positive ranges and unparseable segments
    raise PlanError("E_CITE", ...) instead of being silently dropped.
    """
    nums = []
    for part in re.split(r"[,;]+", display or ""):
        part = part.strip()
        if not part:
            continue
        hit = RANGE_RE.match(part)
        if hit:
            lo, hi = int(hit.group(1)), int(hit.group(2))
            if lo > hi or lo <= 0:
                if strict:
                    raise PlanError("E_CITE", "引用区间非法：%s" % part, [display])
                continue
            nums.extend(range(lo, hi + 1))
        elif part.isdigit():
            val = int(part)
            if val <= 0:
                if strict:
                    raise PlanError("E_CITE", "引用编号必须为正整数：%s" % part, [display])
                continue
            nums.append(val)
        else:
            if strict:
                raise PlanError("E_CITE", "引用标记含无法解析片段：%s" % part, [display])
    return nums


def format_numbers(nums):
    """Format positive integers into sorted canonical display string.

    Runs of length >= 3 are compressed with ASCII hyphen ('115-117');
    runs of length 2 stay comma-separated ('91,92'). No spaces are emitted.
    """
    ordered = sorted({int(n) for n in nums if int(n) > 0})
    if not ordered:
        return ""
    parts = []
    start = prev = ordered[0]
    for n in ordered[1:]:
        if n == prev + 1:
            prev = n
            continue
        _append_span(parts, start, prev)
        start = prev = n
    _append_span(parts, start, prev)
    return ",".join(parts)


def _append_span(parts, start, end):
    if end - start >= 2:
        parts.append("%d-%d" % (start, end))
    elif end - start == 1:
        parts.append(str(start))
        parts.append(str(end))
    else:
        parts.append(str(start))


# ---------------------------------------------------------------- field plumbing
def _fld(run):
    el = run.find(qn("w:fldChar"))
    if el is None:
        return None, None
    return el.get(qn("w:fldCharType")), el


def _field_span(runs, start):
    depth = 0
    sep = None
    end = None
    for j in range(start, len(runs)):
        kind, _ = _fld(runs[j])
        if kind == "begin":
            depth += 1
        elif kind == "end":
            depth -= 1
            if depth == 0:
                end = j
                break
        elif kind == "separate" and depth == 1 and sep is None:
            sep = j
    if end is None:
        raise PlanError("E_FIELD", "发现结构残缺的域，拒绝改动", ["段落内 fldChar 不配对"])
    return sep, end


def _clean_xml_text(raw):
    if not raw:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()


def parse_cites(xml):
    out = []
    for m in re.finditer(r"<Cite>.*?</Cite>", xml, re.S):
        cite = m.group(0)
        clean = re.sub(r"<DisplayText>.*?</DisplayText>", "", cite, flags=re.S)

        def grab(pattern, default=""):
            hit = re.search(pattern, cite, re.S)
            return hit.group(1) if hit else default

        recnum = grab(r"<rec-number>(\d+)</rec-number>") or grab(r"<RecNum>(\d+)</RecNum>")
        out.append(
            {
                "xml": clean,
                "recnum": recnum,
                "author": _clean_xml_text(grab(r"<Author>(.*?)</Author>")),
                "year": grab(r"<Year>(\d{4})"),
                "title": _clean_xml_text(grab(r"<title>(.*?)</title>")),
            }
        )
    return out


def _el(obj):
    """Accept a python-docx Paragraph or a raw w:p element."""
    return getattr(obj, "_p", obj)


def _iter_table_paragraphs(tables, seen_tcs):
    for tbl in tables:
        for row in tbl.rows:
            for cell in row.cells:
                tc_id = id(cell._tc)
                if tc_id in seen_tcs:
                    continue
                seen_tcs.add(tc_id)
                for p in cell.paragraphs:
                    yield p
                if cell.tables:
                    yield from _iter_table_paragraphs(cell.tables, seen_tcs)


def _iter_all_paragraphs(doc):
    for p in doc.paragraphs:
        yield p
    yield from _iter_table_paragraphs(doc.tables, set())


def tokenize(paragraph):
    """Split one paragraph into ordered text / cite / foreign tokens."""
    runs = [c for c in _el(paragraph).iterchildren() if c.tag == qn("w:r")]
    tokens = []
    i = 0
    while i < len(runs):
        kind, el = _fld(runs[i])
        if kind == "begin":
            sep, end = _field_span(runs, i)
            data = el.find(qn("w:fldData"))
            instr = "".join(t.text or "" for r in runs[i:end] for t in r.iter(qn("w:instrText")))
            xml = ""
            if data is not None and data.text:
                xml = base64.b64decode("".join(data.text.split())).decode("utf-8", "replace")
            elif "<EndNote>" in instr:
                # older EndNote layout: full Cite XML sits inline in instrText
                xml = instr[instr.index("<EndNote>"):]
            _res = (
                "".join(t.text or "" for r in runs[sep + 1:end] for t in r.iter(qn("w:t")))
                if sep is not None
                else ""
            )
            if not (data is not None and data.text) and "<EndNote>" not in instr:
                tokens.append({"kind": "foreign", "instr": instr.strip()[:40], "display": _res})
                i = end + 1
                continue
            cites = parse_cites(xml)
            if not cites:
                tokens.append({"kind": "foreign", "instr": instr.strip()[:40], "display": _res})
                i = end + 1
                continue
            display = (
                "".join(t.text or "" for r in runs[sep + 1:end] for t in r.iter(qn("w:t"))).strip()
                if sep is not None
                else ""
            )
            rpr = runs[sep + 1].find(qn("w:rPr")) if sep is not None and sep + 1 < end else None
            tokens.append({"kind": "cite", "display": display, "cites": cites, "rPr": rpr})
            i = end + 1
            continue
        if kind is None:
            text = "".join(t.text or "" for t in runs[i].iter(qn("w:t")))
            if text:
                tokens.append({"kind": "text", "text": text, "rPr": runs[i].find(qn("w:rPr"))})
        i += 1
    return tokens


def to_marked(tokens):
    """Convert tokens to a [[...]]-marked string (without format map)."""
    marked, _ = _to_marked_with_map(tokens)
    return marked


def _to_marked_with_map(tokens):
    out = []
    rpr_map = []
    dropped = []
    for t in tokens:
        if t["kind"] == "text":
            txt = t["text"]
            out.append(txt)
            val = t["rPr"] if t["rPr"] is not None else _ORIG_NONE
            rpr_map.extend([val] * len(txt))
        elif t["kind"] == "cite":
            s = "[[%s]]" % t["display"]
            out.append(s)
            rpr_map.extend([None] * len(s))
        elif not (t.get("display") or "").strip():
            # zero-width residue (e.g. an orphan Zotero field): text-neutral to drop
            dropped.append(t.get("instr", ""))
        else:
            raise PlanError(
                "E_FIELD",
                "该段含有显示着文字的不可重建域（Zotero 或其它），拒绝改动",
                [t.get("instr", ""), (t.get("display") or "")[:40]],
            )
    to_marked.dropped = dropped
    return "".join(out), rpr_map


# ---------------------------------------------------------------- document index
def bibliography_map(doc):
    out = {}
    for p in doc.paragraphs:
        style = getattr(p.style, "name", "") or ""
        if "EndNote Bibliography" not in style:
            continue
        hit = re.match(r"^(\d+)\t(.*)$", p.text)
        if hit:
            out[int(hit.group(1))] = hit.group(2)
    return out


def _title_hit(bibline, rec):
    """Title fingerprint anchor: supports titles >= 8 chars."""
    title = (rec.get("title") or "").strip()
    if len(title) < 8 or not bibline:
        return False
    if len(title) < 20:
        return title.lower() in bibline.lower()
    return title[:40].lower() in bibline.lower()


def _disambiguate_hits(line, hits):
    if len(hits) > 1:
        first_chunk = line.split(",")[0].strip()
        surname = first_chunk.split()[0].lower() if first_chunk else ""
        if surname:
            narrowed = [r for r in hits if surname in (r["author"] or "").lower()]
            if len(narrowed) == 1:
                hits = narrowed
        if len(hits) > 1:
            exact_title = [r for r in hits if (r["title"] or "").strip().lower() in line.lower()]
            if len(exact_title) == 1:
                hits = exact_title
    return hits


def number_index(doc):
    """number -> record already printed in this document, plus contradiction list.

    Resolution order per number:
      1. bibliography line + title fingerprint (unique hit) — decisive;
      2. positional fallback inside the field (Cite order == displayed order);
    Disagreement between the two is reported, never silently resolved.
    """
    bib = bibliography_map(doc)
    exact = {}
    loose = {}
    conflicts = []
    all_recs = {}
    for p in _iter_all_paragraphs(doc):
        try:
            tokens = tokenize(p)
        except PlanError:
            continue
        for tok in tokens:
            if tok["kind"] != "cite":
                continue
            for rec in tok["cites"]:
                all_recs.setdefault(rec["recnum"], rec)
            nums = expand_numbers(tok["display"], strict=False)
            if len(nums) != len(tok["cites"]):
                conflicts.append(
                    ("位置映射", tok["display"], "%d 个数字 / %d 条记录" % (len(nums), len(tok["cites"])))
                )
                continue
            if len(nums) == 1:
                n, rec = nums[0], tok["cites"][0]
                prev = exact.get(n)
                if prev and prev["recnum"] != rec["recnum"]:
                    conflicts.append(("编号重复指向", n, "%s vs %s" % (prev["recnum"], rec["recnum"])))
                exact.setdefault(n, rec)
            else:
                for n, rec in zip(nums, tok["cites"]):
                    loose.setdefault(n, rec)

    idx = {}
    for n, line in bib.items():
        hits = _disambiguate_hits(line, [r for r in all_recs.values() if _title_hit(line, r)])
        if len(hits) == 1:
            idx[n] = hits[0]
            pos = exact.get(n)
            if pos and pos["recnum"] != hits[0]["recnum"]:
                conflicts.append(("题录优先于单域映射", n, "%s -> %s" % (pos["recnum"], hits[0]["recnum"])))
        elif len(hits) > 1:
            conflicts.append(("题名指纹命中多条", n, ",".join(r["recnum"] for r in hits)))
        elif n in exact:
            idx[n] = exact[n]
        elif n in loose:
            idx[n] = loose[n]
        else:
            conflicts.append(("题录无对应记录", n, line[:40]))
    for n, rec in exact.items():
        idx.setdefault(n, rec)
    for n, rec in loose.items():
        idx.setdefault(n, rec)
    return idx, bib, conflicts


# ---------------------------------------------------------------- RUN emission
def _text_run(text, rpr):
    run = parse_xml("<w:r %s/>" % nsdecls("w"))
    if rpr is not None:
        run.append(copy.deepcopy(rpr))
    node = parse_xml('<w:t %s xml:space="preserve"/>' % nsdecls("w"))
    node.text = text
    run.append(node)
    return run


def _raw_run(xml, rpr):
    run = parse_xml(xml % nsdecls("w"))
    if rpr is not None:
        run.insert(0, copy.deepcopy(rpr))
    return run


def _b64(xml):
    # Match native EndNote fldData framing (NUL terminator + 76-col trailing newline)
    # so Word EndNote plugin never misparses mod-3==2 padded tails on refresh.
    payload = xml if xml.endswith("\x00") else xml + "\x00"
    return base64.encodebytes(payload.encode("utf-8")).decode("ascii")


def _strip_vertalign(rpr):
    if rpr is None:
        return None
    out = copy.deepcopy(rpr)
    for node in out.findall(qn("w:vertAlign")):
        out.remove(node)
    return out


def _is_plain_rpr(rpr):
    if rpr is None:
        return True
    for tag in ("w:i", "w:b"):
        node = rpr.find(qn(tag))
        if node is not None and node.get(qn("w:val")) not in ("0", "false"):
            return False
    va = rpr.find(qn("w:vertAlign"))
    if va is not None and va.get(qn("w:val")) in ("superscript", "subscript"):
        return False
    return True


def _pick_body_rpr(tokens):
    plain_counts = {}
    all_counts = {}
    for t in tokens:
        if t["kind"] != "text":
            continue
        rpr = t["rPr"]
        key = str(rpr.xml) if rpr is not None else "__NONE__"
        n = len(t["text"])
        if key not in all_counts:
            all_counts[key] = [0, rpr]
        all_counts[key][0] += n
        if _is_plain_rpr(rpr):
            if key not in plain_counts:
                plain_counts[key] = [0, rpr]
            plain_counts[key][0] += n
    pool = plain_counts or all_counts
    if not pool:
        return None
    return max(pool.values(), key=lambda kv: kv[0])[1]


def _styled_rpr(base_rpr, active):
    if not any(active.values()):
        return base_rpr
    out = copy.deepcopy(base_rpr) if base_rpr is not None else parse_xml("<w:rPr %s/>" % nsdecls("w"))
    if active["i"]:
        for node in out.findall(qn("w:i")):
            out.remove(node)
        out.append(parse_xml("<w:i %s/>" % nsdecls("w")))
    if active["b"]:
        for node in out.findall(qn("w:b")):
            out.remove(node)
        out.append(parse_xml("<w:b %s/>" % nsdecls("w")))
    if active["sup"] or active["sub"]:
        for node in out.findall(qn("w:vertAlign")):
            out.remove(node)
        val = "superscript" if active["sup"] else "subscript"
        out.append(parse_xml('<w:vertAlign %s w:val="%s"/>' % (nsdecls("w"), val)))
    return out


def _emit_formatted_runs(text, base_rpr):
    """Parse paired <i>, <b>, <sup>, <sub> tags and emit Word runs.

    Unmatched tags and bare comparisons like '< 0.05' stay literal text.
    """
    if not text:
        return []
    matches = list(TAG_RE.finditer(text))
    if not matches:
        return [_text_run(text, base_rpr)]

    stack = []
    paired = set()
    for idx, m in enumerate(matches):
        is_close = bool(m.group(1))
        tag = m.group(2)
        if not is_close:
            stack.append((idx, tag))
        else:
            for k in range(len(stack) - 1, -1, -1):
                if stack[k][1] == tag:
                    paired.add(stack[k][0])
                    paired.add(idx)
                    del stack[k:]
                    break

    if not paired:
        return [_text_run(text, base_rpr)]

    runs = []
    active = {"i": 0, "b": 0, "sup": 0, "sub": 0}
    pos = 0
    for idx, m in enumerate(matches):
        if idx not in paired:
            continue
        if m.start() > pos:
            runs.append(_text_run(text[pos:m.start()], _styled_rpr(base_rpr, active)))
        is_close = bool(m.group(1))
        tag = m.group(2)
        active[tag] += -1 if is_close else 1
        pos = m.end()
    if pos < len(text):
        runs.append(_text_run(text[pos:], _styled_rpr(base_rpr, active)))
    return runs


def field_runs(display, cite_xmls, rpr):
    """Emit one EndNote citation field (10 runs, same anatomy EndNote writes)."""
    if not cite_xmls:
        raise PlanError("E_CITE", "没有可用的 Cite 记录，不能生成引用域", [display])
    payload = "<EndNote>" + "".join(cite_xmls) + "</EndNote>"
    payload, n = re.subn(
        r"(<RecNum>.*?</RecNum>)",
        r'\1<DisplayText><style face="superscript">%s</style></DisplayText>' % display,
        payload,
        count=1,
        flags=re.S,
    )
    if n != 1:
        raise PlanError("E_CITE", "Cite 缺少 RecNum，不能注入 DisplayText", [display])
    data = _b64(payload)
    begin = (
        '<w:r %s><w:fldChar w:fldCharType="begin">'
        '<w:fldData xml:space="preserve">' + data + "</w:fldData></w:fldChar></w:r>"
    )
    sup = copy.deepcopy(_strip_vertalign(rpr)) if rpr is not None else parse_xml("<w:rPr %s/>" % nsdecls("w"))
    sup.append(parse_xml('<w:vertAlign %s w:val="superscript"/>' % nsdecls("w")))
    runs = [
        _raw_run(begin, rpr),
        _raw_run('<w:r %s><w:instrText xml:space="preserve"> ADDIN EN.CITE </w:instrText></w:r>', rpr),
        _raw_run(begin, rpr),
        _raw_run('<w:r %s><w:instrText xml:space="preserve"> ADDIN EN.CITE.DATA </w:instrText></w:r>', rpr),
        _raw_run("<w:r %s/>", rpr),
        _raw_run('<w:r %s><w:fldChar w:fldCharType="end"/></w:r>', rpr),
        _raw_run("<w:r %s/>", rpr),
        _raw_run('<w:r %s><w:fldChar w:fldCharType="separate"/></w:r>', rpr),
        _text_run(display, sup),
        _raw_run('<w:r %s><w:fldChar w:fldCharType="end"/></w:r>', rpr),
    ]
    return runs


# ---------------------------------------------------------------- hazard audit
_HAZARD_TAGS = {
    qn("w:commentRangeStart"): "comment",
    qn("w:commentRangeEnd"): "comment",
    qn("w:commentReference"): "comment",
    qn("w:bookmarkStart"): "bookmark",
    qn("w:bookmarkEnd"): "bookmark",
    qn("w:footnoteReference"): "footnote",
    qn("w:endnoteReference"): "footnote",
    qn("w:drawing"): "drawing",
    qn("w:pict"): "drawing",
    qn("w:object"): "drawing",
    qn("w:br"): "line_break",
    qn("w:ins"): "track_change",
    qn("w:del"): "track_change",
    qn("w:hyperlink"): "hyperlink",
}


def inspect_hazards(paragraph):
    """Return {hazard_type: count} for non-plain elements inside a paragraph."""
    pe = _el(paragraph)
    counts = {}
    for node in pe.iter():
        if node is pe:
            continue
        hz = _HAZARD_TAGS.get(node.tag)
        if hz:
            counts[hz] = counts.get(hz, 0) + 1
    return counts


# ---------------------------------------------------------------- plan execution
def locate(doc, anchor):
    paras = doc.paragraphs
    if "marker" in anchor:
        for i, p in enumerate(paras):
            if p.text.startswith(anchor["marker"]):
                return i, p
        raise PlanError("E_ANCHOR", "找不到段号 %s" % anchor["marker"])
    if "contains" in anchor:
        hits = [i for i, p in enumerate(paras) if anchor["contains"] in p.text]
        if len(hits) == 1:
            return hits[0], paras[hits[0]]
        raise PlanError(
            "E_ANCHOR",
            "首句指纹命中 %d 段，无法唯一定位" % len(hits),
            ["index %d" % i for i in hits[:8]],
        )
    if "index" in anchor:
        i = int(anchor["index"])
        if i < 0 or i >= len(paras):
            raise PlanError("E_ANCHOR", "index %d 超出范围（总段数 %d）" % (i, len(paras)))
        if anchor.get("expect") and anchor["expect"] not in paras[i].text:
            raise PlanError("E_ANCHOR", "index %d 内容与 expect 不符" % i, [paras[i].text[:60]])
        return i, paras[i]
    raise PlanError("E_ANCHOR", "anchor 既无 marker / contains / index")


def _local_pool_index(pool, bib):
    local = {}
    for cand in pool:
        if cand["kind"] != "cite":
            continue
        c_nums = expand_numbers(cand["display"], strict=False)
        if len(c_nums) == 1 and len(cand["cites"]) == 1:
            local.setdefault(c_nums[0], cand["cites"][0])
    for cand in pool:
        if cand["kind"] != "cite":
            continue
        c_nums = expand_numbers(cand["display"], strict=False)
        if len(c_nums) <= 1:
            continue
        for n in c_nums:
            if n in local or n not in bib:
                continue
            hits = _disambiguate_hits(bib[n], [r for r in cand["cites"] if _title_hit(bib[n], r)])
            if len(hits) == 1:
                local[n] = hits[0]
    return local


def build_tokens(marked_text, pool, idx, bib=None):
    """Turn marked text into tokens; invalid/unresolved numbers raise E_CITE."""
    bib = bib or {}
    if not hasattr(build_tokens, "used"):
        build_tokens.used = set()
    if not hasattr(build_tokens, "reordered"):
        build_tokens.reordered = []
    if not hasattr(build_tokens, "normalized"):
        build_tokens.normalized = []

    local_idx = _local_pool_index(pool, bib)
    tokens = []
    pos = 0
    for m in MARK_RE.finditer(marked_text):
        if m.start() > pos:
            tokens.append(
                {
                    "kind": "text",
                    "text": marked_text[pos:m.start()],
                    "start": pos,
                    "end": m.start(),
                    "rPr": None,
                }
            )
        display = m.group(1).strip()
        nums = expand_numbers(display, strict=True)
        if not nums:
            raise PlanError("E_CITE", "引用标记 %r 解析不出编号" % display)

        deduped = list(dict.fromkeys(nums))
        sorted_unique = sorted(deduped)
        fixed = format_numbers(sorted_unique)

        reused = None
        for k, cand in enumerate(pool):
            if (
                cand["kind"] == "cite"
                and cand["display"] == display
                and fixed == cand["display"]
                and len(sorted_unique) == len(cand["cites"])
                and k not in build_tokens.used
            ):
                build_tokens.used.add(k)
                reused = cand
                break

        if reused is not None:
            tokens.append({"kind": "cite", "display": display, "cites": reused["cites"], "rPr": reused["rPr"]})
        else:
            missing = [n for n in sorted_unique if n not in local_idx and n not in idx]
            if missing:
                lines = []
                for n in missing:
                    if n in bib:
                        lines.append(
                            "编号 %d：题录里有（%s…），但稿内找不到 EndNote 记录，无法克隆引用域"
                            % (n, bib[n][:36])
                        )
                    else:
                        lines.append("编号 %d：题录与域里都没有，疑似编号写错" % n)
                raise PlanError("E_CITE", "有引用无法在稿内落地", lines)

            recs = [local_idx.get(n) or idx[n] for n in sorted_unique]
            if deduped != sorted_unique:
                build_tokens.reordered.append((display, fixed))
            if fixed != display:
                build_tokens.normalized.append((display, fixed))
            tokens.append({"kind": "cite", "display": fixed, "cites": recs, "rPr": None})
        pos = m.end()
    if pos < len(marked_text):
        tokens.append(
            {
                "kind": "text",
                "text": marked_text[pos:],
                "start": pos,
                "end": len(marked_text),
                "rPr": None,
            }
        )
    return tokens


def _extract_serial(tokens):
    """Strip leading 〈n〉 across exact, merged, or split leading text runs."""
    lead_concat = []
    lead_end = 0
    for t in tokens:
        if t["kind"] != "text":
            break
        lead_concat.append(t["text"])
        lead_end += 1
    joined = "".join(lead_concat)
    hit = SERIAL_RE.match(joined)
    if not hit:
        return None, None, False, tokens

    serial = hit.group(1)
    serial_rpr = tokens[0]["rPr"]
    exact_first_token = (tokens[0]["text"] == serial)

    rem = len(serial)
    new_head = []
    for t in tokens[:lead_end]:
        if rem <= 0:
            new_head.append(t)
        elif len(t["text"]) <= rem:
            rem -= len(t["text"])
        else:
            new_head.append({"kind": "text", "text": t["text"][rem:], "rPr": t["rPr"]})
            rem = 0
    return serial, serial_rpr, exact_first_token, new_head + tokens[lead_end:]


def _rpr_same(a, b):
    if a is b:
        return True
    if a is _ORIG_NONE or b is _ORIG_NONE or a is _NEW_TAG or b is _NEW_TAG:
        return False
    return str(a.xml) == str(b.xml)


def _emit_body_text_runs(text, rpr_slice, body_rpr):
    if not text:
        return []
    runs = []
    start = 0
    cur_tag = rpr_slice[0]
    for i in range(1, len(text) + 1):
        if i == len(text) or not _rpr_same(rpr_slice[i], cur_tag):
            chunk = text[start:i]
            if cur_tag is _NEW_TAG:
                runs.extend(_emit_formatted_runs(chunk, body_rpr))
            elif cur_tag is _ORIG_NONE:
                runs.append(_text_run(chunk, None))
            else:
                runs.append(_text_run(chunk, cur_tag))
            if i < len(text):
                start = i
                cur_tag = rpr_slice[i]
    return runs


def apply_plan(doc, plan, idx, bib=None):
    para_index, para = locate(doc, plan["anchor"])
    style_name = getattr(para.style, "name", "") or ""
    if "EndNote Bibliography" in style_name:
        raise PlanError("E_ANCHOR", "禁止修改参考文献题录段落", [para.text[:60]])

    has_replace = plan.get("replace") is not None
    has_pairs = plan.get("pairs") is not None
    if has_replace and has_pairs:
        raise PlanError("E_PLAN", "replace 与 pairs 不能同时提供")
    if not has_replace and not has_pairs:
        raise PlanError("E_PLAN", "plan 需提供 replace 或 pairs")

    hazards = inspect_hazards(para)
    tokens = tokenize(para)
    serial, serial_rpr, exact_first_token, body_tokens = _extract_serial(tokens)
    if serial is None and not plan.get("allow_unnumbered"):
        raise PlanError(
            "E_ANCHOR",
            "该段没有段号前缀（〈n〉），为防误改已停止；如确需编辑无段号段请设置 allow_unnumbered: true",
            [para.text[:60]],
        )

    marked, rpr_map = _to_marked_with_map(body_tokens)
    if has_replace:
        new_marked = plan["replace"]
        if serial and new_marked.startswith(serial):
            new_marked = new_marked[len(serial):]
        new_rpr_map = [_NEW_TAG] * len(new_marked)
    else:
        pairs = plan["pairs"]
        if not pairs:
            raise PlanError("E_PLAN", "pairs 不能为空数组")
        new_marked = marked
        new_rpr_map = list(rpr_map)
        fallback_map = plan.get("_old_fallbacks") or {}
        for k, pair in enumerate(pairs, 1):
            old, new = pair["old"], pair["new"]
            if not old:
                raise PlanError("E_PAIR", "第 %d 组原句不能为空" % k, [])
            if old not in new_marked:
                alt_old = fallback_map.get(old)
                if alt_old and alt_old in new_marked:
                    old = alt_old
                else:
                    raise PlanError("E_PAIR", "第 %d 组原句在段内找不到" % k, [old[:80]])
            if new_marked.count(old) > 1:
                raise PlanError("E_PAIR", "第 %d 组原句在段内出现多次，无法唯一替换" % k, [old[:80]])
            pos = new_marked.index(old)
            new_marked = new_marked[:pos] + new + new_marked[pos + len(old):]
            new_rpr_map = new_rpr_map[:pos] + ([_NEW_TAG] * len(new)) + new_rpr_map[pos + len(old):]
        if serial and new_marked.startswith(serial):
            new_marked = new_marked[len(serial):]
            new_rpr_map = new_rpr_map[len(serial):]

    stray = SERIAL_RE.match(new_marked)
    if stray:
        raise PlanError("E_PLAN", "方案文本里出现了第二个段号 %s" % stray.group(1))

    build_tokens.used = set()
    build_tokens.reordered = []
    build_tokens.normalized = []
    new_tokens = build_tokens(new_marked, body_tokens, idx, bib)

    body_rpr = _pick_body_rpr(body_tokens)
    for tok in new_tokens:
        if tok["kind"] == "cite":
            if tok.get("rPr") is None:
                tok["rPr"] = body_rpr
            else:
                tok["rPr"] = _strip_vertalign(tok["rPr"])

    pe = _el(para)
    serial_el = None
    for child in list(pe.iterchildren()):
        if child.tag != qn("w:r"):
            continue
        if exact_first_token and serial_el is None and serial:
            if "".join(t.text or "" for t in child.iter(qn("w:t"))) == serial:
                serial_el = child
        pe.remove(child)

    if serial_el is not None:
        pe.append(serial_el)
    elif serial is not None:
        pe.append(_text_run(serial, serial_rpr))

    for tok in new_tokens:
        if tok["kind"] == "text":
            slice_map = new_rpr_map[tok["start"]:tok["end"]]
            for run in _emit_body_text_runs(tok["text"], slice_map, body_rpr):
                pe.append(run)
        else:
            base = tok["rPr"] if tok["rPr"] is not None else body_rpr
            for run in field_runs(tok["display"], [c["xml"] for c in tok["cites"]], base):
                pe.append(run)
    return para_index, para, hazards


def numbering_audit(doc, focus=None):
    """First-appearance order of every number."""
    seen = {}
    order = []
    for p in _iter_all_paragraphs(doc):
        try:
            tokens = tokenize(p)
        except PlanError:
            continue
        for tok in tokens:
            if tok["kind"] != "cite":
                continue
            for n in expand_numbers(tok["display"], strict=False):
                if n not in seen:
                    seen[n] = len(order)
                    order.append(n)
    positions = {n: seen[n] for n in (focus or []) if n in seen}
    bad = []
    for a in positions:
        for b in positions:
            if positions[a] < positions[b] and a > b:
                bad.append((a, b))
    return order, bad, positions


def check_payloads(doc):
    """EndNote fldData must close with </EndNote> and keep Cite tags balanced."""
    bad = []
    for pi, p in enumerate(doc.paragraphs):
        for r in p._p.iterchildren():
            if r.tag != qn("w:r"):
                continue
            fc = r.find(qn("w:fldChar"))
            if fc is None:
                continue
            fd = fc.find(qn("w:fldData"))
            if fd is None or not (fd.text or "").strip():
                continue
            try:
                xml = base64.b64decode("".join(fd.text.split())).decode("utf-8", "replace")
            except Exception:
                bad.append((pi, "base64 解码失败"))
                continue
            cut = xml.find("</EndNote>")
            if cut < 0:
                bad.append((pi, "缺 </EndNote>，长度 %d" % len(xml)))
                continue
            core = xml[:cut + len("</EndNote>")]
            if core.count("<Cite>") != core.count("</Cite>"):
                bad.append((pi, "Cite 标签不配对"))
            elif "\x00" in core:
                bad.append((pi, "负载内部含 NUL 字节"))
    return bad


def stats(doc):
    x = doc.element.xml
    return {
        "paras": len(doc.paragraphs),
        "chars": sum(len(p.text) for p in doc.paragraphs),
        "fld": x.count('w:fldCharType="begin"'),
        "sup": sum(1 for p in doc.paragraphs for r in p.runs if r.font.superscript),
    }


def verify_package(path):
    with zipfile.ZipFile(path) as z:
        broken = z.testzip()
        if broken:
            raise PlanError("E_ZIP", "docx 包损坏：%s" % broken)
        z.read("word/document.xml")


def is_temp_path(path):
    if not path:
        return False
    resolved = os.path.normcase(os.path.abspath(os.path.expanduser(path)))
    tmp_dir = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    return resolved == tmp_dir or resolved.startswith(tmp_dir + os.sep)


def _norm_text(s):
    return re.sub(r"\s+", " ", re.sub(r"[^0-9a-zA-Z]+", " ", (s or "").lower())).strip()


def _extract_surname(author_str):
    raw = (author_str or "").strip()
    if not raw:
        return ""
    first_chunk = raw.split(",")[0].strip()
    toks = [t for t in re.split(r"\s+", first_chunk) if t]
    return toks[0].lower() if toks else ""


def _title_matches(fp_title, cand_text):
    nt = _norm_text(fp_title)
    nc = _norm_text(cand_text)
    if len(nt) < 12 or not nc:
        return False
    if nt in nc or (len(nc) >= 12 and nc in nt):
        return True
    tw = [w for w in nt.split() if len(w) >= 3]
    cw = set(nc.split())
    if len(tw) >= 4:
        overlap = sum(1 for w in tw if w in cw) / len(tw)
        if overlap >= 0.85:
            return True
    return False


def match_fingerprint(fp, idx, bib):
    """Find all document citation numbers matching a reference fingerprint."""
    if not isinstance(fp, dict):
        return []
    doi = (fp.get("doi") or "").strip().lower()
    title = (fp.get("title") or "").strip()
    author = (fp.get("author") or "").strip()
    year = str(fp.get("year") or "").strip()
    surname = _extract_surname(author)

    hits = []
    if doi:
        for n in sorted(idx):
            rec = idx[n]
            hay = ((bib.get(n) or "") + "\n" + (rec.get("xml") or "")).lower()
            if doi in hay:
                hits.append(n)
        if hits:
            return hits

    if not title:
        return []

    for n in sorted(idx):
        rec = idx[n]
        bib_line = bib.get(n) or ""
        rec_title = rec.get("title") or ""
        if not (_title_matches(title, rec_title) or _title_matches(title, bib_line)):
            continue
        if surname:
            auth_hay = ((rec.get("author") or "") + " " + bib_line).lower()
            if surname not in auth_hay:
                continue
        if year:
            yr_hay = str(rec.get("year") or "") + " " + bib_line
            if year not in yr_hay:
                continue
        hits.append(n)
    return hits


def _build_fingerprint_map(edit):
    fp_map = {}
    raw_fps = edit.get("ref_fingerprints")
    if isinstance(raw_fps, dict):
        for k, v in raw_fps.items():
            if isinstance(v, dict):
                fp_map[str(k).strip()] = dict(v)
    refs_blk = edit.get("refs")
    if isinstance(refs_blk, dict):
        for group_key in ("in_docx", "need_import"):
            items = refs_blk.get(group_key) or []
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                tk = item.get("key") or item.get("token") or item.get("num")
                if tk is None:
                    continue
                key = str(tk).strip()
                merged = dict(fp_map.get(key, {}))
                for fld in ("author", "year", "title", "doi", "pmid", "pmcid", "citation_full"):
                    if item.get(fld) and not merged.get(fld):
                        merged[fld] = item[fld]
                if merged:
                    fp_map[key] = merged
    return fp_map


def _has_symbolic_tokens(edit):
    texts = []
    if edit.get("replace") is not None:
        texts.append(edit["replace"])
    for p in edit.get("pairs") or []:
        texts.append(p.get("old") or "")
        texts.append(p.get("new") or "")
    for txt in texts:
        for m in ANY_MARK_RE.finditer(txt):
            inner = m.group(1).strip()
            if not re.fullmatch(r"[0-9,\u2013\u2014\-;\s]+", inner):
                return True
    return False


def _rewrite_marked_tokens(text, fp_map, idx, bib, missing_imports, remaps, dup_warnings, record_missing=True):
    resolved_cache = {}

    def _resolve_part(part):
        part = part.strip()
        if not part:
            return part
        if part in resolved_cache:
            return resolved_cache[part]

        # Numeric range like 115-117 without per-token fingerprint override
        rm = RANGE_RE.match(part)
        if rm and part not in fp_map:
            resolved_cache[part] = part
            return part

        fp = fp_map.get(part)
        is_symbolic = not part.isdigit()
        if fp is None and not is_symbolic:
            resolved_cache[part] = part
            return part

        if fp is None and is_symbolic:
            if record_missing:
                missing_imports[part] = {
                    "token": part,
                    "author": "",
                    "year": "",
                    "title": "",
                    "doi": "",
                    "citation_full": "",
                    "reason": "未提供该符号引用的 ref_fingerprints 元数据",
                }
            return part

        hits = match_fingerprint(fp, idx, bib)
        if not hits:
            if record_missing:
                missing_imports[part] = {
                    "token": part,
                    "author": fp.get("author") or "",
                    "year": str(fp.get("year") or ""),
                    "title": fp.get("title") or "",
                    "doi": fp.get("doi") or "",
                    "citation_full": fp.get("citation_full") or "",
                    "reason": "Word 稿内未找到匹配的 EndNote 记录",
                }
            return part

        if len(hits) > 1:
            if part.isdigit() and int(part) in hits:
                chosen = int(part)
                dup_warnings.append("指纹 %s 命中多条重复记录 %s，沿用原编号 %d" % (part, hits, chosen))
            else:
                raise PlanError(
                    "E_CITE",
                    "标题指纹在稿内命中多条重复 EndNote 记录，无法唯一对号",
                    ["%s -> 命中编号 %s (%s)" % (part, hits, (fp.get("title") or "")[:60])],
                )
        else:
            chosen = hits[0]

        if str(chosen) != part:
            remaps[part] = {
                "plan_token": part,
                "orig_num": int(part) if part.isdigit() else None,
                "resolved_num": chosen,
                "author": fp.get("author") or idx[chosen].get("author") or "",
                "year": str(fp.get("year") or idx[chosen].get("year") or ""),
                "title": fp.get("title") or idx[chosen].get("title") or "",
            }
        resolved_cache[part] = str(chosen)
        return str(chosen)

    def _repl(match):
        inner = match.group(1)
        parts = [p.strip() for p in re.split(r"[,;]+", inner) if p.strip()]
        out_parts = [_resolve_part(p) for p in parts]
        return "[[" + ",".join(out_parts) + "]]"

    return ANY_MARK_RE.sub(_repl, text)


def resolve_plan_fingerprints(edit, idx, bib):
    """Resolve ref_fingerprints / NEW:<tag> citation markers against live EndNote records."""
    fp_map = _build_fingerprint_map(edit)
    if not fp_map and not _has_symbolic_tokens(edit):
        return edit, [], []

    missing_imports = {}
    remaps = {}
    dup_warnings = []

    resolved_edit = copy.deepcopy(edit)
    if resolved_edit.get("replace") is not None:
        resolved_edit["replace"] = _rewrite_marked_tokens(
            resolved_edit["replace"], fp_map, idx, bib, missing_imports, remaps, dup_warnings, record_missing=True
        )
    elif resolved_edit.get("pairs") is not None:
        old_fallbacks = {}
        for pair in resolved_edit["pairs"]:
            pair["new"] = _rewrite_marked_tokens(
                pair["new"], fp_map, idx, bib, missing_imports, remaps, dup_warnings, record_missing=True
            )
            orig_old = pair["old"]
            if ANY_MARK_RE.search(orig_old):
                alt_old = _rewrite_marked_tokens(
                    orig_old, fp_map, idx, bib, {}, {}, dup_warnings, record_missing=False
                )
                if alt_old != orig_old:
                    old_fallbacks[orig_old] = alt_old
        if old_fallbacks:
            resolved_edit["_old_fallbacks"] = old_fallbacks

    if missing_imports:
        details = []
        for tok, info in missing_imports.items():
            full = info.get("citation_full") or info.get("title") or info.get("reason") or "-"
            details.append(
                "[待导入 EndNote] %s | %s (%s) | %s | DOI: %s | 题录: %s"
                % (
                    tok,
                    info.get("author") or "?",
                    info.get("year") or "?",
                    (info.get("title") or "-")[:70],
                    info.get("doi") or "-",
                    full,
                )
            )
        raise PlanError(
            "E_CITE",
            "方案含尚未导入 Word EndNote 或指纹未命中的文献，请先在 EndNote 导入并插入后再落盘",
            details,
        )

    return resolved_edit, list(remaps.values()), dup_warnings


def snapshot_paragraph(para, idx, bib):
    """Capture normalized text, hash, marked text, and ordered reference fingerprints."""
    tokens = tokenize(para)
    _, _, _, body_tokens = _extract_serial(tokens)
    try:
        marked = to_marked(body_tokens)
    except PlanError:
        marked = para.text
    plain = para.text or ""
    norm = re.sub(r"\s+", " ", plain.strip())
    sha = hashlib.sha256(norm.encode("utf-8")).hexdigest()

    seen = set()
    refs = []
    for tok in tokens:
        if tok["kind"] != "cite":
            continue
        nums = expand_numbers(tok["display"], strict=False)
        for i_n, n in enumerate(nums):
            if n in seen:
                continue
            seen.add(n)
            rec = idx.get(n)
            if rec is None and i_n < len(tok["cites"]):
                rec = tok["cites"][i_n]
            rec = rec or {}
            refs.append(
                {
                    "num": n,
                    "recnum": rec.get("recnum") or "",
                    "author": rec.get("author") or "",
                    "year": rec.get("year") or "",
                    "title": rec.get("title") or (bib.get(n) or "")[:80],
                }
            )
    return {"marked": marked, "plain": plain, "text_sha256": sha, "refs": refs}


def _split_sentences(text):
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9〈])", clean) if s.strip()]


def compute_sentence_diff(before_marked, after_marked, pairs=None):
    """Compute human- and audit-readable sentence changes between before and after."""
    if pairs:
        changes = [{"old": p.get("old") or "", "new": p.get("new") or ""} for p in pairs]
        changed_sentences = [p.get("new") or "" for p in pairs if (p.get("new") or "") != (p.get("old") or "")]
        return changes, changed_sentences

    s_before = _split_sentences(before_marked)
    s_after = _split_sentences(after_marked)
    sm = difflib.SequenceMatcher(None, s_before, s_after)
    changes = []
    changed_sentences = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        old_blk = " ".join(s_before[i1:i2])
        new_blk = " ".join(s_after[j1:j2])
        changes.append({"old": old_blk, "new": new_blk})
        changed_sentences.extend(s_after[j1:j2])
    return changes, changed_sentences


def is_desktop_path(path):
    resolved = os.path.abspath(os.path.expanduser(path))
    desktop = os.path.abspath(os.path.join(os.path.expanduser("~"), "Desktop"))
    norm_res = os.path.normcase(resolved)
    norm_desk = os.path.normcase(desktop)
    return (
        norm_res == norm_desk
        or norm_res.startswith(norm_desk + os.sep)
        or (os.sep + "desktop" + os.sep) in norm_res
    )


def resolve_backup_dir(target_path, backup_dir=None, cwd=None):
    """Resolve backup directory, ensuring Desktop edits back up to a workspace."""
    if backup_dir:
        return os.path.abspath(os.path.expanduser(backup_dir))
    base_cwd = os.path.abspath(cwd or os.getcwd())
    if not is_desktop_path(base_cwd):
        direct = os.path.join(base_cwd, "_backup")
        if os.path.isdir(direct):
            return direct
        out_root = os.path.join(base_cwd, "output")
        if os.path.isdir(out_root):
            found = []
            for entry in os.listdir(out_root):
                cand = os.path.join(out_root, entry, "_backup")
                if os.path.isdir(cand):
                    found.append(cand)
            if len(found) == 1:
                return found[0]
        return direct
    if is_desktop_path(target_path):
        raise PlanError(
            "E_BACKUP",
            "改写桌面稿前必须把改前备份存到非桌面工作区目录，请传入 --backup-dir <工作区/_backup> 或在工作区目录运行",
            [target_path],
        )
    return os.path.join(os.path.dirname(os.path.abspath(target_path)), "_backup")


def write_out(doc, src_path, out_path=None, backup_dir=None):
    target = os.path.abspath(out_path or src_path)

    backup = None
    if os.path.exists(target):
        bdir = resolve_backup_dir(target, backup_dir)
        if is_desktop_path(target) and is_desktop_path(bdir):
            raise PlanError(
                "E_BACKUP",
                "桌面原位改写时，改前备份必须保存到非桌面工作区目录，禁止备份在桌面",
                [bdir],
            )
        try:
            with open(target, "r+b"):
                pass
        except OSError:
            raise PlanError("E_LOCK", "目标文件被其他程序占用（多半是 Word 开着），未写盘", [target])

        os.makedirs(bdir, exist_ok=True)
        stamp = re.sub(r"\W+", "", os.path.basename(target))[-40:]
        ts = time.strftime("%Y%m%d_%H%M%S")
        backup = os.path.join(bdir, "%s_before_%s.docx" % (stamp, ts))
        src_size = os.path.getsize(target)
        shutil.copy2(target, backup)
        if not os.path.exists(backup) or os.path.getsize(backup) != src_size:
            raise PlanError("E_BACKUP", "改前备份校验失败，未修改原文件", [backup])

    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    stage = target + ".stage"
    try:
        doc.save(stage)
        verify_package(stage)
        try:
            os.replace(stage, target)
        except OSError:
            raise PlanError("E_LOCK", "目标文件被其他程序占用（多半是 Word 开着），未写盘", [target])
    except Exception:
        if os.path.exists(stage):
            try:
                os.remove(stage)
            except OSError:
                pass
        raise
    return target, backup
