"""verify_pdfs.py - 下载完的 PDF 逐篇验真 + 版本识别 + DOI 防错 + 安全去重

判真与防错四件套：
  1) 头 5 字节是 %PDF-
  2) 页数 > 1
  3) 首页能提出文本，且文本长度 >= 30（纯图/挑战页通常提不出字）
  4) 识别 Postprint / Accepted Manuscript (AM) / Author Manuscript 非正式版；
     传 --expect 或 --check-doi 时核对前两页 DOI，拦截下错/误传他篇论文！

用法：
    python verify_pdfs.py <pdf_dir>                         # 只体检，打印表格
    python verify_pdfs.py <pdf_dir> --forbidden             # 顺手列出疑似源标记副本
    python verify_pdfs.py <pdf_dir> --dedupe                # 预演可安全删除的同哈希冗余副本
    python verify_pdfs.py <pdf_dir> --dedupe-apply          # 仅删除与合格主文件 SHA-256 完全一致的源标记副本
    python verify_pdfs.py <pdf_file> --check-doi 10.xxxx/y  # 单篇核验（入库/引用核验前防错必跑）
    python verify_pdfs.py <pdf_dir> --manifest out.csv --expect expect.tsv
       expect.tsv 每行：<编号>\t<DOI>\t<相对文件名>
"""
import argparse
import csv
import hashlib
import os
import re
import sys

DUP_PATTERNS = (
    "_CrossrefPage.pdf", "_Crossref.pdf", "_NatureDirect.pdf",
    "_PublisherDirect.pdf", "_OpenAlexOA.pdf", "_NatureBrowser.pdf",
    "_ElsevierBrowser.pdf", "_OpenAIRE.pdf",
)

DOI_IN_TEXT_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>\]\)）]+", re.I)
NON_VOR_MARKERS = (
    ("AM/Postprint", "author manuscript"),
    ("AM/Postprint", "accepted manuscript"),
    ("AM/Postprint", "nih public access"),
    ("AM/Postprint", "hhs public access"),
    ("AM/Postprint", "europe pmc funders"),
    ("AM/Postprint", "postprint"),
    ("HAL-Repo", "hal id:"),
    ("Preprint", "biorxiv preprint"),
    ("Preprint", "medrxiv preprint"),
    ("Preprint", "not certified by peer review"),
)

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf


def norm_doi(raw):
    s = (raw or "").strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.I)
    s = re.sub(r"^doi:\s*", "", s, flags=re.I)
    return s.strip().rstrip(".,;:)").lower()


def detect_version_flag(front_text):
    low = (front_text or "").lower()
    for label, marker in NON_VOR_MARKERS:
        if marker in low:
            return label
    return ""


def extract_dois(front_text):
    found = []
    for m in DOI_IN_TEXT_RE.findall(front_text or ""):
        d = norm_doi(m)
        if d and d not in found:
            found.append(d)
    return found


def check_doi_match(expected_doi, observed_dois):
    exp = norm_doi(expected_doi)
    if not exp:
        return "unassessed", ""
    if not observed_dois:
        return "unverified", "前两页未检出 DOI，建议目检标题"
    if any(exp == d or exp in d or d in exp for d in observed_dois):
        return "match", ""
    return "conflict", f"DOI 冲突：期望 {exp}，正文检出 {observed_dois[0]}"


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(path):
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        head = fh.read(5)
    pages, text, front_text = -1, "", ""
    if head == b"%PDF-":
        try:
            with pymupdf.open(path) as doc:
                pages = doc.page_count
                if pages > 0:
                    text = re.sub(r"\s+", " ", doc[0].get_text() or "").strip()
                    p2 = re.sub(r"\s+", " ", doc[1].get_text() or "").strip() if pages > 1 else ""
                    front_text = (text + " " + p2).strip()
        except Exception as exc:
            text = "ERR:" + str(exc)[:60]
    return {
        "kb": round(size / 1024),
        "bytes": size,
        "head": head.decode("latin-1", "replace"),
        "pages": pages,
        "text": text,
        "version_flag": detect_version_flag(front_text),
        "observed_dois": extract_dois(front_text),
    }


def verdict(info, expected_doi=None):
    """返回 (ok, reason)。ok=False 的一律不进交付目录或采纳。"""
    if info["head"] != "%PDF-":
        return False, "不是 PDF（多半是挑战页/HTML）"
    if info["pages"] <= 1:
        return False, f"只有 {info['pages']} 页"
    if len(info["text"]) < 30:
        return False, "首页提不出文本（纯图或挑战页）"
    if expected_doi:
        dstat, dmsg = check_doi_match(expected_doi, info.get("observed_dois") or [])
        if dstat == "conflict":
            return False, dmsg
        if dstat == "unverified":
            return True, f"ok（{dmsg}）" + (f" [{info['version_flag']}]" if info.get("version_flag") else "")
    if info.get("version_flag"):
        return True, f"ok [{info['version_flag']} 非正式版]"
    return True, "ok"


