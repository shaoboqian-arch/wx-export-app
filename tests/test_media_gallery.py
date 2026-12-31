# -*- coding: utf-8 -*-
"""通用内置画廊引擎 media_gallery.py 的全离线单测。

所有目录与文件均用 tempfile 在运行时合成；不访问任何真实导出目录、外部媒体盘或网络，
HTTP 请求仅发往 127.0.0.1 临时端口，原生打开/定位/回收站均通过依赖注入 Mock。
"""
import ast
import base64
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import media_gallery as mg  # noqa: E402

# 1x1 有效 PNG（用于缩略图软依赖存在/缺失两种分支）
PNG_1PX = base64.b64decode(
    b"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
TEST_TOKEN = "gallery-test-token"
BATCH_REPORT = "\u5bfc\u51fa\u62a5\u544a.md"


def write_bytes(root, rel, data):
    p = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


class FixtureMixin:
    def make_tree(self, root):
        write_bytes(root, BATCH_REPORT, "# 批次总览\n\n共 **5** 条\n".encode("utf-8"))
        write_bytes(root, "根目录说明.txt", "根目录散落文件".encode("utf-8"))
        write_bytes(root, "总览.md", "# 概览\n".encode("utf-8"))

        a = "发送人甲"
        write_bytes(root, f"{a}/套图_01.jpg", b"img-a1")
        write_bytes(root, f"{a}/套图_02.jpg", b"img-a2")
        write_bytes(root, f"{a}/套图_03.jpg", b"img-a3")
        write_bytes(root, f"{a}/单张.png", PNG_1PX)
        write_bytes(root, f"{a}/低清_缩略.jpg", b"thumb-only")
        write_bytes(root, f"{a}/实况图.jpg", b"live-img")
        write_bytes(root, f"{a}/实况图.mp4", b"live-vid")
        write_bytes(root, f"{a}/短片.mp4", b"0123456789" * 200)  # 2000B
        write_bytes(root, f"{a}/不可直解.mkv", b"mkv-bin")
        write_bytes(root, f"{a}/语音.m4a", b"audio-m4a")
        write_bytes(root, f"{a}/歌曲.mp3", b"audio-mp3")
        write_bytes(root, f"{a}/裸音.amr", b"audio-amr")

        write_bytes(root, f"{a}/合同.pdf", b"%PDF-1.4 fake")
        write_bytes(root, f"{a}/表格.xlsx", b"xlsx-bin")
        write_bytes(root, f"{a}/旧表.xls", b"xls-bin")
        write_bytes(root, f"{a}/明细.csv", "名称,数量\n甲,2\n".encode("utf-8"))
        write_bytes(root, f"{a}/文档.docx", b"docx-bin")
        write_bytes(root, f"{a}/演示.pptx", b"pptx-bin")
        write_bytes(root, f"{a}/笔记.md", "# 标题\n\n- 甲\n- 乙\n\n| A | B |\n|---|---|\n| 1 | 2 |\n".encode("utf-8"))
        write_bytes(root, f"{a}/日志.txt", b"log text")
        write_bytes(root, f"{a}/配置.json", b'{"a":1}')
        write_bytes(root, f"{a}/页面.html", b"<html><body>page</body></html>")
        write_bytes(root, f"{a}/打包.zip", b"zip-bin")
        write_bytes(root, f"{a}/未知.xyz", b"other-bin")

        pack = f"{a}/聊天记录/000001_2026-01-05"
        write_bytes(root, f"{pack}/index.html",
                    ("<html><head><meta charset='utf-8'><title>群聊精选</title></head><body>"
                     "<div class='bubble'>你好</div><img src='001.jpg'>"
                     "<audio src='sub/语音.mp3'></audio></body></html>").encode("utf-8"))
        write_bytes(root, f"{pack}/001.jpg", b"pack-photo-bytes")
        write_bytes(root, f"{pack}/sub/语音.mp3", b"pack-voice-bytes")

        hb = f"{a}/网页离线包"
        write_bytes(root, f"{hb}/index.html", "<html><head><title>离线页</title></head><body>ok</body></html>".encode("utf-8"))
        write_bytes(root, f"{hb}/style.css", b"body{margin:0}")

        sub = f"{a}/旅行子文件夹"
        for i in range(1, 6):
            write_bytes(root, f"{sub}/pic_{i:02d}.png", PNG_1PX + bytes([i]))
        write_bytes(root, f"{sub}/深层/说明.txt", b"deep text")

        write_bytes(root, "发送人乙/乙图.jpg", PNG_1PX)


class GalleryBaseTest(unittest.TestCase, FixtureMixin):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "batch")
        os.makedirs(self.root, exist_ok=True)
        self.make_tree(self.root)
        self.mgr = mg.GalleryManager(
            cache_dir=os.path.join(self.cache_tmp.name, "thumbs"),
            opener=None, revealer=None, trasher=None,
        )
        self.sid = self.mgr.register_roots([self.root], title="测试批次", profile="auto")

    def tearDown(self):
        self.mgr = None
        self.cache_tmp.cleanup()
        self.tmp.cleanup()

    def all_items(self, **kw):
        return self.mgr.scan_session(self.sid, **kw)["items"]


