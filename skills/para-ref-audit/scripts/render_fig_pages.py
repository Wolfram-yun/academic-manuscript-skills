#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
0-Token PDF Figure Page Auto-Renderer for para-ref-audit.

Automatically locates pages containing target Figure panels (e.g. Fig. 2, Fig. 4-6)
in local PDFs and renders them to crisp PNGs so a lightweight Hydrogen M worker can
pre-read bar-chart significance stars (*, **, ***, ns) into a 10-line text table
before Neon High verification starts (eliminating expensive Neon High vision turns).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

import pymupdf


def find_figure_pages(pdf_path: Path, target_figs: Set[str]) -> List[Dict[str, Any]]:
    doc = pymupdf.open(str(pdf_path))
    candidates: List[Dict[str, Any]] = []
    fig_pat = re.compile(r"\b(?:Figure|Fig\.?)\s*(\d+[A-Za-z]?)\b", re.I)

    for pno, page in enumerate(doc, 1):
        txt = page.get_text("text") or ""
        img_cnt = len(page.get_images(full=True))
        draw_cnt = len(page.get_drawings())
        has_graphics = img_cnt > 0 or draw_cnt >= 25
        # Find strong figure labels (start of line or caption) vs inline mentions
        strong_figs = set(re.findall(r"(?:^|\n)\s*(?:Figure|Fig\.?)\s*(\d+)\b", txt, re.I))
        any_figs = {re.match(r"(\d+)", m).group(1) for m in fig_pat.findall(txt) if re.match(r"(\d+)", m)}

        matched = set()
        if target_figs:
            matched = (strong_figs & target_figs) if (strong_figs & target_figs) else ((any_figs & target_figs) if has_graphics else set())
        else:
            if has_graphics and (strong_figs or any_figs):
                matched = strong_figs or any_figs

        if matched and (has_graphics or strong_figs):
            candidates.append({
                "page": pno,
                "figs": sorted(matched, key=lambda x: int(x)),
                "images": img_cnt,
                "drawings": draw_cnt,
                "strong_caption": bool(strong_figs & matched),
            })

    doc.close()
    # If target_figs specified, prefer pages with graphics or strong captions (dedup redundant text-only mentions)
    if target_figs and candidates:
        graphic_pages = [c for c in candidates if c["images"] > 0 or c["drawings"] >= 25]
        if graphic_pages:
            return graphic_pages
    return candidates


def render_pages(pdf_path: Path, pages: List[Dict[str, Any]], out_dir: Path, prefix: str, dpi: int) -> List[Dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(str(pdf_path))
    rendered: List[Dict[str, Any]] = []
    for info in pages:
        pno = info["page"]
        fig_tag = "_".join(f"Fig{f}" for f in info["figs"][:3]) or "Fig"
        out_png = out_dir / f"{prefix}_p{pno:02d}_{fig_tag}.png"
        pix = doc[pno - 1].get_pixmap(dpi=dpi, alpha=False)
        pix.save(str(out_png))
        rendered.append({
            "page": pno,
            "figs": info["figs"],
            "png_path": str(out_png),
            "size_kb": round(out_png.stat().st_size / 1024, 1),
        })
    doc.close()
    return rendered


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="0-token PDF Figure page renderer for Hydrogen M visual star-mark pre-read.")
    ap.add_argument("--pdf", type=Path, default=None, help="Single PDF file path")
    ap.add_argument("--manifest", type=Path, default=None, help="Optional manifest JSON (uses pdf_path / zotero_path)")
    ap.add_argument("--refs", nargs="+", default=[], help="Ref IDs to render when using --manifest")
    ap.add_argument("--figs", nargs="+", default=[], help="Target Figure numbers (e.g. 2 4 5 6); omit for all graphic Figure pages")
    ap.add_argument("--out-dir", type=Path, required=True, help="Directory to save rendered PNG pages")
    ap.add_argument("--dpi", type=int, default=160, help="Render DPI (default: 160)")
    args = ap.parse_args()

    target_figs = {re.sub(r"[^0-9]", "", f) for f in args.figs if re.sub(r"[^0-9]", "", f)}
    jobs: List[tuple[str, Path]] = []
    if args.pdf:
        jobs.append((args.pdf.stem[:32], args.pdf))
    elif args.manifest:
        raw = json.loads(args.manifest.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else list((raw.get("records") or {}).values())
        wanted = {str(r) for r in args.refs}
        for it in items:
            rid = str(it.get("ref") or "")
            if wanted and rid not in wanted:
                continue
            p = it.get("pdf_path") or it.get("zotero_path") or ""
            if p and Path(p).exists():
                jobs.append((f"ref{int(rid):03d}" if rid.isdigit() else rid, Path(p)))

    if not jobs:
        print("ERROR: Provide --pdf or --manifest with existing local PDFs", file=sys.stderr)
        return 1

    index: List[Dict[str, Any]] = []
    for prefix, pdf_p in jobs:
        pages = find_figure_pages(pdf_p, target_figs)
        rendered = render_pages(pdf_p, pages, args.out_dir, prefix, args.dpi)
        index.append({"prefix": prefix, "pdf": str(pdf_p), "rendered": rendered})

    idx_path = args.out_dir / "fig_pages_index.json"
    idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    total_pngs = sum(len(x["rendered"]) for x in index)
    print(f"RENDER_FIGS_DONE: pdfs={len(index)} | pngs={total_pngs} | index={idx_path}")
    for entry in index:
        for r in entry["rendered"][:8]:
            print(f"  + {Path(r['png_path']).name} (p.{r['page']}, Figs={','.join(r['figs'])}, {r['size_kb']}KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
