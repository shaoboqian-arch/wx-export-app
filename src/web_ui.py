# -*- coding: utf-8 -*-
"""微信收藏导出 · WebView2 液态玻璃界面本地桥接服务（仅绑定 127.0.0.1 随机端口）。"""
import datetime as dt
import inspect
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlparse

import engine
import export_list as el
import mcp_config
import media_gallery
from common import APP_NAME, VERSION, data_dir, prefs_path

_GALLERY_BOOT_LOCK = threading.Lock()

GROUPS = (("image", "图片"), ("video", "视频"), ("other", "其他资料"))
PHASES = (("index", "读取"), ("export", "导出"), ("report", "清单"), ("done", "完成"))


def _base_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _ui_dir():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "ui")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")


def _host_exe():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, "host", "GlassHost.exe")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "host", "bin", "GlassHost.exe")


def _icon_path():
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = os.path.join(sys._MEIPASS, "app.ico")
        if os.path.isfile(p):
            return p
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico")
    return p if os.path.isfile(p) else ""


def _load_prefs():
    try:
        with open(prefs_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_prefs(dest, frm, to, last_batch=""):
    try:
        p = prefs_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        cur = _load_prefs()
        cur.update(dest=dest, frm=frm, to=to)
        if last_batch:
            cur["last_batch"] = last_batch
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False)
    except OSError:
        pass


def _default_range():
    today = dt.date.today()
    return today.replace(day=1).isoformat(), today.isoformat()


def _blank_stats():
    return {g: {"total": 0, "ok": 0, "failed": 0} for g, _ in GROUPS}


