# -*- coding: utf-8 -*-
"""批次目录防碰撞、路径归一与批次状态/清单/报告读写。"""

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


def _unique_batch(dest, base):
    p = os.path.join(dest, base)
    n = 1
    while os.path.exists(p):
        p = os.path.join(dest, f"{base}-{n}")
        n += 1
    return p

REASONS = {
    "本地仅缩略图": "本地只有缩略图，未取到原件",
    "未定位本体": "本机无本体（原件只在微信 CDN）",
    "头部缺失": "拿到容器但缺图片密钥",
}

RETRY_STATE = "_补导状态.json"

def _hide_file(path):
    """Windows 下把批次内部状态文件设为隐藏属性。"""
    if os.name != "nt":
        return
    try:
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
    except Exception:
        pass

def _unhide_file(path):
    """覆盖写入前解除隐藏属性，避免 Windows 上 os.replace 触发 PermissionError。"""
    if os.name != "nt" or not os.path.exists(path):
        return
    try:
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x80)
    except Exception:
        pass

def _rel_in_batch(batch_path, path):
    """把批次目录内的绝对路径转为 POSIX 相对路径，避免把本机路径写进状态文件。"""
    s = ("" if path is None else str(path)).strip()
    if not s:
        return ""
    base = os.path.abspath(batch_path)
    p = os.path.abspath(s) if os.path.isabs(s) else os.path.abspath(os.path.join(base, s))
    try:
        if os.path.commonpath([base, p]) == base:
            return os.path.relpath(p, base).replace("\\", "/")
    except ValueError:
        pass
    return s

def _abs_in_batch(batch_path, path):
    """把状态文件里保存的相对路径还原为规范绝对路径。"""
    s = ("" if path is None else str(path)).strip()
    if not s:
        return ""
    if os.path.isabs(s):
        return os.path.normpath(s)
    return os.path.normpath(os.path.join(os.path.abspath(batch_path), s))

def write_retry_state(batch_path, *, frm, to, kinds, include_text_links, pending_lids,
                      rows=None, manifest_rows=None):
    """批次内机器状态（补导与对账）。严禁写入密钥、image_key 或账号完整路径。"""
    if isinstance(kinds, str):
        ks = [k.strip() for k in kinds.split(",") if k.strip()]
    else:
        ks = sorted(kinds)
    lids = []
    for x in pending_lids or []:
        try:
            lids.append(int(x))
        except (TypeError, ValueError):
            continue
    data = {
        "from": frm,
        "to": to,
        "kinds": ks,
        "include_text_links": bool(include_text_links),
        "pending_lids": lids,
    }
    if rows is not None:
        ser_rows = []
        for r in rows:
            item = {k: ("" if r.get(k) is None else str(r.get(k))) for k in _facade().sa.REPORT_HEADERS}
            item["输出路径"] = _facade()._rel_in_batch(batch_path, item.get("输出路径"))
            ser_rows.append(item)
        data["rows"] = ser_rows
    if manifest_rows is not None:
        ser_manifest = []
        for r in manifest_rows:
            if isinstance(r, dict):
                item = {k: ("" if r.get(k) is None else str(r.get(k))) for k in _facade().el.MANIFEST_HEADERS}
            else:
                item = {
                    k: ("" if idx >= len(r) or r[idx] is None else str(r[idx]))
                    for idx, k in enumerate(_facade().el.MANIFEST_HEADERS)
                }
            item["输出路径"] = _facade()._rel_in_batch(batch_path, item.get("输出路径"))
            ser_manifest.append(item)
        data["manifest"] = ser_manifest
    path = os.path.join(batch_path, _facade().RETRY_STATE)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    _facade()._unhide_file(path)
    os.replace(tmp, path)
    _facade()._hide_file(path)
    return path

def read_retry_state(batch_path):
    path = os.path.join(os.path.abspath(batch_path), _facade().RETRY_STATE)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f) or {}
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    for k in list(data.keys()):
        lk = str(k).lower()
        if "key" in lk or "account" in lk or "secret" in lk or "aes" in lk:
            data.pop(k, None)
    return data

def _read_state_table(batch_path, state_key):
    """从 _补导状态.json 读取表格数组，还原输出路径并将字段统一转为 str（与 CSV 口径一致）。"""
    batch_abs = os.path.abspath(batch_path)
    st = _facade().read_retry_state(batch_abs)
    records = st.get(state_key)
    if not isinstance(records, list):
        return None
    out = []
    for r in records:
        if not isinstance(r, dict):
            continue
        item = {k: ("" if v is None else str(v)) for k, v in r.items()}
        item["输出路径"] = _facade()._abs_in_batch(batch_abs, item.get("输出路径"))
        out.append(item)
    return out