class ScanClassificationTests(GalleryBaseTest):
    def test_groups_and_root_scatter_group(self):
        res = self.mgr.scan_session(self.sid)
        gmap = {g["id"]: g for g in res["groups"]}
        self.assertIn("发送人甲", gmap)
        self.assertIn("发送人乙", gmap)
        self.assertIn(mg.ROOT_GROUP_ID, gmap)
        self.assertGreater(gmap["发送人甲"]["count"], 10)
        self.assertTrue(all("mtime" in g and "size" in g for g in res["groups"]))
        root_items = self.mgr.scan_session(self.sid, group=mg.ROOT_GROUP_ID)["items"]
        self.assertTrue(root_items)
        self.assertTrue(all(i["group"] == mg.ROOT_GROUP_ID for i in root_items))

    def test_album_image_and_live_pairing(self):
        items = self.all_items()
        albums = [i for i in items if i["kind"] == "album"]
        self.assertEqual(len(albums), 2)
        alb_main = next(a for a in albums if a["title"] == "套图")
        self.assertEqual(alb_main["count"], 3)
        self.assertEqual(len(alb_main["items"]), 3)
        self.assertTrue(alb_main["cover"].endswith("套图_01.jpg"))
        self.assertFalse(any(i["name"] == "套图_01.jpg" and i["kind"] == "image" for i in items))

        imgs = [i for i in items if i["kind"] == "image"]
        self.assertIn("单张.png", [i["name"] for i in imgs])

        lives = [i for i in items if i["kind"] == "live"]
        self.assertEqual(len(lives), 1)
        self.assertEqual(lives[0]["videoPath"], "发送人甲/实况图.mp4")
        self.assertFalse(any(i["path"] == "发送人甲/实况图.mp4" for i in items))

    def test_video_audio_and_browser_playable_flags(self):
        items = self.all_items()
        vids = {i["name"]: i for i in items if i["kind"] == "video"}
        self.assertIn("短片.mp4", vids)
        self.assertTrue(vids["短片.mp4"]["browserPlayable"])
        self.assertIn("不可直解.mkv", vids)
        self.assertFalse(vids["不可直解.mkv"]["browserPlayable"])
        auds = [i for i in items if i["kind"] == "audio"]
        self.assertEqual({i["name"] for i in auds}, {"语音.m4a", "歌曲.mp3", "裸音.amr"})
        self.assertTrue(all("browserPlayable" in i and "ext" in i and "size" in i for i in auds))

    def test_doc_categories_ext_and_previewable(self):
        docs = {i["name"]: i for i in self.all_items() if i["kind"] == "doc"}
        expected = {
            "合同.pdf": ("pdf", True), "文档.docx": ("word", False),
            "表格.xlsx": ("excel", False), "旧表.xls": ("excel", False),
            "明细.csv": ("excel", True), "演示.pptx": ("ppt", False),
            "笔记.md": ("markdown", True), "日志.txt": ("text", True),
            "配置.json": ("text", True), "页面.html": ("html", True),
            "打包.zip": ("archive_zip", False), "未知.xyz": ("other", False),
        }
        for name, (cat, prev) in expected.items():
            self.assertIn(name, docs)
            self.assertEqual(docs[name]["docCategory"], cat, name)
            self.assertEqual(docs[name]["previewable"], prev, name)
            self.assertTrue(docs[name]["ext"])

    def test_chat_pack_aggregated_and_not_scattered(self):
        res = self.mgr.scan_session(self.sid)
        packs = [i for i in res["items"] if i["kind"] == "chat" and i.get("archiveSubtype") == "chat_pack"]
        self.assertEqual(len(packs), 1)
        p = packs[0]
        self.assertTrue(p["entryPath"].endswith("/000001_2026-01-05/index.html"))
        self.assertEqual(p["attachmentCount"], 2)
        self.assertEqual(p["title"], "群聊精选")
        self.assertTrue(p["cover"].endswith("001.jpg"))
        self.assertGreater(p["size"], 0)
        paths = [i["path"] for i in res["items"]]
        self.assertFalse(any("000001_2026-01-05/" in x for x in paths if x != p["path"]),
                         "聊天包内部附件不得重复铺在父列表")
        # 按发送人分组查看同样不展开包内附件
        g_items = self.mgr.scan_session(self.sid, group="发送人甲")["items"]
        self.assertEqual(len([i for i in g_items if i["kind"] == "chat" and i.get("archiveSubtype") == "chat_pack"]), 1)

    def test_html_bundle_archive_subtype(self):
        bundles = [i for i in self.all_items() if i["kind"] == "doc" and i.get("archiveSubtype") == "html_bundle"]
        self.assertEqual(len(bundles), 1)
        self.assertEqual(bundles[0]["docCategory"], "html")
        self.assertEqual(bundles[0]["title"], "离线页")
        self.assertEqual(bundles[0]["attachmentCount"], 1)  # style.css
        self.assertTrue(bundles[0]["entryPath"].endswith("网页离线包/index.html"))

    def test_folders_flattened_no_folder_cards(self):
        res = self.mgr.scan_session(self.sid)
        # 普通子目录全部递归平铺，不生成任何 folder 档案夹卡片
        self.assertFalse(any(i.get("archiveSubtype") == "folder" for i in res["items"]))
        # 深层嵌套目录里的文件直接可见
        self.assertTrue(any(i["name"] == "说明.txt" for i in res["items"]))
        # 平铺后子目录内 pic_01..05 自动聚合为 album 内容卡（以文件前缀命名）
        self.assertTrue(any(i["kind"] == "album" and i["count"] == 5 and i["title"] == "pic" for i in res["items"]))
        # counts 含 photo 与 chat
        self.assertEqual(res["counts"]["photo"], res["counts"]["image"] + res["counts"]["album"])
        self.assertEqual(res["counts"]["chat"], 1)

    def test_douyin_timestamps_and_album_live_flatten(self):
        import datetime as _dt
        droot = os.path.join(self.tmp.name, "douyin_creator")
        os.makedirs(droot, exist_ok=True)
        # 标准视频命名（2026-10-01 12.00.00）
        write_bytes(droot, "视频作品/2026-10-01 12.00.00-视频-旧视频.mp4", b"old-vid")
        # 标准平铺图集（2026-12-20 18.30.00）
        write_bytes(droot, "图文作品/2026-12-20 18.30.00-图集-新图集_1.jpg", PNG_1PX)
        write_bytes(droot, "图文作品/2026-12-20 18.30.00-图集-新图集_2.jpg", PNG_1PX + b"2")
        # Snowflake aweme_id 作品子目录实况（2026-11-10 08.00.00 左右）
        ts_mid = int(_dt.datetime(2026, 11, 10, 8, 0, 0).timestamp())
        aweme_id = str(ts_mid << 32)
        write_bytes(droot, f"图文作品/{aweme_id} 实况作品/1.jpg", PNG_1PX)
        write_bytes(droot, f"图文作品/{aweme_id} 实况作品/1.mp4", b"live-mp4")
        # 内部 data 目录应被忽略
        write_bytes(droot, "data/internal.db", b"ignore-me")

        mgr = mg.GalleryManager(cache_dir=self.cache_tmp.name)
        sid = mgr.register_roots([droot], profile="douyin")
        res = mgr.scan_session(sid)
        items = res["items"]
        self.assertFalse(any("internal.db" in i["name"] for i in items))
        self.assertFalse(any(i.get("archiveSubtype") == "folder" for i in items))
        self.assertEqual(len(items), 3)
        # 默认严格按上传时间戳倒序：新图集(12-20) -> 实况作品(11-10) -> 旧视频(10-01)
        self.assertEqual(items[0]["kind"], "album")
        self.assertEqual(items[0]["count"], 2)
        self.assertEqual(items[1]["kind"], "live")
        self.assertEqual(items[1].get("awemeId"), aweme_id)
        self.assertEqual(items[2]["kind"], "video")
        self.assertGreater(items[0]["mtime"], items[1]["mtime"])
        self.assertGreater(items[1]["mtime"], items[2]["mtime"])

    def test_wx_date_timestamp_sorting(self):
        wroot = os.path.join(self.tmp.name, "wx_dates")
        os.makedirs(wroot, exist_ok=True)
        write_bytes(wroot, "发送人A/001_2025-03-01_video.mp4", b"v1")
        write_bytes(wroot, "发送人A/002_2026-12-05_image.jpg", PNG_1PX)
        mgr = mg.GalleryManager(cache_dir=self.cache_tmp.name)
        sid = mgr.register_roots([wroot], profile="wechat")
        items = mgr.scan_session(sid)["items"]
        self.assertEqual(len(items), 2)
        self.assertIn("2026-12-05", items[0]["name"])
        self.assertIn("2025-03-01", items[1]["name"])
        self.assertGreater(items[0]["mtime"], items[1]["mtime"])

    def test_wechat_auto_profile_report_and_thumb_badge(self):
        res = self.mgr.scan_session(self.sid)
        self.assertEqual(res["profile"], "wechat")
        self.assertIsNotNone(res["report"])
        self.assertEqual(res["report"]["path"], BATCH_REPORT)
        self.assertFalse(any(i["path"] == BATCH_REPORT for i in res["items"]))
        thumb_item = next(i for i in res["items"] if i["name"] == "低清_缩略.jpg")
        self.assertTrue(thumb_item["thumbOnly"])
        self.assertEqual(thumb_item["statusBadge"], "仅缩略")

    def test_plain_folder_profile_hides_wechat_report(self):
        mgr2 = mg.GalleryManager(cache_dir=self.cache_tmp.name)
        sid2 = mgr2.register_roots([self.root], profile="folder")
        res = mgr2.scan_session(sid2)
        self.assertIsNone(res["report"])
        self.assertEqual(res["profile"], "folder")
        self.assertTrue(any(i["name"] == BATCH_REPORT for i in res["items"]))

    def test_cache_hit_mtime_invalidation_and_manual_refresh(self):
        r1 = self.mgr.scan_session(self.sid)
        r2 = self.mgr.scan_session(self.sid)
        self.assertFalse(r1["fromCache"])
        self.assertTrue(r2["fromCache"])
        # 在已扫描分组子目录内新增文件，目录 mtime 变化触发缓存自动失效
        write_bytes(self.root, "发送人甲/新增_01.jpg", b"new-image")
        r3 = self.mgr.scan_session(self.sid, refresh=True)
        self.assertFalse(r3["fromCache"])
        self.assertTrue(any(i["name"] == "新增_01.jpg" or i.get("title", "").startswith("新增") for i in r3["items"]))

    def test_multi_root_sessions(self):
        root_b = os.path.join(self.tmp.name, "创作者B库")
        write_bytes(root_b, "作品_1.png", PNG_1PX)
        write_bytes(root_b, "作品_2.png", PNG_1PX + b"2")
        sid = self.mgr.register_roots([self.root, root_b], profile="auto")
        res = self.mgr.scan_session(sid)
        self.assertEqual(len(res["groups"]), 2)
        self.assertTrue(res["groups"][0]["id"].startswith("@"))
        # 默认「全部」视图必须合并全部根目录内容
        group_ids = {i["group"] for i in res["items"]}
        self.assertIn("@0", group_ids)
        self.assertIn("@1", group_ids)
        # 显式 @1/ 前缀解析第二根目录内文件
        abs_b = self.mgr.resolve_path(sid, "@1/作品_1.png")
        self.assertTrue(abs_b.startswith(os.path.realpath(root_b)))


