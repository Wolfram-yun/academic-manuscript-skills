# -*- coding: utf-8 -*-
"""Shared tri-skill manuscript synchronization engine.

Connects:
  1. para-language-polish  -> stages finalized/sealed plans into pending_plans/
  2. para-docx-edit        -> consumes pending_plans/, writes diffs & marks audits stale
  3. para-ref-audit        -> inspects edit diffs/stale flags, records completed audits

Storage layout:
  Local machine ledger & dashboard:
    <workspace>/_manuscript_sync/<doc_slug>/
      state.json
      pending_plans/<para_slug>.json
      applied_plans/<para_slug>_<YYYYMMDD_HHMMSS>.json
      HISTORY.md

  Obsidian human dashboard mirror (optional, enabled by default when vault exists):
    <figures_obsidian_vault>\\<project>\\00 改稿与引文联动总控台.md
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

DEFAULT_OBSIDIAN_VAULT = os.environ.get("OBSIDIAN_FIGURES_VAULT", "")
DASHBOARD_FILENAME = "00 改稿与引文联动总控台.md"
USER_NOTES_START = "<!-- USER_NOTES_START -->"
USER_NOTES_END = "<!-- USER_NOTES_END -->"

_PERSONAL_VAULT_TOKENS = tuple(t.strip() for t in os.environ.get("OBSIDIAN_PERSONAL_VAULT_TOKENS", "personal-vault").split(",") if t.strip())


def now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def now_stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def is_desktop_path(path: str) -> bool:
    resolved = os.path.abspath(os.path.expanduser(path))
    desktop = os.path.abspath(os.path.join(os.path.expanduser("~"), "Desktop"))
    norm_res = os.path.normcase(resolved)
    norm_desk = os.path.normcase(desktop)
    return (
        norm_res == norm_desk
        or norm_res.startswith(norm_desk + os.sep)
        or (os.sep + "desktop" + os.sep) in norm_res
    )


def is_temp_path(path: str) -> bool:
    if not path:
        return False
    resolved = os.path.normcase(os.path.abspath(os.path.expanduser(path)))
    tmp_dir = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    return resolved == tmp_dir or resolved.startswith(tmp_dir + os.sep)


def assert_safe_target(path: str, allow_temp: bool = True) -> str:
    """Block writes to the Personal Obsidian Vault or Desktop."""
    if not path:
        raise ValueError("Empty path is not allowed")
    resolved = os.path.abspath(os.path.expanduser(path))
    norm_lower = os.path.normcase(resolved)
    for tok in _PERSONAL_VAULT_TOKENS:
        if tok.lower() in norm_lower:
            raise ValueError(f"Refusing to touch Personal Obsidian Vault path: {resolved}")
    if is_desktop_path(resolved):
        raise ValueError(f"Refusing to write sync artifacts on Desktop: {resolved}")
    if not allow_temp and is_temp_path(resolved):
        raise ValueError(f"Temp path disallowed here: {resolved}")
    return resolved


def slugify_doc_name(docx_path: str) -> str:
    stem = Path(docx_path).stem.strip()
    slug = re.sub(r"[^\w\-]+", "_", stem, flags=re.UNICODE).strip("_")
    return slug or "manuscript"


def normalize_para_key(anchor_or_str) -> str:
    """Normalize paragraph identifier into canonical key like '〈32〉' or 'idx_34'."""
    if isinstance(anchor_or_str, dict):
        if anchor_or_str.get("marker"):
            val = str(anchor_or_str["marker"]).strip()
            m = re.match(r"^[〈<]?\s*(\d+)\s*[〉>]?$", val)
            return f"〈{m.group(1)}〉" if m else val
        if anchor_or_str.get("index") is not None:
            return f"idx_{int(anchor_or_str['index'])}"
        if anchor_or_str.get("contains"):
            fp = hashlib.md5(str(anchor_or_str["contains"]).encode("utf-8")).hexdigest()[:8]
            return f"contains_{fp}"
        raise ValueError(f"Unsupported anchor for para key: {anchor_or_str}")

    raw = str(anchor_or_str or "").strip()
    if not raw:
        raise ValueError("Empty paragraph key")
    m_num = re.match(r"^(?:para_)?[〈<]?\s*(\d+)\s*[〉>]?$", raw, re.I)
    if m_num:
        return f"〈{m_num.group(1)}〉"
    m_idx = re.match(r"^idx_(\d+)$", raw, re.I)
    if m_idx:
        return f"idx_{m_idx.group(1)}"
    return raw


def para_slug(para_key: str) -> str:
    key = normalize_para_key(para_key)
    m = re.fullmatch(r"〈(\d+)〉", key)
    if m:
        return f"para_{m.group(1)}"
    safe = re.sub(r"[^\w\-]+", "_", key, flags=re.UNICODE).strip("_")
    return safe or "para_unknown"


def _para_sort_key(para_key: str):
    m = re.fullmatch(r"〈(\d+)〉", para_key)
    if m:
        return (0, int(m.group(1)), para_key)
    m2 = re.fullmatch(r"idx_(\d+)", para_key)
    if m2:
        return (1, int(m2.group(1)), para_key)
    return (2, 0, para_key)


def text_sha256(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def body_text_sha256(marked_or_plain: str) -> str:
    """Compute citation-invariant hash of paragraph body text (ignoring serial & [[ref]] markers)."""
    s = (marked_or_plain or "").strip()
    s = re.sub(r"^〈\d+〉\s*", "", s)
    s = re.sub(r"\[\[[^\]]+\]\]", "", s)
    s = re.sub(r"</?(?:i|b|sup|sub)>", "", s, flags=re.I)
    norm = re.sub(r"\s+", " ", s).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def recnum_signature(refs: list[dict] | None) -> list[str]:
    """Return ordered list of EndNote rec-numbers for a paragraph's citations."""
    out: list[str] = []
    for r in refs or []:
        if not isinstance(r, dict):
            continue
        rc = str(r.get("recnum") or "").strip()
        if rc:
            out.append(rc)
    return out


def _load_cite_docx():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import docx as docx_mod
    import cite_docx as C
    return docx_mod, C


def _strip_known_cite_nums(plain_text: str, nums: list[int | str]) -> str:
    s = re.sub(r"^〈\d+〉\s*", "", (plain_text or "").strip())
    tokens = sorted({str(n).strip() for n in nums if str(n).strip()}, key=lambda x: -len(x))
    if tokens:
        pat = r"(?<=[.,)\da-zA-Z])(?:" + "|".join(re.escape(t) for t in tokens) + r")(?:,(?:" + "|".join(re.escape(t) for t in tokens) + r"))*(?=$|[\s.,;])"
        s = re.sub(pat, "", s)
    return re.sub(r"\s+", " ", s).strip()


def _legacy_text_matches_renumbered(after_text: str, live_plain: str, prev_refs: list[dict], live_refs: list[dict]) -> bool:
    """Check whether legacy after_text differs from live_plain only in displayed citation numbers."""
    prev_clean = _strip_known_cite_nums(after_text, [r.get("num") for r in prev_refs if isinstance(r, dict) and r.get("num") is not None])
    live_clean = _strip_known_cite_nums(live_plain, [r.get("num") for r in live_refs if isinstance(r, dict) and r.get("num") is not None])
    return bool(prev_clean and prev_clean == live_clean)