def read_batch_rows(batch_path):
    """读取批次对账行，优先走 _补导状态.json，兼容旧版含 _导出报告.csv 的批次。"""
    rows = _facade()._read_state_table(batch_path, "rows")
    if rows is not None:
        return rows
    return _facade().sa.read_report(os.path.join(os.path.abspath(batch_path), "_导出报告.csv"))

def read_batch_manifest(batch_path):
    """读取批次导出清单行，优先走 _补导状态.json，兼容旧版含 _导出清单.csv 的批次。"""
    mrows = _facade()._read_state_table(batch_path, "manifest")
    if mrows is not None:
        return mrows
    csv_path = os.path.join(os.path.abspath(batch_path), "_导出清单.csv")
    if not os.path.isfile(csv_path):
        return []
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def _pending_lids(rows):
    out = []
    for r in rows:
        if (r.get("状态") or "") == "完整":
            continue
        if (r.get("类型") or "") not in ("image", "video"):
            continue
        # 聊天记录的子项不能按 lid 单条重取：一个 lid 对应整包几十上百条子项，
        # 重取只会拿回包里第一条。它们不参与补导（见报告「所属收藏」列）。
        if str(r.get("所属收藏") or "").strip():
            continue
        try:
            lid = int(r.get("local_id") or 0)
        except (TypeError, ValueError):
            continue
        if lid:
            out.append(lid)
    return out

def _items_from_report(rows, existing_items=None):
    by_i = {it["i"]: it for it in (existing_items or []) if it.get("i") is not None}
    items = []
    by_kind = {g: {"total": 0, "ok": 0, "failed": 0} for g in ("image", "video", "other")}
    for r in rows:
        try:
            i = int(r.get("序号") or 0)
        except (TypeError, ValueError):
            i = 0
        kind = r.get("类型") or "other"
        g = kind if kind in ("image", "video") else "other"
        state = r.get("状态") or ""
        ok = state == "完整"
        it = dict(by_i.get(i) or {})
        lid = r.get("local_id") or it.get("local_id") or it.get("lid") or ""
        it.update({
            "i": i,
            "kind": kind,
            "group": g,
            "state": state,
            "ok": ok,
            "name": os.path.basename(r.get("输出路径") or it.get("name") or "") or it.get("name") or "",
            "when": r.get("收藏时间") or it.get("when") or "",
            "desc": (r.get("描述") or it.get("desc") or "")[:60],
            "fromusr": r.get("来源") or it.get("fromusr") or "",
            "lid": lid,
            "local_id": lid,
            "path": r.get("输出路径") or "",
            "reason": "" if ok else _facade().REASONS.get(state, state),
        })
        items.append(it)
        if state != "仅元数据":
            by_kind[g]["total"] += 1
            by_kind[g]["ok" if ok else "failed"] += 1
    # 「仅元数据」不是失败：本机从来没有这个件，不该进未取到原件清单
    failed = [it for it in items if not it["ok"] and it["state"] != "仅元数据"]
    for it in failed:
        _facade().el.enrich_failed_item(it)
    return items, failed, by_kind

def _write_sidecars(out, *, frm, to, include_tl, ks, counts, written,
                    rows, failed_items, texts, links, census, chat_items=None,
                    chat=None, pending_lids=None, sender_names=None):
    """批次内人读报告《导出报告.md》；机器状态统一落进隐藏的 _补导状态.json。

    不再在批次目录残留 _导出报告.csv / _导出清单.csv。
    """
    mrows = _facade().el.build_manifest_rows(rows, texts if include_tl else [],
                                   links if include_tl else [],
                                   chat_items if include_tl else [])
    _facade().report_md.write_report(
        out,
        frm=frm, to=to,
        include_text_links=include_tl, resolve_kinds=ks,
        counts=counts, written=written, media_total=len(rows),
        text_count=len(texts) if include_tl else 0,
        link_count=len(links) if include_tl else 0,
        census=census, chat=chat, failed_items=failed_items,
        report_rows=rows, manifest_rows=mrows, pending_lids=pending_lids,
        sender_names=sender_names,
    )
    return mrows, _facade().report_md.report_md_path(out)