class WeChatWebController:
    def __init__(self):
        self.lock = threading.Lock()
        prefs = _load_prefs()
        default_dest = os.path.join(os.path.expanduser("~"), "Desktop", "微信收藏导出")
        a, b = _default_range()

        self.dest = prefs.get("dest") or default_dest
        self.frm = prefs.get("frm") or a
        self.to = prefs.get("to") or b
        self.busy = False
        self.retrying = False
        self.env_ready = False
        self.env_info = {}
        self.env_message = ""
        self.last_batch = ""
        self._gallery_mgr = None
        self._gallery_local_srv = None
        self._gallery_base_url = ""
        self._gallery_token = ""
        self.panel_visible = False
        self.hint_visible = False
        self.phase = ""
        self.progress = {"value": 0, "max": 1, "indeterminate": False}
        self.stats = _blank_stats()
        self.failed = []
        self.pack_failed = []
        self.state_text = "正在检查环境…"
        self.state_level = "muted"
        self.full_state = ""

        self._restore_retry(prefs)
        threading.Thread(target=self.refresh_env, daemon=True).start()

    def _restore_retry(self, prefs):
        batch = (prefs or {}).get("last_batch") or ""
        if not batch or not os.path.isdir(batch):
            return
        try:
            st = engine.read_retry_state(batch)
            if not st.get("pending_lids"):
                return
            self.last_batch = batch
            rows = engine.read_batch_rows(batch)
            _items, failed, by_kind = engine._items_from_report(rows)
            self.stats = by_kind
            self.failed = failed
            self.phase = "done"
            self.panel_visible = True
            self.hint_visible = True
            self.set_state("上次导出还有未取到的原件，处理完后可直接补导", "text")
        except Exception:
            if batch and os.path.isdir(batch):
                self.last_batch = batch
                self.hint_visible = True
                self.set_state("发现可补导的上次批次，点「补导」继续", "text")

    def set_state(self, text, level="muted"):
        self.full_state = str(text or "")
        self.state_text = self.full_state
        self.state_level = level

    def snapshot(self):
        with self.lock:
            failed_rows = []
            for it in self.failed:
                label = it.get("display") or it.get("name") or el.display_name(it)
                if not str(label).strip() or str(label).strip() == "（无文件）":
                    label = el.display_name(it)
                failed_rows.append({"name": str(label), "reason": str(it.get("reason") or "")})
            for p in self.pack_failed:
                failed_rows.append({
                    "name": f'包：{p.get("title") or "（无标题）"}',
                    "reason": str(p.get("reason") or "HTML 生成失败"),
                })
            return {
                "app": APP_NAME,
                "version": VERSION,
                "dest": self.dest,
                "frm": self.frm,
                "to": self.to,
                "busy": self.busy,
                "retrying": self.retrying,
                "env_ready": self.env_ready,
                "env_message": self.env_message,
                "env_info": dict(self.env_info),
                "last_batch": self.last_batch,
                "has_folder": bool(self.last_batch and os.path.isdir(self.last_batch)),
                "panel_visible": self.panel_visible,
                "hint_visible": self.hint_visible,
                "phase": self.phase,
                "progress": dict(self.progress),
                "stats": {k: dict(v) for k, v in self.stats.items()},
                "failed": failed_rows,
                "failed_count": len(self.failed),
                "pack_failed_count": len(self.pack_failed),
                "state_text": self.state_text,
                "state_level": self.state_level,
                "full_state": self.full_state,
            }

    def refresh_env(self):
        payload = engine.safe_call(engine.status)
        with self.lock:
            self.env_info = payload if isinstance(payload, dict) else {}
            self.env_ready = bool(self.env_info.get("ready"))
            missing = []
            if not self.env_info.get("account_root"):
                missing.append("微信账号目录")
            if not self.env_info.get("db_keys"):
                missing.append("数据库密钥")
            if not self.env_info.get("image_key"):
                missing.append("图片密钥")
            if self.env_ready:
                self.env_message = ""
                if not self.busy and not self.hint_visible:
                    self.set_state("已就绪", "ok")
            else:
                msg = ("点「初始化本机环境」补齐：" + "、".join(missing)) if missing else (
                    self.env_info.get("message") or "环境未就绪")
                self.env_message = msg
                if not self.busy:
                    short = ("缺少" + "、".join(missing)) if missing else (
                        self.env_info.get("message") or "环境未就绪")
                    self.set_state(short, "err")
        return self.env_info

    def _on_event(self, e):
        typ = (e or {}).get("type")
        with self.lock:
            if typ == "phase":
                self.phase = e.get("name", "")
            elif typ == "pack":
                p = e.get("pack") or {}
                if not p.get("ok"):
                    self.pack_failed.append(p)
            elif typ == "item":
                total = int(e.get("total") or 0)
                index = int(e.get("index") or 0)
                if total > 0:
                    self.progress = {"value": index, "max": total, "indeterminate": False}
                if self.retrying:
                    return
                it = e.get("item") or {}
                g = it.get("group")
                if g in self.stats:
                    self.stats[g]["total"] += 1
                    self.stats[g]["ok" if it.get("ok") else "failed"] += 1
                if not it.get("ok"):
                    self.failed.append(it)

    def start_export(self, dest, frm, to):
        dest = str(dest or "").strip()
        frm = str(frm or "").strip()
        to = str(to or "").strip()
        with self.lock:
            if self.busy:
                return {"ok": False, "error": "导出正在进行中"}
            if not self.env_ready:
                return {"ok": False, "error": "环境未就绪，请先初始化本机环境"}
        if not dest:
            return {"ok": False, "error": "请选择目标文件夹"}
        for label, val in (("起始日期", frm), ("结束日期", to)):
            try:
                dt.datetime.strptime(val, "%Y-%m-%d")
            except ValueError:
                return {"ok": False, "error": f"{label}格式：YYYY-MM-DD"}
        if dt.date.fromisoformat(to) < dt.date.fromisoformat(frm):
            return {"ok": False, "error": "结束日期早于起始日期"}

        with self.lock:
            self.dest, self.frm, self.to = dest, frm, to
            self.busy = True
            self.retrying = False
            self.last_batch = ""
            self.stats = _blank_stats()
            self.failed = []
            self.pack_failed = []
            self.phase = "index"
            self.panel_visible = True
            self.hint_visible = False
            self.progress = {"value": 0, "max": 1, "indeterminate": True}
            self.set_state("正在读取收藏库…", "muted")
        _save_prefs(dest, frm, to)

        def work():
            r = engine.safe_call(
                engine.export, frm, to, dest,
                on_progress=lambda m: self._set_progress_text(m),
                on_event=self._on_event,
            )
            self._finish_export(r, retried=False)

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def start_retry(self):
        with self.lock:
            if self.busy or not self.last_batch:
                return {"ok": False, "error": "没有可补导的批次"}
            batch = self.last_batch
            self.busy = True
            self.retrying = True
            self.phase = "index"
            self.panel_visible = True
            self.progress = {"value": 0, "max": 1, "indeterminate": True}
            self.set_state("正在补导未取到的原件…", "muted")

        def work():
            r = engine.safe_call(
                engine.retry_missing, batch,
                on_progress=lambda m: self._set_progress_text(m),
                on_event=self._on_event,
            )
            self._finish_export(r, retried=True)

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def _set_progress_text(self, text):
        with self.lock:
            if self.busy:
                self.set_state(text, "muted")

    def _finish_export(self, payload, retried=False):
        with self.lock:
            self.busy = False
            self.retrying = False
            self.progress = {"value": 1, "max": 1, "indeterminate": False}
            if payload and payload.get("ok"):
                self.last_batch = payload.get("batch_path") or self.last_batch
                _save_prefs(self.dest, self.frm, self.to, self.last_batch)
                if payload.get("by_kind"):
                    self.stats = payload["by_kind"]
                if payload.get("failed_items") is not None:
                    self.failed = payload["failed_items"]
                self.phase = "done"
                self.env_message = payload.get("warning") or ""
                failed_n = int(payload.get("failed_count") or 0)
                if retried:
                    upgraded = int(payload.get("upgraded") or 0)
                    if failed_n == 0:
                        self.set_state("补导完成，本批原件已全部取到", "ok")
                        self.hint_visible = False
                    else:
                        self.set_state(f"补导完成，升格 {upgraded} 条，仍有 {failed_n} 条未取到原件", "text")
                        self.hint_visible = True
                else:
                    self.set_state(el.format_done_status(payload), "ok")
                    self.hint_visible = failed_n > 0
            else:
                err = (payload or {}).get("error") or "导出失败"
                self.set_state(err, "err")
                self.env_message = ""
                if retried and self.failed:
                    self.hint_visible = True

    def _ensure_gallery_manager(self):
        # 兼容 object.__new__ 绕过 __init__ 的控制器实例
        mgr = getattr(self, "_gallery_mgr", None)
        if mgr is None:
            mgr = media_gallery.GalleryManager()
            self._gallery_mgr = mgr
        return mgr

    def _gallery_runtime_url(self, sid, mgr):
        """复用 create_server 已挂载的画廊路由；独立调用时惰性启动 127.0.0.1 临时画廊服务。"""
        base = getattr(self, "_gallery_base_url", "")
        tok = getattr(self, "_gallery_token", "") or ""
        if base:
            qs = {"sid": sid}
            if tok:
                qs["token"] = tok
            return f"{base}/gallery/?{urlencode(qs)}"
        with _GALLERY_BOOT_LOCK:
            base = getattr(self, "_gallery_base_url", "")
            if not base:
                srv, port, tok = media_gallery.create_gallery_server(manager=mgr)
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                self._gallery_local_srv = srv
                self._gallery_base_url = f"http://127.0.0.1:{port}"
                self._gallery_token = tok
            qs = {"sid": sid}
            if tok:
                qs["token"] = tok
            return f"{self._gallery_base_url}/gallery/?{urlencode(qs)}"

    def open_folder(self, mode="gallery"):
        with self.lock:
            p = self.last_batch
        if not p or not os.path.isdir(p):
            return {"ok": False, "error": "目录不存在"}
        mode = str(mode or "gallery").strip().lower()

        def _open_explorer(fallback=False):
            os.startfile(p)
            return {"ok": True, "mode": "explorer-fallback" if fallback else "explorer"}

        if mode == "explorer":
            try:
                return _open_explorer(False)
            except OSError as e:
                return {"ok": False, "error": str(e)}

        # 默认内置画廊模式；找不到资产或窗口拉起失败时优雅回退系统资源管理器
        if os.path.isfile(media_gallery.gallery_index_html_path()):
            try:
                mgr = self._ensure_gallery_manager()
                title = os.path.basename(os.path.normpath(p)) or p
                sid = mgr.register_roots([p], title=title, profile="auto")
                url = self._gallery_runtime_url(sid, mgr)
                if media_gallery.open_gallery_window(url, title=title):
                    return {"ok": True, "mode": "gallery", "url": url, "sid": sid}
            except Exception:
                pass
        try:
            return _open_explorer(True)
        except OSError as e:
            return {"ok": False, "error": str(e)}

    def settings_status(self):
        cmd, _args = mcp_config.current_command()
        return {
            "ok": True,
            "command": cmd,
            "fragment": mcp_config.fragment_text(),
            "inspect": mcp_config.inspect_config(),
            "env": self.env_info or engine.safe_call(engine.status),
        }