def is_dup_tagged(name):
    return any(name.endswith(s) for s in DUP_PATTERNS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf_dir", help="PDF 目录（或配合 --check-doi 传单个 PDF 文件）")
    ap.add_argument("--check-doi", help="单篇模式下核对期望 DOI（不匹配返回退出码 1）")
    ap.add_argument("--manifest", help="写 CSV 清单")
    ap.add_argument("--expect", help="TSV：编号\\tDOI\\t文件名")
    ap.add_argument("--forbidden", action="store_true", help="列出疑似源标记重复副本")
    ap.add_argument("--dedupe", action="store_true", help="预演可安全清理的同哈希源标记副本")
    ap.add_argument("--dedupe-apply", action="store_true", help="删除与合格主文件 SHA-256 相同的源标记副本")
    args = ap.parse_args()

    d = args.pdf_dir
    if os.path.isfile(d):
        info = probe(d)
        good, reason = verdict(info, expected_doi=args.check_doi)
        dstat, _ = check_doi_match(args.check_doi, info.get("observed_dois") or []) if args.check_doi else ("unassessed", "")
        print(f"{info['pages']:>4}p {info['kb']:>7}KB {'OK ' if good else 'BAD'} {reason}  {os.path.basename(d)}")
        if args.check_doi:
            print(f"  doi_check={dstat} | expected={norm_doi(args.check_doi)} | observed={info.get('observed_dois')[:3]}")
        if info.get("version_flag"):
            print(f"  version_flag={info['version_flag']}（非正式排版版，引用页码需核对）")
        print(f"  head_text={info['text'][:140]}")
        sys.exit(0 if good else 1)

    if not os.path.isdir(d):
        sys.exit(f"not a dir or file: {d}")

    if args.expect:
        rows, ok_n = [], 0
        with open(args.expect, encoding="utf-8") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if not line.strip() or line.startswith("#"):
                    continue
                parts = line.split("\t")
                rid, doi, name = (parts + ["", "", ""])[:3]
                p = os.path.join(d, name)
                if not os.path.exists(p):
                    rows.append(dict(id=rid, doi=doi, file=name, pages=0, kb=0,
                                     ok="MISSING", version_flag="", doi_check="missing",
                                     reason="文件不存在", text=""))
                    continue
                info = probe(p)
                good, reason = verdict(info, expected_doi=doi)
                dstat, _ = check_doi_match(doi, info.get("observed_dois") or [])
                ok_n += int(good)
                rows.append(dict(id=rid, doi=doi, file=name, pages=info["pages"],
                                 kb=info["kb"], ok="OK" if good else "BAD",
                                 version_flag=info.get("version_flag") or "",
                                 doi_check=dstat, reason=reason, text=info["text"][:110]))
                print(f"{rid:>5} {info['pages']:>3}p {info['kb']:>7}KB "
                      f"{'OK ' if good else 'BAD'} {reason:30} {name}")
        if args.manifest:
            fields = list(rows[0].keys()) if rows else [
                "id", "doi", "file", "pages", "kb", "ok", "version_flag", "doi_check", "reason", "text"
            ]
            with open(args.manifest, "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=fields)
                w.writeheader()
                w.writerows(rows)
            print(f"\nmanifest -> {args.manifest}")
        print(f"verified {ok_n}/{len(rows)}")
        return

    bad, dups, non_vor = [], [], []
    ok_primary_hashes = {}
    scanned = []
    for name in sorted(os.listdir(d)):
        if not name.lower().endswith(".pdf"):
            continue
        full = os.path.join(d, name)
        info = probe(full)
        good, reason = verdict(info)
        tag = "OK " if good else "BAD"
        print(f"{info['pages']:>4}p {info['kb']:>7}KB {tag} {reason:30} {name}")
        scanned.append((name, full, good))
        if not good:
            bad.append(name)
        elif info.get("version_flag"):
            non_vor.append((name, info["version_flag"]))
        if is_dup_tagged(name):
            dups.append((name, full, good))
        elif good:
            ok_primary_hashes[sha256_file(full)] = name

    print(f"\n合计 {len(scanned)} 篇，不合格 {len(bad)} 篇，非正式排版版(AM/Preprint) {len(non_vor)} 篇")
    for b in bad:
        print("  BAD:", b)
    for n, flag in non_vor:
        print(f"  NON-VOR [{flag}]: {n}")

    if args.forbidden and dups:
        print(f"\n疑似源标记副本 {len(dups)} 个（确认主文件后再删）：")
        for x, _full, _good in dups:
            print("  DUP:", x)

    if (args.dedupe or args.dedupe_apply) and dups:
        removable = []
        for name, full, _good in dups:
            h = sha256_file(full)
            if h in ok_primary_hashes:
                removable.append((name, full, ok_primary_hashes[h]))
        print(f"\nSHA-256 与合格主文件完全一致的冗余副本：{len(removable)} 个")
        for name, full, primary in removable:
            if args.dedupe_apply:
                os.remove(full)
                print(f"  DELETED: {name}  (== {primary})")
            else:
                print(f"  WOULD_DELETE: {name}  (== {primary})")


if __name__ == "__main__":
    main()
