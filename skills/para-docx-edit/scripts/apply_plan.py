# -*- coding: utf-8 -*-
"""Apply a single- or multi-paragraph revision plan to a .docx without breaking EndNote fields.

Usage:
    python apply_plan.py plan.json                         # dry run, prints what would change
    python apply_plan.py plan.json --write                 # backup to workspace -> edit -> verify -> overwrite
    python apply_plan.py plan.json --write --out copy.docx # optional: write to a separate copy
    python apply_plan.py plan.json --index                 # dump number -> record table only
    python apply_plan.py --queue [--docx path]             # inspect queued plans from polish
    python apply_plan.py --apply-queue all [--write]       # dry-run or apply queued plans

Exit codes:
    0 ok
    2 unresolved or invalid citation (E_CITE)
    3 anchor error (E_ANCHOR)
    4 file locked (E_LOCK)
    5 bad plan / field / pair / hazard / zip verification failure
    6 backup directory invalid or on Desktop when editing Desktop target (E_BACKUP)
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import docx as docx_mod

import cite_docx as C
import manuscript_sync as S

EXIT_CODES = {
    "E_CITE": 2,
    "E_ANCHOR": 3,
    "E_LOCK": 4,
    "E_BACKUP": 6,
}


def field_count(doc):
    return doc.element.xml.count('w:fldCharType="separate"')


def describe(rec):
    return "rec %s %s %s" % (rec["recnum"], rec["author"], rec["year"])


def dump_index(idx, bib):
    print("[编号索引] 共 %d 条" % len(idx))
    for n in sorted(idx):
        rec = idx[n]
        title = (rec["title"] or "")[:60]
        print("  %3d  %-14s %s  %s" % (n, describe(rec), "", title))


def _is_mixed_rpr(para):
    try:
        toks = C.tokenize(para)
        _, _, _, body_toks = C._extract_serial(toks)
        rprs = {str(t["rPr"].xml) for t in body_toks if t["kind"] == "text" and t["rPr"] is not None}
        return len(rprs) > 1
    except Exception:
        return False


def _extract_edits(plan):
    has_edits = "edits" in plan
    has_single = any(k in plan for k in ("anchor", "replace", "pairs"))
    if has_edits and has_single:
        raise C.PlanError("E_PLAN", "plan 不能同时包含 edits 与单段 anchor/replace/pairs")
    if has_edits:
        edits = plan["edits"]
        if not isinstance(edits, list) or not edits:
            raise C.PlanError("E_PLAN", "edits 必须是非空数组")
        out = []
        for item in edits:
            merged = dict(item)
            for k in ("allow_unnumbered", "allow_hazards", "ref_fingerprints", "refs"):
                if k not in merged and k in plan:
                    merged[k] = plan[k]
            out.append(merged)
        return out
    if "anchor" not in plan:
        raise C.PlanError("E_PLAN", "plan 缺少 anchor 或 edits")
    return [plan]


def _fail(exc, idx=None, bib=None):
    print("[停止] %s  %s" % (exc.code, exc))
    for line in exc.detail:
        print("      ", line)
    if exc.code == "E_CITE" and idx is not None and bib is not None:
        print("\n[稿内现有编号]")
        dump_index(idx, bib)
    return EXIT_CODES.get(exc.code, 5)


def _select_queue_items(items, selector):
    raw = (selector or "all").strip()
    if raw.lower() == "all":
        selected = [it for it in items if it["status"] != "draft"]
        if not selected and items:
            raise C.PlanError("E_PLAN", "队列里只有草稿（draft）方案，如需强制合并请显式指定段号")
        return selected

    wanted = {S.normalize_para_key(tok) for tok in raw.split(",") if tok.strip()}
    by_key = {it["para_key"]: it for it in items}
    missing = [k for k in sorted(wanted) if k not in by_key]
    if missing:
        raise C.PlanError("E_ANCHOR", "队列中找不到指定段落：%s" % ", ".join(missing))
    return [it for it in items if it["para_key"] in wanted]


def _load_queue_plan(args):
    sync_dir = S.resolve_sync_dir(args.docx, args.sync_dir)
    if not sync_dir:
        raise C.PlanError("E_PLAN", "当前工作区尚未建立 _manuscript_sync 台账，请先在 polish 封箱导出或传入 --sync-dir")
    items = S.list_queue(sync_dir)
    if not items:
        raise C.PlanError("E_PLAN", "待落盘队列为空：%s" % os.path.join(sync_dir, "pending_plans"))
    selected = _select_queue_items(items, args.apply_queue)
    state = S.load_state(sync_dir, args.docx)
    target_docx = args.docx or next((it["plan"].get("docx") for it in selected if it["plan"].get("docx")), None) or state.get("docx_path")
    if not target_docx:
        raise C.PlanError("E_PLAN", "队列方案未绑定 docx 路径，请传入 --docx <path>")

    edits = []
    for it in selected:
        ed = dict(it["plan"])
        ed["_consumed_plan_path"] = it["path"]
        edits.append(ed)
    plan = {"docx": target_docx, "edits": edits}
    return plan, sync_dir


def _handle_queue_listing(args):
    try:
        sync_dir = S.resolve_sync_dir(args.docx, args.sync_dir)
    except ValueError as exc:
        print("[停止] %s" % exc)
        return 5
    if not sync_dir:
        print("[队列] 当前工作区未找到 _manuscript_sync 台账。")
        return 0
    items = S.list_queue(sync_dir)
    print("[待落盘队列] %s | 共 %d 份" % (sync_dir, len(items)))
    if not items:
        print("  （当前为空）")
        return 0
    for it in items:
        print("  - %-8s | 状态=%-22s | 待导入=%d | %s" % (it["para_key"], it["status"], len(it["need_import"]), it["summary"] or "-"))
        for ref in it["need_import"]:
            print("      [待导入 EndNote] %s | %s (%s) | %s" % (ref.get("key") or "NEW", ref.get("author") or "?", ref.get("year") or "?", (ref.get("title") or "")[:65]))
    print("\n[下一步] 预演全队列：python apply_plan.py --apply-queue all")
    return 0


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="EndNote-field-safe docx revision plan applier")
    parser.add_argument("plan_path", nargs="?", help="Path to plan.json")
    parser.add_argument("--write", action="store_true", help="Write changes to disk")
    parser.add_argument("--index", action="store_true", help="Dump citation number -> record index only")
    parser.add_argument("--out", help="Optional: write modified document to a separate output path")
    parser.add_argument("--backup-dir", help="Override workspace backup directory")
    parser.add_argument("--allow-hazards", action="store_true", help="Allow writing paragraphs with comments/bookmarks/breaks")
    parser.add_argument("--queue", action="store_true", help="List queued revision plans from _manuscript_sync")
    parser.add_argument("--apply-queue", nargs="?", const="all", default=None, help="Load queued plans ('all' or comma-separated para keys)")
    parser.add_argument("--docx", help="Optional .docx path override for --queue / --apply-queue")
    parser.add_argument("--sync-dir", help="Override _manuscript_sync/<doc_slug> directory")
    parser.add_argument("--no-sync", action="store_true", help="Do not update _manuscript_sync ledger after --write")
    parser.add_argument("--obsidian-vault", help="Override Obsidian Figures-Manuscript vault path")
    parser.add_argument("--obsidian-project", help="Override Obsidian subfolder name")
    parser.add_argument("--no-obsidian", action="store_true", help="Do not mirror dashboard into Obsidian vault")
    args = parser.parse_args(argv[1:])

    if args.queue:
        return _handle_queue_listing(args)

    if args.apply_queue is not None and args.plan_path:
        print("[停止] E_PLAN  不能同时传入 plan.json 与 --apply-queue")
        return 5

    explicit_sync_dir = None
    if args.apply_queue is not None:
        try:
            plan, explicit_sync_dir = _load_queue_plan(args)
        except (C.PlanError, ValueError) as exc:
            if isinstance(exc, C.PlanError):
                return _fail(exc)
            print("[停止] %s" % exc)
            return 5
    elif args.plan_path:
        with open(args.plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
        if args.docx:
            plan["docx"] = args.docx
    else:
        parser.print_help()
        return 5

    src_path = plan["docx"]
    doc = docx_mod.Document(src_path)
    idx, bib, conflicts = C.number_index(doc)

    if args.index:
        dump_index(idx, bib)
        if conflicts:
            print("[索引冲突] %d 条" % len(conflicts))
            for row in conflicts[:20]:
                print("  ", row)
        return 0

    try:
        edits = _extract_edits(plan)
    except C.PlanError as exc:
        return _fail(exc)

    before = C.stats(doc)
    before_fields = field_count(doc)

    edit_reports = []
    all_focus = set()
    touched_indices = set()
    blocked_hazards = []

    for step_no, edit in enumerate(edits, 1):
        try:
            _, pre_para = C.locate(doc, edit["anchor"])
            mixed = _is_mixed_rpr(pre_para)
            before_snap = C.snapshot_paragraph(pre_para, idx, bib)
            resolved_edit, remaps, dup_warnings = C.resolve_plan_fingerprints(edit, idx, bib)
            index, para, hazards = C.apply_plan(doc, resolved_edit, idx, bib)
            after_snap = C.snapshot_paragraph(para, idx, bib)
        except C.PlanError as exc:
            return _fail(exc, idx, bib)

        touched_indices.add(index)
        dropped = list(getattr(C.to_marked, "dropped", []))
        reordered = list(getattr(C.build_tokens, "reordered", []))
        normalized = list(getattr(C.build_tokens, "normalized", []))
        focus = sorted(
            {
                n
                for tok in C.tokenize(para)
                if tok["kind"] == "cite"
                for n in C.expand_numbers(tok["display"], strict=False)
            }
        )
        all_focus.update(focus)
        if hazards and not (args.allow_hazards or edit.get("allow_hazards")):
            blocked_hazards.append((index, hazards))

        before_nums = {r["num"]: r for r in before_snap["refs"]}
        after_nums = {r["num"]: r for r in after_snap["refs"]}
        refs_added = [after_nums[n] for n in sorted(after_nums) if n not in before_nums]
        refs_removed = [before_nums[n] for n in sorted(before_nums) if n not in after_nums]
        changes, changed_sentences = C.compute_sentence_diff(
            before_snap["marked"],
            after_snap["marked"],
            pairs=resolved_edit.get("pairs"),
        )
        try:
            para_key = S.normalize_para_key(edit["anchor"])
        except Exception:
            para_key = "idx_%d" % index

        consumed_plan_path = edit.get("_consumed_plan_path")
        if not consumed_plan_path and args.plan_path:
            consumed_plan_path = os.path.abspath(args.plan_path)

        edit_reports.append(
            {
                "step": step_no,
                "index": index,
                "para_key": para_key,
                "anchor": edit["anchor"],
                "para": para,
                "hazards": hazards,
                "mixed": mixed,
                "dropped": dropped,
                "reordered": reordered,
                "normalized": normalized,
                "remaps": remaps,
                "dup_warnings": dup_warnings,
                "focus": focus,
                "mode": "replace" if edit.get("replace") is not None else "pairs",
                "before_snap": before_snap,
                "after_snap": after_snap,
                "refs_added": refs_added,
                "refs_removed": refs_removed,
                "changes": changes,
                "changed_sentences": changed_sentences,
                "consumed_plan_path": consumed_plan_path,
            }
        )

    bad = [b for b in C.check_payloads(doc) if b[0] in touched_indices]
    if bad:
        print("[致命] 目标段引用域负载不完整：%s" % bad)
        print("       写盘会造出 EndNote 解析不了的域，已停止。")
        return 5

    after = C.stats(doc)
    after_fields = field_count(doc)
    _, inversions, positions = C.numbering_audit(doc, sorted(all_focus))

    for rep in edit_reports:
        para = rep["para"]
        if len(edit_reports) > 1:
            print("=== [编辑 %d/%d] ===" % (rep["step"], len(edit_reports)))
        print("[锚点] index=%d (%s)" % (rep["index"], rep["para_key"]))
        print("[改后文本]")
        print(para.text)
        print()
        print("[引用挂点]")
        for tok in C.tokenize(para):
            if tok["kind"] == "cite":
                print("  %-8s -> %s" % (tok["display"], " + ".join(describe(c) for c in tok["cites"])))
        for rm in rep["remaps"]:
            print("  [自动对号] %s -> [%d] (%s %s: %s)" % (rm["plan_token"], rm["resolved_num"], rm.get("author") or "?", rm.get("year") or "?", (rm.get("title") or "")[:45]))
        for dw in rep["dup_warnings"]:
            print("  [重复指纹提醒] %s" % dw)
        for ins in rep["dropped"]:
            print("  [清理空域] %s" % ins)
        for old, new in rep["reordered"]:
            print("  [组内升序重排] %s -> %s" % (old, new))
        for old, new in rep["normalized"]:
            if (old, new) not in rep["reordered"]:
                print("  [标记规范化] %s -> %s" % (old, new))
        if rep["hazards"]:
            hz_str = ", ".join("%s×%d" % (k, v) for k, v in sorted(rep["hazards"].items()))
            print("  [结构风险] 目标段含 %s；重发正文 run 可能移动或丢失这些锚点" % hz_str)
        if rep["mixed"]:
            if rep["mode"] == "pairs":
                print("  [提醒] 该段落存在多种字符格式；pairs 模式保留未改动文本原格式，替换片段按正文基准格式及内联标签重建")
            else:
                print("  [提醒] 该段落存在多种字符格式；replace 模式将按正文基准格式及内联标签（<i>/<b>/<sup>/<sub>）重建")
        print()

    focus_list = sorted(all_focus)
    print(
        "[统计] 段 %d→%d | 域 %d→%d | 上标 run %d→%d | 字符 %d→%d"
        % (
            before["paras"],
            after["paras"],
            before_fields,
            after_fields,
            before["sup"],
            after["sup"],
            before["chars"],
            after["chars"],
        )
    )
    print("[编号] 本次涉及 %s；全文首现位次 %s" % (focus_list, [positions.get(n) for n in focus_list]))
    if inversions:
        print("[编号倒挂] %d 处（按约定不自动重编，需你决定）" % len(inversions))
        for a, b in inversions[:10]:
            print("   %d 出现在 %d 之前" % (a, b))
    else:
        print("[编号] 本次涉及范围内部升序正常")
    if conflicts:
        rel = [r for r in conflicts if isinstance(r[1], int) and r[1] in all_focus]
        print("[索引冲突] 全表 %d 条；与本次相关 %d 条" % (len(conflicts), len(rel)))
        for row in (rel or conflicts)[:8]:
            print("   ", row)

    out_path = args.out or plan.get("out")
    backup_dir = args.backup_dir or plan.get("backup_dir")
    target_preview = os.path.abspath(out_path or src_path)
    print("[目标路径] %s" % target_preview)
    if os.path.exists(target_preview):
        try:
            bdir_preview = C.resolve_backup_dir(target_preview, backup_dir)
            if C.is_desktop_path(target_preview) and C.is_desktop_path(bdir_preview):
                print("[警告] E_BACKUP 桌面原位改写时，改前备份必须保存到非桌面工作区目录：%s（--write 时将拦截）" % bdir_preview)
            else:
                print("[改前备份目录] %s" % bdir_preview)
        except C.PlanError as exc:
            print("[警告] %s %s（--write 时将拦截）" % (exc.code, exc))
    else:
        print("[改前备份目录] （新建输出副本，无需改前备份）")

    if not args.write:
        print("\n[dry-run] 未改动磁盘文件。确认无误后加 --write 落盘。")
        return 0

    if blocked_hazards:
        details = ["index %d: %s" % (idx_i, ", ".join("%s×%d" % kv for kv in sorted(hz.items()))) for idx_i, hz in blocked_hazards]
        return _fail(
            C.PlanError(
                "E_HAZARD",
                "目标段含批注/书签/换行等结构锚点，已阻止写盘；确认后可加 --allow-hazards 放行",
                details,
            )
        )

    try:
        written_path, backup = C.write_out(
            doc,
            src_path,
            out_path=out_path,
            backup_dir=backup_dir,
        )
    except C.PlanError as exc:
        return _fail(exc)

    check = docx_mod.Document(written_path)
    bad_post = [b for b in C.check_payloads(check) if b[0] in touched_indices]
    if bad_post:
        print("[致命] 写盘后负载校验失败：%s" % bad_post)
        return 5
    post = C.stats(check)
    post_fields = field_count(check)
    ok = (
        post["paras"] == after["paras"]
        and post["chars"] == after["chars"]
        and post_fields == after_fields
        and post["sup"] == after["sup"]
        and not bad_post
    )
    print("\n[写盘] %s" % written_path)
    print("[备份] %s" % (backup if backup else "（新输出副本，未覆写原文件）"))
    print(
        "[复检] 段落 %d | 字符 %d | 域 %d | 上标 run %d | %s"
        % (post["paras"], post["chars"], post_fields, post["sup"], "一致" if ok else "不一致，请回滚")
    )

    if ok and not args.no_sync:
        target_is_temp = C.is_temp_path(written_path)
        if not target_is_temp or args.sync_dir or explicit_sync_dir:
            try:
                eff_sync_dir = explicit_sync_dir or S.resolve_sync_dir(written_path, args.sync_dir)
                if eff_sync_dir:
                    obs_note = ""
                    for rep in edit_reports:
                        res_sync = S.record_edit(
                            eff_sync_dir,
                            {
                                "para_key": rep["para_key"],
                                "para_index": rep["index"],
                                "anchor": rep["anchor"],
                                "backup_path": backup or "",
                                "mode": rep["mode"],
                                "changes": rep["changes"],
                                "before_text": rep["before_snap"]["plain"],
                                "after_text": rep["after_snap"]["plain"],
                                "marked_after": rep["after_snap"]["marked"],
                                "text_sha256": rep["after_snap"]["text_sha256"],
                                "body_sha256": S.body_text_sha256(rep["after_snap"]["marked"]),
                                "recnums_after": S.recnum_signature(rep["after_snap"]["refs"]),
                                "refs_before": rep["before_snap"]["refs"],
                                "refs_after": rep["after_snap"]["refs"],
                                "refs_added": rep["refs_added"],
                                "refs_removed": rep["refs_removed"],
                                "fingerprint_remaps": rep["remaps"],
                                "changed_sentences": rep["changed_sentences"],
                            },
                            docx_path=written_path,
                            consumed_plan_path=rep["consumed_plan_path"],
                            obsidian_vault=args.obsidian_vault,
                            obsidian_project=args.obsidian_project,
                            no_obsidian=args.no_obsidian,
                        )
                        obs_note = res_sync.get("obsidian_note") or obs_note
                    print("[联动记账] %s" % os.path.join(eff_sync_dir, "state.json"))
                    if obs_note:
                        print("[Obsidian看板] %s" % obs_note)
            except Exception as exc:
                print("[联动记账警告] 已完成 docx 写盘，但更新台账失败：%s" % exc)

    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main(sys.argv))
