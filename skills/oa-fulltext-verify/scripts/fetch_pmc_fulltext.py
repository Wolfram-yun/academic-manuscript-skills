#!/usr/bin/env python3
r"""fetch_pmc_fulltext.py —— PubMed / PMC 官方免费全文入口（v1.2 · 2026-12-11）

给 DOI / DOI 列表 / zotero missing JSON / PMCID，一次性查 PMC 归属并抓官方 JATS 全文 XML；
顺带产出可直接喂给 `para-nlm-sync --manifest` 的 packet_manifest.json。

为什么需要它（实测背景）：
  - 相比网页端易遇限流或验证，官方结构化 API 更稳定；
  - **只有 NCBI eutils efetch (db=pmc) 稳定出货**，Europe PMC fullTextXML 可作为兜底（部分作者稿返 500）。

用法:
    python fetch_pmc_fulltext.py dois.txt -o pmc_xml --manifest packet_manifest.json
    python fetch_pmc_fulltext.py zotero_missing.json -o pmc_xml --manifest packet_manifest.json
    python fetch_pmc_fulltext.py 10.1136/jitc-2024-009243 -o pmc_xml
    python fetch_pmc_fulltext.py PMC11218001 PMC11831474 -o pmc_xml
    python fetch_pmc_fulltext.py dois.txt -o pmc_xml --no-efetch    # 只走 EPMC REST
"""
from __future__ import annotations

import argparse
import os
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
UA_BASE = "oa-fulltext-verify/2.0"


def build_ua(email: str = "") -> str:
    return f"{UA_BASE} (mailto:{email})" if email else f"{UA_BASE} (+https://github.com/)"

AM_MARKERS = ("author manuscript", "accepted manuscript", "nih public access", "hhs public access")


def load_cfg() -> dict:
    return {
        "email": os.environ.get("NCBI_EMAIL") or os.environ.get("UNPAYWALL_EMAIL") or "",
        "network_proxy": os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or "",
    }


def norm_doi(raw: str) -> str:
    s = (raw or "").strip()
    s = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", s, flags=re.I)
    s = re.sub(r"^doi:\s*", "", s, flags=re.I)
    return s.strip().rstrip(".,;:)").lower()


def read_inputs(argv: list[str]) -> tuple[list[str], list[str]]:
    """返回 (dois, pmcids)。支持 DOI 文本列表、zotero missing JSON、单个 DOI 或 PMCID。"""
    dois: list[str] = []
    pmcs: list[str] = []

    def push_token(raw_val: str) -> None:
        token = (raw_val or "").strip()
        if not token or token.startswith("#"):
            return
        token = token.split()[0]
        if token.upper().startswith("PMC") and token[3:].isdigit():
            pmcs.append("PMC" + token[3:])
            return
        d = norm_doi(token)
        if d.startswith("10."):
            dois.append(d)

    for a in argv:
        p = Path(a)
        if p.exists() and p.is_file():
            raw_text = p.read_text(encoding="utf-8", errors="ignore").strip()
            if p.suffix.lower() == ".json":
                try:
                    data = json.loads(raw_text)
                    records = data.get("items") if isinstance(data, dict) else data
                    if isinstance(records, list):
                        for rec in records:
                            if isinstance(rec, dict):
                                if rec.get("pmcid"):
                                    push_token(str(rec["pmcid"]))
                                elif rec.get("doi"):
                                    push_token(str(rec["doi"]))
                            elif isinstance(rec, str):
                                push_token(rec)
                        continue
                except Exception:
                    pass
            for line in raw_text.splitlines():
                push_token(line)
        else:
            push_token(a)
    uniq = lambda xs: list(dict.fromkeys(xs))  # noqa: E731
    return uniq(dois), uniq(pmcs)


def _get(sess: requests.Session, url: str, *, params=None, proxies=None, timeout=30, tries=3, ua: str = UA_BASE):
    """带重试与「代理失败退直连」的 GET。返回 (response, error)。"""
    last = ""
    for attempt in range(tries):
        for px in ((proxies, None) if proxies else (None,)):
            try:
                r = sess.get(url, params=params, headers={"User-Agent": ua}, proxies=px, timeout=timeout)
                return r, ""
            except Exception as exc:
                last = f"{type(exc).__name__}: {str(exc)[:70]}"
        if attempt + 1 < tries:
            time.sleep(1.5 * (attempt + 1))
    return None, last


