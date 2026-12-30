# -*- coding: utf-8 -*-
"""聊天记录纯辅助：包标题、时间 ISO 化、子项查询、索引、补导清单行与子项升格。"""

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


CHAT_DIR = "聊天记录"

_INVISIBLE = "\u3164\u115f\u1160\u2800 \t\r\n"

def _visible(s):
    return bool((s or "").strip(_facade()._INVISIBLE))

def _self_of(content):
    """这条收藏的归属人（<tousr>），用于气泡左右分栏。认不出就返回空。"""
    m = re.search(r"<tousr>(.*?)</tousr>", content or "", re.S)
    return (m.group(1).strip() if m else "")

def _pack_title(rec, name):
    """聊天记录包的标题。

    多数条目在库里没有可用的 <title>，其余是微信在**渲染时**拼的，
    规则就是「"<显示名>"的聊天记录」（与微信展示规则一致）。
    另外一部分库里的 <title> 长得像「ㅤ的聊天记录」——名字是不可见字符，
    对人没有信息量，这种也按上面的规则重拼。
    """
    raw = (rec.get("title") or "").strip()
    usable = _facade()._visible(raw) and not raw.lstrip(_facade()._INVISIBLE).startswith("的聊天记录")
    if usable:
        return raw
    who = name if _facade()._visible(name) and name != _facade().sa.UNKNOWN else ""
    if who:
        return f'"{who}"的聊天记录'
    return f"聊天记录（{len(rec.get('items') or [])} 条）"

def _iso(stime, fallback=""):
    """聊天记录子项的时间是「2015-1-14 上午11:37」这种中文格式，转成可排序的 ISO。

    认不出就退回整条收藏的时间，绝不留空 —— 清单按时间排序，空值会把行吹到最前。
    """
    s = (stime or "").strip()
    m = re.match(r"(\d{4})\D(\d{1,2})\D(\d{1,2})\s*(上午|下午|凌晨|晚上|中午)?\s*(\d{1,2}):(\d{2})", s)
    if not m:
        return fallback
    y, mo, d, half, hh, mi = m.groups()
    try:
        h = int(hh)
        if half in ("下午", "晚上") and h < 12:
            h += 12
        elif half == "凌晨" and h == 12:
            h = 0
        elif half == "中午" and h < 11:
            h += 12
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d} {h:02d}:{int(mi):02d}"
    except (TypeError, ValueError):
        return fallback

def _chat_rows(fe, frm, query_to):
    conn = fe.open_fav_db()
    try:
        cur = conn.execute(
            "SELECT local_id, update_time, content, fromusr FROM fav_db_item "
            "WHERE update_time >= ? AND update_time < ? AND type = 14 "
            "ORDER BY update_time",
            (fe.ts(frm), fe.ts(query_to)))
        return cur.fetchall()
    finally:
        conn.close()

def _chat_indices(fe, parsed):
    """聊天记录子项的媒体索引。只在 cmd_export 没留下现成索引时才单独建。"""
    want = set()
    for rec in parsed:
        for it in rec["items"]:
            if _facade().cr.is_media(it) or _facade().cr.is_audio(it):
                if it["size"]:
                    want.add(it["size"])
                if it["thumb_size"]:
                    want.add(it["thumb_size"])
    idx = fe.build_size_index()
    pidx = fe.build_plain_index(want)
    hidx = fe.build_head_index(fe.KEY)
    return idx, pidx, hidx

def _chat_manifest_items(fe, frm, query_to, batch_dir=None):
    """补导场景用：只重建聊天记录的清单行，不碰任何文件。

    媒体子项的行已经在批次状态里（补导会重写），这里只补
    父行 + 正文行 + 仅元数据行，否则补导一次聊天记录里的正文就没了。
    已生成的 index.html 会被复用（不重写页面），父行的「输出路径」据此回填。
    """
    out = []
    for lid, ut, content, fromusr in _facade()._chat_rows(fe, frm, query_to):
        when = dt.datetime.fromtimestamp(ut).strftime("%Y-%m-%d %H:%M:%S")
        rec = _facade().cr.expand(content)
        folder, html_path = _facade()._find_pack_html(batch_dir, lid)
        name = _facade().sa.raw_display_name(fromusr) if _facade()._visible(fromusr) else ""
        title = _facade()._pack_title(rec, folder or name)
        out.append({
            "when": when, "type_zh": "聊天记录", "title": title,
            "state": _facade().el.STATE_CHAT_HTML if html_path else _facade().el.STATE_CHAT_HTML_FAIL,
            "summary": f"共 {len(rec['items'])} 条", "fromusr": fromusr or "",
            "parent": lid, "path": html_path,
        })
        for it in rec["items"]:
            item_when = _facade()._iso(it["when"], when)
            sender = it["fromusr"] or fromusr or ""
            if it["text"]:
                out.append({
                    "when": item_when, "type_zh": "聊天记录", "title": "",
                    "body": it["text"],
                    "summary": " · ".join(x for x in (it["sender"], it["when"]) if x),
                    "fromusr": sender, "parent": lid, "path": "",
                })
            elif _facade().cr.is_meta_only(it):
                out.append({
                    "when": item_when, "type_zh": "聊天记录",
                    "title": it["title"] or f"{it['name']}（仅元数据）",
                    "summary": " · ".join(x for x in (it["name"], it["sender"], it["when"]) if x)
                               + "；本机无本体",
                    "fromusr": sender, "parent": lid, "path": "",
                })
    return out

def _find_pack_html(batch_dir, lid):
    """在已有批次里找某个聊天记录包的 index.html，返回 (发送人目录名, 路径)。"""
    if not batch_dir:
        return "", ""
    try:
        base = os.path.join(batch_dir, "*", _facade().CHAT_DIR, f"{int(lid):06d}_*", "index.html")
        hits = sorted(glob.glob(base))
    except (TypeError, ValueError, OSError):
        return "", ""
    if not hits:
        return "", ""
    p = hits[0]
    return os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(p)))), p

def _upgrade_chat_subitem(fe, row, data):
    """把聊天记录里的一个子项从缩略图升成原件。

    与顶层媒体的 difference：目标是**包目录**（<发送人>/聊天记录/<lid>_<日期>/），
    不是发送人根目录；文件名保留序号与类型，只去掉「_缩略」。
    已有同目录不同内容的完整件时不覆盖，返回空串。
    """
    old = (row.get("输出路径") or "").strip()
    if not data or not old:
        return ""
    d = os.path.dirname(old)
    stem, old_ext = os.path.splitext(os.path.basename(old))
    if stem.endswith("_缩略"):
        stem = stem[:-len("_缩略")]
    ext = (fe.sniff_tail(data) or old_ext.lstrip(".") or "bin").lower()
    dest = os.path.join(d, f"{stem}.{ext}")
    if os.path.abspath(dest) == os.path.abspath(old):
        dest = os.path.join(d, f"{stem}_1.{ext}")
    if os.path.isfile(dest):
        try:
            if _facade().sa.md5_of(dest) != _facade().sa.md5_of_bytes(data):
                return ""
        except OSError:
            return ""
    else:
        os.makedirs(d, exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
    if os.path.isfile(old) and os.path.abspath(old) != os.path.abspath(dest):
        if _facade().sa.is_own_filename(old):
            try:
                os.remove(old)
            except OSError:
                pass
    row["状态"] = "完整"
    row["输出路径"] = dest
    return dest
