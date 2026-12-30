# -*- coding: utf-8 -*-
"""只读环境状态、区间预检与文本/链接/类型普查查询。"""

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


def _query_text_links(fe, frm, query_to):
    """按 type 读取文本和链接卡片，不走 resolve_item / kind_of。"""
    conn = fe.open_fav_db()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT local_id, type, update_time, content, fromusr "
            "FROM fav_db_item WHERE update_time >= ? AND update_time < ? "
            "AND type IN (1, 5) ORDER BY update_time",
            (fe.ts(frm), fe.ts(query_to)))
        texts, links = [], []
        for lid, typ, ut, content, fromusr in cur.fetchall():
            when = dt.datetime.fromtimestamp(ut).strftime("%Y-%m-%d %H:%M:%S")
            base = {"lid": lid, "type": typ, "when": when, "fromusr": fromusr or ""}
            if typ == 1:
                rec = dict(base)
                rec["kind"] = "text"
                rec["body"] = _facade().el.parse_text_content(content)
                texts.append(rec)
            elif typ == 5:
                rec = dict(base)
                rec["kind"] = "article"
                rec.update(_facade().el.parse_link_content(content))
                links.append(rec)
        return texts, links
    finally:
        conn.close()

def _census_types(fe, frm, query_to):
    conn = fe.open_fav_db()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT type, COUNT(*) FROM fav_db_item "
            "WHERE update_time >= ? AND update_time < ? GROUP BY type",
            (fe.ts(frm), fe.ts(query_to)))
        counts = {int(t): int(n) for t, n in cur.fetchall()}
    finally:
        conn.close()
    return _facade().el.census_from_types(counts)

def status(root=None):
    """只读：报告本机是否具备导出条件。任何异常都不抛出，只体现在 ready/message。"""
    out = {"version": _facade().VERSION, **_facade()._keys_state()}
    out["account_root"] = ""
    out["favorite_db"] = False
    out["favorite_base"] = False
    try:
        # 任何底层 print 都不能漏到 MCP 的 stdout（协议通道）
        with contextlib.redirect_stdout(io.StringIO()):
            fe, _paths = _facade()._load()
            r = _facade()._resolve_root(root)
            out["account_root"] = r
            out["favorite_db"] = os.path.isfile(os.path.join(r, "db_storage", "favorite", "favorite.db"))
            out["favorite_base"] = os.path.isdir(os.path.join(r, "business", "favorite"))
    except Exception as e:
        out["message"] = f"账号目录未就绪：{e}"
    out["ready"] = bool(out["favorite_db"] and out["db_keys"] and out["image_key"])
    if out["ready"]:
        out["message"] = "就绪"
    elif "message" not in out:
        missing = []
        if not out["favorite_db"]:
            missing.append("收藏库")
        if not out["db_keys"]:
            missing.append("数据库密钥 all_keys.json")
        if not out["image_key"]:
            missing.append("图片密钥 image_aes_key")
        out["message"] = "缺少：" + "、".join(missing)
    return out

def preflight(frm, to, kinds=None, root=None, image_key=None):
    """只读预检：区间内真实条数与类型分布，不写任何文件。

    total / by_kind 仍是 resolve_item 类型（默认 image,video），以保持既有对账。
    省略 kinds 时额外给出 text_count / link_count（文本与链接卡片）。
    """
    a, b, query_to = _facade()._range(frm, to)
    include_tl = _facade().el.kinds_omitted(kinds)
    ks = _facade()._kinds(kinds)
    fe = _facade()._setup(root, image_key)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rows = fe.query(a.isoformat(), query_to, ks)
    by_kind = {}
    for r in rows:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
    out = {
        "ok": True,
        "from": a.isoformat(),
        "to": b.isoformat(),
        "range_inclusive": True,
        "kinds": sorted(ks),
        "total": len(rows),
        "by_kind": by_kind,
        "earliest": min((r["when"] for r in rows), default=""),
        "latest": max((r["when"] for r in rows), default=""),
        "senders": len({r["fromusr"] for r in rows if r["fromusr"]}),
        "account_root": fe.R,
        "include_text_links": include_tl,
        "text_count": 0,
        "link_count": 0,
    }
    if include_tl:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                texts, links = _facade()._query_text_links(fe, a.isoformat(), query_to)
            out["text_count"] = len(texts)
            out["link_count"] = len(links)
        except Exception:
            out["text_count"] = None
            out["link_count"] = None
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                out["census"] = _facade()._census_types(fe, a.isoformat(), query_to)
        except Exception:
            out["census"] = None
    return out