def epmc_lookup(sess: requests.Session, doi: str, proxies, email: str, ua: str = UA_BASE) -> dict:
    """DOI -> {pmcid, inEPMC, is_open_access, pmid}；查询失败用 error 标出，勿当成「无 PMC」。"""
    params = {"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"}
    if email:
        params["email"] = email
    r, err = _get(
        sess,
        f"{EPMC}/search",
        params=params,
        proxies=proxies,
        timeout=30,
        ua=ua,
    )
    if r is None:
        return {"error": f"EPMC 查询超时/失败（{err}）", "lookup_failed": True}
    if r.status_code != 200:
        return {"error": f"EPMC search HTTP {r.status_code}", "lookup_failed": True}
    try:
        res = ((r.json() or {}).get("resultList") or {}).get("result") or []
    except Exception as exc:
        return {"error": f"EPMC 返回无法解析（{type(exc).__name__}）", "lookup_failed": True}
    if not res:
        return {"error": "EPMC 无该 DOI 记录"}
    it = res[0]
    return {
        "pmcid": (it.get("pmcid") or "").strip() or "",
        "inEPMC": (it.get("inEPMC") or "N").strip(),
        "is_open_access": (it.get("isOpenAccess") or "N").strip(),
        "pmid": (it.get("pmid") or "").strip(),
        "title": (it.get("title") or "").strip(),
        "journal": ((it.get("journalInfo") or {}).get("journal") or {}).get("title") or "",
        "year": (it.get("pubYear") or "").strip(),
        "doi": (it.get("doi") or "").strip(),
    }


def fetch_efetch(sess: requests.Session, pmcid: str, proxies, *, email: str = "", ua: str = UA_BASE) -> bytes | None:
    num = pmcid.replace("PMC", "")
    params = {"db": "pmc", "id": num, "rettype": "xml", "tool": "oa-fulltext-verify"}
    if email:
        params["email"] = email
    r, _ = _get(sess, EFETCH, params=params, proxies=proxies, timeout=60, tries=2, ua=ua)
    if r is not None and r.status_code == 200 and b"<article" in r.content and b"<body" in r.content:
        return r.content
    return None


def fetch_epmc_xml(sess: requests.Session, pmcid: str, proxies, *, ua: str = UA_BASE) -> bytes | None:
    r, _ = _get(sess, f"{EPMC}/{pmcid}/fullTextXML", proxies=proxies, timeout=60, tries=2, ua=ua)
    if r is not None and r.status_code == 200 and b"<article" in r.content and b"<body" in r.content:
        return r.content
    return None


def _lt(tag: str) -> str:
    return tag.split("}")[-1]


