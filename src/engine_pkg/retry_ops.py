# -*- coding: utf-8 -*-
"""批次内补导主流程（原地升格，不新建批次、不删整批）。"""

import argparse
import contextlib
import csv
import ctypes
import datetime as dt
import glob
import io
import json
import os
import re
import shutil
import sys
import traceback

import export_list as el
import chatrecord as cr
import report_html
import report_md
import sender_archive as sa
from common import core_dir, DEFAULT_KINDS, VERSION, ensure_vendor

from engine_pkg.base import _facade


def retry_missing(batch_path, root=None, image_key=None,
                  on_progress=None, on_event=None):
    """对同一批次里未取到原件的图片/视频再导一次，不新建批次。

    中途失败不会 shutil.rmtree 整个批次。仍未取到则保留原文件，
    不重写一份相同缩略图。升格为完整时写入发送人文件夹并去掉 _缩略。
    """
    def say(msg):
        if on_progress:
            try:
                on_progress(msg)
            except Exception:
                pass

    def emit(kind, **kw):
        if on_event:
            try:
                on_event({"type": kind, **kw})
            except Exception:
                pass

    if not batch_path or not str(batch_path).strip():
        raise _facade().EngineError("请指定要补导的批次目录")
    out = os.path.abspath(str(batch_path).strip())
    if not os.path.isdir(out):
        raise _facade().EngineError(f"找不到批次目录：{os.path.basename(out)}")

    st = _facade().read_retry_state(out)
    if not st.get("from") or not st.get("to"):
        raise _facade().EngineError("找不到补导状态，请先用本程序完成一次导出")

    a, b, query_to = _facade()._range(st["from"], st["to"])
    include_tl = bool(st.get("include_text_links"))
    ks = _facade()._kinds(st.get("kinds") or None)
    rows = _facade().read_batch_rows(out)
    if not rows:
        raise _facade().EngineError("批次里没有导出记录，无法补导")

    pending_rows = [
        r for r in rows
        if (r.get("状态") or "") != "完整"
        and (r.get("类型") or "") in ("image", "video")
    ]
    if not pending_rows:
        items, failed_items, by_kind = _facade()._items_from_report(rows)
        written = sum(1 for r in rows if (r.get("输出路径") or "").strip())
        counts = {}
        for r in rows:
            s = r.get("状态") or ""
            if s:
                counts[s] = counts.get(s, 0) + 1
        say("没有需要补导的条目")
        emit("phase", name="done", message="没有需要补导的条目")
        rep_md = _facade().report_md.report_md_path(out)
        return {
            "ok": True,
            "retried": True,
            "from": a.isoformat(),
            "to": b.isoformat(),
            "range_inclusive": True,
            "kinds": sorted(ks),
            "batch": os.path.basename(out),
            "batch_path": out,
            "report": rep_md,
            "total": len(rows),
            "written": written,
            "counts": counts,
            "by_kind": by_kind,
            "failed_count": len(failed_items),
            "failed_items": failed_items,
            "upgraded": 0,
            "still_missing": 0,
            "warning": "",
            "include_text_links": include_tl,
            "list": "",
            "report_md": rep_md,
            "state": os.path.join(out, _facade().RETRY_STATE),
            "census": {},
        }

    emit("phase", name="index", message="正在读取收藏库")
    say("正在读取收藏库…")
    fe = _facade()._setup(root, image_key)

    want_lids = set()
    row_by_lid = {}
    for r in pending_rows:
        try:
            lid = int(r.get("local_id") or 0)
        except (TypeError, ValueError):
            lid = 0
        if lid:
            want_lids.add(lid)
            row_by_lid[lid] = r

    with contextlib.redirect_stdout(io.StringIO()):
        queried = fe.query(a.isoformat(), query_to, ks)
    targets = [r for r in queried if r.get("lid") in want_lids]
    by_lid = {r["lid"]: r for r in targets}
    total_hint = len(pending_rows)

    emit("phase", name="export", message="正在补导未取到的原件", total=total_hint)
    say("正在补导未取到的原件…")

    want_sizes = ({r["size"] for r in targets if r.get("size")}
                  | {r["thumb_size"] for r in targets if r.get("thumb_size")})
    # 聊天记录子项不靠 fe.query 取（一个 lid 对应整包，query 只给包级别的字段），
    # 它们的体积/ md5 就在报告行里，这里补进索引想找的体积集合。
    for rec in pending_rows:
        if str(rec.get("所属收藏") or "").strip():
            try:
                sz = int(rec.get("体积") or 0)
            except (TypeError, ValueError):
                sz = 0
            if sz:
                want_sizes.add(sz)
    with contextlib.redirect_stdout(io.StringIO()):
        idx = fe.build_size_index()
        pidx = fe.build_plain_index(want_sizes)
        hidx = fe.build_head_index(fe.KEY)

    contacts = _facade().sa.load_contacts_safe()
    names = _facade().sa.folder_names_for(
        [(r.get("来源") or r.get("fromusr") or "") for r in rows],
        contacts=contacts,
    )

    upgraded = 0
    still_missing = 0
    chat_lids = set()
    # 中途失败不得 rmtree 批次：此处不再包一层删除
    for i, rec in enumerate(pending_rows, 1):
        try:
            lid = int(rec.get("local_id") or 0)
        except (TypeError, ValueError):
            lid = 0

        # —— 聊天记录里的附件：按报告行自己的体积/md5 认领，不是按包 ——
        # 以前这类行被「所属收藏 非空」直接排除，补导对它们完全是空转，
        # 界面却照样报「补导完成，升格 0 条」，用户只能靠重新导出才能拿到原件。
        if str(rec.get("所属收藏") or "").strip():
            try:
                csize = int(rec.get("体积") or 0)
            except (TypeError, ValueError):
                csize = 0
            probe = {"lid": lid, "type": 14, "kind": rec.get("类型") or "",
                     "when": rec.get("收藏时间") or "", "size": csize,
                     "md5": (rec.get("fullmd5") or "").lower(),
                     "thumb_size": 0, "md5t": "",
                     "desc": rec.get("描述") or "", "fromusr": rec.get("来源") or ""}
            with contextlib.redirect_stdout(io.StringIO()):
                cstate, cdata, _ctier = fe.resolve_item(probe, idx, pidx, fe.KEY, hidx)
            c_ok = cstate == "完整" and cdata is not None
            if c_ok:
                if _facade()._upgrade_chat_subitem(fe, rec, cdata):
                    upgraded += 1
                    chat_lids.add(lid)
                else:
                    c_ok = False
                    still_missing += 1
            else:
                _facade().sa.leave_unresolved(rec)
                still_missing += 1
            emit("item", item={
                "i": rec.get("序号"), "kind": rec.get("类型") or "",
                "group": rec.get("类型") or "other",
                "state": rec.get("状态") or cstate, "ok": c_ok,
                "name": os.path.basename(rec.get("输出路径") or ""),
                "when": rec.get("收藏时间") or "", "desc": rec.get("描述") or "",
                "fromusr": rec.get("来源") or "",
                "lid": lid, "local_id": lid, "path": rec.get("输出路径") or "",
                "reason": "" if c_ok else _facade().REASONS.get(cstate, cstate),
            }, index=i, total=total_hint)
            continue

        src = by_lid.get(lid)
        if not src:
            still_missing += 1
            emit("item", item={
                "i": rec.get("序号"), "kind": rec.get("类型") or "",
                "group": rec.get("类型") if rec.get("类型") in ("image", "video") else "other",
                "state": rec.get("状态") or "", "ok": False,
                "name": os.path.basename(rec.get("输出路径") or ""),
                "when": rec.get("收藏时间") or "",
                "fromusr": rec.get("来源") or "",
                "lid": lid, "local_id": lid,
                "reason": _facade().REASONS.get(rec.get("状态") or "", rec.get("状态") or "未取到原件"),
            }, index=i, total=total_hint)
            continue
        with contextlib.redirect_stdout(io.StringIO()):
            state, data, _tier = fe.resolve_item(src, idx, pidx, fe.KEY, hidx)
        ok = state == "完整" and data is not None
        if ok:
            ext = fe.sniff_tail(data) if data else ""
            folder = _facade().sa.sender_folder_for_row(out, rec, names)
            new_path = _facade().sa.apply_upgrade(out, rec, data, ext, folder_name=folder, names=names)
            if new_path:
                upgraded += 1
            else:
                # 已有不同内容的完整件，不覆盖，保留原文件
                ok = False
                still_missing += 1
        else:
            _facade().sa.leave_unresolved(rec)
            still_missing += 1
            ok = False
        item = {
            "i": rec.get("序号"),
            "kind": src.get("kind") or rec.get("类型") or "",
            "group": (src.get("kind") or rec.get("类型") or "other")
            if (src.get("kind") or rec.get("类型")) in ("image", "video") else "other",
            "state": rec.get("状态") or state,
            "ok": (rec.get("状态") == "完整"),
            "name": os.path.basename(rec.get("输出路径") or ""),
            "when": rec.get("收藏时间") or src.get("when") or "",
            "desc": (rec.get("描述") or src.get("desc") or "")[:60],
            "fromusr": rec.get("来源") or src.get("fromusr") or "",
            "lid": lid, "local_id": lid,
            "path": rec.get("输出路径") or "",
            "reason": "" if rec.get("状态") == "完整" else _facade().REASONS.get(rec.get("状态") or state, state),
        }
        emit("item", item=item, index=i, total=total_hint)

    if chat_lids:
        # 附件换了，页面里的缩略图/占位符就过期了：按当前状态重渲染这几个包
        say("正在更新聊天记录页面…")
        for lid in sorted(chat_lids):
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    _facade()._export_chat_records(out, fe, a.isoformat(), query_to, names, 0,
                                         idx=idx, pidx=pidx, hidx=hidx, emit=None,
                                         only_lids={lid})
            except Exception:
                pass

    emit("phase", name="report", message="正在更新导出清单")
    say("正在更新导出清单…")
    items, failed_items, by_kind = _facade()._items_from_report(rows)
    written = sum(1 for r in rows if (r.get("输出路径") or "").strip())
    counts = {}
    for r in rows:
        s = r.get("状态") or ""
        if s:
            counts[s] = counts.get(s, 0) + 1

    texts, links, census, chat_items = [], [], None, []
    if include_tl:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                texts, links = _facade()._query_text_links(fe, a.isoformat(), query_to)
                census = _facade()._census_types(fe, a.isoformat(), query_to)
                chat_items = _facade()._chat_manifest_items(fe, a.isoformat(), query_to,
                                                  batch_dir=out)
            extra = [
                (x.get("fromusr") or "").strip()
                for x in (texts + links + chat_items)
                if (x.get("fromusr") or "").strip() and (x.get("fromusr") or "").strip() not in names
            ]
            if extra:
                names.update(_facade().sa.folder_names_for(extra, contacts=contacts))
        except Exception:
            texts, links, census, chat_items = [], [], None, []
    plids = _facade()._pending_lids(rows)
    mrows, report_md_path = _facade()._write_sidecars(
        out, frm=a.isoformat(), to=b.isoformat(), include_tl=include_tl, ks=ks,
        counts=counts, written=written, rows=rows, failed_items=failed_items,
        texts=texts, links=links, census=census, chat_items=chat_items,
        chat=None, pending_lids=plids, sender_names=names)
    state_path = _facade().write_retry_state(
        out, frm=a.isoformat(), to=b.isoformat(), kinds=ks,
        include_text_links=include_tl, pending_lids=plids,
        rows=rows, manifest_rows=mrows)

    emit("phase", name="done", message="补导完成")
    say("补导完成")
    warning = "" if fe.KEY else "图片密钥缺失：可能只能导出缩略图或头部缺失件"
    return {
        "ok": True,
        "retried": True,
        "from": a.isoformat(),
        "to": b.isoformat(),
        "range_inclusive": True,
        "kinds": sorted(ks),
        "batch": os.path.basename(out),
        "batch_path": out,
        "report": report_md_path,
        "total": len(rows),
        "written": written,
        "counts": counts,
        "by_kind": by_kind,
        "failed_count": len(failed_items),
        "failed_items": failed_items,
        "upgraded": upgraded,
        "still_missing": still_missing,
        "warning": warning,
        "include_text_links": include_tl,
        "text_count": len(texts) if include_tl else 0,
        "link_count": len(links) if include_tl else 0,
        "list": "",
        "report_md": report_md_path,
        "state": state_path,
        "census": census or {},
    }