def resolve_sync_dir(docx_path: str | None = None, sync_dir: str | None = None, cwd: str | None = None) -> str | None:
    """Locate <cwd>/_manuscript_sync/<doc_slug> cleanly."""
    if sync_dir:
        return assert_safe_target(sync_dir)
    base_cwd = os.path.abspath(cwd or os.getcwd())
    if is_desktop_path(base_cwd):
        raise ValueError(f"Refusing to place _manuscript_sync under Desktop cwd: {base_cwd}")
    sync_root = os.path.join(base_cwd, "_manuscript_sync")
    if docx_path:
        slug = slugify_doc_name(docx_path)
        return assert_safe_target(os.path.join(sync_root, slug))
    if not os.path.isdir(sync_root):
        return None
    candidates = []
    for entry in sorted(os.listdir(sync_root)):
        cand = os.path.join(sync_root, entry)
        if os.path.isfile(os.path.join(cand, "state.json")) or os.path.isdir(os.path.join(cand, "pending_plans")):
            candidates.append(cand)
    if len(candidates) == 1:
        return assert_safe_target(candidates[0])
    if len(candidates) > 1:
        names = ", ".join(os.path.basename(c) for c in candidates)
        raise ValueError(f"Multiple manuscript sync ledgers found ({names}); pass --docx or --sync-dir")
    return None


def _atomic_write_text(path: str, content: str) -> None:
    assert_safe_target(path)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, path)


def _atomic_write_json(path: str, data: dict) -> None:
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _detect_obsidian_project(doc_slug: str, explicit_project: str | None = None, cwd: str | None = None) -> str:
    if explicit_project:
        return explicit_project.strip()
    base_cwd = os.path.abspath(cwd or os.getcwd())
    reg_path = os.path.join(base_cwd, "scripts", "prompt_registry.json")
    if os.path.isfile(reg_path):
        try:
            reg = json.loads(Path(reg_path).read_text(encoding="utf-8"))
            for k in ("obsidian_project", "project_folder", "vault_subfolder"):
                val = reg.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        except Exception:
            pass
    lower = doc_slug.lower()
    return doc_slug


def load_state(sync_dir: str, docx_path: str | None = None, obsidian_vault: str | None = None, obsidian_project: str | None = None) -> dict:
    sync_dir = assert_safe_target(sync_dir)
    state_path = os.path.join(sync_dir, "state.json")
    if os.path.isfile(state_path):
        state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    else:
        slug = slugify_doc_name(docx_path) if docx_path else os.path.basename(sync_dir)
        state = {
            "schema_version": 1,
            "doc_slug": slug,
            "docx_path": os.path.abspath(docx_path) if docx_path else "",
            "obsidian_vault": obsidian_vault or DEFAULT_OBSIDIAN_VAULT,
            "obsidian_project": _detect_obsidian_project(slug, obsidian_project),
            "obsidian_note": "",
            "created_at": now_iso(),
            "updated_at": now_iso(),
            "paragraphs": {},
            "events": [],
        }
    if docx_path and not state.get("docx_path"):
        state["docx_path"] = os.path.abspath(docx_path)
    if obsidian_vault:
        state["obsidian_vault"] = obsidian_vault
    if obsidian_project:
        state["obsidian_project"] = obsidian_project
    if not state.get("obsidian_project"):
        state["obsidian_project"] = _detect_obsidian_project(state.get("doc_slug") or os.path.basename(sync_dir))
    state.setdefault("paragraphs", {})
    state.setdefault("events", [])
    return state


def save_state(sync_dir: str, state: dict) -> str:
    sync_dir = assert_safe_target(sync_dir)
    state["updated_at"] = now_iso()
    state_path = os.path.join(sync_dir, "state.json")
    _atomic_write_json(state_path, state)
    return state_path


def _collect_fingerprints(plan_obj: dict) -> dict:
    fps = {}
    raw_fps = plan_obj.get("ref_fingerprints")
    if isinstance(raw_fps, dict):
        for k, v in raw_fps.items():
            if isinstance(v, dict):
                fps[str(k)] = dict(v)
    refs_blk = plan_obj.get("refs")
    if isinstance(refs_blk, dict):
        for group_key in ("in_docx", "need_import"):
            items = refs_blk.get(group_key) or []
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                token_key = item.get("key") or item.get("token") or item.get("num")
                if token_key is None:
                    continue
                key_str = str(token_key)
                merged = dict(fps.get(key_str, {}))
                for fld in ("author", "year", "title", "doi", "pmid", "pmcid", "citation_full"):
                    if item.get(fld) and not merged.get(fld):
                        merged[fld] = item[fld]
                if merged:
                    fps[key_str] = merged
    return fps


def _append_event(state: dict, kind: str, para_key: str, summary: str, detail: dict | None = None) -> None:
    events = state.setdefault("events", [])
    events.append(
        {
            "timestamp": now_iso(),
            "kind": kind,
            "para_key": para_key,
            "summary": summary,
            "detail": detail or {},
        }
    )
    if len(events) > 200:
        del events[:-200]


def _ensure_para_entry(state: dict, para_key: str, anchor: dict | None = None) -> dict:
    paras = state.setdefault("paragraphs", {})
    entry = paras.get(para_key)
    if entry is None:
        entry = {
            "para_key": para_key,
            "anchor": anchor or ({"marker": para_key} if para_key.startswith("〈") else {}),
            "status": "unknown",
            "pending_plan": None,
            "last_polish": None,
            "last_edit": None,
            "last_audit": None,
        }
        paras[para_key] = entry
    elif anchor:
        entry["anchor"] = anchor
    return entry


def stage_plan(
    sync_dir: str,
    plan_obj: dict,
    docx_path: str | None = None,
    mode_label: str = "",
    summary: str = "",
    draft: bool = False,
    obsidian_vault: str | None = None,
    obsidian_project: str | None = None,
    no_obsidian: bool = False,
) -> dict:
    """Queue a revision plan produced by para-language-polish for para-docx-edit."""
    sync_dir = assert_safe_target(sync_dir)
    if "anchor" not in plan_obj:
        raise ValueError("Single-paragraph plan for stage_plan must contain 'anchor'")
    if plan_obj.get("replace") is None and plan_obj.get("pairs") is None:
        raise ValueError("Plan must contain 'replace' or 'pairs'")

    eff_docx = docx_path or plan_obj.get("docx")
    state = load_state(sync_dir, eff_docx, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project)
    if (
        eff_docx
        and state.get("docx_path")
        and is_desktop_path(eff_docx)
        and os.path.basename(eff_docx) == os.path.basename(state["docx_path"])
        and os.path.normcase(os.path.abspath(eff_docx)) != os.path.normcase(os.path.abspath(state["docx_path"]))
        and os.path.isfile(state["docx_path"])
    ):
        raise ValueError(
            f"Refusing to stage plan against non-active desktop copy: {eff_docx} "
            f"(active benchmark: {state['docx_path']})"
        )
    if eff_docx:
        plan_obj = dict(plan_obj)
        plan_obj["docx"] = os.path.abspath(eff_docx)
    elif state.get("docx_path"):
        plan_obj = dict(plan_obj)
        plan_obj["docx"] = state["docx_path"]

    para_key = normalize_para_key(plan_obj["anchor"])
    pslug = para_slug(para_key)

    refs_blk = plan_obj.get("refs") if isinstance(plan_obj.get("refs"), dict) else {}
    need_import = list(refs_blk.get("need_import") or [])
    in_docx = list(refs_blk.get("in_docx") or [])
    removed = list(refs_blk.get("removed") or [])

    resolved_imports: list[dict] = []
    still_missing_imports = list(need_import)
    live_docx = plan_obj.get("docx")
    if not draft and need_import and live_docx and os.path.isfile(live_docx):
        try:
            docx_mod, C = _load_cite_docx()
            doc = docx_mod.Document(io.BytesIO(Path(live_docx).read_bytes()))
            idx, bib, _ = C.number_index(doc)
            tmp_missing = []
            for ref in need_import:
                hits = C.match_fingerprint(ref, idx, bib)
                if hits:
                    n = hits[0]
                    rec = idx.get(n) or {}
                    resolved_imports.append({
                        "key": ref.get("key") or "",
                        "num": n,
                        "recnum": rec.get("recnum") or "",
                        "author": rec.get("author") or ref.get("author") or "",
                        "year": rec.get("year") or ref.get("year") or "",
                        "title": rec.get("title") or ref.get("title") or "",
                    })
                else:
                    tmp_missing.append(ref)
            still_missing_imports = tmp_missing
        except Exception:
            pass

    if draft or plan_obj.get("status") == "draft":
        plan_status = "draft"
        para_status = "draft"
    elif still_missing_imports:
        plan_status = "waiting_endnote_import"
        para_status = "waiting_endnote_import"
    else:
        plan_status = "ready"
        para_status = "pending_ready"

    fps = _collect_fingerprints(plan_obj)
    staged = dict(plan_obj)
    staged["para_key"] = para_key
    staged["status"] = plan_status
    staged["staged_at"] = now_iso()
    staged["polish_mode"] = mode_label or staged.get("polish_mode") or "Mode A Seal"
    if resolved_imports:
        staged["resolved_imports"] = resolved_imports
    if summary:
        staged["summary"] = summary
    if fps:
        staged["ref_fingerprints"] = fps

    pending_dir = os.path.join(sync_dir, "pending_plans")
    os.makedirs(pending_dir, exist_ok=True)
    plan_file = os.path.join(pending_dir, f"{pslug}.json")
    _atomic_write_json(plan_file, staged)

    entry = _ensure_para_entry(state, para_key, staged["anchor"])
    entry["status"] = para_status
    entry["pending_plan"] = {
        "path": plan_file,
        "status": plan_status,
        "staged_at": staged["staged_at"],
        "need_import": still_missing_imports,
        "resolved_imports": resolved_imports,
        "in_docx_count": len(in_docx),
        "removed_count": len(removed),
        "summary": staged.get("summary") or staged.get("note") or "",
    }
    entry["last_polish"] = {
        "timestamp": staged["staged_at"],
        "mode": staged["polish_mode"],
        "summary": staged.get("summary") or staged.get("note") or "",
        "refs_in_docx": in_docx,
        "refs_need_import": still_missing_imports,
        "refs_removed": removed,
    }

    ev_msg = f"入队改稿方案（{plan_status}），待导入新文献 {len(still_missing_imports)} 篇，淘汰 {len(removed)} 篇"
    _append_event(state, "polish_stage", para_key, ev_msg, {"plan_file": plan_file, "status": plan_status})
    save_state(sync_dir, state)
    obs_note = render_dashboards(sync_dir, state, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project, no_obsidian=no_obsidian)
    return {"sync_dir": sync_dir, "para_key": para_key, "status": plan_status, "plan_file": plan_file, "obsidian_note": obs_note}


