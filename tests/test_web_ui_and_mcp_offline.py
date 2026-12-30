# -*- coding: utf-8 -*-
"""Web 桥接服务与 MCP stdio 服务的纯离线单测。

不启动真实窗口、不连接真实微信目录、不读写本机配置：
请求只发往 127.0.0.1 临时端口，MCP 输出重定向到内存缓冲。
"""
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import mcp_server  # noqa: E402
import web_ui  # noqa: E402


def bare_controller():
    """绕过 __init__ 构造控制器：不读 prefs、不探测真实微信环境、不起后台线程。"""
    ctrl = object.__new__(web_ui.WeChatWebController)
    ctrl.lock = threading.Lock()
    ctrl.dest = ""
    ctrl.frm = "2026-01-01"
    ctrl.to = "2026-01-31"
    ctrl.busy = False
    ctrl.retrying = False
    ctrl.env_ready = False
    ctrl.env_info = {}
    ctrl.env_message = ""
    ctrl.last_batch = ""
    ctrl.panel_visible = False
    ctrl.hint_visible = False
    ctrl.phase = ""
    ctrl.progress = {"value": 0, "max": 1, "indeterminate": False}
    ctrl.stats = web_ui._blank_stats()
    ctrl.failed = []
    ctrl.pack_failed = []
    ctrl.state_text = ""
    ctrl.state_level = "muted"
    ctrl.full_state = ""
    return ctrl