def _text(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def parse_meta(xml_bytes: bytes) -> dict:
    """仅从 <article>/<front> 解析本文元数据，严格避开 <body> 与 <back>/<ref-list> 防止串入参考文献字段。"""
    raw = xml_bytes.decode("utf-8", "replace")
    meta = {
        "title": "", "first_author": "", "year": "", "journal": "",
        "volume": "", "issue": "", "pages": "", "doi": "", "pmid": "", "pmcid": "",
        "article_type": "", "version_flag": "",
    }
    # 仅在前置元信息段检测 AM/Postprint 标记，避免参考文献或致谢中的字样误触发
    front_head = raw.split("<body", 1)[0].lower()
    for marker in AM_MARKERS:
        if marker in front_head:
            meta["version_flag"] = "AM/Postprint"
            break
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        m = re.search(r"<article-title>(.*?)</article-title>", front_head, re.S)
        if m:
            meta["title"] = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        return meta

    article_el = root if _lt(root.tag) == "article" else next((e for e in root.iter() if _lt(e.tag) == "article"), root)
    meta["article_type"] = article_el.attrib.get("article-type", "")

    front_el = next((c for c in article_el if _lt(c.tag) == "front"), None)
    if front_el is None:
        return meta

    journal_meta = next((c for c in front_el if _lt(c.tag) == "journal-meta"), None)
    article_meta = next((c for c in front_el if _lt(c.tag) == "article-meta"), front_el)

    if journal_meta is not None:
        for el in journal_meta.iter():
            if _lt(el.tag) == "journal-title" and not meta["journal"]:
                meta["journal"] = _text(el)
                break

    fpage = lpage = eloc = ""
    fallback_author = ""
    pub_year_priority: dict[str, str] = {}
    fallback_year = ""

    for el in article_meta.iter():
        t = _lt(el.tag)
        if t == "journal-title" and not meta["journal"]:
            meta["journal"] = _text(el)
        elif t == "article-title" and not meta["title"]:
            meta["title"] = _text(el)
        elif t == "contrib" and not meta["first_author"]:
            ctype = (el.attrib.get("contrib-type") or "author").lower()
            sur = giv = ""
            for c in el.iter():
                ct = _lt(c.tag)
                if ct == "surname" and not sur:
                    sur = _text(c)
                elif ct == "given-names" and not giv:
                    giv = _text(c)
            if sur:
                name = f"{sur}, {giv}".strip(", ")
                if ctype == "author":
                    meta["first_author"] = name
                elif not fallback_author:
                    fallback_author = name
        elif t == "article-id":
            kind = (el.attrib.get("pub-id-type") or "").lower()
            if kind == "doi" and not meta["doi"]:
                meta["doi"] = _text(el).lower()
            elif kind == "pmid" and not meta["pmid"]:
                meta["pmid"] = _text(el)
            elif kind in ("pmc", "pmcid") and not meta["pmcid"]:
                val = _text(el).strip()
                meta["pmcid"] = val if val.upper().startswith("PMC") else (f"PMC{val}" if val.isdigit() else val)
        elif t == "volume" and not meta["volume"]:
            meta["volume"] = _text(el)
        elif t == "issue" and not meta["issue"]:
            meta["issue"] = _text(el)
        elif t == "fpage" and not fpage:
            fpage = _text(el)
        elif t == "lpage" and not lpage:
            lpage = _text(el)
        elif t == "elocation-id" and not eloc:
            eloc = _text(el)
        elif t == "pub-date":
            ptype = (el.attrib.get("pub-type") or el.attrib.get("date-type") or "").lower()
            yr_el = next((c for c in el if _lt(c.tag) == "year"), None)
            yr_val = _text(yr_el)
            if yr_val:
                if ptype and ptype not in pub_year_priority:
                    pub_year_priority[ptype] = yr_val
                if not fallback_year:
                    fallback_year = yr_val

    if not meta["first_author"] and fallback_author:
        meta["first_author"] = fallback_author
    if fpage and lpage and lpage != fpage:
        meta["pages"] = f"{fpage}-{lpage}"
    else:
        meta["pages"] = fpage or eloc

    for pref in ("ppub", "collection", "epub", "pub", "pmc-release"):
        if pref in pub_year_priority:
            meta["year"] = pub_year_priority[pref]
            break
    if not meta["year"]:
        meta["year"] = fallback_year
    return meta


def safe_stem(surname: str, year: str, title: str, pmid: str, max_len: int = 72) -> str:
    """{Author}_{Year}_{短标题}_{PMID}，严格控制总长 <= max_len（匹配 nlm-sync _slug_token(72)），永不截断尾部 PMID。"""
    sur = re.sub(r"[^A-Za-z0-9]", "", surname or "Anon") or "Anon"
    yr = re.sub(r"[^0-9A-Za-z]", "", year or "nd") or "nd"
    pmid_clean = re.sub(r"[^0-9A-Za-z]", "", pmid or "") or "NA"
    suffix = f"_PMID{pmid_clean}"
    max_sur = max(4, max_len - len(yr) - len(suffix) - 2)
    sur = sur[:max_sur]
    prefix = f"{sur}_{yr}"
    budget = max_len - len(prefix) - len(suffix) - 1
    words: list[str] = []
    acc = 0
    if budget > 0:
        for w in re.split(r"[^A-Za-z0-9]+", title or ""):
            if not w:
                continue
            add = len(w) + (1 if words else 0)
            if acc + add > budget:
                if not words and budget >= 4:
                    words.append(w[:budget])
                break
            words.append(w)
            acc += add
    core = "_".join(words)
    stem = f"{prefix}_{core}{suffix}" if core else f"{prefix}{suffix}"
    return stem[:max_len]


def main() -> int:
    ap = argparse.ArgumentParser(description="PubMed/PMC 官方免费全文抓取（DOI → PMC → JATS XML + manifest）")
    ap.add_argument("inputs", nargs="+", help="DOI、DOI 列表文件、或 PMCxxxxx")
    ap.add_argument("-o", "--out-xml", required=True, help="XML 输出目录（如 <lib>/pmc_xml）")
    ap.add_argument("--manifest", help="可选：输出 packet_manifest.json（可直接给 para-nlm-sync --manifest）")
    ap.add_argument("--report", help="可选：输出 JSON 结果报告")
    ap.add_argument("--no-efetch", action="store_true", help="跳过 eutils efetch，只走 EPMC fullTextXML")
    ap.add_argument("--email", help="联系邮箱（NCBI/EPMC 礼貌池参数，默认读 NCBI_EMAIL / UNPAYWALL_EMAIL）")
    ap.add_argument("--proxy", help="可选 HTTP/HTTPS 代理 URL（默认读 HTTPS_PROXY / HTTP_PROXY）")
    args = ap.parse_args()

    cfg = load_cfg()
    email = args.email or cfg.get("email") or ""
    ua = build_ua(email)
    proxy = args.proxy or cfg.get("network_proxy") or ""
    proxies = {"http": proxy, "https": proxy} if proxy else None

    dois, pmcs = read_inputs(args.inputs)
    if not dois and not pmcs:
        print("没有可用的 DOI / PMCID 输入", file=sys.stderr)
        return 2

    out = Path(args.out_xml)
    out.mkdir(parents=True, exist_ok=True)
    sess = requests.Session()
    sess.trust_env = False

    print(f"输入：DOI {len(dois)} 篇 | 直接给 PMCID {len(pmcs)} 篇 | proxy={proxy or '直连'}")

    targets: list[dict] = []
    for d in dois:
        info = epmc_lookup(sess, d, proxies, email, ua=ua)
        pmcid = info.get("pmcid") or ""
        targets.append({"doi": d, "pmcid": pmcid, "lookup": info})
        tag = pmcid or "无 PMC 全文"
        print(f"  [查] {d} -> {tag}" + (f" | OA={info.get('is_open_access')}" if pmcid else ""))
    for p in pmcs:
        targets.append({"doi": "", "pmcid": p, "lookup": {"pmcid": p}})

    manifest: list[dict] = []
    report: list[dict] = []
    ok = 0
    for t in targets:
        pmcid = t["pmcid"]
        doi = t["doi"]
        if not pmcid:
            failed = t["lookup"].get("lookup_failed")
            status = "lookup_failed" if failed else "no_pmc"
            reason = t["lookup"].get("error") or "该 DOI 无 PMC 全文"
            report.append({**t, "status": status, "reason": reason})
            note = "查询失败（不代表没有全文，建议重跑）" if failed else "无 PMC 全文"
            print(f"  [{'重试' if failed else '跳过'}] {doi} —— {note}（{reason}）")
            continue

        xml = None
        used = ""
        if not args.no_efetch:
            xml = fetch_efetch(sess, pmcid, proxies, email=email, ua=ua)
            used = "efetch"
        if xml is None:
            xml = fetch_epmc_xml(sess, pmcid, proxies, ua=ua)
            used = "epmc_rest"
        if xml is None:
            report.append({**t, "status": "failed", "reason": "efetch 与 EPMC fullTextXML 均未取到正文"})
            print(f"  [失败] {pmcid} —— efetch/EPMC 均未取到 <body>")
            continue

        dst = out / f"{pmcid}.xml"
        dst.write_bytes(xml)
        meta = parse_meta(xml)
        doi_final = meta["doi"] or doi
        meta.update({
            "pmcid": meta["pmcid"] or pmcid,
            "doi": doi_final,
            "pmid": meta["pmid"] or (t["lookup"].get("pmid") or ""),
            "journal": meta["journal"] or t["lookup"].get("journal") or "",
            "year": meta["year"] or t["lookup"].get("year") or "",
            "title": meta["title"] or t["lookup"].get("title") or "",
        })
        surname = (meta["first_author"].split(",")[0] or "Anon").strip()
        stem = safe_stem(surname, meta["year"], meta["title"], meta["pmid"])
        version = meta["version_flag"] or "VOR/PMC"
        manifest.append({
            "ref": "",
            "paper_key": f"{pmcid}_{doi_final}",
            "readable_stem": stem,
            "title": meta["title"],
            "first_author": meta["first_author"],
            "year": meta["year"],
            "journal": meta["journal"],
            "pmid": meta["pmid"],
            "pmcid": meta["pmcid"],
            "doi": doi_final,
            "volume": meta["volume"],
            "issue": meta["issue"],
            "pages": meta["pages"],
            "xml_path": str(dst.resolve()),
            "pub_type": meta["article_type"] or "journal-article",
            "source_tier": f"PubMed {used} JATS ({version})",
        })
        ok += 1
        report.append({**t, "status": "ok", "xml": str(dst), "via": used, "version": version,
                       "bytes": len(xml), "title": meta["title"][:90]})
        print(f"  [OK] {pmcid} ({used}, {len(xml)//1024}KB, {version}) -> {dst.name}")
        print(f"        {meta['title'][:88]}")

    if args.manifest:
        mpath = Path(args.manifest)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nmanifest -> {mpath}  ({len(manifest)} 条，可直接给 pdf_nlm_sync.py --manifest)")
    if args.report:
        rpath = Path(args.report)
        rpath.parent.mkdir(parents=True, exist_ok=True)
        rpath.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"report   -> {rpath}")

    total = len(targets)
    n_no = sum(1 for r in report if r["status"] == "no_pmc")
    n_lf = sum(1 for r in report if r["status"] == "lookup_failed")
    n_fail = sum(1 for r in report if r["status"] == "failed")
    print(f"\n合计 {total} 篇：成功 {ok} ｜ 无 PMC 全文 {n_no} ｜ 查询失败待重跑 {n_lf} ｜ 取文失败 {n_fail}")
    if ok == 0 or n_lf:
        print("提示：查询失败 ≠ 没有全文；请先重试网络查询，无 PMC 开放全文的文献请走机构图书馆或联系作者获取。")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