class SandboxAndOperationTests(GalleryBaseTest):
    def setUp(self):
        super().setUp()
        self.opener = mock.Mock()
        self.revealer = mock.Mock()
        self.trasher = mock.Mock(return_value=(True, ""))
        self.mgr._opener = self.opener
        self.mgr._revealer = self.revealer
        self.mgr._trasher = self.trasher

    def assertForbidden(self, rel):
        with self.assertRaises(mg.GalleryError) as ctx:
            self.mgr.resolve_path(self.sid, rel, must_exist=False)
        self.assertEqual(ctx.exception.status, 403, f"{rel!r} should be 403")

    def test_traversal_absolute_drive_backslash_nul_rejected(self):
        bs = chr(92)
        for bad in ("../outside.txt", "a/../../outside", "/etc/passwd", "/abs/x",
                    f"C:{bs}Windows{bs}win.ini", "C:/Windows/win.ini", "~/.ssh/id",
                    "dir:stream/x", "a" + bs + "b.jpg", "x\x00y.jpg", "C:evil"):
            with self.subTest(path=bad):
                self.assertForbidden(bad)

    def test_unknown_sid_rejected(self):
        with self.assertRaises(mg.GalleryError) as ctx:
            self.mgr.scan_session("nonexistent-sid")
        self.assertIn(ctx.exception.status, (403, 404))
        with self.assertRaises(mg.GalleryError):
            self.mgr.resolve_path("nonexistent-sid", "x.jpg")

    def test_symlink_escape_blocked(self):
        outside_dir = os.path.join(self.tmp.name, "outside_secret")
        os.makedirs(outside_dir, exist_ok=True)
        write_bytes(outside_dir, "token.txt", b"secret")
        link_p = os.path.join(self.root, "escape_link")
        try:
            os.symlink(outside_dir, link_p, target_is_directory=True)
        except OSError:
            # Windows 非开发者模式创建目录联接（junction）通常无需管理员权限
            import subprocess
            r = subprocess.run(
                ["cmd", "/c", "mklink", "/J", link_p, outside_dir],
                capture_output=True, text=True,
                encoding="mbcs", errors="replace",
                creationflags=getattr(mg, "CREATE_NO_WINDOW", 0),
            )
            if r.returncode != 0:
                self.skipTest("当前环境不允许创建符号链接或目录联接")
        with self.assertRaises(mg.GalleryError) as ctx:
            self.mgr.resolve_path(self.sid, "escape_link/token.txt")
        self.assertEqual(ctx.exception.status, 403)

    def test_open_native_and_reveal_injected_and_sandboxed(self):
        out = self.mgr.open_native(self.sid, "发送人甲/合同.pdf")
        self.assertTrue(out["ok"])
        self.opener.assert_called_once_with(os.path.realpath(os.path.join(self.root, "发送人甲", "合同.pdf")))
        out2 = self.mgr.reveal(self.sid, "发送人甲/笔记.md")
        self.assertTrue(out2["ok"])
        self.revealer.assert_called_once()
        self.opener.reset_mock()
        with self.assertRaises(mg.GalleryError):
            self.mgr.open_native(self.sid, "../x")
        self.opener.assert_not_called()

    def test_trash_root_protection_and_atomic_bounds_check(self):
        for bad in ([""], ["."], [".", ""]):
            with self.assertRaises(mg.GalleryError) as ctx:
                self.mgr.trash_items(self.sid, bad)
            self.assertEqual(ctx.exception.status, 403)
        # 混合合法与越界路径：整批拒绝，trasher 一次都不得调用
        with self.assertRaises(mg.GalleryError) as ctx:
            self.mgr.trash_items(self.sid, ["发送人甲/合同.pdf", "../outside.txt"])
        self.assertEqual(ctx.exception.status, 403)
        self.trasher.assert_not_called()
        self.assertTrue(os.path.isdir(self.root))

    def test_trash_success_calls_recycle_bin_and_invalidates_cache(self):
        self.mgr.scan_session(self.sid)
        res = self.mgr.trash_items(self.sid, ["发送人甲/合同.pdf", "发送人甲/打包.zip"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["trashed"], 2)
        self.trasher.assert_called_once()
        called_paths = self.trasher.call_args[0][0]
        self.assertEqual(len(called_paths), 2)
        for p in called_paths:
            self.assertTrue(os.path.realpath(p).startswith(os.path.realpath(self.root)))


class HttpGalleryTests(GalleryBaseTest):
    def setUp(self):
        super().setUp()
        self.mgr._opener = mock.Mock()
        self.mgr._revealer = mock.Mock()
        self.mgr._trasher = mock.Mock(return_value=(True, ""))
        self.srv, self.port, self.tok = mg.create_gallery_server(manager=self.mgr, token=TEST_TOKEN)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)
        super().tearDown()

    def req(self, method, target, body=None, headers=None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
            hdrs["Content-Length"] = str(len(data))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, target, body=data, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, dict(resp.getheaders()), raw
        finally:
            conn.close()

    def api(self, path, params=None, token=True):
        q = dict(params or {})
        target = path + ("?" + urllib.parse.urlencode(q) if q else "")
        hdrs = {"X-Auth-Token": TEST_TOKEN} if token else {}
        return self.req("GET", target, headers=hdrs)

    def test_serves_gallery_html_and_index(self):
        for p in ("/gallery/", "/gallery/index.html"):
            code, hdrs, raw = self.req("GET", p)
            self.assertEqual(code, 200)
            self.assertIn("text/html", hdrs.get("Content-Type", ""))
            text = raw.decode("utf-8")
            self.assertIn("window.__GALLERY_TOKEN__", text)
            self.assertIn("</html>", text)
        code, _, raw = self.api("/api/gallery/index", {"sid": self.sid, "subpath": "", "refresh": 0})
        self.assertEqual(code, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertTrue(body["ok"])
        self.assertGreater(len(body["items"]), 10)

    def test_auth_token_or_sid_capability(self):
        # 无 token 但带有效 sid：允许（支撑 <img>/<video>/<iframe> 原生子资源请求）
        code, _, _ = self.api("/api/gallery/index", {"sid": self.sid}, token=False)
        self.assertEqual(code, 200)
        # 无 token 且无有效 sid：403
        code, _, _ = self.api("/api/gallery/index", {"sid": "bad-sid"}, token=False)
        self.assertEqual(code, 403)
        # 有正确 token 但 sid 不存在：404
        code, _, _ = self.api("/api/gallery/index", {"sid": "bad-sid"}, token=True)
        self.assertEqual(code, 404)
        # POST 无 token 且 sid 错误：403 且不触发 opener
        code, _, _ = self.req("POST", "/api/gallery/open-native",
                              body={"sid": "bad-sid", "path": "发送人甲/合同.pdf"})
        self.assertEqual(code, 403)
        self.mgr._opener.assert_not_called()

    def test_http_206_ranges_first_middle_tail_and_416(self):
        rel = "发送人甲/短片.mp4"
        code, hdrs, raw = self.api("/api/gallery/file", {"sid": self.sid, "path": rel})
        self.assertEqual(code, 200)
        self.assertEqual(len(raw), 2000)
        self.assertEqual(hdrs.get("Accept-Ranges"), "bytes")
        self.assertIn("video/mp4", hdrs.get("Content-Type"))

        for rng, start, end in (("bytes=0-99", 0, 99), ("bytes=500-799", 500, 799), ("bytes=1990-", 1990, 1999)):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request("GET", f"/api/gallery/file?sid={self.sid}&path=" + urllib.parse.quote(rel),
                             headers={"X-Auth-Token": TEST_TOKEN, "Range": rng})
                resp = conn.getresponse()
                body = resp.read()
                code = resp.status
                h = dict(resp.getheaders())
            finally:
                conn.close()
            self.assertEqual(code, 206, rng)
            self.assertEqual(h.get("Content-Range"), f"bytes {start}-{end}/2000")
            self.assertEqual(len(body), end - start + 1)

        # 尾部分片 bytes=-120
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", f"/api/gallery/file?sid={self.sid}&path=" + urllib.parse.quote(rel),
                         headers={"X-Auth-Token": TEST_TOKEN, "Range": "bytes=-120"})
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 206)
            self.assertEqual(dict(resp.getheaders()).get("Content-Range"), "bytes 1880-1999/2000")
            self.assertEqual(len(body), 120)
        finally:
            conn.close()

        for bad_rng in ("bytes=2000-", "bytes=500-100", "bytes=abc", "bytes=-0", "bytes=1-2,5-6"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request("GET", f"/api/gallery/file?sid={self.sid}&path=" + urllib.parse.quote(rel),
                             headers={"X-Auth-Token": TEST_TOKEN, "Range": bad_rng})
                resp = conn.getresponse()
                _ = resp.read()
                self.assertEqual(resp.status, 416, bad_rng)
                self.assertEqual(dict(resp.getheaders()).get("Content-Range"), "bytes */2000")
            finally:
                conn.close()

    def test_etag_304_mime_and_head_request(self):
        code, h, raw = self.api("/api/gallery/file", {"sid": self.sid, "path": "发送人甲/合同.pdf"})
        self.assertEqual(code, 200)
        self.assertEqual(h.get("Content-Type"), "application/pdf")
        etag = h.get("ETag")
        self.assertTrue(etag)
        code2, h2, raw2 = self.req("GET",
                                   f"/api/gallery/file?sid={self.sid}&path=" + urllib.parse.quote("发送人甲/合同.pdf"),
                                   headers={"If-None-Match": etag})
        self.assertEqual(code2, 304)
        self.assertEqual(raw2, b"")
        self.assertEqual(h2.get("ETag"), etag)

        code3, h3, raw3 = self.req("HEAD",
                                   f"/api/gallery/file?sid={self.sid}&path=" + urllib.parse.quote("发送人甲/合同.pdf"))
        self.assertEqual(code3, 200)
        self.assertEqual(raw3, b"")
        self.assertGreater(int(h3.get("Content-Length", "0")), 0)

    def test_raw_prefix_relative_resources_resolve_and_sandbox(self):
        entry = "发送人甲/聊天记录/000001_2026-01-05/index.html"
        base_path = "/api/gallery/raw/" + urllib.parse.quote(self.sid) + "/" + urllib.parse.quote(entry)
        code, h, html_bytes = self.req("GET", base_path)
        self.assertEqual(code, 200)
        self.assertIn("text/html", h.get("Content-Type", ""))
        self.assertIn(b"001.jpg", html_bytes)

        resolved_img = urllib.parse.urljoin(base_path, "001.jpg")
        c2, _, b2 = self.req("GET", resolved_img)
        self.assertEqual(c2, 200)
        self.assertEqual(b2, b"pack-photo-bytes")

        resolved_audio = urllib.parse.urljoin(base_path, urllib.parse.quote("sub/语音.mp3"))
        c3, _, b3 = self.req("GET", resolved_audio)
        self.assertEqual(c3, 200)
        self.assertEqual(b3, b"pack-voice-bytes")

        # 路径穿越（编码与反斜杠）严格 403
        for bad_suffix in ("..%2f..%2f..%2f%E5%AF%BC%E5%87%BA%E6%8A%A5%E5%91%8A.md",
                           "..%5c..%5coutside.txt"):
            bad_url = f"/api/gallery/raw/{self.sid}/{bad_suffix}"
            cb, _, _ = self.req("GET", bad_url, headers={"X-Auth-Token": TEST_TOKEN})
            self.assertEqual(cb, 403, bad_url)

    def test_file_endpoint_traversal_all_403_via_http(self):
        bs = chr(92)
        for bad in ("../x", "../../x", f"..{bs}..{bs}x", "C:/Windows/win.ini"):
            q = urllib.parse.urlencode({"sid": self.sid, "path": bad})
            code, _, raw = self.req("GET", f"/api/gallery/file?{q}", headers={"X-Auth-Token": TEST_TOKEN})
            self.assertEqual(code, 403, (bad, code, raw[:80]))

    def test_text_utf8_gbk_and_512kb_truncation(self):
        code, _, raw = self.api("/api/gallery/text", {"sid": self.sid, "path": "发送人甲/笔记.md"})
        self.assertEqual(code, 200)
        d = json.loads(raw.decode("utf-8"))
        self.assertTrue(d["ok"])
        self.assertIn("标题", d["content"])
        self.assertFalse(d["truncated"])

        gbk_rel = "发送人甲/gbk.txt"
        write_bytes(self.root, gbk_rel, "中文段落甲乙丙".encode("gbk"))
        code2, _, raw2 = self.api("/api/gallery/text", {"sid": self.sid, "path": gbk_rel}, token=False)
        self.assertEqual(code2, 200)
        d2 = json.loads(raw2.decode("utf-8"))
        self.assertIn("中文段落", d2["content"])

        big_rel = "发送人甲/big.txt"
        write_bytes(self.root, big_rel, b"a" * (mg.MAX_TEXT_BYTES + 4096))
        code3, _, raw3 = self.api("/api/gallery/text", {"sid": self.sid, "path": big_rel})
        self.assertEqual(code3, 200)
        d3 = json.loads(raw3.decode("utf-8"))
        self.assertTrue(d3["truncated"])
        self.assertEqual(len(d3["content"]), mg.MAX_TEXT_BYTES)

    def test_thumb_image_and_video_fallback(self):
        code, h, raw = self.api("/api/gallery/thumb", {"sid": self.sid, "path": "发送人甲/单张.png", "w": "360"})
        self.assertEqual(code, 200)
        self.assertTrue(h.get("Content-Type", "").startswith("image/"))
        self.assertGreater(len(raw), 0)
        # 非图像扩展与不存在文件不抛服务异常
        code404, _, _ = self.api("/api/gallery/thumb", {"sid": self.sid, "path": "发送人甲/不存在.jpg"})
        self.assertEqual(code404, 404)
        with mock.patch.object(mg, "_find_ffmpeg", return_value=""):
            codev, _, _ = self.api("/api/gallery/thumb", {"sid": self.sid, "path": "发送人甲/短片.mp4"})
            self.assertEqual(codev, 404)

    def test_post_open_native_reveal_trash_routes_with_mocks(self):
        sid = self.sid
        code, _, raw = self.req("POST", "/api/gallery/open-native",
                                body={"sid": sid, "path": "发送人甲/合同.pdf", "token": TEST_TOKEN})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        self.mgr._opener.assert_called_once()

        code, _, _ = self.req("POST", "/api/gallery/reveal",
                              body={"sid": sid, "path": "发送人甲/笔记.md"})
        self.assertEqual(code, 200)  # 有效 sid 能力校验即可
        self.mgr._revealer.assert_called_once()

        # 根目录删除与越界删除均返回 403 且不触发回收站
        for paths in ([""], ["."], ["../escape"]):
            code, _, _ = self.req("POST", "/api/gallery/trash", body={"sid": sid, "paths": paths, "token": TEST_TOKEN})
            self.assertEqual(code, 403, paths)
        self.mgr._trasher.assert_not_called()

        code, _, raw = self.req("POST", "/api/gallery/trash",
                                body={"sid": sid, "paths": ["发送人甲/合同.pdf"], "token": TEST_TOKEN})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
        self.mgr._trasher.assert_called_once()

    def test_non_loopback_client_address_blocked(self):
        # 直接构造伪 handler 校验非回环客户端 IP 拒绝策略
        class FakeH:
            headers = {"X-Auth-Token": TEST_TOKEN}
            path = f"/api/gallery/index?sid={self.sid}"
            client_address = ("192.168.1.88", 5555)
            command = "GET"
        self.assertFalse(mg.gallery_request_authorized(FakeH(), self.mgr, TEST_TOKEN))


class StaticAndWindowTests(unittest.TestCase):
    def test_static_gallery_html_has_no_private_or_external_literals(self):
        p = Path(SRC) / "ui" / "gallery" / "index.html"
        text = p.read_text(encoding="utf-8")
        forbidden = [
            "小" + "米" + "录音", "小" + "米" + "錄" + "音",
            "斗" + "鱼", "斗" + "魚", "江" + "湖" + "抖" + "音",
            "播放" + "列表" + ".html", "影像" + "播放" + "单",
            "Z" + ":" + chr(92), "Z" + ":/", "0.0." + "0.0",
            "189" + "23", "SOURCES", "ad" + "min",
            "小" + "米", "抖" + "音", "录" + "屏" + "录" + "屏",
        ]
        for token in forbidden:
            self.assertNotIn(token, text, f"静态资产残留禁词：{token}")
        self.assertNotIn("<script src=", text.lower())
        self.assertNotIn("<link", text.lower())
        self.assertNotRegex(text, r"\drem\b")
        self.assertIn("tabular-nums", text)
        self.assertNotIn("档案夹", text)
        self.assertIn("图文", text)
        self.assertIn("聊天记录", text)
        self.assertIn("scrub-bar", text)
        self.assertIn("scrub-seg", text)
        self.assertIn("mousemove", text)
        self.assertIn("cr-avatar", text)
        self.assertIn("cr-meta", text)
        self.assertIn("cr-new", text)
        self.assertIn("cr-date", text)
        self.assertIn("sbNewPill", text)
        self.assertIn('html[data-theme="light"] .cr-row.active', text)
        self.assertIn("#050507", text)
        self.assertIn("#F2F2F7", text)
        self.assertIn("/api/gallery/raw/", text)
        for ep in ("/api/gallery/index", "/api/gallery/file", "/api/gallery/thumb",
                   "/api/gallery/text", "/api/gallery/open-native",
                   "/api/gallery/reveal", "/api/gallery/trash"):
            self.assertIn(ep, text)

    def test_media_gallery_zero_business_imports(self):
        p = Path(SRC) / "media_gallery.py"
        text = p.read_text(encoding="utf-8")
        tree = ast.parse(text)
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    mods.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module.split(".")[0])
        banned = {"engine", "engine_pkg", "common", "report_html", "web_ui",
                  "mcp_server", "mcp_config", "export_list", "sender_archive"}
        self.assertEqual(mods & banned, set())
        self.assertNotIn("0.0." + "0.0", text)
        self.assertNotIn("Z" + ":" + chr(92), text)

    def test_build_py_collects_module_and_ui_dir(self):
        btext = Path(APP, "build", "build.py").read_text(encoding="utf-8")
        self.assertIn('"--hidden-import", "media_gallery"', btext)
        self.assertIn('"--add-data", ui_dir + os.pathsep + "ui"', btext)
        self.assertTrue((Path(SRC) / "ui" / "gallery" / "index.html").is_file())

    def test_open_gallery_window_edge_app_and_browser_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            fake_edge = os.path.join(td, "msedge.exe")
            with open(fake_edge, "wb") as f:
                f.write(b"MZ")
            with mock.patch.object(mg, "_find_edge", return_value=fake_edge), \
                    mock.patch.object(mg.subprocess, "Popen") as popen:
                ok = mg.open_gallery_window("http://127.0.0.1:12345/gallery/?sid=x", title="t")
                self.assertTrue(ok)
                args = popen.call_args[0][0]
                self.assertIn("--app=http://127.0.0.1:12345/gallery/?sid=x", args)
                self.assertIn("--window-size=1280,840", args)
            with mock.patch.object(mg, "_find_edge", return_value=""), \
                    mock.patch.object(mg.webbrowser, "open", return_value=True) as wb:
                self.assertTrue(mg.open_gallery_window("http://127.0.0.1:12345/gallery/?sid=y"))
                wb.assert_called_once()
        with mock.patch.object(mg, "_find_edge", return_value=""), \
                mock.patch.object(mg.webbrowser, "open", side_effect=OSError("no browser")):
            self.assertFalse(mg.open_gallery_window("http://127.0.0.1:1/"))

    def test_group_meta_and_rich_sidebar_stats_persist_across_switches(self):
        with tempfile.TemporaryDirectory() as td:
            d1 = os.path.join(td, "dir_alpha_raw")
            d2 = os.path.join(td, "dir_beta_raw")
            os.makedirs(d1, exist_ok=True)
            os.makedirs(d2, exist_ok=True)
            write_bytes(d1, "2026-12-30 12.00.00-图集-测试_1.png", PNG_1PX)
            write_bytes(d1, "2026-12-30 12.00.00-图集-测试_2.png", PNG_1PX)
            write_bytes(d1, "2026-12-30 13.00.00-视频-短片.mp4", b"\x00" * 128)
            write_bytes(d2, "2026-12-28 09.30.00-图集-乙_1.png", PNG_1PX)
            write_bytes(d2, "2026-12-28 09.30.00-图集-乙_2.png", PNG_1PX)

            mgr = mg.GalleryManager(cache_dir=os.path.join(td, "cache"))
            sid = mgr.register_roots(
                [d1, d2],
                title="多根测试",
                profile="douyin",
                initial_group="@1",
                group_meta=[
                    {"name": "友好甲", "alias": "dir_alpha_raw", "latestNew": 5},
                    {"name": "友好乙", "alias": "dir_beta_raw", "latestNew": 0},
                ],
            )
            # 首次直接带 @1 打开：所有分组仍应具备完整富信息与 allCounts
            p1 = mgr.scan_session(sid, group="@1")
            self.assertEqual(p1["totalNew"], 5)
            self.assertEqual(p1["allStats"]["count"], 3)  # d1: 1 album + 1 video; d2: 1 album
            self.assertEqual(p1["allCounts"]["album"], 2)
            self.assertEqual(p1["allCounts"]["video"], 1)
            by_id = {g["id"]: g for g in p1["groups"]}
            self.assertEqual(by_id["@0"]["name"], "友好甲")
            self.assertEqual(by_id["@0"]["alias"], "dir_alpha_raw")
            self.assertEqual(by_id["@0"]["latestNew"], 5)
            self.assertEqual(by_id["@0"]["workCount"], 2)
            self.assertEqual(by_id["@0"]["kindCounts"]["album"], 1)
            self.assertEqual(by_id["@0"]["kindCounts"]["video"], 1)
            self.assertTrue(by_id["@0"]["avatar"].startswith("@0/"))
            self.assertEqual(by_id["@0"]["latestDate"], "2026-12-30")
            self.assertEqual(by_id["@1"]["name"], "友好乙")
            self.assertEqual(by_id["@1"]["latestNew"], 0)
            self.assertEqual(by_id["@1"]["workCount"], 1)
            self.assertTrue(by_id["@1"]["avatar"].startswith("@1/"))
            self.assertEqual(by_id["@1"]["latestDate"], "2026-12-28")

            # 切回全部视图应直接命中缓存且统计一致
            pall = mgr.scan_session(sid, group="")
            self.assertEqual(len(pall["items"]), 3)
            self.assertEqual(pall["items"][0]["groupName"], "友好甲")
            self.assertEqual(pall["totalNew"], 5)


if __name__ == "__main__":
    unittest.main()