class WebControllerTests(unittest.TestCase):
    def test_helpers(self):
        a, b = web_ui._default_range()
        self.assertRegex(a, r"^\d{4}-\d{2}-01$")
        self.assertRegex(b, r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(web_ui._blank_stats(),
                         {"image": {"total": 0, "ok": 0, "failed": 0},
                          "video": {"total": 0, "ok": 0, "failed": 0},
                          "other": {"total": 0, "ok": 0, "failed": 0}})

    def test_snapshot_and_state(self):
        ctrl = bare_controller()
        ctrl.set_state("已就绪", "ok")
        self.assertEqual(ctrl.state_text, "已就绪")
        self.assertEqual(ctrl.full_state, "已就绪")
        self.assertEqual(ctrl.state_level, "ok")
        ctrl.failed = [
            {"display": "某图", "reason": "只有缩略图"},
            {"display": "（无文件）", "when": "2026-01-02 10:00:00", "kind": "video",
             "state": "未定位本体"},
        ]
        ctrl.pack_failed = [{"title": "包一", "reason": "写入失败"}]
        snap = ctrl.snapshot()
        self.assertEqual(snap["app"], web_ui.APP_NAME)
        self.assertEqual(snap["version"], web_ui.VERSION)
        self.assertEqual(snap["failed"][0], {"name": "某图", "reason": "只有缩略图"})
        self.assertEqual(snap["failed"][1]["name"], "2026-01-02 视频")
        self.assertEqual(snap["failed"][2], {"name": "包：包一", "reason": "写入失败"})
        self.assertEqual(snap["failed_count"], 2)
        self.assertEqual(snap["pack_failed_count"], 1)
        self.assertFalse(snap["has_folder"])

    def test_on_event_updates_stats_and_failed(self):
        ctrl = bare_controller()
        ctrl._on_event({"type": "phase", "name": "export"})
        self.assertEqual(ctrl.phase, "export")
        ctrl._on_event({"type": "item", "total": 4, "index": 2,
                        "item": {"group": "image", "ok": True}})
        ctrl._on_event({"type": "item", "total": 4, "index": 3,
                        "item": {"group": "video", "ok": False, "reason": "缺"}})
        self.assertEqual(ctrl.progress, {"value": 3, "max": 4, "indeterminate": False})
        self.assertEqual(ctrl.stats["image"], {"total": 1, "ok": 1, "failed": 0})
        self.assertEqual(ctrl.stats["video"], {"total": 1, "ok": 0, "failed": 1})
        self.assertEqual(len(ctrl.failed), 1)
        ctrl._on_event({"type": "pack", "pack": {"ok": True}})
        self.assertEqual(ctrl.pack_failed, [])
        ctrl._on_event({"type": "pack", "pack": {"ok": False, "title": "坏包"}})
        self.assertEqual(len(ctrl.pack_failed), 1)

        # 补导期间不重复累计分类统计
        ctrl.retrying = True
        ctrl._on_event({"type": "item", "total": 4, "index": 4,
                        "item": {"group": "image", "ok": False}})
        self.assertEqual(ctrl.stats["image"]["total"], 1)
        self.assertEqual(len(ctrl.failed), 1)
        self.assertEqual(ctrl.progress["value"], 4)

    def test_start_export_validation(self):
        ctrl = bare_controller()
        ctrl.busy = True
        self.assertEqual(ctrl.start_export("d", "2026-01-01", "2026-01-02"),
                         {"ok": False, "error": "导出正在进行中"})
        ctrl.busy = False
        r = ctrl.start_export("d", "2026-01-01", "2026-01-02")
        self.assertFalse(r["ok"])
        self.assertIn("环境未就绪", r["error"])
        ctrl.env_ready = True
        r = ctrl.start_export("", "2026-01-01", "2026-01-02")
        self.assertFalse(r["ok"])
        self.assertIn("目标文件夹", r["error"])
        r = ctrl.start_export("d", "2026/01/01", "2026-01-02")
        self.assertEqual(r, {"ok": False, "error": "起始日期格式：YYYY-MM-DD"})
        r = ctrl.start_export("d", "2026-01-01", "bad")
        self.assertEqual(r, {"ok": False, "error": "结束日期格式：YYYY-MM-DD"})
        r = ctrl.start_export("d", "2026-02-02", "2026-01-01")
        self.assertEqual(r, {"ok": False, "error": "结束日期早于起始日期"})

    def test_start_export_success_sets_busy_without_real_work(self):
        ctrl = bare_controller()
        ctrl.env_ready = True
        started = []

        class FakeThread:
            def __init__(self, target=None, daemon=None, **kw):
                started.append(target)

            def start(self):
                return None

        with mock.patch.object(web_ui, "_save_prefs") as saved, \
                mock.patch.object(web_ui.threading, "Thread", FakeThread):
            r = ctrl.start_export("D:/out", "2026-01-01", "2026-01-02")
        self.assertEqual(r, {"ok": True})
        self.assertTrue(ctrl.busy)
        self.assertEqual(ctrl.phase, "index")
        self.assertEqual(ctrl.dest, "D:/out")
        self.assertEqual(len(started), 1)
        saved.assert_called_once_with("D:/out", "2026-01-01", "2026-01-02")

    def test_start_retry_requires_batch(self):
        ctrl = bare_controller()
        self.assertEqual(ctrl.start_retry(), {"ok": False, "error": "没有可补导的批次"})
        ctrl.busy = True
        ctrl.last_batch = "somewhere"
        self.assertEqual(ctrl.start_retry(), {"ok": False, "error": "没有可补导的批次"})

    def test_finish_export_states(self):
        ctrl = bare_controller()
        ctrl.busy = True
        ctrl.retrying = True
        ctrl._save_prefs = lambda *a, **kw: None
        ctrl._finish_export({
            "ok": True, "by_kind": {"image": {"total": 2, "ok": 1, "failed": 1}},
            "failed_items": [{"kind": "image"}], "failed_count": 1,
            "upgraded": 1,
        }, retried=True)
        self.assertFalse(ctrl.busy)
        self.assertEqual(ctrl.phase, "done")
        self.assertEqual(ctrl.state_level, "text")
        self.assertIn("升格 1 条", ctrl.state_text)
        self.assertTrue(ctrl.hint_visible)
        self.assertEqual(ctrl.stats["image"]["total"], 2)

        ctrl._finish_export({"ok": False, "error": "磁盘已满"}, retried=False)
        self.assertEqual(ctrl.state_text, "磁盘已满")
        self.assertEqual(ctrl.state_level, "err")
        self.assertEqual(ctrl.env_message, "")

        ctrl._finish_export({
            "ok": True, "failed_count": 0, "written": 1, "total": 1,
            "counts": {"完整": 1}, "batch_path": "D:/batch",
        }, retried=True)
        self.assertEqual(ctrl.state_text, "补导完成，本批原件已全部取到")
        self.assertEqual(ctrl.state_level, "ok")
        self.assertFalse(ctrl.hint_visible)
        self.assertEqual(ctrl.last_batch, "D:/batch")

    def test_open_folder_missing(self):
        ctrl = bare_controller()
        self.assertEqual(ctrl.open_folder(), {"ok": False, "error": "目录不存在"})


class WebHttpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ui_root = self._tmp.name
        for rel, text in (("index.html", "<html><head><title>t</title></head><body>hi</body></html>"),
                          ("style.css", "body{color:#fff}"),
                          ("app.js", "console.log(1);")):
            with open(os.path.join(self.ui_root, rel), "w", encoding="utf-8") as f:
                f.write(text)
        self.calls = []

        class Stub:
            last_batch = ""
            token = "tok-abc"

            def snapshot(self):
                return {"ok": True, "app": "stub"}

            def settings_status(self):
                return {"ok": True, "command": "stub"}

            def start_export(self, dest, frm, to):
                self.calls = getattr(self, "calls", []) + [("export", dest, frm, to)]
                return {"ok": True, "dest": dest}

            def start_retry(self):
                return {"ok": True, "retry": True}

            def open_folder(self):
                return {"ok": False, "error": "目录不存在"}

        self.stub = Stub()
        stub = self.stub
        handler = type("BoundHandler", (web_ui._Handler,), {
            "controller": stub,
            "token": "tok-abc",
            "ui_root": self.ui_root,
        })
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(2)
        self._tmp.cleanup()

    def request(self, method, path, body=None, token=None):
        headers = {}
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        if token is not None:
            headers["X-Auth-Token"] = token
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def test_api_requires_token(self):
        code, _, raw = self.request("GET", "/api/state")
        self.assertEqual(code, 403)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": False, "error": "unauthorized"})
        code, _, _ = self.request("GET", "/api/state", token="wrong")
        self.assertEqual(code, 403)
        code, _, raw = self.request("GET", "/api/state", token="tok-abc")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "app": "stub"})
        code, _, raw = self.request("GET", "/api/settings/status", token="tok-abc")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["command"], "stub")
        code, _, raw = self.request("GET", "/api/unknown", token="tok-abc")
        self.assertEqual(code, 404)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "not found")

    def test_post_routes_and_body_parsing(self):
        code, _, raw = self.request("POST", "/api/export", body={"dest": "x"})
        self.assertEqual(code, 403)
        code, _, raw = self.request("POST", "/api/export", token="tok-abc",
                                    body={"dest": "D:/o", "frm": "2026-01-01", "to": "2026-01-02"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "dest": "D:/o"})
        self.assertEqual(self.stub.calls, [("export", "D:/o", "2026-01-01", "2026-01-02")])
        code, _, raw = self.request("POST", "/api/retry", token="tok-abc", body={})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["retry"])
        code, _, raw = self.request("POST", "/api/open-folder", token="tok-abc", body={})
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": False, "error": "目录不存在"})
        # 非法 JSON 按空对象处理；未知 /api 路由返回 404 JSON
        code, _, raw = self.request("POST", "/api/export", token="tok-abc", body=b"{bad")
        self.assertEqual(code, 200)
        self.assertEqual(self.stub.calls[-1], ("export", None, None, None))
        code, _, raw = self.request("POST", "/api/nope", token="tok-abc", body={})
        self.assertEqual(code, 404)
        self.assertEqual(json.loads(raw.decode("utf-8"))["error"], "not found")
        # setup/db-keys 缺 root 时直接拦截，不触碰引擎
        code, _, raw = self.request("POST", "/api/setup/db-keys", token="tok-abc", body={})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")),
                         {"ok": False, "error": "请先选择微信账号目录"})

    def test_non_api_post_and_static_states(self):
        code, _, raw = self.request("POST", "/index.html", body={})
        self.assertEqual(code, 404)
        code, headers, raw = self.request("GET", "/index.html")
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        text = raw.decode("utf-8")
        self.assertIn("window.__APP_TOKEN__", text)
        self.assertIn('"tok-abc"', text)
        self.assertIn("</head>", text)
        code, headers, _ = self.request("GET", "/style.css")
        self.assertEqual(code, 200)
        self.assertIn("text/css", headers.get("Content-Type", ""))
        code, headers, _ = self.request("GET", "/app.js")
        self.assertEqual(code, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        code, _, _ = self.request("GET", "/missing.css")
        self.assertEqual(code, 404)
        code, _, _ = self.request("GET", "/../outside.txt")
        self.assertEqual(code, 403)


class FakeStdout:
    def __init__(self):
        self.buffer = io.BytesIO()


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self._old_stdout = mcp_server.sys.stdout
        self._old_mode = mcp_server._FRAME_MODE
        self._old_exit = mcp_server._EXIT
        mcp_server._EXIT = False
        mcp_server._FRAME_MODE = "line"
        self.fake = FakeStdout()
        mcp_server.sys.stdout = self.fake

    def tearDown(self):
        mcp_server.sys.stdout = self._old_stdout
        mcp_server._FRAME_MODE = self._old_mode
        mcp_server._EXIT = self._old_exit

    def output(self):
        raw = self.fake.buffer.getvalue()
        self.fake.buffer = io.BytesIO()
        return raw

    def parse_lines(self, raw):
        return [json.loads(line) for line in raw.decode("ascii").splitlines() if line]

    def test_send_line_and_lsp_frames_are_ascii(self):
        mcp_server._send({"jsonrpc": "2.0", "id": 1, "result": {"中文": "值"}})
        raw = self.output()
        self.assertTrue(raw.endswith(b"\n"))
        raw.decode("ascii")
        self.assertIn(b"\\u4e2d\\u6587", raw)
        self.assertEqual(json.loads(raw.decode("ascii"))["result"], {"中文": "值"})

        mcp_server._FRAME_MODE = "lsp"
        mcp_server._send({"jsonrpc": "2.0", "id": 2, "result": {}})
        raw = self.output()
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"Content-Length: "))
        self.assertEqual(int(head.split(b":", 1)[1]), len(body))
        self.assertEqual(json.loads(body.decode("ascii"))["id"], 2)

    def test_initialize_ping_tools_and_capabilities(self):
        mcp_server._handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26"}})
        res = self.parse_lines(self.output())[0]["result"]
        self.assertEqual(res["protocolVersion"], "2025-03-26")
        self.assertEqual(res["serverInfo"]["name"], mcp_server.MCP_SERVER_NAME)
        self.assertEqual(res["serverInfo"]["version"], mcp_server.VERSION)
        self.assertIn("tools", res["capabilities"])
        self.assertTrue(res["instructions"])

        mcp_server._handle({"jsonrpc": "2.0", "id": 2, "method": "initialize"})
        res = self.parse_lines(self.output())[0]["result"]
        self.assertEqual(res["protocolVersion"], mcp_server.PROTOCOL_FALLBACK)

        mcp_server._handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {})
        mcp_server._handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        tools = self.parse_lines(self.output())[0]["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools),
                         ["wx_export", "wx_preflight", "wx_retry", "wx_status"])
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertIn("description", t)

        mcp_server._handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(self.output(), b"")
        for method, key in (("resources/list", "resources"),
                            ("resources/templates/list", "resourceTemplates"),
                            ("prompts/list", "prompts")):
            mcp_server._handle({"jsonrpc": "2.0", "id": 5, "method": method})
            self.assertEqual(self.parse_lines(self.output())[0]["result"], {key: []})
        mcp_server._handle({"jsonrpc": "2.0", "id": 6, "method": "resources/read"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {"contents": []})
        mcp_server._handle({"jsonrpc": "2.0", "id": 7, "method": "completion/complete"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"]["completion"]["total"], 0)
        mcp_server._handle({"jsonrpc": "2.0", "id": 8, "method": "logging/setLevel"})
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {})
        mcp_server._handle({"jsonrpc": "2.0", "id": 9, "method": "no/such/method"})
        err = self.parse_lines(self.output())[0]["error"]
        self.assertEqual(err["code"], -32601)
        self.assertIn("no/such/method", err["message"])
        self.assertIsNone(mcp_server._handle({"jsonrpc": "2.0", "method": "no/such/method"}))

        mcp_server._handle({"jsonrpc": "2.0", "id": 10, "method": "shutdown"})
        self.assertTrue(mcp_server._EXIT)
        self.assertEqual(self.parse_lines(self.output())[0]["result"], {})

    def test_dispatch_parse_and_invalid_request(self):
        mcp_server._dispatch("{bad")
        resp = self.parse_lines(self.output())[0]
        self.assertEqual(resp["error"]["code"], -32700)
        self.assertIsNone(resp["id"])

        mcp_server._dispatch("123")
        self.assertEqual(self.parse_lines(self.output())[0]["error"]["code"], -32600)

        mcp_server._dispatch(json.dumps([
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]))
        ids = [x["id"] for x in self.parse_lines(self.output())]
        self.assertEqual(ids, [1, 2])

    def test_call_tool_argument_guards_and_validation(self):
        res = mcp_server._call_tool("wx_status", ["not", "dict"])
        self.assertTrue(res["isError"])
        self.assertIn("arguments 必须是对象", json.loads(res["content"][0]["text"])["error"])

        res = mcp_server._call_tool("no_such_tool", {})
        self.assertTrue(res["isError"])
        self.assertIn("未知工具", json.loads(res["content"][0]["text"])["error"])

        res = mcp_server._call_tool("wx_export", {})
        self.assertTrue(res["isError"])
        body = json.loads(res["content"][0]["text"])
        self.assertFalse(body["ok"])
        self.assertIn("起始日期", body["error"])

        res = mcp_server._call_tool("wx_preflight",
                                    {"from": "2026-02-02", "to": "2026-01-01"})
        self.assertTrue(res["isError"])
        body = json.loads(res["content"][0]["text"])
        self.assertIn("结束日期", body["error"])

        res = mcp_server._call_tool("wx_retry", {"batch_path": ""})
        self.assertTrue(res["isError"])
        body = json.loads(res["content"][0]["text"])
        self.assertIn("补导", body["error"])

    def test_tools_call_dispatch_injects_elapsed_and_wraps_errors(self):
        with mock.patch.object(mcp_server.engine, "status",
                               lambda root=None: {"ok": True, "ready": False}):
            mcp_server._handle({"jsonrpc": "2.0", "id": 21, "method": "tools/call",
                                "params": {"name": "wx_status", "arguments": {}}})
        resp = self.parse_lines(self.output())[0]
        self.assertEqual(resp["id"], 21)
        self.assertFalse(resp["result"]["isError"])
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(body["ok"])
        self.assertIsInstance(body["elapsed_ms"], int)
        self.assertGreaterEqual(body["elapsed_ms"], 0)

        with mock.patch.object(mcp_server, "_call_tool", side_effect=RuntimeError("炸了")), \
                mock.patch.object(mcp_server.sys, "stderr", io.StringIO()):
            mcp_server._handle({"jsonrpc": "2.0", "id": 22, "method": "tools/call",
                                "params": {"name": "wx_status", "arguments": {}}})
        resp = self.parse_lines(self.output())[0]
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("炸了", resp["result"]["content"][0]["text"])


class WebGalleryIntegrationTests(unittest.TestCase):
    """画廊挂载与双模式 open_folder 的离线增量测试（兼容 bare_controller）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.batch = os.path.join(self._tmp.name, "批次目录")
        os.makedirs(os.path.join(self.batch, "发送人甲"), exist_ok=True)
        with open(os.path.join(self.batch, "发送人甲", "说明.pdf"), "wb") as f:
            f.write(b"%PDF-1.4 test")
        self._servers = []
        self._threads = []

    def tearDown(self):
        for srv in self._servers:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        for t in self._threads:
            t.join(3)
        self._tmp.cleanup()

    def track_server(self, srv):
        self._servers.append(srv)
        return srv

    def _start_web_server(self, ctrl, token="web-tok"):
        srv, port, tok, _ = web_ui.create_server(controller=ctrl, token=token)
        self.track_server(srv)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self._threads.append(t)
        return port, tok

    def http(self, port, method, path, body=None, token=None):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        if token is not None:
            headers["X-Auth-Token"] = token
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def test_bare_controller_gallery_default_explorer_and_fallback(self):
        ctrl = bare_controller()
        ctrl.last_batch = self.batch
        self.assertFalse(hasattr(ctrl, "_gallery_mgr") and ctrl._gallery_mgr is not None)

        with mock.patch.object(web_ui.os, "startfile") as startfile:
            r = ctrl.open_folder(mode="explorer")
            self.assertEqual(r, {"ok": True, "mode": "explorer"})
            startfile.assert_called_once_with(self.batch)
            startfile.reset_mock()

            with mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True) as win:
                rg = ctrl.open_folder()
                self.assertTrue(rg["ok"])
                self.assertEqual(rg["mode"], "gallery")
                self.assertIn("/gallery/?", rg["url"])
                self.assertIn("sid=", rg["url"])
                self.assertTrue(rg["url"].startswith("http://127.0.0.1:"))
                win.assert_called_once()
            startfile.assert_not_called()

            # 拉起窗口失败时优雅回退资源管理器
            with mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=False):
                rf = ctrl.open_folder("gallery")
                self.assertEqual(rf["mode"], "explorer-fallback")
                startfile.assert_called_once_with(self.batch)
                startfile.reset_mock()

            # 页面资产缺失时同样回退
            with mock.patch.object(web_ui.media_gallery, "gallery_index_html_path", return_value=""), \
                    mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True) as win2:
                rm = ctrl.open_folder()
                self.assertEqual(rm["mode"], "explorer-fallback")
                win2.assert_not_called()

        if getattr(ctrl, "_gallery_local_srv", None) is not None:
            self.track_server(ctrl._gallery_local_srv)

    def test_open_folder_via_create_server_uses_mounted_routes(self):
        ctrl = bare_controller()
        ctrl.last_batch = self.batch
        port, tok = self._start_web_server(ctrl, token="mounted-tok")
        self.assertEqual(ctrl._gallery_base_url, f"http://127.0.0.1:{port}")
        with mock.patch.object(web_ui.media_gallery, "open_gallery_window", return_value=True) as win:
            r = ctrl.open_folder("gallery")
        self.assertTrue(r["ok"])
        self.assertIn(f"http://127.0.0.1:{port}/gallery/", r["url"])
        self.assertIsNone(getattr(ctrl, "_gallery_local_srv", None))

        # 通过 create_server 挂载的路由直接取索引（X-Auth-Token 与 sid 能力均可）
        code, headers, raw = self.http(port, "GET", "/gallery/", token=None)
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn("window.__GALLERY_TOKEN__", raw.decode("utf-8"))

        sid = r["sid"]
        code2, _, raw2 = self.http(port, "GET", f"/api/gallery/index?sid={sid}&token={tok}", token=None)
        self.assertEqual(code2, 200)
        body = json.loads(raw2.decode("utf-8"))
        self.assertTrue(body["ok"])
        self.assertTrue(any(i["kind"] == "doc" for i in body["items"]))

        # /api/open-folder 传 mode=explorer 时调用资源管理器
        with mock.patch.object(web_ui.os, "startfile") as sf:
            code3, _, raw3 = self.http(port, "POST", "/api/open-folder",
                                       body={"mode": "explorer"}, token=tok)
            self.assertEqual(code3, 200)
            self.assertEqual(json.loads(raw3.decode("utf-8"))["mode"], "explorer")
            sf.assert_called_once_with(self.batch)

    def test_open_folder_legacy_stub_without_mode_param_still_works(self):
        ctrl = bare_controller()
        ctrl.last_batch = self.batch
        port, tok = self._start_web_server(ctrl, token="legacy-tok")

        class Legacy:
            last_batch = self.batch
            def snapshot(self): return {}
            def open_folder(self): return {"ok": True, "legacy": True}

        # 通过新起一个 Legacy 控制器服务验证 inspect 分支
        srv2, port2, tok2, _ = web_ui.create_server(controller=Legacy(), token="legacy2")
        self.track_server(srv2)
        t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
        t2.start()
        self._threads.append(t2)
        code, _, raw = self.http(port2, "POST", "/api/open-folder", body={}, token=tok2)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"ok": True, "legacy": True})
        self.assertIsNotNone(port)


if __name__ == "__main__":
    unittest.main()