class _Handler(BaseHTTPRequestHandler):
    controller = None
    token = ""
    ui_root = ""
    gallery_manager = None

    def log_message(self, format, *args):
        return

    def _get_gallery_manager(self):
        mgr = getattr(self, "gallery_manager", None)
        if mgr is None and self.controller is not None:
            mgr = getattr(self.controller, "_gallery_mgr", None)
        if mgr is None:
            mgr = media_gallery.GalleryManager()
            if self.controller is not None:
                self.controller._gallery_mgr = mgr
        self.gallery_manager = mgr
        return mgr

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _check_token(self):
        got = self.headers.get("X-Auth-Token") or ""
        return bool(got) and secrets.compare_digest(got, self.token)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or "0")
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 2 * 1024 * 1024))
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _serve_static(self, rel_path):
        rel = rel_path.lstrip("/") or "index.html"
        if ".." in rel or rel.startswith("/"):
            self.send_error(403)
            return
        full = os.path.normpath(os.path.join(self.ui_root, rel))
        if not full.startswith(os.path.normpath(self.ui_root)):
            self.send_error(403)
            return
        if not os.path.isfile(full):
            self.send_error(404)
            return
        ctype, _ = mimetypes.guess_type(full)
        if full.endswith(".woff2"):
            ctype = "font/woff2"
        elif full.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif full.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif full.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        with open(full, "rb") as f:
            data = f.read()
        if full.endswith("index.html"):
            inject = f'<script>window.__APP_TOKEN__={json.dumps(self.token)};</script>'.encode("utf-8")
            data = data.replace(b"</head>", inject + b"</head>", 1)
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if media_gallery.is_gallery_path(path):
            media_gallery.dispatch_gallery_get(self, self._get_gallery_manager(), token=self.token)
            return
        if path.startswith("/api/"):
            if not self._check_token():
                self._send_json(403, {"ok": False, "error": "unauthorized"})
                return
            if path == "/api/state":
                self._send_json(200, self.controller.snapshot())
                return
            if path == "/api/settings/status":
                self._send_json(200, self.controller.settings_status())
                return
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        self._serve_static(path)

    def do_HEAD(self):
        parsed = urlparse(self.path)
        if media_gallery.is_gallery_path(parsed.path):
            media_gallery.dispatch_gallery_get(self, self._get_gallery_manager(), token=self.token)
            return
        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/gallery/"):
            data = self._read_json()
            media_gallery.dispatch_gallery_post(self, data, self._get_gallery_manager(), token=self.token)
            return
        if not path.startswith("/api/"):
            self.send_error(404)
            return
        if not self._check_token():
            self._send_json(403, {"ok": False, "error": "unauthorized"})
            return
        data = self._read_json()
        if path == "/api/export":
            res = self.controller.start_export(data.get("dest"), data.get("frm"), data.get("to"))
            self._send_json(200, res)
        elif path == "/api/retry":
            self._send_json(200, self.controller.start_retry())
        elif path == "/api/open-folder":
            fn = self.controller.open_folder
            mode = str(data.get("mode") or "gallery")
            try:
                params = inspect.signature(fn).parameters
                takes_mode = "mode" in params or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            except (TypeError, ValueError):
                takes_mode = True
            self._send_json(200, fn(mode=mode) if takes_mode else fn())
        elif path == "/api/settings/write-mcp":
            self._send_json(200, engine.safe_call(mcp_config.merge_into))
        elif path == "/api/settings/test-mcp":
            self._send_json(200, engine.safe_call(mcp_config.test_connection))
        elif path == "/api/settings/refresh-env":
            info = self.controller.refresh_env()
            self._send_json(200, {"ok": True, "env": info})
        elif path == "/api/setup/candidates":
            self._send_json(200, engine.safe_call(engine.candidate_roots))
        elif path == "/api/setup/db-keys":
            root = str(data.get("root") or "").strip()
            if not root:
                self._send_json(200, {"ok": False, "error": "请先选择微信账号目录"})
                return
            res = engine.safe_call(engine.setup_db_keys, os.path.join(root, "db_storage"))
            self.controller.refresh_env()
            self._send_json(200, res)
        elif path == "/api/setup/image-key":
            root = str(data.get("root") or "").strip() or None
            res = engine.safe_call(engine.capture_image_key, root)
            self.controller.refresh_env()
            self._send_json(200, res)
        else:
            self._send_json(404, {"ok": False, "error": "not found"})