def record_edit(
    sync_dir: str,
    edit_record: dict,
    docx_path: str | None = None,
    consumed_plan_path: str | None = None,
    obsidian_vault: str | None = None,
    obsidian_project: str | None = None,
    no_obsidian: bool = False,
) -> dict:
    """Record a completed para-docx-edit --write, archive pending plan, and invalidate prior audits."""
    sync_dir = assert_safe_target(sync_dir)
    state = load_state(sync_dir, docx_path, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project)
    para_key = normalize_para_key(edit_record.get("para_key") or edit_record.get("anchor"))
    pslug = para_slug(para_key)

    archived_path = None
    pending_candidate = consumed_plan_path or os.path.join(sync_dir, "pending_plans", f"{pslug}.json")
    if pending_candidate and os.path.isfile(pending_candidate):
        pending_root = os.path.normcase(os.path.abspath(os.path.join(sync_dir, "pending_plans")))
        cand_abs = os.path.normcase(os.path.abspath(pending_candidate))
        if cand_abs.startswith(pending_root + os.sep):
            applied_dir = os.path.join(sync_dir, "applied_plans")
            os.makedirs(applied_dir, exist_ok=True)
            archived_path = os.path.join(applied_dir, f"{pslug}_{now_stamp()}.json")
            shutil.move(pending_candidate, archived_path)

    entry = _ensure_para_entry(state, para_key, edit_record.get("anchor"))
    entry["pending_plan"] = None

    ts = now_iso()
    changes = list(edit_record.get("changes") or [])
    changed_sentences = list(edit_record.get("changed_sentences") or [])
    refs_added = list(edit_record.get("refs_added") or [])
    refs_removed = list(edit_record.get("refs_removed") or [])
    remaps = list(edit_record.get("fingerprint_remaps") or [])

    entry["last_edit"] = {
        "timestamp": ts,
        "mode": edit_record.get("mode") or "pairs",
        "para_index": edit_record.get("para_index"),
        "backup_path": edit_record.get("backup_path") or "",
        "archived_plan": archived_path or "",
        "changes": changes,
        "changed_sentences": changed_sentences,
        "before_text": edit_record.get("before_text") or "",
        "after_text": edit_record.get("after_text") or "",
        "marked_after": edit_record.get("marked_after") or "",
        "text_sha256": edit_record.get("text_sha256") or text_sha256(edit_record.get("after_text") or ""),
        "body_sha256": edit_record.get("body_sha256") or body_text_sha256(edit_record.get("marked_after") or edit_record.get("after_text") or ""),
        "recnums_after": edit_record.get("recnums_after") or recnum_signature(edit_record.get("refs_after")),
        "refs_before": list(edit_record.get("refs_before") or []),
        "refs_after": list(edit_record.get("refs_after") or []),
        "refs_added": refs_added,
        "refs_removed": refs_removed,
        "fingerprint_remaps": remaps,
    }

    p_idx = edit_record.get("para_index")
    if p_idx is not None:
        for other_k, other_e in list((state.get("paragraphs") or {}).items()):
            if other_k == para_key or other_e.get("status") == "superseded":
                continue
            other_idx = (other_e.get("live_snapshot") or {}).get("para_index")
            if other_idx is None and isinstance(other_e.get("anchor"), dict) and other_e["anchor"].get("index") is not None:
                other_idx = other_e["anchor"].get("index")
            if other_idx == p_idx and not other_k.startswith("〈"):
                pp = other_e.get("pending_plan")
                pp_path = pp.get("path") if isinstance(pp, dict) else None
                if not pp_path or not os.path.isfile(pp_path):
                    other_e["pending_plan"] = None
                    other_e["status"] = "superseded"

    changed_ref_nums = sorted(
        {
            *(r.get("num") for r in refs_added if isinstance(r, dict) and r.get("num")),
            *(r.get("num") for r in refs_removed if isinstance(r, dict) and r.get("num")),
            *(rm.get("resolved_num") for rm in remaps if isinstance(rm, dict) and rm.get("resolved_num")),
        }
    )

    last_audit = entry.get("last_audit")
    if isinstance(last_audit, dict):
        last_audit["stale"] = True
        last_audit["stale_reason"] = f"Word 正文于 {ts} 被 para-docx-edit 更新"
        last_audit["stale_since"] = ts
        last_audit["changed_sentences"] = changed_sentences
        last_audit["changed_refs"] = changed_ref_nums

    entry["status"] = "applied_need_reaudit"

    ev_parts = [f"Word 落盘完成（改 {len(changes)} 处）"]
    if refs_added:
        ev_parts.append("新增引用 " + ",".join(str(r.get("num")) for r in refs_added))
    if refs_removed:
        ev_parts.append("移出引用 " + ",".join(str(r.get("num")) for r in refs_removed))
    if remaps:
        ev_parts.append("指纹对号 " + ",".join(f"{rm.get('plan_token')}->{rm.get('resolved_num')}" for rm in remaps))
    _append_event(state, "docx_edit", para_key, "；".join(ev_parts), {"backup_path": edit_record.get("backup_path") or ""})

    save_state(sync_dir, state)
    obs_note = render_dashboards(sync_dir, state, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project, no_obsidian=no_obsidian)
    return {"sync_dir": sync_dir, "para_key": para_key, "status": entry["status"], "archived_plan": archived_path, "obsidian_note": obs_note}


