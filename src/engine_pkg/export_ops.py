# -*- coding: utf-8 -*-
"""首次导出主流程（观察钩子包装 resolve_item，core 零改写）。"""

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


def export(frm, to, dest, kinds=None, root=None, image_key=None,
           on_progress=None, on_event=None):
    """执行导出。返回结构化结果；失败抛 EngineError。

    on_event 接收 {"type":"phase"|"item", ...}，用于分类进度表与失败清单。
    逐条结果通过**观察钩子**取得：只包装 fe.resolve_item，不改写 core 里任何一行
    解密 / 命名 / 写出代码，保证与基线产物一致。

    kinds 省略时与主界面相同：图片/视频走 resolve_item，文本和链接卡片写入清单。
    显式指定 kinds 时仍只选择 resolve_item 类型，不自动附带文本和链接。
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

    a, b, query_to = _facade()._range(frm, to)
    include_tl = _facade().el.kinds_omitted(kinds)
    ks = _facade()._kinds(kinds)
    if not dest or not str(dest).strip():
        raise _facade().EngineError("请先选择目标文件夹")
    dest = os.path.abspath(str(dest).strip())
    if os.path.exists(dest) and not os.path.isdir(dest):
        raise _facade().EngineError(f"目标路径不是文件夹：{dest}")

    emit("phase", name="index", message="正在读取收藏库")
    say("正在读取收藏库…")
    fe = _facade()._setup(root, image_key)

    # 基线口径（run_month.py）：区间 0 条就停，绝不产出一个空包
    # 这里查全量（kinds=None）而不只是 media：聊天记录（type=14）要单独展开，
    # 只在「图片+视频」里看会把它漏掉，区间只含聊天记录时会误判成 0 条。
    with contextlib.redirect_stdout(io.StringIO()):
        all_rows = fe.query(a.isoformat(), query_to, None)
        rows_in_range = [r for r in all_rows if r.get("kind") in ks]
        texts, links = ([], [])
        if include_tl:
            texts, links = _facade()._query_text_links(fe, a.isoformat(), query_to)
    has_chat = bool(include_tl and any(r.get("type") == 14 for r in all_rows))
    if not all_rows and not texts and not links:
        raise _facade().EngineError(f"{a.isoformat()} ~ {b.isoformat()} 区间 0 条，未创建导出批次")
    chat_hint = sum(1 for r in all_rows if r.get("type") == 14) if has_chat else 0
    total_hint = len(rows_in_range) + chat_hint

    base = f"export-{a.isoformat()}_{b.isoformat()}-{dt.datetime.now():%Y%m%d-%H%M%S}"
    out = _facade()._unique_batch(dest, base)
    os.makedirs(out, exist_ok=True)
    args = argparse.Namespace(
        frm=a.isoformat(), to=query_to, kind=",".join(sorted(ks)),
        csv="", export=True, selftest=False, image_key="", out=out,
        root="", limit=0,
    )

    # ---- 观察钩子：拿到每条的结果与文件名，core 代码零改写 ----
    items, counter = [], [0]
    seen, tiers = {}, {}

    orig_resolve = fe.resolve_item

    def watched(r, idx, pidx, key, hidx=None):
        if not seen:
            # 聊天记录子项要复用同一批索引，否则会为了 295 个子项再扫一遍 16 万文件
            seen.update(idx=idx, pidx=pidx, hidx=hidx)
        state, data, tier = orig_resolve(r, idx, pidx, key, hidx)
        counter[0] += 1
        i = counter[0]
        tiers[i] = tier or ""
        k = r.get("kind") or "other"
        ok = (state == "完整")
        ext = fe.sniff_tail(data) if data else ""
        suffix = "_缩略" if state == "本地仅缩略图" else ""
        # 与 fav_export.cmd_export 的命名规则一致（未定位本体不写文件）
        name = f"{i:03d}_{r['when'][:10]}_{k}{suffix}.{ext}" if (data and ext) else ""
        lid = r.get("lid", "")
        item = {
            "i": i, "kind": k,
            "group": k if k in ("image", "video") else "other",
            "state": state, "ok": ok, "name": name,
            "when": r.get("when", ""),
            "desc": (r.get("desc") or r.get("fromusr") or "")[:60],
            "fromusr": r.get("fromusr", ""), "size": r.get("size", 0),
            "lid": lid, "local_id": lid,
            "reason": "" if ok else _facade().REASONS.get(state, state),
        }
        items.append(item)
        emit("item", item=item, index=i, total=total_hint)
        return state, data, tier

    emit("phase", name="export", message="正在导出文件", total=total_hint)
    say("正在还原并写出文件…")
    buf = io.StringIO()
    fe.resolve_item = watched
    try:
        with contextlib.redirect_stdout(buf):
            stat = fe.cmd_export(args)
    except Exception:
        # out 是本次新建的目录，里面只可能有本工具刚写的文件；失败不留半成品
        shutil.rmtree(out, ignore_errors=True)
        raise
    finally:
        fe.resolve_item = orig_resolve

    emit("phase", name="report", message="正在按发送人归档并生成清单")
    rp = os.path.join(out, "_导出报告.csv")
    rows = _facade().sa.read_report(rp) if os.path.isfile(rp) else []
    # fe.cmd_export 会写出临时 _导出报告.csv；读入内存后立即删除，批次只留《导出报告.md》与隐藏状态。
    if os.path.isfile(rp):
        try:
            os.remove(rp)
        except OSError:
            pass
    # 还原方式只有 resolve_item 知道，cmd_export 写的中间报告没有这一列；
    # 按序号回填，供用户与验收脚本区分「容器解出」与「缓存异或还原」。
    for r in rows:
        try:
            r["还原"] = tiers.get(int(r.get("序号") or 0), "")
        except (TypeError, ValueError):
            r["还原"] = ""
    archive_warning = ""
    names = {}
    contacts = {}
    try:
        contacts = _facade().sa.load_contacts_safe()
        names = _facade().sa.archive_batch(out, rows, contacts=contacts) or {}
    except Exception as e:
        # 归档失败不撤销已写出的批次，也不让整个导出被误删
        archive_warning = f"按发送人归档未完成：{type(e).__name__}"

    # ---- 聊天记录（type=14）：展开 datalist，媒体落文件、正文进清单 ----
    chat_items, chat_stat = [], {}
    if has_chat:
        emit("phase", name="chat", message="正在展开聊天记录")
        say("正在展开聊天记录…")
        # 聊天记录的发送人可能一条媒体都没导出，不在 archive_batch 的 names 里，
        # 不补这一下，整包会被扔进「未知发送人」。
        try:
            senders = [r[3] for r in _facade()._chat_rows(fe, a.isoformat(), query_to)]
            names.update(_facade().sa.folder_names_for(senders, contacts=contacts))
        except Exception:
            pass
        start_seq = 0
        for r in rows:
            try:
                start_seq = max(start_seq, int(r.get("序号") or 0))
            except (TypeError, ValueError):
                continue
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                chat_rows, chat_items, chat_stat = _facade()._export_chat_records(
                    out, fe, a.isoformat(), query_to, names, start_seq,
                    idx=seen.get("idx"), pidx=seen.get("pidx"), hidx=seen.get("hidx"),
                    emit=emit)
            rows.extend(chat_rows)
        except Exception as e:
            archive_warning = (archive_warning + "；" if archive_warning else "") + \
                f"聊天记录展开未完成：{type(e).__name__}"

    # 文本 / 链接等未走 resolve_item 的发送人也补进 names，确保人读报告按真名分组
    if include_tl:
        extra_senders = [
            (t.get("fromusr") or "").strip()
            for t in (texts + links)
            if (t.get("fromusr") or "").strip() and (t.get("fromusr") or "").strip() not in names
        ]
        if extra_senders:
            try:
                names.update(_facade().sa.folder_names_for(extra_senders, contacts=contacts))
            except Exception:
                pass

    # 语音归一：必须在写报告与状态前完成，确保人读报告与状态里的「仅元数据」一致。
    for r in rows:
        if (r.get("类型") or "") != "voice":
            continue
        if (r.get("状态") or "") == "未定位本体":
            r["状态"] = "仅元数据"
            r["输出路径"] = ""
        try:  # type=3 的 <duration> 是毫秒，换回秒
            ms = int(r.get("时长") or 0)
        except (TypeError, ValueError):
            ms = 0
        if ms > 600:
            r["时长"] = int(round(ms / 1000.0))

    written = sum(1 for r in rows if (r.get("输出路径") or "").strip())
    counts = {k: int(v) for k, v in (stat or {}).items()} if isinstance(stat, dict) else {}
    for k in ("完整", "本地仅缩略图", "头部缺失", "未定位本体", "缓存还原"):
        if chat_stat.get(k):
            counts[k] = int(counts.get(k, 0)) + int(chat_stat[k])
    counts["缓存还原"] = sum(1 for r in rows if (r.get("还原") or "") == "缓存还原")
    # 语音从「未定位本体」改记「仅元数据」后，要把 std 计数里的那一份扣回来，
    # 否则同一批语音既算未定位又算仅元数据，两个数字都虚高。
    voice_meta = sum(1 for r in rows
                     if (r.get("类型") or "") == "voice"
                     and (r.get("状态") or "") == "仅元数据")
    if voice_meta:
        counts["未定位本体"] = max(0, int(counts.get("未定位本体", 0)) - voice_meta)
    meta_only = sum(1 for r in rows if (r.get("状态") or "") == "仅元数据")
    if meta_only or chat_stat.get("仅元数据"):
        counts["仅元数据"] = meta_only + int(chat_stat.get("仅元数据") or 0)
    items, failed_items, by_kind = _facade()._items_from_report(rows, items)

    census = None
    if include_tl:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                census = _facade()._census_types(fe, a.isoformat(), query_to)
        except Exception:
            census = None
    plids = _facade()._pending_lids(rows)
    mrows, report_md_path = _facade()._write_sidecars(
        out, frm=a.isoformat(), to=b.isoformat(), include_tl=include_tl, ks=ks,
        counts=counts, written=written, rows=rows, failed_items=failed_items,
        texts=texts, links=links, census=census, chat_items=chat_items,
        chat=chat_stat, pending_lids=plids, sender_names=names)
    state_path = _facade().write_retry_state(
        out, frm=a.isoformat(), to=b.isoformat(), kinds=ks,
        include_text_links=include_tl, pending_lids=plids,
        rows=rows, manifest_rows=mrows)

    emit("phase", name="done", message="完成")
    say("完成")
    warning = "" if fe.KEY else "图片密钥缺失：可能只能导出缩略图或头部缺失件"
    if archive_warning:
        warning = (warning + "；" if warning else "") + archive_warning
    return {
        "ok": True,
        "from": a.isoformat(),
        "to": b.isoformat(),
        "range_inclusive": True,
        "kinds": sorted(ks),
        "dest": dest,
        "batch": os.path.basename(out),
        "batch_path": out,
        "report": report_md_path,
        "total": len(rows),
        "written": written,
        "counts": counts,
        "by_kind": by_kind,
        "failed_count": len(failed_items),
        "failed_items": failed_items,
        "account_root": fe.R,
        "warning": warning,
        "log_tail": "\n".join(buf.getvalue().strip().splitlines()[-8:]),
        "include_text_links": include_tl,
        "text_count": len(texts) if include_tl else 0,
        "link_count": len(links) if include_tl else 0,
        "chat": chat_stat or {},
        "manifest_rows": len(mrows),
        "list": "",
        "report_md": report_md_path,
        "state": state_path,
        "census": census or {},
    }
