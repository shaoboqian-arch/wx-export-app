# -*- coding: utf-8 -*-
"""引擎基础设施：异常、环境/密钥定位、日期与类型口径、safe_call 与环境初始化。"""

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


def _facade():
    """动态回查 engine 薄门面，确保 patch("engine.xxx") 在运行时生效。"""
    mod = sys.modules.get("engine")
    if mod is None:
        import engine as mod
    return mod


class EngineError(Exception):
    pass

def _load():
    _facade().ensure_vendor()          # 源码态也能用 Crypto；冻结态自动跳过
    cd = _facade().core_dir()
    if cd not in sys.path:
        sys.path.insert(0, cd)
    import fav_export as fe
    import paths
    return fe, paths

def _date(s, label):
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        raise _facade().EngineError(f"{label} 必须是 YYYY-MM-DD，收到 {s!r}")

def _range(frm, to):
    a, b = _facade()._date(frm, "起始日期"), _facade()._date(to, "结束日期")
    if b < a:
        raise _facade().EngineError(f"结束日期 {to} 早于起始日期 {frm}")
    # 基线脚本的 --to 是半开区间；对外口径是「含当天」，故 +1 天
    return a, b, (b + dt.timedelta(days=1)).isoformat()

def _keys_state():
    home = os.path.expanduser("~")
    cfg = os.path.join(home, ".wechat-cli", "config.json")
    allkeys = os.path.join(home, ".wechat-cli", "all_keys.json")
    image_key = ""
    try:
        with open(cfg, encoding="utf-8") as f:
            image_key = (json.load(f).get("image_aes_key") or "").strip()
    except OSError:
        pass
    return {
        "db_keys": os.path.isfile(allkeys),
        "image_key": bool(image_key),
        "config_dir": os.path.join(home, ".wechat-cli"),
    }

def _resolve_root(explicit=None):
    """定位微信账号目录。

    优先用基线 paths.account_root()；它失配时（微信装在非默认位置、或
    config.json 的 db_dir 层级与其假设不同）退到内置候选扫描，避免用户在
    陌生电脑上卡在「找不到账号目录」。
    """
    if explicit:
        return os.path.abspath(explicit)
    _facade()._load()
    r = ""
    try:
        import paths as _paths
        r = _paths.account_root()
    except Exception:
        r = ""
    if r and os.path.isdir(os.path.join(r, "db_storage")):
        return r
    try:
        rs = _facade()._wxkeys().candidate_roots()
    except Exception:
        rs = []
    if rs:
        return rs[0]["path"]
    if r:
        return r
    raise _facade().EngineError(
        "找不到微信账号目录：请在「初始化本机环境」里点「浏览…」，"
        "选择包含 db_storage 的账号目录")

def _setup(root=None, image_key=None):
    st = _facade()._keys_state()
    if not st["db_keys"]:
        raise _facade().EngineError(
            f"缺少数据库密钥 {os.path.join(st['config_dir'], 'all_keys.json')}；"
            "请在主界面点「初始化本机环境」提取")
    fe, _paths = _facade()._load()
    r = _facade()._resolve_root(root)
    fe.R = r
    fe.FAVDB = os.path.join(r, "db_storage", "favorite", "favorite.db")
    fe.FBASE = os.path.join(r, "business", "favorite")
    if not os.path.isfile(fe.FAVDB):
        raise _facade().EngineError(f"收藏库不存在：{fe.FAVDB}")
    fe.KEY = fe.resolve_key(image_key)
    return fe

def _kinds(kinds):
    if not kinds:
        return set(_facade().DEFAULT_KINDS)
    if isinstance(kinds, str):
        return {k.strip() for k in kinds.split(",") if k.strip()}
    return set(kinds)

def version():
    return {"name": "wx-fav-export", "version": _facade().VERSION}

def safe_call(fn, *a, **kw):
    """把任意异常转成结构化结果，供 GUI / MCP / CLI 共用。"""
    try:
        return fn(*a, **kw)
    except _facade().EngineError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc(limit=6)}

def _wxkeys():
    """core/ 在 sys.path 后按源码方式加载（冻结态走 _MEIPASS）。"""
    _facade()._load()
    import wxkeys
    return wxkeys

def candidate_roots():
    return _facade().safe_call(lambda: {"ok": True, "roots": _facade()._wxkeys().candidate_roots()})

def probe_env(root=None):
    return _facade().safe_call(_facade()._wxkeys().probe, root)

def setup_db_keys(db_dir, on_step=None):
    return _facade().safe_call(_facade()._wxkeys().extract_db_keys, db_dir, on_step=on_step)

def capture_image_key(root, on_tick=None, should_stop=None):
    return _facade().safe_call(_facade()._wxkeys().capture_image_key, root,
                     on_tick=on_tick, should_stop=should_stop)

def image_sample_count(root=None):
    """本机可用于校验密钥的容器样本数；为 0 说明还没点开过图片。"""
    def _do():
        wx = _facade()._wxkeys()
        r = root
        if not r:
            rs = wx.candidate_roots()
            r = rs[0]["path"] if rs else ""
        return {"ok": True, "count": len(wx.image_samples(r)) if r else 0}
    return _facade().safe_call(_do)

def set_account_root(root):
    """只写 config.json 的 db_dir，保留已有密钥。"""
    def _do():
        wx = _facade()._wxkeys()
        p = os.path.abspath(root)
        db = os.path.join(p, "db_storage")
        if not os.path.isdir(db):
            raise _facade().EngineError("该目录不是微信账号目录（缺少 db_storage）")
        cfg = wx.read_json(wx.CONFIG)
        if cfg.get("db_dir") == db:
            return {"ok": True, "db_dir": db}
        cfg["db_dir"] = db
        wx._atomic_write_json(wx.CONFIG, cfg)
        return {"ok": True, "db_dir": db}
    return _facade().safe_call(_do)

def set_image_key_manual(key):
    def _do():
        k = (key or "").strip()
        if re.fullmatch(r"[0-9a-fA-F]{32}", k):
            k = bytes.fromhex(k).decode("latin-1")
        if len(k) != 16 or not all(33 <= ord(c) <= 126 for c in k):
            raise _facade().EngineError("密钥应为 16 个可见字符（或 32 位十六进制）")
        wx = _facade()._wxkeys()
        roots = wx.candidate_roots()
        samples = wx.image_samples(roots[0]["path"]) if roots else []
        ok, hits = wx.verify_image_key(k.encode(), samples) if samples else (True, 0)
        if samples and not ok:
            raise _facade().EngineError(f"密钥未通过本机容器校验（命中 {hits}/{len(samples)}）")
        wx.save_image_key(k)
        return {"ok": True, "message": "已写入图片密钥"}
    return _facade().safe_call(_do)