def _read_para_text_from_docx(docx_path: str, para_key: str) -> str | None:
    if not docx_path or not os.path.isfile(docx_path):
        return None
    try:
        import docx as docx_mod
        doc = docx_mod.Document(docx_path)
    except Exception:
        return None
    m_idx = re.fullmatch(r"idx_(\d+)", para_key)
    if m_idx:
        idx_i = int(m_idx.group(1))
        if 0 <= idx_i < len(doc.paragraphs):
            return doc.paragraphs[idx_i].text
        return None
    for p in doc.paragraphs:
        if p.text.startswith(para_key):
            return p.text
    return None


def record_audit(
    sync_dir: str,
    para_key_or_id,
    report_path: str,
    scope: str = "full",
    summary: str = "",
    verdicts: dict | None = None,
    docx_path: str | None = None,
    text_sha256_val: str | None = None,
    obsidian_vault: str | None = None,
    obsidian_project: str | None = None,
    no_obsidian: bool = False,
) -> dict:
    """Record a completed para-ref-audit report and clear any stale flag."""
    sync_dir = assert_safe_target(sync_dir)
    state = load_state(sync_dir, docx_path, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project)
    para_key = normalize_para_key(para_key_or_id)
    entry = _ensure_para_entry(state, para_key)

    eff_docx = docx_path or state.get("docx_path")
    sha = text_sha256_val
    body_sha = ""
    audited_recnums: list[str] = []
    if eff_docx and os.path.isfile(eff_docx):
        try:
            docx_mod, C = _load_cite_docx()
            doc = docx_mod.Document(io.BytesIO(Path(eff_docx).read_bytes()))
            idx, bib, _ = C.number_index(doc)
            anchor = entry.get("anchor") or ({"marker": para_key} if para_key.startswith("〈") else ({"index": int(para_key[4:])} if para_key.startswith("idx_") else None))
            if anchor:
                _, live_p = C.locate(doc, anchor)
                snap = C.snapshot_paragraph(live_p, idx, bib)
                if not sha:
                    sha = snap["text_sha256"]
                body_sha = body_text_sha256(snap["marked"])
                audited_recnums = recnum_signature(snap["refs"])
        except Exception:
            pass
    if not sha and eff_docx:
        live_text = _read_para_text_from_docx(eff_docx, para_key)
        if live_text is not None:
            sha = text_sha256(live_text)
    if not sha and isinstance(entry.get("last_edit"), dict):
        sha = entry["last_edit"].get("text_sha256") or ""
    if not body_sha and isinstance(entry.get("last_edit"), dict):
        body_sha = entry["last_edit"].get("body_sha256") or ""
        audited_recnums = audited_recnums or list(entry["last_edit"].get("recnums_after") or [])

    ts = now_iso()
    entry["last_audit"] = {
        "timestamp": ts,
        "report_path": os.path.abspath(report_path) if report_path else "",
        "scope": scope,
        "summary": summary,
        "verdicts": verdicts or {},
        "audited_text_sha256": sha or "",
        "audited_body_sha256": body_sha or "",
        "audited_recnums": audited_recnums,
        "stale": False,
        "stale_reason": "",
    }
    if not entry.get("pending_plan"):
        entry["status"] = "synced"

    _append_event(state, "ref_audit", para_key, f"完成核验（{scope}），已清除待复核标记", {"report_path": report_path})
    save_state(sync_dir, state)
    obs_note = render_dashboards(sync_dir, state, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project, no_obsidian=no_obsidian)
    return {"sync_dir": sync_dir, "para_key": para_key, "status": entry["status"], "obsidian_note": obs_note}


def list_queue(sync_dir: str) -> list[dict]:
    sync_dir = assert_safe_target(sync_dir)
    pending_dir = os.path.join(sync_dir, "pending_plans")
    if not os.path.isdir(pending_dir):
        return []
    items = []
    for fn in os.listdir(pending_dir):
        if not fn.endswith(".json"):
            continue
        fpath = os.path.join(pending_dir, fn)
        try:
            obj = json.loads(Path(fpath).read_text(encoding="utf-8"))
        except Exception:
            continue
        para_key = obj.get("para_key") or normalize_para_key(obj.get("anchor") or fn[:-5])
        refs_blk = obj.get("refs") if isinstance(obj.get("refs"), dict) else {}
        resolved_keys = {
            str(r.get("key") or "").strip()
            for r in (obj.get("resolved_imports") or [])
            if isinstance(r, dict) and r.get("key")
        }
        raw_need = list(refs_blk.get("need_import") or [])
        if (obj.get("status") == "ready") or resolved_keys:
            need_import = [r for r in raw_need if isinstance(r, dict) and str(r.get("key") or "").strip() not in resolved_keys]
        else:
            need_import = raw_need
        items.append(
            {
                "para_key": para_key,
                "para_slug": para_slug(para_key),
                "path": fpath,
                "status": obj.get("status") or "ready",
                "staged_at": obj.get("staged_at") or "",
                "summary": obj.get("summary") or obj.get("note") or "",
                "need_import": need_import,
                "resolved_imports": list(obj.get("resolved_imports") or []),
                "in_docx": list(refs_blk.get("in_docx") or []),
                "removed": list(refs_blk.get("removed") or []),
                "plan": obj,
            }
        )
    items.sort(key=lambda it: _para_sort_key(it["para_key"]))
    return items


def get_para_sync_context(
    sync_dir: str | None,
    para_key_or_id,
    current_text_sha256: str | None = None,
    current_body_sha256: str | None = None,
    current_recnums: list[str] | None = None,
) -> dict:
    """Return read-only sync context for para-ref-audit."""
    if not sync_dir or not os.path.isdir(sync_dir):
        return {"has_ledger": False, "stale": False, "recommended_mode": "full"}
    state_path = os.path.join(sync_dir, "state.json")
    if not os.path.isfile(state_path):
        return {"has_ledger": False, "stale": False, "recommended_mode": "full"}

    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    para_key = normalize_para_key(para_key_or_id)
    entry = state.get("paragraphs", {}).get(para_key)
    if not entry:
        return {"has_ledger": True, "para_key": para_key, "stale": False, "recommended_mode": "full", "sync_dir": sync_dir}

    last_edit = entry.get("last_edit")
    last_audit = entry.get("last_audit")
    stale = bool(isinstance(last_audit, dict) and last_audit.get("stale"))
    hash_mismatch = False
    if isinstance(last_audit, dict):
        prev_body_sha = last_audit.get("audited_body_sha256") or ""
        prev_recnums = list(last_audit.get("audited_recnums") or [])
        if prev_body_sha and current_body_sha256:
            if prev_body_sha != current_body_sha256 or (current_recnums is not None and prev_recnums and prev_recnums != current_recnums):
                stale = True
                hash_mismatch = True
        elif current_text_sha256:
            prev_sha = last_audit.get("audited_text_sha256") or ""
            if prev_sha and prev_sha != current_text_sha256:
                stale = True
                hash_mismatch = True

    needs_initial_or_reaudit = stale or (last_edit is not None and last_audit is None)
    changed_sentences = list((last_edit or {}).get("changed_sentences") or [])
    refs_added = list((last_edit or {}).get("refs_added") or [])
    refs_removed = list((last_edit or {}).get("refs_removed") or [])

    recommended = "incremental" if (needs_initial_or_reaudit and (changed_sentences or refs_added)) else "full"
    return {
        "has_ledger": True,
        "sync_dir": sync_dir,
        "para_key": para_key,
        "status": entry.get("status") or "unknown",
        "stale": needs_initial_or_reaudit,
        "hash_mismatch": hash_mismatch,
        "recommended_mode": recommended,
        "last_edit": last_edit,
        "last_audit": last_audit,
        "changed_sentences": changed_sentences,
        "refs_added": refs_added,
        "refs_removed": refs_removed,
    }


def _extract_user_notes(existing_md: str) -> str:
    if USER_NOTES_START in existing_md and USER_NOTES_END in existing_md:
        i0 = existing_md.index(USER_NOTES_START) + len(USER_NOTES_START)
        i1 = existing_md.index(USER_NOTES_END)
        return existing_md[i0:i1].strip("\n")
    return "（在此保留你自己的手工备忘、导师意见或待确认文献，自动刷新不会覆盖此区块）"


