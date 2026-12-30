# -*- coding: utf-8 -*-
"""聊天记录整包展开落地与一包一 HTML 编排。"""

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


def _export_chat_records(out, fe, frm, query_to, names, start_seq,
                         idx=None, pidx=None, hidx=None, emit=None,
                         only_lids=None):
    """把 type=14 聊天记录展开落地。

    媒体子项：复用 fe.resolve_item 认领本地容器，写到
              <批次>/<发送人>/聊天记录/<lid>_<日期>/ 下，单独一层避免与图片视频混放。
    文本子项：正文进批次元数据与《导出报告.md》，不落单文件（避免上千条零碎文件）。
    语音/位置/未知：只记来源与时间，标「仅元数据」——本机没有它们的本体。

    **每个包另出一份 index.html**（V0.3.1）：一包一目录，附件与 html 同目录、
    相对路径引用，可离线打开。语音/视频/位置尽量补齐：语音画时长条、视频给封面帧、
    位置给地址 + 地图链接，都没有就写清楚「本机未缓存」，不留空白。

    返回 (报告行, 清单项, 统计)。报告行保留「所属收藏」，
    补导逻辑据此按附件体积与 md5 认领（不能按整包 lid 重取）。
    """
    raw = _facade()._chat_rows(fe, frm, query_to)
    if only_lids:
        raw = [r for r in raw if r[0] in only_lids]
    stat = {"records": len(raw), "items": 0, "text": 0, "media": 0,
            "files": 0, "完整": 0, "本地仅缩略图": 0, "未定位本体": 0,
            "仅元数据": 0, "packs_ok": 0, "packs_failed": 0, "html": 0}
    if not raw:
        return [], [], stat

    parsed = [_facade().cr.expand(c) for _lid, _ut, c, _f in raw]
    if idx is None or pidx is None or hidx is None:
        idx, pidx, hidx = _facade()._chat_indices(fe, parsed)
    else:
        # cmd_export 建的明文索引只按整条收藏的体积，包内语音子项的体积不在里面。
        # 有语音候选就按需补建一次，否则「被当文件发过的语音」永远认领不到。
        audio_sizes = {it["size"] for rec in parsed for it in rec["items"]
                       if _facade().cr.is_audio(it) and it["size"]}
        if audio_sizes:
            want = set(audio_sizes)
            for rec in parsed:
                for it in rec["items"]:
                    if _facade().cr.is_media(it) and it["size"]:
                        want.add(it["size"])
            with contextlib.redirect_stdout(io.StringIO()):
                pidx = fe.build_plain_index(want)

    report_rows, chat_items, failed_packs = [], [], []
    seq = int(start_seq or 0)

    for (lid, ut, content, fromusr), rec in zip(raw, parsed):
        when = dt.datetime.fromtimestamp(ut).strftime("%Y-%m-%d %H:%M:%S")
        who = fromusr or ""
        self_id = _facade()._self_of(content)
        folder = names.get(who) or _facade().sa.raw_display_name(who) or _facade().sa.UNKNOWN
        sub_dir = os.path.join(out, folder, _facade().CHAT_DIR, f"{lid:06d}_{when[:10]}")
        title = _facade()._pack_title(rec, folder)
        entries = []
        pstat = {"完整": 0, "本地仅缩略图": 0, "未定位本体": 0, "仅元数据": 0}

        for n, it in enumerate(rec["items"], 1):
            stat["items"] += 1
            item_when = _facade()._iso(it["when"], when)
            sender = it["fromusr"] or who
            # 子项的 datasrcname 有时是不可见字符（对方昵称就是这样），
            # 那种情况退回收藏来源的显示名，否则页面上会出现一片空白。
            shown = it["sender"] if _facade()._visible(it["sender"]) else (
                folder if _facade()._visible(folder) else (sender or ""))
            base = {"when": item_when, "sender": shown,
                    "me": bool(self_id) and sender == self_id}

            if it["text"]:
                stat["text"] += 1
                chat_items.append({
                    "when": item_when, "type_zh": "聊天记录",
                    "title": "", "body": it["text"],
                    "summary": " · ".join(x for x in (it["sender"], it["when"]) if x),
                    "fromusr": sender, "parent": lid, "path": "",
                })
                entries.append({**base, "kind": "text", "text": it["text"]})
                continue

            if _facade().cr.is_audio(it):
                # 语音：先试本地音频（被当文件发过的 dt8 常常就在 msg/file 里），
                # 拿不到再退回「仅元数据」占位。PC 端从不保留 silk 语音本体。
                stat["语音候选"] = stat.get("语音候选", 0) + 1
                vstate, vdata, _vtier = "", None, ""
                if it["md5"]:
                    probe = {"lid": lid, "type": 14, "kind": "voice",
                             "when": item_when, "size": it["size"], "md5": it["md5"],
                             "thumb_size": it["thumb_size"], "md5t": it["md5t"],
                             "desc": it["title"] or "", "fromusr": sender}
                    with contextlib.redirect_stdout(io.StringIO()):
                        vstate, vdata, _vtier = fe.resolve_item(
                            probe, idx, pidx, fe.KEY, hidx)
                vpath = ""
                if vdata is not None:
                    ext = (it["fmt"] or "").lower() or fe.sniff_tail(vdata) or "mp3"
                    if ext in ("riff", "bin", ""):
                        ext = "mp3"
                    os.makedirs(sub_dir, exist_ok=True)
                    vpath = os.path.join(
                        sub_dir, f"{n:03d}_{item_when[:10]}_voice.{ext}")
                    with open(vpath, "wb") as f:
                        f.write(vdata)
                    stat["files"] += 1
                    stat["语音可播"] = stat.get("语音可播", 0) + 1
                else:
                    stat["仅元数据"] += 1
                    pstat["仅元数据"] += 1
                dur_txt = f"{int(it['duration'])} 秒" if it["duration"] else "语音"
                chat_items.append({
                    "when": item_when, "type_zh": "聊天记录",
                    "title": it["title"] or f"{it['name']}（仅元数据）",
                    "summary": " · ".join(x for x in (it["name"], it["sender"], it["when"]) if x)
                               + ("；已导出音频" if vpath else "；本机无本体"),
                    "fromusr": sender, "parent": lid, "path": vpath,
                })
                entries.append({**base, "kind": "voice", "duration": it["duration"],
                                "fmt": it["fmt"], "size": it["size"], "path": vpath,
                                "dur_txt": dur_txt})
                continue

            if _facade().cr.is_meta_only(it):
                stat["仅元数据"] += 1
                pstat["仅元数据"] += 1
                chat_items.append({
                    "when": item_when, "type_zh": "聊天记录",
                    "title": it["title"] or f"{it['name']}（仅元数据）",
                    "summary": " · ".join(x for x in (it["name"], it["sender"], it["when"]) if x)
                               + "；本机无本体",
                    "fromusr": sender, "parent": lid, "path": "",
                })
                if (it["lat"] and it["lng"]) or it["place"] or it["poi"]:
                    # 有坐标就给地图链接；只有地名时也走位置块（渲染成「无坐标」+ 地址），
                    # 别退化成「位置（仅元数据）」这种没信息量的文字。
                    entries.append({**base, "kind": "location", "lat": it["lat"],
                                    "lng": it["lng"], "place": it["place"],
                                    "poi": it["poi"]})
                elif it["kind"] in ("article", "link") or it.get("url"):
                    # 包内链接卡片：给生成器走 link 分支，别退化成「其他」
                    entries.append({**base, "kind": "link",
                                    "url": it.get("url") or "",
                                    "title": it["title"] or it["text"] or "链接"})
                elif it["kind"] == "voice":
                    entries.append({**base, "kind": "voice", "duration": it["duration"],
                                    "fmt": it["fmt"], "size": it["size"], "path": ""})
                else:
                    entries.append({**base, "kind": "other",
                                    "text": it["title"] or f"{it['name']}（仅元数据）"})
                continue

            if not _facade().cr.is_media(it):
                continue

            stat["media"] += 1
            seq += 1
            probe = {"lid": lid, "type": 14, "kind": it["kind"], "when": item_when,
                     "size": it["size"], "md5": it["md5"],
                     "thumb_size": it["thumb_size"], "md5t": it["md5t"],
                     "desc": it["title"] or "", "fromusr": sender}
            state, data, _tier = fe.resolve_item(probe, idx, pidx, fe.KEY, hidx)
            stat[state] = stat.get(state, 0) + 1
            pstat[state] = pstat.get(state, 0) + 1
            if _tier == "缓存还原":
                stat["缓存还原"] = stat.get("缓存还原", 0) + 1
            path = ""
            if data is not None:
                ext = fe.sniff_tail(data) or "bin"
                suffix = "_缩略" if state == "本地仅缩略图" else ""
                os.makedirs(sub_dir, exist_ok=True)
                path = os.path.join(
                    sub_dir, f"{n:03d}_{item_when[:10]}_{it['kind']}{suffix}.{ext}")
                with open(path, "wb") as f:
                    f.write(data)
                stat["files"] += 1
            entries.append({**base, "kind": it["kind"], "state": state, "path": path,
                            "thumb": path if state == "本地仅缩略图" else "",
                            "title": it["title"], "size": it["size"],
                            "duration": it["duration"], "fmt": it["fmt"]})
            row = {
                "序号": seq, "收藏时间": item_when, "类型": it["kind"],
                "体积": it["size"] or "", "时长": it["duration"] or "",
                "状态": state,
                "local_id": lid, "fullmd5": it["md5"], "head256md5": "",
                "输出路径": path,
                "描述": (it["title"] or it["text"] or "")[:60],
                "来源": sender, "所属收藏": lid, "还原": _tier or "",
            }
            report_rows.append(row)
            if emit:
                emit("item", item={
                    "i": seq, "kind": it["kind"], "group": it["kind"],
                    "state": state, "ok": state == "完整",
                    "name": os.path.basename(path), "when": item_when,
                    "desc": row["描述"], "fromusr": sender,
                    "lid": lid, "local_id": lid, "path": path,
                    "reason": "" if state == "完整" else _facade().REASONS.get(state, state),
                }, index=seq, total=stat["media"])

        # ---- 一包一 HTML ----
        html_path = os.path.join(sub_dir, "index.html")
        ok = True
        try:
            _facade().report_html.render({
                "title": title, "when": when, "who": folder, "fromusr": who,
                "stats": pstat, "entries": entries,
            }, html_path)
            stat["packs_ok"] += 1
            stat["html"] += 1
            state_zh = _facade().el.STATE_CHAT_HTML
        except Exception as e:  # noqa: BLE001 —— 单个包失败不能拖垮整批
            ok = False
            stat["packs_failed"] += 1
            state_zh = _facade().el.STATE_CHAT_HTML_FAIL
            reason = f"{type(e).__name__}: {e}"
            failed_packs.append({"local_id": lid, "title": title, "reason": reason})
            html_path = ""
            if emit:
                emit("pack", pack={"ok": False, "lid": lid, "title": title,
                                   "reason": reason})

        chat_items.append({
            "when": when, "type_zh": "聊天记录", "title": title,
            "state": state_zh,
            "summary": f"共 {len(rec['items'])} 条" + ("" if ok else "；HTML 生成失败"),
            "fromusr": who, "parent": lid, "path": html_path,
        })
        if ok and emit:
            emit("pack", pack={"ok": True, "lid": lid, "title": title, "reason": ""})

    stat["failed_packs"] = failed_packs
    return report_rows, chat_items, stat