def create_server(controller=None, token=None):
    ctrl = controller or WeChatWebController()
    tok = token or secrets.token_urlsafe(24)
    ui_dir_path = _ui_dir()
    mgr = getattr(ctrl, "_gallery_mgr", None)
    if mgr is None:
        mgr = media_gallery.GalleryManager()
        ctrl._gallery_mgr = mgr

    class BoundHandler(_Handler):
        controller = ctrl
        token = tok
        ui_root = ui_dir_path
        gallery_manager = mgr

    srv = ThreadingHTTPServer(("127.0.0.1", 0), BoundHandler)
    port = srv.server_address[1]
    try:
        ctrl._gallery_base_url = f"http://127.0.0.1:{port}"
        ctrl._gallery_token = tok
    except Exception:
        pass
    return srv, port, tok, ctrl


def run():
    host = _host_exe()
    ui_root = _ui_dir()
    if not os.path.isfile(host) or not os.path.isfile(os.path.join(ui_root, "index.html")):
        return False
    srv, port, _tok, _ctrl = create_server()
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{port}/index.html"
        userdata = os.path.join(
            os.environ.get("LOCALAPPDATA") or data_dir(),
            "微信收藏导出", "WebView2",
        )
        cmd = [
            host,
            "--url", url,
            "--title", f"{APP_NAME}  {VERSION}",
            "--width", "620",
            "--height", "306",
            "--min-width", "580",
            "--min-height", "280",
            "--userdata", userdata,
            "--parent-pid", str(os.getpid()),
        ]
        ico = _icon_path()
        if ico:
            cmd.extend(["--icon", ico])
        proc = subprocess.Popen(cmd, cwd=os.path.dirname(host))
        rc = proc.wait()
        if rc == 42:
            return False
        return True
    except Exception:
        return False
    finally:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