def _status_label(status: str) -> str:
    return {
        "synced": "已同步",
        "pending_ready": "待落盘(就绪)",
        "waiting_endnote_import": "红牌(待导入EndNote)",
        "draft": "草稿",
        "applied_need_reaudit": "已改待复核",
        "superseded": "已合并归档",
    }.get(status, status or "未知")


def reconcile_with_docx(
    sync_dir: str,
    docx_path: str | None = None,
    obsidian_vault: str | None = None,
    obsidian_project: str | None = None,
    no_obsidian: bool = False,
    force: bool = False,
) -> dict:
    """Read-only reconciliation against desktop .docx EndNote XML & live paragraph bodies."""
    sync_dir = assert_safe_target(sync_dir)
    state = load_state(sync_dir, docx_path, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project)
    eff_docx = docx_path or state.get("docx_path")
    if not eff_docx or not os.path.isfile(eff_docx):
        return {
            "sync_dir": sync_dir,
            "docx_path": eff_docx or "",
            "skipped": True,
            "reason": "docx_missing",
            "promoted_ready": [],
            "demoted_waiting": [],
            "auto_archived": [],
            "renumbered": [],
            "body_changed": [],
        }

    raw_bytes = Path(eff_docx).read_bytes()
    docx_sha = hashlib.sha256(raw_bytes).hexdigest()
    st = os.stat(eff_docx)

    pending_dir = os.path.join(sync_dir, "pending_plans")
    pending_files = sorted(
        os.path.join(pending_dir, fn)
        for fn in (os.listdir(pending_dir) if os.path.isdir(pending_dir) else [])
        if fn.endswith(".json")
    )
    all_pending_stamped = True
    for pf in pending_files:
        try:
            if json.loads(Path(pf).read_text(encoding="utf-8")).get("reconciled_docx_sha256") != docx_sha:
                all_pending_stamped = False
                break
        except Exception:
            all_pending_stamped = False
            break

    paras = state.get("paragraphs") or {}
    has_missing_ptr = any(
        isinstance(e.get("pending_plan"), dict) and not os.path.isfile(e["pending_plan"].get("path") or "")
        for e in paras.values()
    )
    has_unreconciled_para = any(
        e.get("status") != "superseded" and not isinstance(e.get("live_snapshot"), dict)
        for e in paras.values()
    )

    if (
        not force
        and state.get("last_reconciled_docx_sha256") == docx_sha
        and all_pending_stamped
        and not has_missing_ptr
        and not has_unreconciled_para
    ):
        return {
            "sync_dir": sync_dir,
            "docx_path": eff_docx,
            "docx_sha256": docx_sha,
            "skipped": True,
            "reason": "unchanged",
            "promoted_ready": [],
            "demoted_waiting": [],
            "auto_archived": [],
            "renumbered": [],
            "body_changed": [],
        }

    docx_mod, C = _load_cite_docx()
    doc = docx_mod.Document(io.BytesIO(raw_bytes))
    idx, bib, conflicts = C.number_index(doc)
    _, inversions, _ = C.numbering_audit(doc, sorted(idx))

    promoted_ready: list[dict] = []
    demoted_waiting: list[dict] = []
    auto_archived: list[dict] = []
    renumbered: list[dict] = []
    body_changed: list[dict] = []
    orphans_cleaned: list[str] = []

    # Pass 1: Reconcile pending_plans/*.json
    for pf in pending_files:
        try:
            plan_obj = json.loads(Path(pf).read_text(encoding="utf-8"))
        except Exception:
            continue

        para_key = plan_obj.get("para_key") or normalize_para_key(plan_obj.get("anchor") or Path(pf).stem)
        entry = _ensure_para_entry(state, para_key, plan_obj.get("anchor"))
        refs_blk = plan_obj.get("refs") if isinstance(plan_obj.get("refs"), dict) else {}
        need_import = list(refs_blk.get("need_import") or [])

        matched_imports: list[dict] = []
        still_missing: list[dict] = []
        for ref in need_import:
            hits = C.match_fingerprint(ref, idx, bib)
            if hits:
                n = hits[0]
                rec = idx.get(n) or {}
                matched_imports.append({
                    "key": ref.get("key") or "",
                    "num": n,
                    "recnum": rec.get("recnum") or "",
                    "author": rec.get("author") or ref.get("author") or "",
                    "year": rec.get("year") or ref.get("year") or "",
                    "title": rec.get("title") or ref.get("title") or "",
                })
            else:
                still_missing.append(ref)

        live_body_sha = ""
        live_recnums: set[str] = set()
        if plan_obj.get("anchor"):
            try:
                _, live_p = C.locate(doc, plan_obj["anchor"])
                snap = C.snapshot_paragraph(live_p, idx, bib)
                live_body_sha = body_text_sha256(snap["marked"])
                live_recnums = set(recnum_signature(snap["refs"]))
            except Exception:
                pass

        matched_recnums = {str(m.get("recnum") or "").strip() for m in matched_imports if m.get("recnum")}
        is_already_applied = bool(
            plan_obj.get("replace")
            and live_body_sha
            and body_text_sha256(plan_obj["replace"]) == live_body_sha
            and not still_missing
            and matched_recnums.issubset(live_recnums)
        )

        if is_already_applied:
            applied_dir = os.path.join(sync_dir, "applied_plans")
            os.makedirs(applied_dir, exist_ok=True)
            dst_arch = os.path.join(applied_dir, f"{para_slug(para_key)}_reconciled_{now_stamp()}.json")
            shutil.move(pf, dst_arch)
            entry["pending_plan"] = None
            la = entry.get("last_audit")
            if isinstance(la, dict) and not la.get("stale") and la.get("audited_body_sha256") == live_body_sha:
                entry["status"] = "synced"
            else:
                entry["status"] = "applied_need_reaudit"
            auto_archived.append({"para_key": para_key, "archived_to": dst_arch})
            _append_event(state, "reconcile_auto_archived", para_key, "桌面稿已核实与待落盘正文及 EndNote 引文一致，自动归档重复工单", {"archived_plan": dst_arch})
            continue

        old_status = plan_obj.get("status") or "ready"
        if old_status == "draft":
            new_plan_status = "draft"
        elif still_missing:
            new_plan_status = "waiting_endnote_import"
        else:
            new_plan_status = "ready"

        plan_changed = (
            old_status != new_plan_status
            or plan_obj.get("resolved_imports") != matched_imports
            or plan_obj.get("reconciled_docx_sha256") != docx_sha
        )
        if plan_changed:
            plan_obj["status"] = new_plan_status
            plan_obj["resolved_imports"] = matched_imports
            plan_obj["reconciled_docx_sha256"] = docx_sha
            _atomic_write_json(pf, plan_obj)

        entry["pending_plan"] = {
            "path": pf,
            "status": new_plan_status,
            "staged_at": plan_obj.get("staged_at") or "",
            "need_import": still_missing,
            "resolved_imports": matched_imports,
            "in_docx_count": len(refs_blk.get("in_docx") or []),
            "removed_count": len(refs_blk.get("removed") or []),
            "summary": plan_obj.get("summary") or plan_obj.get("note") or "",
        }
        if new_plan_status == "ready":
            entry["status"] = "pending_ready"
        elif new_plan_status == "waiting_endnote_import":
            entry["status"] = "waiting_endnote_import"
        else:
            entry["status"] = "draft"

        if old_status == "waiting_endnote_import" and new_plan_status == "ready":
            promoted_ready.append({"para_key": para_key, "resolved": matched_imports})
            resolved_desc = "、".join(f"{m['author']}{m['year']}->[{m['num']}]" for m in matched_imports) or "全部待导入文献"
            _append_event(state, "reconcile_red_to_green", para_key, f"检测到桌面 EndNote 已导入（{resolved_desc}），红牌自动转绿灯就绪")
        elif old_status == "ready" and new_plan_status == "waiting_endnote_import":
            demoted_waiting.append({"para_key": para_key, "missing": [m.get("key") for m in still_missing]})

    # Pass 2: Reconcile all tracked paragraph entries
    for pk in sorted(list(paras.keys()), key=_para_sort_key):
        entry = paras[pk]
        if entry.get("status") == "superseded":
            continue

        pp = entry.get("pending_plan")
        if isinstance(pp, dict) and not os.path.isfile(pp.get("path") or ""):
            entry["pending_plan"] = None
            orphans_cleaned.append(pk)
            if entry.get("status") in ("waiting_endnote_import", "pending_ready", "draft"):
                la = entry.get("last_audit")
                if isinstance(la, dict) and not la.get("stale"):
                    entry["status"] = "synced"
                elif entry.get("last_edit"):
                    entry["status"] = "applied_need_reaudit"
                else:
                    entry["status"] = "unknown"

        anchor = entry.get("anchor") or (
            {"marker": pk} if pk.startswith("〈") else ({"index": int(pk[4:])} if pk.startswith("idx_") else None)
        )
        if not anchor:
            continue

        p_idx = None
        live_p = None
        try:
            p_idx, live_p = C.locate(doc, anchor)
        except Exception:
            ls = entry.get("live_snapshot")
            if isinstance(ls, dict) and ls.get("para_index") is not None:
                try:
                    p_idx, live_p = C.locate(doc, {"index": ls["para_index"]})
                except Exception:
                    live_p = None

        if live_p is None:
            continue

        snap = C.snapshot_paragraph(live_p, idx, bib)
        live_body_sha = body_text_sha256(snap["marked"])
        live_recnums = recnum_signature(snap["refs"])

        prev_snap = entry.get("live_snapshot") if isinstance(entry.get("live_snapshot"), dict) else {}
        le = entry.get("last_edit") if isinstance(entry.get("last_edit"), dict) else {}
        prev_refs = prev_snap.get("refs") if prev_snap.get("refs") is not None else (le.get("refs_after") or [])
        prev_body_sha = prev_snap.get("body_sha256") or le.get("body_sha256") or ""
        prev_recnums = prev_snap.get("recnums") or le.get("recnums_after") or recnum_signature(prev_refs)

        if prev_body_sha:
            same_body = (prev_body_sha == live_body_sha)
        elif le.get("after_text"):
            same_body = _legacy_text_matches_renumbered(le["after_text"], snap["plain"], prev_refs, snap["refs"])
        else:
            same_body = False

        same_recnums = bool(prev_recnums and live_recnums and set(prev_recnums) == set(live_recnums))

        prev_by_rec = {str(r.get("recnum")): r.get("num") for r in (prev_refs or []) if isinstance(r, dict) and r.get("recnum")}
        live_by_rec = {str(r.get("recnum")): r.get("num") for r in snap["refs"] if isinstance(r, dict) and r.get("recnum")}
        num_shifts = [
            {"recnum": rc, "old_num": prev_by_rec[rc], "new_num": live_by_rec[rc]}
            for rc in live_recnums
            if rc in prev_by_rec and prev_by_rec[rc] != live_by_rec[rc]
        ]

        if num_shifts and same_body and same_recnums:
            renumbered.append({"para_key": pk, "shifts": num_shifts})
            if le:
                le.setdefault("refs_after_at_edit", list(le.get("refs_after") or []))
                le["refs_after"] = snap["refs"]
                le["body_sha256"] = live_body_sha
                le["recnums_after"] = live_recnums
        elif le and same_body and not le.get("body_sha256"):
            le["body_sha256"] = live_body_sha
            le["recnums_after"] = live_recnums
        elif prev_body_sha and not same_body:
            la = entry.get("last_audit")
            if isinstance(la, dict) and not la.get("stale") and la.get("audited_body_sha256") != live_body_sha:
                la["stale"] = True
                la["stale_reason"] = f"检测到桌面 Word 正文变更（{now_iso()}）"
                la["stale_since"] = now_iso()
                if entry.get("pending_plan") is None:
                    entry["status"] = "applied_need_reaudit"
                body_changed.append({"para_key": pk})

        entry["live_snapshot"] = {
            "para_index": p_idx,
            "body_sha256": live_body_sha,
            "text_sha256": snap["text_sha256"],
            "recnums": live_recnums,
            "refs": snap["refs"],
            "reconciled_at": now_iso(),
        }

    if renumbered:
        parts = [
            f"{it['para_key']}(" + ",".join(f"{s['old_num']}->{s['new_num']}" for s in it["shifts"]) + ")"
            for it in renumbered
        ]
        _append_event(state, "reconcile_renumber", "ALL", "检测到 EndNote 更新重编号（正文未改，未误标过期）：" + "；".join(parts))

    state["last_reconciled_docx_sha256"] = docx_sha
    state["last_reconciled_mtime_ns"] = st.st_mtime_ns
    state["last_reconciled_size"] = st.st_size
    state["last_reconciled_at"] = now_iso()
    state["citation_index_summary"] = {
        "count": len(idx),
        "conflicts_count": len(conflicts),
        "inversions_count": len(inversions),
        "reconciled_at": state["last_reconciled_at"],
    }

    save_state(sync_dir, state)
    obs_note = render_dashboards(sync_dir, state, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project, no_obsidian=no_obsidian)
    return {
        "sync_dir": sync_dir,
        "docx_path": eff_docx,
        "docx_sha256": docx_sha,
        "skipped": False,
        "index_count": len(idx),
        "conflicts_count": len(conflicts),
        "inversions_count": len(inversions),
        "promoted_ready": promoted_ready,
        "demoted_waiting": demoted_waiting,
        "auto_archived": auto_archived,
        "renumbered": renumbered,
        "body_changed": body_changed,
        "orphans_cleaned": orphans_cleaned,
        "obsidian_note": obs_note,
    }


def _format_ref_brief(ref_item: dict) -> str:
    if not isinstance(ref_item, dict):
        return str(ref_item)
    num = ref_item.get("num") or ref_item.get("key") or "?"
    author = ref_item.get("author") or ""
    year = ref_item.get("year") or ""
    title = (ref_item.get("title") or "")[:45]
    return f"[{num}] {author} {year} {title}".strip()


def _build_dashboard_markdown(state: dict, sync_dir: str, user_notes: str) -> str:
    paras = state.get("paragraphs") or {}
    sorted_keys = [k for k in sorted(paras.keys(), key=_para_sort_key) if paras[k].get("status") != "superseded"]
    queue_items = list_queue(sync_dir)
    need_reaudit = [
        paras[k] for k in sorted_keys
        if paras[k].get("status") == "applied_need_reaudit"
        or (isinstance(paras[k].get("last_audit"), dict) and paras[k]["last_audit"].get("stale"))
    ]

    reconcile_line = ""
    if state.get("last_reconciled_at"):
        cis = state.get("citation_index_summary") or {}
        reconcile_line = (
            f"- **最近桌面稿对账**: {state.get('last_reconciled_at')} "
            f"（EndNote 索引 {cis.get('count', 0)} 条，冲突 {cis.get('conflicts_count', 0)}，倒挂 {cis.get('inversions_count', 0)}）"
        )

    lines = [
        "---",
        "type: manuscript-sync-hub",
        f"doc_slug: \"{state.get('doc_slug', '')}\"",
        f"docx_path: \"{state.get('docx_path', '')}\"",
        f"sync_dir: \"{sync_dir}\"",
        f"updated_at: \"{state.get('updated_at', now_iso())}\"",
        f"pending_count: {len(queue_items)}",
        f"need_reaudit_count: {len(need_reaudit)}",
        "---",
        "",
        f"# 改稿与引文联动总控台（{state.get('doc_slug', '')}）",
        "",
        f"- **基准文稿**: `{state.get('docx_path') or '未绑定'}`",
        f"- **机器台账**: `{sync_dir}`",
        f"- **最近同步**: {state.get('updated_at', '')}",
        *([reconcile_line] if reconcile_line else []),
        "",
        "## 一、待落盘队列（polish -> edit）",
        "",
    ]

    if not queue_items:
        lines.append("当前无待落盘改稿方案。")
    else:
        lines.append("| 段落 | 状态 | 入队时间 | 待新导入 EndNote | 摘要说明 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for it in queue_items:
            ni = it["need_import"]
            ni_str = "；".join(_format_ref_brief(x) for x in ni) if ni else "0 篇"
            lines.append(f"| {it['para_key']} | {_status_label(it['status'])} | {it['staged_at']} | {ni_str} | {it['summary'] or '-'} |")

        waiting = [it for it in queue_items if it["need_import"]]
        if waiting:
            lines.extend(["", "### 红牌清单：待在 Word / EndNote 导入的文献", ""])
            for it in waiting:
                lines.append(f"**{it['para_key']}**")
                for ref in it["need_import"]:
                    full = ref.get("citation_full") or ref.get("title") or ""
                    doi = ref.get("doi") or "-"
                    lines.append(f"- `{ref.get('key') or 'NEW'}` | {ref.get('author', '')} ({ref.get('year', '')}) | {ref.get('title', '')} | DOI: `{doi}`")
                    if full and full != ref.get("title"):
                        lines.append(f"  - 完整题录: {full}")

    lines.extend(["", "## 二、刚改待复核清单（edit -> ref-audit）", ""])
    if not need_reaudit:
        lines.append("当前无因 Word 改稿而过期或待复核的段落。")
    else:
        for entry in need_reaudit:
            pk = entry.get("para_key", "")
            le = entry.get("last_edit") or {}
            la = entry.get("last_audit") or {}
            lines.append(f"### {pk}（落盘于 {le.get('timestamp', '-')}）")
            lines.append(f"- **改前备份**: `{le.get('backup_path') or '-'}`")
            added = le.get("refs_added") or []
            removed = le.get("refs_removed") or []
            lines.append(f"- **引文变动**: 新增 {len(added)} 篇（{'；'.join(_format_ref_brief(r) for r in added) or '无'}）；移出 {len(removed)} 篇（{'；'.join(_format_ref_brief(r) for r in removed) or '无'}）")
            remaps = le.get("fingerprint_remaps") or []
            if remaps:
                lines.append("- **指纹对号**: " + "；".join(f"`{m.get('plan_token')}` -> `[{m.get('resolved_num')}]`" for m in remaps))
            changes = le.get("changes") or []
            if changes:
                lines.append("- **逐处改写明细**:")
                for idx_c, ch in enumerate(changes[:8], 1):
                    lines.append(f"  {idx_c}. 原: `{(ch.get('old') or '')[:140]}`")
                    lines.append(f"     新: `{(ch.get('new') or '')[:140]}`")
            if la.get("report_path"):
                lines.append(f"- **旧核验报告（已标过期）**: `{la.get('report_path')}`")
            lines.append("")

    lines.extend(["", "## 三、全稿段落联动状态总表", "", "| 段落 | 当前状态 | 当前引文编号 | 最近 polish | 最近 edit | 最近 ref-audit |", "| :--- | :--- | :--- | :--- | :--- | :--- |"])
    if not sorted_keys:
        lines.append("| - | 暂无记录 | - | - | - | - |")
    else:
        for pk in sorted_keys:
            e = paras[pk]
            live_refs = ((e.get("live_snapshot") or {}).get("refs")) or ((e.get("last_edit") or {}).get("refs_after")) or []
            ref_nums_str = ", ".join(str(r.get("num")) for r in live_refs if isinstance(r, dict) and r.get("num") is not None) or "-"
            lp = (e.get("last_polish") or {}).get("timestamp", "-")
            le = (e.get("last_edit") or {}).get("timestamp", "-")
            la_obj = e.get("last_audit") or {}
            la = la_obj.get("timestamp", "-")
            if la_obj.get("stale"):
                la = f"{la}（已过期）"
            lines.append(f"| {pk} | {_status_label(e.get('status', ''))} | {ref_nums_str} | {lp} | {le} | {la} |")

    lines.extend(["", "## 四、近期联动流水（最新 25 条）", ""])
    events = list(reversed((state.get("events") or [])[-25:]))
    if not events:
        lines.append("暂无流水。")
    else:
        for ev in events:
            lines.append(f"- `{ev.get('timestamp', '')}` [{ev.get('kind', '')}] **{ev.get('para_key', '')}**: {ev.get('summary', '')}")

    lines.extend(["", "## 五、人工备忘区", "", USER_NOTES_START, user_notes, USER_NOTES_END, ""])
    return "\n".join(lines)


def render_dashboards(
    sync_dir: str,
    state: dict | None = None,
    obsidian_vault: str | None = None,
    obsidian_project: str | None = None,
    no_obsidian: bool = False,
) -> str:
    """Render local HISTORY.md and (when available) Obsidian Figures-Manuscript dashboard."""
    sync_dir = assert_safe_target(sync_dir)
    if state is None:
        state = load_state(sync_dir, obsidian_vault=obsidian_vault, obsidian_project=obsidian_project)

    local_hist = os.path.join(sync_dir, "HISTORY.md")
    local_notes = _extract_user_notes(Path(local_hist).read_text(encoding="utf-8")) if os.path.isfile(local_hist) else _extract_user_notes("")
    _atomic_write_text(local_hist, _build_dashboard_markdown(state, sync_dir, local_notes))

    if no_obsidian:
        return ""

    vault_dir = obsidian_vault or state.get("obsidian_vault") or DEFAULT_OBSIDIAN_VAULT
    if not vault_dir or not os.path.isdir(vault_dir):
        return ""
    vault_dir = assert_safe_target(vault_dir)
    proj = obsidian_project or state.get("obsidian_project") or _detect_obsidian_project(state.get("doc_slug") or "manuscript")
    obs_note = assert_safe_target(os.path.join(vault_dir, proj, DASHBOARD_FILENAME))

    obs_notes = _extract_user_notes(Path(obs_note).read_text(encoding="utf-8")) if os.path.isfile(obs_note) else _extract_user_notes("")
    _atomic_write_text(obs_note, _build_dashboard_markdown(state, sync_dir, obs_notes))
    if state.get("obsidian_note") != obs_note:
        state["obsidian_note"] = obs_note
        _atomic_write_json(os.path.join(sync_dir, "state.json"), state)
    return obs_note


def print_status(sync_dir: str | None, para_filter: str | None = None, as_json: bool = False) -> int:
    if not sync_dir or not os.path.isdir(sync_dir) or not os.path.isfile(os.path.join(sync_dir, "state.json")):
        if as_json:
            print(json.dumps({"has_ledger": False}, ensure_ascii=False))
        else:
            print("[联动台账] 当前工作区尚未初始化 _manuscript_sync 记录。")
        return 0

    state = load_state(sync_dir)
    if para_filter:
        pk = normalize_para_key(para_filter)
        ctx = get_para_sync_context(sync_dir, pk)
        if as_json:
            print(json.dumps(ctx, ensure_ascii=False, indent=2))
            return 0
        print(f"[联动状态] {pk} | 状态={_status_label(ctx.get('status', ''))} | 建议模式={ctx.get('recommended_mode')}")
        if ctx.get("last_edit"):
            le = ctx["last_edit"]
            print(f"  最近edit: {le.get('timestamp')} | 改 {len(le.get('changes') or [])} 处 | 新增引文 {len(le.get('refs_added') or [])} | 移出 {len(le.get('refs_removed') or [])}")
        if ctx.get("last_audit"):
            la = ctx["last_audit"]
            print(f"  最近核验: {la.get('timestamp')} | stale={la.get('stale')} | {la.get('report_path')}")
        return 0

    queue_items = list_queue(sync_dir)
    paras = state.get("paragraphs") or {}
    stale_keys = [k for k in sorted(paras, key=_para_sort_key) if paras[k].get("status") == "applied_need_reaudit" or (isinstance(paras[k].get("last_audit"), dict) and paras[k]["last_audit"].get("stale"))]
    if as_json:
        print(json.dumps({"has_ledger": True, "sync_dir": sync_dir, "queue": queue_items, "need_reaudit": stale_keys, "state": state}, ensure_ascii=False, indent=2))
        return 0

    print(f"[联动台账] {state.get('doc_slug')} | 更新={state.get('updated_at')}")
    print(f"  台账目录: {sync_dir}")
    if state.get("obsidian_note"):
        print(f"  Obsidian: {state.get('obsidian_note')}")
    print(f"  待落盘方案: {len(queue_items)} 份 | 刚改待复核: {len(stale_keys)} 段 | 已登记段落: {len(paras)}")
    for it in queue_items[:8]:
        print(f"  [队列] {it['para_key']} -> {_status_label(it['status'])} (待导入 {len(it['need_import'])} 篇) {it['summary'][:40]}")
    for pk in stale_keys[:8]:
        le = paras[pk].get("last_edit") or {}
        print(f"  [待复核] {pk} <- edit于 {le.get('timestamp', '-')} (新增 {len(le.get('refs_added') or [])} / 移出 {len(le.get('refs_removed') or [])})")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Shared tri-skill manuscript sync bus")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_stat = sub.add_parser("status", help="Show concise sync ledger status")
    p_stat.add_argument("--docx", default=None)
    p_stat.add_argument("--sync-dir", default=None)
    p_stat.add_argument("--para", default=None)
    p_stat.add_argument("--json", action="store_true")

    p_q = sub.add_parser("queue", help="List queued pending revision plans")
    p_q.add_argument("--docx", default=None)
    p_q.add_argument("--sync-dir", default=None)
    p_q.add_argument("--json", action="store_true")

    p_st = sub.add_parser("stage-plan", help="Stage a plan.json into pending_plans/")
    p_st.add_argument("plan_path")
    p_st.add_argument("--docx", default=None)
    p_st.add_argument("--sync-dir", default=None)
    p_st.add_argument("--mode", default="")
    p_st.add_argument("--summary", default="")
    p_st.add_argument("--draft", action="store_true")
    p_st.add_argument("--obsidian-vault", default=None)
    p_st.add_argument("--obsidian-project", default=None)
    p_st.add_argument("--no-obsidian", action="store_true")

    p_au = sub.add_parser("record-audit", help="Record completed ref-audit and clear stale flag")
    p_au.add_argument("--para", required=True)
    p_au.add_argument("--report", required=True)
    p_au.add_argument("--docx", default=None)
    p_au.add_argument("--sync-dir", default=None)
    p_au.add_argument("--scope", choices=("full", "incremental"), default="full")
    p_au.add_argument("--summary", default="")
    p_au.add_argument("--obsidian-vault", default=None)
    p_au.add_argument("--obsidian-project", default=None)
    p_au.add_argument("--no-obsidian", action="store_true")

    p_rd = sub.add_parser("render", help="Regenerate HISTORY.md and Obsidian dashboard")
    p_rd.add_argument("--docx", default=None)
    p_rd.add_argument("--sync-dir", default=None)
    p_rd.add_argument("--obsidian-vault", default=None)
    p_rd.add_argument("--obsidian-project", default=None)
    p_rd.add_argument("--no-obsidian", action="store_true")

    p_rc = sub.add_parser("reconcile", help="Read-only reconcile against desktop .docx EndNote XML")
    p_rc.add_argument("--docx", default=None)
    p_rc.add_argument("--sync-dir", default=None)
    p_rc.add_argument("--force", action="store_true")
    p_rc.add_argument("--json", action="store_true")
    p_rc.add_argument("--obsidian-vault", default=None)
    p_rc.add_argument("--obsidian-project", default=None)
    p_rc.add_argument("--no-obsidian", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "status":
        sdir = resolve_sync_dir(args.docx, args.sync_dir)
        return print_status(sdir, para_filter=args.para, as_json=args.json)

    if args.cmd == "queue":
        sdir = resolve_sync_dir(args.docx, args.sync_dir)
        if not sdir:
            print("[队列] 暂无 _manuscript_sync 台账。")
            return 0
        items = list_queue(sdir)
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        print(f"[待落盘队列] 共 {len(items)} 份 ({sdir})")
        for it in items:
            print(f"  {it['para_key']:<8} | {_status_label(it['status']):<18} | 待导入 {len(it['need_import'])} | {it['summary'][:50]}")
        return 0

    if args.cmd == "stage-plan":
        plan_obj = json.loads(Path(args.plan_path).read_text(encoding="utf-8"))
        eff_docx = args.docx or plan_obj.get("docx")
        sdir = resolve_sync_dir(eff_docx, args.sync_dir)
        if not sdir:
            raise SystemExit("ERROR: Provide --docx, plan.docx, or --sync-dir to initialize ledger")
        res = stage_plan(
            sdir,
            plan_obj,
            docx_path=eff_docx,
            mode_label=args.mode,
            summary=args.summary,
            draft=args.draft,
            obsidian_vault=args.obsidian_vault,
            obsidian_project=args.obsidian_project,
            no_obsidian=args.no_obsidian,
        )
        print(f"[入队成功] {res['para_key']} | 状态={res['status']} | {res['plan_file']}")
        if res.get("obsidian_note"):
            print(f"[Obsidian看板] {res['obsidian_note']}")
        return 0

    if args.cmd == "record-audit":
        sdir = resolve_sync_dir(args.docx, args.sync_dir)
        if not sdir:
            raise SystemExit("ERROR: Could not locate _manuscript_sync directory; pass --docx or --sync-dir")
        res = record_audit(
            sdir,
            args.para,
            args.report,
            scope=args.scope,
            summary=args.summary,
            docx_path=args.docx,
            obsidian_vault=args.obsidian_vault,
            obsidian_project=args.obsidian_project,
            no_obsidian=args.no_obsidian,
        )
        print(f"[核验入账] {res['para_key']} | 状态={res['status']} | scope={args.scope}")
        if res.get("obsidian_note"):
            print(f"[Obsidian看板] {res['obsidian_note']}")
        return 0

    if args.cmd == "render":
        sdir = resolve_sync_dir(args.docx, args.sync_dir)
        if not sdir:
            raise SystemExit("ERROR: Could not locate _manuscript_sync directory")
        obs = render_dashboards(sdir, obsidian_vault=args.obsidian_vault, obsidian_project=args.obsidian_project, no_obsidian=args.no_obsidian)
        print(f"[看板刷新] {os.path.join(sdir, 'HISTORY.md')}")
        if obs:
            print(f"[Obsidian看板] {obs}")
        return 0

    if args.cmd == "reconcile":
        sdir = resolve_sync_dir(args.docx, args.sync_dir)
        if not sdir:
            raise SystemExit("ERROR: Could not locate _manuscript_sync directory")
        res = reconcile_with_docx(
            sdir,
            docx_path=args.docx,
            obsidian_vault=args.obsidian_vault,
            obsidian_project=args.obsidian_project,
            no_obsidian=args.no_obsidian,
            force=args.force,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if res.get("skipped"):
            print(f"[对账跳过] {res.get('reason')} ({res.get('docx_path')})")
            return 0
        print(
            f"[对账完成] 索引={res.get('index_count', 0)} 冲突={res.get('conflicts_count', 0)} 倒挂={res.get('inversions_count', 0)} | "
            f"转绿={len(res['promoted_ready'])} 自动归档={len(res['auto_archived'])} 重编号={len(res['renumbered'])} 正文改={len(res['body_changed'])}"
        )
        if res.get("obsidian_note"):
            print(f"[Obsidian看板] {res['obsidian_note']}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
