# -*- coding: utf-8 -*-
"""核心模块离线边界单测：聊天记录 / 类型注册表 / 清单 / 报告 / 引擎纯逻辑。

全部使用合成 XML 与 tempfile 临时目录，不读真实微信数据与密钥，不弹窗、不联网。
"""
import csv
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
SRC = os.path.join(APP, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import chatrecord as cr  # noqa: E402
import engine  # noqa: E402
import export_list as el  # noqa: E402
import report_html as rh  # noqa: E402
import report_md as rm  # noqa: E402
import sender_archive as sa  # noqa: E402
import type_registry as tr  # noqa: E402


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


CHAT_XML = (
    "<favitem><title>拼图 &amp; 聊天</title>"
    '<datalist count="8">'
    '<dataitem datatype="1"><datasrcname>甲</datasrcname>'
    "<datasrctime>2026-01-02 03:04</datasrctime>"
    "<datadesc>你好 &lt;世界&gt;</datadesc></dataitem>"
    '<dataitem datatype="4"><datasrcname>乙</datasrcname><duration>12</duration>'
    "<fullsize>2048</fullsize>"
    "<fullmd5>ABCDEF0123456789ABCDEF0123456789</fullmd5>"
    "<thumbfullsize>100</thumbfullsize>"
    "<thumbfullmd5>0123456789ABCDEF0123456789ABCDEF</thumbfullmd5></dataitem>"
    '<dataitem datatype="3"><duration>4019</duration><fullsize>900</fullsize></dataitem>'
    '<dataitem datatype="15"><duration>5</duration><fullsize>10</fullsize></dataitem>'
    '<dataitem datatype="6"><lat>30.1</lat><lng>120.2</lng>'
    "<label>某地</label><poiname>某地点</poiname></dataitem>"
    '<dataitem datatype="5"><datatitle>卡片</datatitle>'
    "<link>https://example.com/x?a=1&amp;b=2</link></dataitem>"
    '<dataitem datatype="8"><duration>7</duration><fullsize>500</fullsize></dataitem>'
    '<dataitem datatype="99"><datadesc>奇异</datadesc></dataitem>'
    "</datalist></favitem>"
)


class ChatRecordTests(unittest.TestCase):
    def test_expand_parses_nested_items_and_units(self):
        pack = cr.expand(CHAT_XML)
        self.assertEqual(pack["title"], "拼图 & 聊天")
        self.assertEqual(pack["count"], 8)
        items = pack["items"]
        self.assertEqual(len(items), 8)

        text = items[0]
        self.assertEqual(text["datatype"], 1)
        self.assertEqual(text["name"], "文本")
        self.assertEqual(text["kind"], "text")
        self.assertEqual(text["sender"], "甲")
        self.assertEqual(text["when"], "2026-01-02 03:04")
        self.assertEqual(text["text"], "你好 <世界>")

        video = items[1]
        self.assertEqual(video["name"], "视频")
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["duration"], 12)
        self.assertEqual(video["size"], 2048)
        self.assertEqual(video["md5"], "abcdef0123456789abcdef0123456789")
        self.assertEqual(video["thumb_size"], 100)
        self.assertEqual(video["md5t"], "0123456789abcdef0123456789abcdef")

        audio = items[2]
        # 语音 datatype=3 的时长是毫秒，统一成秒；原始值保留在 duration_raw
        self.assertEqual(audio["duration"], 4)
        self.assertEqual(audio["duration_raw"], 4019)
        self.assertEqual(audio["name"], "语音")
        self.assertEqual(audio["kind"], "voice")

        dt15 = items[3]
        self.assertEqual(dt15["name"], "视频")
        self.assertEqual(dt15["kind"], "video")

        loc = items[4]
        self.assertEqual(loc["name"], "位置")
        self.assertEqual(loc["kind"], "other")
        self.assertEqual((loc["lat"], loc["lng"]), ("30.1", "120.2"))
        self.assertEqual(loc["place"], "某地")
        self.assertEqual(loc["poi"], "某地点")

        link = items[5]
        self.assertEqual(link["name"], "链接")
        self.assertEqual(link["kind"], "article")
        self.assertEqual(link["title"], "卡片")
        self.assertEqual(link["url"], "https://example.com/x?a=1&b=2")

        dt8 = items[6]
        self.assertEqual(dt8["name"], "语音")
        self.assertEqual(dt8["kind"], "voice")

        weird = items[7]
        self.assertEqual(weird["datatype"], 99)
        self.assertEqual(weird["name"], "未知类型 99")
        self.assertEqual(weird["kind"], "other")
        self.assertEqual(weird["text"], "奇异")

    def test_expand_handles_malformed_or_empty_xml(self):
        for bad in (None, "", "not xml at all", "<dataitem", "<dataitem datatype='1'>"):
            pack = cr.expand(bad)
            self.assertEqual(pack["title"], "")
            self.assertEqual(pack["items"], [])
            self.assertEqual(pack["count"], 0)

        # 未闭合或未声明 datatype 的条目仍能返回结构，不抛异常
        pack = cr.expand('<dataitem datatype="1"><datadesc>ok</datadesc></dataitem>'
                         "<dataitem><datadesc>无类型</datadesc></dataitem>")
        self.assertEqual(pack["count"], 2)
        self.assertEqual(pack["items"][1]["datatype"], 0)
        self.assertEqual(pack["items"][1]["name"], "未知类型 0")

    def test_expand_accepts_bytes_and_count_falls_back_to_len(self):
        raw = '<datalist><dataitem datatype="1"><datadesc>字节</datadesc></dataitem></datalist>'
        pack = cr.expand(raw.encode("utf-8"))
        self.assertEqual(pack["count"], 1)
        self.assertEqual(pack["items"][0]["text"], "字节")
        self.assertEqual(cr.title_of(raw.encode("utf-8")), "")

    def test_sub_name_and_kind_fallbacks(self):
        self.assertEqual(cr.sub_name("4"), "视频")
        self.assertEqual(cr.sub_name(6), "位置")
        self.assertEqual(cr.sub_name(None), "未知")
        self.assertEqual(cr.sub_name("abc"), "未知")
        self.assertEqual(cr.sub_kind("bad"), "other")
        self.assertEqual(cr.sub_kind(15), "video")
        self.assertEqual(cr.sub_kind(1), "text")
        self.assertEqual(cr.sub_kind(4), "video")

    def test_item_classification_helpers(self):
        text = {"kind": "text", "text": "hi", "name": "文本"}
        image = {"kind": "image", "size": 10, "name": "图片"}
        thumb_only = {"kind": "image", "thumb_size": 5, "name": "图片"}
        voice = {"kind": "voice", "size": 100, "md5": "a" * 32, "name": "语音"}
        voice_empty = {"kind": "voice", "name": "语音"}
        other = {"kind": "other", "size": 10, "name": "其他"}

        self.assertFalse(cr.is_media(None))
        self.assertFalse(cr.is_media(text))
        self.assertTrue(cr.is_media(image))
        self.assertTrue(cr.is_media(thumb_only))
        self.assertFalse(cr.is_media(voice))
        self.assertFalse(cr.is_media(other))

        self.assertFalse(cr.is_audio(None))
        self.assertFalse(cr.is_audio(text))
        self.assertTrue(cr.is_audio(voice))
        self.assertFalse(cr.is_audio(voice_empty))
        self.assertFalse(cr.is_audio(image))

        self.assertTrue(cr.is_meta_only(voice_empty))
        self.assertTrue(cr.is_meta_only(voice))
        self.assertFalse(cr.is_meta_only(text))
        self.assertFalse(cr.is_meta_only(image))
        self.assertFalse(cr.is_meta_only(None))
        self.assertFalse(cr.is_meta_only({"kind": "other"}))


class TypeRegistryTests(unittest.TestCase):
    def test_known_types_and_capabilities(self):
        self.assertTrue(tr.is_known(14))
        self.assertTrue(tr.is_known("4"))
        k14 = tr.classify(14)
        self.assertEqual((k14.kind, k14.name), ("link", "聊天记录"))
        self.assertTrue(k14.container and k14.textual and k14.payload)
        self.assertEqual(tr.get("2").name, "图片")
        self.assertIsNone(tr.get(19))
        self.assertEqual(tr.name_of(5), "链接")
        self.assertEqual(tr.name_of(19, "兜底"), "兜底")
        self.assertEqual(tr.kind_of(16), "video")
        self.assertEqual(tr.kind_of(3), "voice")
        self.assertEqual(tr.name_by_kind("voice"), "语音")
        self.assertEqual(tr.name_by_kind("chat"), "聊天")
        self.assertEqual(tr.name_by_kind("other"), "其他")
        self.assertEqual(tr.name_by_kind(""), "其他")
        self.assertEqual(tr.name_by_kind("nope", "未知"), "未知")

    def test_unknown_type_falls_back_without_keyerror(self):
        k = tr.classify(19)
        self.assertEqual(k.type, 19)
        self.assertEqual(k.kind, "other")
        self.assertEqual(k.name, "未知类型 19")
        self.assertTrue(tr.unavailable(19))
        k2 = tr.classify("abc")
        self.assertEqual(k2.type, -1)
        self.assertEqual(k2.kind, "other")
        self.assertEqual(k2.name, "未知类型 abc")
        self.assertIsNone(tr.get(None))
        self.assertFalse(tr.is_known("abc"))

    def test_capability_sets(self):
        self.assertEqual(tr.default_media_kinds(), ("image", "voice", "video"))
        self.assertEqual(tr.default_included_types(), {1, 2, 3, 4, 5, 8, 14, 16})
        self.assertEqual(tr.media_types(), {2, 4, 16})
        self.assertEqual(tr.default_media_types(), {2, 3, 4, 8, 16})
        self.assertEqual(tr.textual_types(), {1, 5, 14})
        self.assertEqual(tr.container_types(), {14})
        self.assertFalse(tr.unavailable(2))
        self.assertTrue(tr.unavailable(3))
        self.assertTrue(tr.unavailable(20))
        self.assertIn("silk", tr.note_of(3))
        self.assertEqual(tr.note_of(1), "")
        self.assertEqual(tr.note_for_name("视频"), "")
        self.assertIn("m4a", tr.note_of(8))


class ExportListTests(unittest.TestCase):
    def test_text_and_link_parsing(self):
        self.assertEqual(el.as_text(None), "")
        self.assertEqual(el.as_text("x"), "x")
        self.assertEqual(el.as_text("字节".encode("utf-8")), "字节")
        self.assertEqual(el.xml_get(r"<a>(.*?)</a>", "<a> 1 &amp; 2 </a>"), "1 & 2")
        self.assertEqual(el.xml_get(r"<a>(.*?)</a>", ""), "")
        info = el.parse_link_content("<pagetitle>标题 &amp; 说明</pagetitle>")
        self.assertEqual(info["title"], "标题 & 说明")
        self.assertEqual(info["summary"], "")
        self.assertEqual(info["url"], "")
        self.assertEqual(el.parse_link_content("<x/>")["title"], "(无标题)")
        self.assertEqual(el.parse_text_content("<desc>正文</desc>"), "正文")

    def test_kind_labels_and_display_name(self):
        self.assertEqual(el.kind_zh("video"), "视频")
        self.assertEqual(el.kind_zh("不存在"), "其他")
        self.assertTrue(el.kinds_omitted(None))
        self.assertTrue(el.kinds_omitted(""))
        self.assertFalse(el.kinds_omitted("image"))

        long_desc = "字" * 60
        name = el.display_name({
            "when": "2026-08-11T12:00:00", "kind": "image", "desc": long_desc,
        })
        self.assertTrue(name.startswith("2026-08-11 图片："))
        self.assertEqual(len(name), len("2026-08-11 图片：") + 41)
        self.assertTrue(name.endswith("…"))
        self.assertEqual(el.display_name({"kind": "video", "desc": "  多   空白\n标题 "}),
                         "视频：多 空白 标题")
        self.assertEqual(el.display_name({"type_zh": "文本"}), "文本")
        self.assertEqual(el.display_name({}), "其他")

    def test_suggestions_and_enrich(self):
        self.assertIn("密钥", el.suggestion({"state": "头部缺失"}))
        self.assertIn("播放", el.suggestion({"kind": "video"}))
        self.assertIn("点开", el.suggestion({"kind": "image"}))
        self.assertIn("打开", el.suggestion({}))
        item = {"when": "2026-08-11 10:00:00", "kind": "video", "state": "未定位本体",
                "desc": "视频一"}
        out = el.enrich_failed_item(item)
        self.assertIs(out, item)
        self.assertEqual(item["type_zh"], "视频")
        self.assertEqual(item["display"], "2026-08-11 视频：视频一")
        self.assertIn("播放", item["suggestion"])
        self.assertEqual(item["path"], "")

    def test_census_and_missing_rows(self):
        self.assertEqual(el.census_from_types({1: 3, 2: 5, 14: 2, 20: 1, 18: 2}),
                         {"视频号": 1, "未知类型 18": 2})
        self.assertEqual(el.census_from_types({2: 0, 20: -1, "bad": 1, 19: 4}),
                         {"未知类型 19": 4})
        self.assertEqual(el.census_from_types(None), {})

        rows = el.build_missing_rows([
            {"when": "2026-08-11 10:00:00", "kind": "image", "state": "本地仅缩略图",
             "reason": "只有缩略图", "desc": "图一", "fromusr": "wxid_short",
             "local_id": 88, "lid": "77"},
            {"kind": "video", "state": "未定位本体", "source": "好友甲", "lid": "99"},
        ])
        self.assertEqual(rows[0]["local_id"], 88)
        self.assertEqual(rows[0]["类型"], "图片")
        self.assertEqual(rows[0]["显示名称"], "2026-08-11 图片：图一")
        self.assertEqual(rows[0]["来源"], "wxid_short")
        self.assertEqual(rows[1]["local_id"], "99")
        self.assertEqual(rows[1]["来源"], "好友甲")
        self.assertEqual(rows[1]["类型"], "视频")

    def test_md_cell_link_and_voice_helpers(self):
        self.assertEqual(el._md_cell("a|b\nc\r\nd"), "a\\|b<br>c<br>d")
        self.assertEqual(el._md_cell(None), "")
        self.assertEqual(el._md_link(""), "")
        self.assertIn("[打开网页](<photos/index.html>)", el._md_link("photos/index.html"))
        self.assertIn("[文件](<a/b.jpg>)", el._md_link("a\\b.jpg"))
        # 绝对路径与父级跳转不转成可点链接
        for path in ("/tmp/x.jpg", "..\\outside.jpg", "a/../../b"):
            link = el._md_link(path)
            self.assertNotIn("](", link, path)
        self.assertIn("[文件](<b>)", el._md_link("a/../b"))
        self.assertEqual(el._voice_summary("语音", 12), "语音 · 12 秒")
        self.assertEqual(el._voice_summary("语音", 0), "语音")
        self.assertEqual(el._voice_summary("视频", 12), "")

    def test_build_manifest_rows_sorting_and_mixed_parent_types(self):
        media = [{
            "收藏时间": "2026-08-11 10:00:00", "类型": "video", "状态": "本地仅缩略图",
            "描述": "视频一", "输出路径": "甲/001.mp4", "来源": "wxid_a",
        }, {
            "收藏时间": "2026-08-11 09:30:00", "类型": "voice", "状态": "仅元数据",
            "描述": "语音一", "时长": 5, "输出路径": "", "来源": "wxid_a",
        }]
        texts = [{"when": "2026-08-11 10:00:00", "body": "文本正文", "fromusr": "wxid_a"}]
        links = [{"when": "2026-08-11 10:00:00", "title": "文章", "summary": "摘要",
                  "url": "https://example.com/a", "source": "来源"}]
        chats = [{"when": "2026-08-11 10:00:00", "type_zh": "聊天记录", "body": "子项正文",
                  "summary": "甲 · 10:00", "fromusr": "wxid_a", "parent": 42,
                  "title": "包"}]
        rows = el.build_manifest_rows(media, texts, links, chats)
        self.assertEqual(len(rows), 5)
        self.assertEqual([r[0] for r in rows], [1, 2, 3, 4, 5])
        by_type = {r[2]: r for r in rows}
        self.assertEqual(by_type["语音"][6], "语音 · 5 秒")
        self.assertEqual(by_type["文本"][5], "文本正文")
        self.assertEqual(by_type["文本"][3], "已写入清单")
        self.assertEqual(by_type["链接"][7], "https://example.com/a")
        self.assertEqual(by_type["聊天记录"][10], 42)

    def test_write_manifest_csv_and_kinds_phrase_and_status(self):
        with tempfile.TemporaryDirectory() as td:
            path, n = el.write_manifest_csv(
                os.path.join(td, "_导出清单.csv"),
                [{"when": "2026-08-11 10:00:00", "kind": "image", "state": "完整",
                  "desc": "图", "path": "甲/a.jpg", "fromusr": "wxid_a"}],
                [], [], [])
            self.assertEqual(n, 1)
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0], el.MANIFEST_HEADERS)
            self.assertEqual(rows[1][2], "图片")

        self.assertEqual(el.kinds_phrase(True), "图片、视频、语音、文本、链接、聊天记录")
        self.assertEqual(el.kinds_phrase(False, ["video", "image"]), "图片、视频")
        self.assertEqual(el.kinds_phrase(False, None), "指定类型")
        self.assertEqual(el.kinds_phrase(False, ["weird"]), "其他")

        status = el.format_done_status({
            "include_text_links": True, "written": 3, "total": 5,
            "counts": {"完整": 2, "本地仅缩略图": 1, "头部缺失": 1, "未定位本体": 1},
            "text_count": 2, "link_count": 1,
            "chat": {"records": 2, "packs_ok": 1, "packs_failed": 1},
            "batch": "export-test",
        })
        self.assertIn("写出 3/5 个文件", status)
        self.assertIn("聊天记录包 1/2（失败 1）", status)
        self.assertTrue(status.endswith("export-test"))
        short = el.format_done_status({})
        self.assertIn("写出 0/0 个文件", short)
        self.assertNotIn("本批含图片", short)
        self.assertNotIn("聊天记录包", short)


class ReportMdTests(unittest.TestCase):
    def test_formatters(self):
        self.assertEqual(rm._human_size(0), "")
        self.assertEqual(rm._human_size("bad"), "")
        self.assertEqual(rm._human_size(500), "500 B")
        self.assertEqual(rm._human_size(1536), "1.5 KB")
        self.assertEqual(rm._human_size(10240), "10 KB")
        self.assertEqual(rm._human_size(5 * 1024 * 1024), "5.00 MB")
        self.assertEqual(rm._human_size(2 * 1024 ** 3), "2.00 GB")
        self.assertEqual(rm._human_dur(0), "")
        self.assertEqual(rm._human_dur("x"), "")
        self.assertEqual(rm._human_dur(45), "45 秒")
        self.assertEqual(rm._human_dur(60), "1 分钟")
        self.assertEqual(rm._human_dur(125), "2 分 05 秒")
        self.assertEqual(rm._short_when("2026-08-11 12:00:00"), "2026-08-11 12:00")
        self.assertEqual(rm._short_when("2026-08-11T12:00:00"), "2026-08-11 12:00")
        self.assertEqual(rm._short_when("2026-08-11"), "2026-08-11")
        self.assertEqual(rm._inline("  a|b \n c  "), "a\\|b c")
        self.assertEqual(rm._inline(None), "")
        self.assertEqual(rm._inline_link("[甲]", "a/b.jpg"), "[\\[甲\\]](<a/b.jpg>)")
        self.assertEqual(rm._inline_link("", ""), "文件")
        self.assertIn("[标题](<https://example.com/a>)", rm._safe_url_link("标题", "https://example.com/a"))
        self.assertEqual(rm._safe_url_link("[x]", "javascript:alert(1)"), "\\[x\\]")
        self.assertEqual(rm._safe_url_link("", "https://example.com"),
                         "[https://example.com](<https://example.com>)")
        self.assertEqual(rm._safe_url_link("", ""), "链接")

    def test_rel_path_safety(self):
        with tempfile.TemporaryDirectory() as td:
            inner = os.path.join(td, "sub", "a.jpg")
            self.assertEqual(rm._rel_path(inner, td), "sub/a.jpg")
            self.assertEqual(rm._rel_path("sub\\a.jpg", td), "sub/a.jpg")
            self.assertEqual(rm._rel_path(os.path.join(td, "..", "outside.jpg"), td), "")
            self.assertEqual(rm._rel_path("/tmp/elsewhere.jpg", td), "")
            self.assertEqual(rm._rel_path("/tmp/elsewhere.jpg", ""), "")
            self.assertEqual(rm._rel_path("..\\evil.jpg", td), "")
            self.assertEqual(rm._rel_path("", td), "")
            self.assertEqual(rm._rel_path(".", td), "")
            dest = rm.report_md_path(td)
            self.assertEqual(os.path.dirname(dest), os.path.abspath(td))
            self.assertEqual(os.path.basename(dest), "导出报告.md")

    def test_empty_batch_renders_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            path = rm.write_report(
                td, frm="2026-08-11", to="2026-08-11",
                include_text_links=False, resolve_kinds=("image",),
                counts={}, written=0, media_total=0, text_count=0, link_count=0,
            )
            text = read_text(path)
        self.assertIn("# 微信收藏导出报告", text)
        self.assertIn("## 概览", text)
        self.assertNotIn("| 类别 | 总数 | 已完成 | 未取到原件 |", text)
        self.assertIn("本批无未取到原件。", text)
        self.assertIn("## 导出明细（0 条）", text)
        self.assertIn("本批无导出条目。", text)
        self.assertNotIn("同期还有、本次未纳入的类型", text)

    def test_special_chars_and_failed_items_and_packs(self):
        with tempfile.TemporaryDirectory() as td:
            special_title = "标题|带竖线\n换行 [方括号] <b>x</b>"
            rows = [
                {"序号": "1", "收藏时间": "2026-08-11 10:00:00", "类型": "image",
                 "状态": "完整", "local_id": "11", "输出路径": os.path.join(td, "甲", "001.jpg"),
                 "描述": special_title, "来源": "wxid_a", "所属收藏": "", "体积": "2048",
                 "时长": "", "还原": ""},
                {"序号": "2", "收藏时间": "2026-08-11 11:00:00", "类型": "article",
                 "状态": "已写入清单", "local_id": "12", "输出路径": "",
                 "描述": "坏链接", "来源": "wxid_b", "所属收藏": "", "体积": "", "时长": "",
                 "还原": ""},
            ]
            manifest = [
                [1, "2026-08-11 10:00:00", "图片", "完整", special_title, "", "",
                 "", os.path.join(td, "甲", "001.jpg"), "wxid_a", ""],
                [2, "2026-08-11 11:00:00", "链接", "已写入清单", "坏链接", "", "摘要",
                 "javascript:alert(1)", "", "wxid_b", ""],
                [3, "2026-08-11 11:30:00", "聊天记录", "HTML生成失败", "包标题", "", "共 1 条",
                 "", "", "wxid_b", "42"],
            ]
            failed = [
                {"when": "2026-08-11 12:00:00", "kind": "image", "state": "头部缺失",
                 "reason": "缺密钥", "desc": "坏图", "fromusr": "wxid_b",
                 "path": "", "name": "002.jpg", "local_id": 333},
                {"when": "2026-08-11 12:00:00", "kind": "image", "state": "头部缺失",
                 "reason": "缺密钥", "desc": "坏图", "fromusr": "wxid_b",
                 "path": "", "name": "dup.jpg", "local_id": 333},
            ]
            path = rm.write_report(
                td, frm="2026-08-11", to="2026-08-11",
                include_text_links=True, resolve_kinds=("image",),
                counts={"完整": 1, "头部缺失": 1},
                written=1, media_total=2, text_count=0, link_count=1,
                census={"语音": 2},
                chat={"records": 1, "items": 1, "packs_ok": 0, "packs_failed": 1,
                      "failed_packs": [{"title": "包|一", "local_id": 42, "reason": "写入失败"}]},
                failed_items=failed, report_rows=rows, manifest_rows=manifest,
                pending_lids=[333], sender_names={"wxid_a": "甲", "wxid_b": "乙"},
            )
            text = read_text(path)

        self.assertIn("带竖线 换行 \\[方括号\\] <b>x</b>", text)
        self.assertNotIn("标题|带竖线", text)
        # 非 http(s) 链接不生成可点 Markdown 链接
        self.assertNotIn("[坏链接](<javascript:", text)
        self.assertIn("坏链接", text)
        self.assertIn("### HTML 生成失败的包", text)
        self.assertIn("包\\|一", text)
        self.assertIn("写入失败", text)
        self.assertIn("语音：2", text)
        self.assertIn("未取到原件（2 条）", text)
        self.assertIn("× 2 件", text)
        self.assertIn("待补条目：1（local_id：333）", text)
        self.assertIn("| 图片 | 1 | 1 | 0 |", text)
        self.assertIn("| 链接 | 1 | 1 | 0 |", text)
        self.assertIn("| 聊天记录 | 1 | 0 | 1 |", text)


class ReportHtmlTests(unittest.TestCase):
    def test_esc_size_and_rel(self):
        self.assertEqual(rh.esc('<a href="x">&\''), "&lt;a href=&quot;x&quot;&gt;&amp;&#x27;")
        self.assertEqual(rh.esc(None), "")
        self.assertEqual(rh._size_zh(0), "")
        self.assertEqual(rh._size_zh("x"), "")
        self.assertEqual(rh._size_zh(500), "500 B")
        self.assertEqual(rh._size_zh(2048), "2.0 KB")
        self.assertEqual(rh._size_zh(5 * 1024 * 1024), "5.0 MB")
        self.assertEqual(rh._size_zh(2 * 1024 ** 3), "2.0 GB")
        with tempfile.TemporaryDirectory() as td:
            sub = os.path.join(td, "子 目录")
            os.makedirs(sub)
            target = os.path.join(sub, "a b.jpg")
            with open(target, "wb") as f:
                f.write(b"x")
            self.assertEqual(rh.rel(target, td), "%E5%AD%90%20%E7%9B%AE%E5%BD%95/a%20b.jpg")
            self.assertEqual(rh.rel("", td), "")

    def test_entry_text_and_link_escaping(self):
        html_doc = rh.entry_html({
            "kind": "text", "text": "<script>alert('x')</script>",
            "sender": "甲<&>", "when": "2026-01-02 09:05:00", "me": True,
        }, ".")
        self.assertIn('class="row me"', html_doc)
        self.assertIn("&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;", html_doc)
        self.assertNotIn("<script>", html_doc)
        self.assertIn("甲&lt;&amp;&gt; · 09:05", html_doc)

        link = rh.entry_html({
            "kind": "link", "title": "标题<b>", "url": "https://example.com/a?x=1&y=2",
            "sender": "甲", "when": "2026-01-02 09:05:00",
        }, ".")
        self.assertIn('href="https://example.com/a?x=1&amp;y=2"', link)
        self.assertIn("标题&lt;b&gt;", link)
        bad = rh.entry_html({
            "kind": "link", "title": "x", "url": "javascript:alert(1)",
            "sender": "甲", "when": "",
        }, ".")
        self.assertNotIn("href=", bad)
        self.assertNotIn("<a ", bad)

    def test_entry_media_voice_location(self):
        with tempfile.TemporaryDirectory() as td:
            img = os.path.join(td, "p.jpg")
            vid = os.path.join(td, "v.mp4")
            for p in (img, vid):
                with open(p, "wb") as f:
                    f.write(b"data")

            img_html = rh.entry_html({"kind": "image", "path": img, "sender": "甲",
                                      "when": ""}, td)
            self.assertIn("<img loading=\"lazy\" src=\"p.jpg\"", img_html)
            thumb_html = rh.entry_html({"kind": "image", "path": img, "state": rh.STATE_THUMB,
                                        "sender": "甲", "when": ""}, td)
            self.assertIn("本地仅缩略图", thumb_html)
            miss_img = rh.entry_html({"kind": "image", "path": "", "sender": "甲",
                                      "when": ""}, td)
            self.assertIn("本机未缓存", miss_img)

            video_html = rh.entry_html({"kind": "video", "path": vid, "duration": 7,
                                        "sender": "", "when": ""}, td)
            self.assertIn("<video controls", video_html)
            self.assertIn("视频 · 7 秒", video_html)
            cover_html = rh.entry_html({"kind": "video", "path": img,
                                        "state": rh.STATE_THUMB, "sender": "",
                                        "when": ""}, td)
            self.assertIn("本机只有封面", cover_html)
            miss_video = rh.entry_html({"kind": "video", "path": "", "sender": "",
                                        "when": ""}, td)
            self.assertIn("视频：本机未缓存", miss_video)

            file_html = rh.entry_html({"kind": "file", "path": img, "title": "说明.pdf",
                                       "size": 2048, "sender": "", "when": ""}, td)
            self.assertIn('class="filelink"', file_html)
            self.assertIn("2.0 KB", file_html)
            miss_file = rh.entry_html({"kind": "file", "path": "", "title": "说明.pdf",
                                       "sender": "", "when": ""}, td)
            self.assertIn("文件 说明.pdf：本机未缓存", miss_file)

            voice_html = rh.entry_html({"kind": "voice", "path": vid, "duration": 9,
                                        "sender": "", "when": ""}, td)
            self.assertIn('data-audio="1"', voice_html)
            self.assertIn("<audio preload=\"none\"", voice_html)
            voice_na = rh.entry_html({"kind": "voice", "path": "", "duration": 0,
                                      "sender": "", "when": ""}, td)
            self.assertIn("voice na", voice_na)
            self.assertIn("本体不在本机", voice_na)
            self.assertNotIn("<audio", voice_na)

            loc = rh.entry_html({"kind": "location", "lat": "30.1", "lng": "120.2",
                                 "place": "某地<&>", "poi": "地标", "sender": "",
                                 "when": ""}, td)
            self.assertIn("uri.amap.com/marker?position=120.2,30.1", loc)
            self.assertIn("某地&lt;&amp;&gt;", loc)
            self.assertIn("地标", loc)
            loc_plain = rh.entry_html({"kind": "location", "place": "某地"}, td)
            self.assertIn("无坐标", loc_plain)
            other = rh.entry_html({"kind": "other", "text": "卡片说明"}, td)
            self.assertIn("卡片说明", other)
            empty = rh.entry_html({"kind": "image", "path": None}, td)
            self.assertIn("本机未缓存", empty)

    def test_render_pack_to_file(self):
        with tempfile.TemporaryDirectory() as td:
            html_path = os.path.join(td, "pack", "index.html")
            out = rh.render({
                "title": "标题<&>",
                "when": "2026-01-02 03:04:05",
                "who": "来源甲",
                "entries": [
                    {"kind": "text", "text": "第一句", "sender": "甲",
                     "when": "2026-01-02 03:04:05"},
                    {"kind": "image", "path": "", "sender": "乙", "when": ""},
                ],
                "stats": {rh.STATE_FULL: 1, rh.STATE_MISS: 1, rh.STATE_META: 2},
            }, html_path)
            self.assertTrue(os.path.isfile(out))
            doc = read_text(out)
        self.assertIn("<!DOCTYPE html>", doc)
        self.assertIn("<title>标题&lt;&amp;&gt;</title>", doc)
        self.assertIn("共 <b>2</b> 条", doc)
        self.assertIn("完整 <b>1</b>", doc)
        self.assertIn("本机未缓存 <b>1</b>", doc)
        self.assertIn("仅元数据 <b>2</b>", doc)
        self.assertIn("第一句", doc)
        self.assertIn("来源甲", doc)

        with tempfile.TemporaryDirectory() as td:
            out2 = rh.render({"entries": []}, os.path.join(td, "index.html"))
            doc2 = read_text(out2)
        self.assertIn("这个包里没有可展开的子项。", doc2)


class EngineLogicTests(unittest.TestCase):
    def test_visible_self_and_pack_title(self):
        self.assertFalse(engine._visible(""))
        self.assertFalse(engine._visible(" \t\r\n\u3164\u115f"))
        self.assertTrue(engine._visible("张三"))
        self.assertEqual(engine._self_of("<tousr> 自己 </tousr>"), "自己")
        self.assertEqual(engine._self_of(None), "")

        self.assertEqual(engine._pack_title({"title": "群聊记录"}, "张三"), "群聊记录")
        self.assertEqual(engine._pack_title({"title": "\u3164的聊天记录", "items": []}, "张三"),
                         '"张三"的聊天记录')
        self.assertEqual(engine._pack_title({"title": "", "items": [1, 2]}, "未知发送人"),
                         "聊天记录（2 条）")
        self.assertEqual(engine._pack_title({"title": " ", "items": []}, ""), "聊天记录（0 条）")

    def test_iso_and_range_validation(self):
        self.assertEqual(engine._iso("2015-1-14 上午11:37"), "2015-01-14 11:37")
        self.assertEqual(engine._iso("2015-1-14 下午3:05"), "2015-01-14 15:05")
        self.assertEqual(engine._iso("2015-01-14 晚上8:00"), "2015-01-14 20:00")
        self.assertEqual(engine._iso("2015-01-14 凌晨12:10"), "2015-01-14 00:10")
        self.assertEqual(engine._iso("2015-01-14 中午10:00"), "2015-01-14 22:00")
        self.assertEqual(engine._iso("2015-01-14 中午12:00"), "2015-01-14 12:00")
        self.assertEqual(engine._iso("无法识别", "2026-01-01 00:00:00"), "2026-01-01 00:00:00")
        self.assertEqual(engine._iso("", "兜底"), "兜底")

        with self.assertRaises(engine.EngineError) as cm:
            engine._date("2026-13-01", "起始日期")
        self.assertIn("起始日期", str(cm.exception))
        with self.assertRaises(engine.EngineError):
            engine._date(None, "结束日期")

        a, b, query_to = engine._range("2026-01-31", "2026-02-01")
        self.assertEqual(a.isoformat(), "2026-01-31")
        self.assertEqual(b.isoformat(), "2026-02-01")
        self.assertEqual(query_to, "2026-02-02")  # 含当天：结束日 +1 天
        with self.assertRaises(engine.EngineError):
            engine._range("2026-02-02", "2026-02-01")

    def test_kinds_and_unique_batch(self):
        self.assertEqual(engine._kinds(None), set(engine.DEFAULT_KINDS))
        self.assertEqual(engine._kinds(""), set(engine.DEFAULT_KINDS))
        self.assertEqual(engine._kinds(" image, video ,, "), {"image", "video"})
        self.assertEqual(engine._kinds(["image", "image", "file"]), {"image", "file"})
        with tempfile.TemporaryDirectory() as td:
            base = os.path.join(td, "b")
            self.assertEqual(engine._unique_batch(td, "b"), base)
            os.makedirs(base)
            self.assertTrue(engine._unique_batch(td, "b").endswith("b-1"))
            os.makedirs(os.path.join(td, "b-1"))
            self.assertTrue(engine._unique_batch(td, "b").endswith("b-2"))

    def test_batch_path_and_state_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            inside = os.path.join(td, "甲", "a.jpg")
            self.assertEqual(engine._rel_in_batch(td, inside), "甲/a.jpg")
            self.assertEqual(engine._rel_in_batch(td, "甲/a.jpg"), "甲/a.jpg")
            self.assertEqual(engine._rel_in_batch(td, ""), "")
            outside = os.path.join(os.path.dirname(td), "elsewhere.bin")
            self.assertEqual(engine._rel_in_batch(td, outside), outside)
            self.assertEqual(engine._abs_in_batch(td, "甲/a.jpg"),
                             os.path.normpath(os.path.join(os.path.abspath(td), "甲", "a.jpg")))
            self.assertEqual(engine._abs_in_batch(td, outside), os.path.normpath(outside))
            self.assertEqual(engine._abs_in_batch(td, ""), "")

            rows = [{
                "序号": 1, "收藏时间": "2026-11-01 10:00:00", "类型": "image",
                "体积": None, "时长": "", "状态": "本地仅缩略图", "local_id": 11,
                "fullmd5": "", "head256md5": "", "输出路径": inside, "描述": "图",
                "来源": "wxid_short", "所属收藏": "", "还原": "",
            }]
            manifest = [[1, "2026-11-01 10:00:00", "图片", "完整", "图", "", "", "",
                         inside, "wxid_short", 7]]
            path = engine.write_retry_state(
                td, frm="2026-11-01", to="2026-11-02",
                kinds="video,image", include_text_links=True,
                pending_lids=["11", "bad", None, 22],
                rows=rows, manifest_rows=manifest,
            )
            self.assertEqual(os.path.basename(path), engine.RETRY_STATE)
            st = engine.read_retry_state(td)
            self.assertEqual(st["kinds"], ["video", "image"])
            self.assertEqual(st["pending_lids"], [11, 22])
            self.assertTrue(st["include_text_links"])
            self.assertNotIn(td, read_text(path))
            self.assertEqual(st["rows"][0]["体积"], "")
            self.assertEqual(st["rows"][0]["输出路径"], "甲/a.jpg")
            self.assertEqual(st["manifest"][0]["输出路径"], "甲/a.jpg")
            self.assertEqual(st["manifest"][0]["所属收藏"], "7")

            got = engine.read_batch_rows(td)
            self.assertEqual(os.path.normpath(got[0]["输出路径"]), os.path.normpath(inside))
            man = engine.read_batch_manifest(td)
            self.assertEqual(os.path.normpath(man[0]["输出路径"]), os.path.normpath(inside))

            # 读状态时剔除疑似密钥字段；非 dict / 损坏 json 返回空
            engine._unhide_file(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"from":"2026-01-01","image_key":"x","secret_a":"y",'
                        '"account_root":"z","aes":"w","ok":1}')
            cleaned = engine.read_retry_state(td)
            self.assertEqual(set(cleaned), {"from", "ok"})
            with open(path, "w", encoding="utf-8") as f:
                f.write("[1,2,3]")
            self.assertEqual(engine.read_retry_state(td), {})
            with open(path, "w", encoding="utf-8") as f:
                f.write("{broken")
            self.assertEqual(engine.read_retry_state(td), {})
            self.assertEqual(engine.read_retry_state(os.path.join(td, "missing")), {})
            self.assertEqual(engine.read_batch_rows(os.path.join(td, "missing")), [])
            self.assertEqual(engine.read_batch_manifest(os.path.join(td, "missing")), [])

    def test_pending_lids_and_items_from_report(self):
        rows = [
            {"状态": "完整", "类型": "image", "local_id": "1", "所属收藏": ""},
            {"状态": "本地仅缩略图", "类型": "image", "local_id": "2", "所属收藏": ""},
            {"状态": "未定位本体", "类型": "video", "local_id": "3", "所属收藏": "99"},
            {"状态": "未定位本体", "类型": "text", "local_id": "4", "所属收藏": ""},
            {"状态": "未定位本体", "类型": "image", "local_id": "bad", "所属收藏": ""},
            {"状态": "未定位本体", "类型": "image", "local_id": "0", "所属收藏": ""},
        ]
        self.assertEqual(engine._pending_lids(rows), [2])

        report_rows = [
            {"序号": "1", "收藏时间": "2026-11-01 10:00:00", "类型": "image",
             "状态": "完整", "输出路径": "甲/a.jpg", "描述": "图一", "来源": "wxid_a",
             "local_id": "11"},
            {"序号": "2", "收藏时间": "2026-11-01 10:01:00", "类型": "voice",
             "状态": "仅元数据", "输出路径": "", "描述": "语音", "来源": "wxid_a",
             "local_id": "12"},
            {"序号": "3", "收藏时间": "2026-11-01 10:02:00", "类型": "video",
             "状态": "本地仅缩略图", "输出路径": "甲/b.jpg", "描述": "视",
             "来源": "wxid_b", "local_id": "13"},
            {"序号": "bad", "类型": "unknown", "状态": "未定位本体", "输出路径": ""},
        ]
        items, failed, by_kind = engine._items_from_report(
            report_rows, existing_items=[{"i": 3, "local_id": "old", "desc": "旧描述"}])
        self.assertEqual(len(items), 4)
        self.assertEqual(by_kind["image"], {"total": 1, "ok": 1, "failed": 0})
        self.assertEqual(by_kind["video"], {"total": 1, "ok": 0, "failed": 1})
        self.assertEqual(by_kind["other"], {"total": 1, "ok": 0, "failed": 1})
        # 仅元数据不计入失败清单
        self.assertEqual([f["local_id"] for f in failed], ["13", ""])
        self.assertEqual(failed[0]["reason"], engine.REASONS["本地仅缩略图"])
        self.assertTrue(failed[0]["display"])
        self.assertEqual(items[0]["name"], "a.jpg")
        self.assertEqual(items[2]["lid"], "13")
        # 已有条目里同序号的信息被保留（local_id 字段由新行覆盖）
        self.assertEqual(items[2]["desc"], "视")

    def test_safe_call_and_version(self):
        self.assertEqual(engine.version(), {"name": "wx-fav-export", "version": engine.VERSION})

        def boom_engine():
            raise engine.EngineError("已知错误")

        def boom_other():
            raise ValueError("未知错误")

        self.assertEqual(engine.safe_call(lambda: 5), 5)
        r1 = engine.safe_call(boom_engine)
        self.assertEqual(r1, {"ok": False, "error": "已知错误"})
        self.assertNotIn("trace", r1)
        r2 = engine.safe_call(boom_other)
        self.assertFalse(r2["ok"])
        self.assertIn("ValueError: 未知错误", r2["error"])
        self.assertIn("trace", r2)


class EngineBoundaryTests(unittest.TestCase):
    """engine 薄门面离线边界补盲：全部 mock/临时目录，不触真实微信目录、密钥与数据库。"""

    def test_date_leap_year_and_strict_format(self):
        self.assertEqual(engine._date("2024-02-29", "起始日期"), dt.date(2024, 2, 29))
        for bad in ("2026-02-29", "2026/01/01", " 2026-01-01", "", None, 20260101):
            with self.subTest(bad=bad):
                with self.assertRaises(engine.EngineError):
                    engine._date(bad, "结束日期")

    def test_range_year_rollover_and_same_day_inclusive(self):
        a, b, query_to = engine._range("2026-12-31", "2026-12-31")
        self.assertEqual((a, b), (dt.date(2026, 12, 31), dt.date(2026, 12, 31)))
        self.assertEqual(query_to, "2027-01-01")
        a2, b2, q2 = engine._range("2024-02-28", "2024-03-01")
        self.assertEqual(q2, "2024-03-02")
        self.assertEqual((a2 - b2).days, -2)

    def test_date_error_message_and_subclass_contract(self):
        with self.assertRaises(engine.EngineError) as cm:
            engine._date("2026-02-30", "起始日期")
        self.assertIn("起始日期", str(cm.exception))
        self.assertIn("2026-02-30", str(cm.exception))
        self.assertTrue(issubclass(engine.EngineError, Exception))

        class SubEngineError(engine.EngineError):
            pass

        r = engine.safe_call(lambda: (_ for _ in ()).throw(SubEngineError("子类错误")))
        self.assertEqual(r, {"ok": False, "error": "子类错误"})

    def test_kinds_iterables_empty_and_dedup(self):
        self.assertEqual(engine._kinds(("image", "image", "video")), {"image", "video"})
        self.assertEqual(engine._kinds({"video"}), {"video"})
        self.assertEqual(engine._kinds("image,,link, "), {"image", "link"})
        # 空元组/空列表属于 falsy，按既有口径回落默认 kinds
        self.assertEqual(engine._kinds(()), set(engine.DEFAULT_KINDS))
        self.assertEqual(engine._kinds([]), set(engine.DEFAULT_KINDS))

    def test_pack_title_boundary_variants(self):
        self.assertEqual(engine._pack_title({"title": "周末徒步群"}, "李四"), "周末徒步群")
        self.assertEqual(engine._pack_title({"title": "\u3164\u3164的聊天记录", "items": [1]}, "王五"),
                         '"王五"的聊天记录')
        self.assertEqual(engine._pack_title({"title": None, "items": None}, sa.UNKNOWN),
                         "聊天记录（0 条）")
        self.assertEqual(engine._pack_title({"title": "", "items": [1, 2, 3]}, "\u3164"),
                         "聊天记录（3 条）")
        self.assertIs(engine.sa, sa)

    def test_iso_separators_half_day_and_fallback(self):
        self.assertEqual(engine._iso("2015/3/4 下午12:05", "FB"), "2015-03-04 12:05")
        self.assertEqual(engine._iso("2015-03-04 下午 3:04", "FB"), "2015-03-04 15:04")
        self.assertEqual(engine._iso("2015.3.4 中午11:00", "FB"), "2015-03-04 11:00")
        self.assertEqual(engine._iso("2015-03-04T15:06", "FB"), "FB")
        self.assertEqual(engine._iso(None, "FB"), "FB")
        self.assertEqual(engine._iso(None), "")

    def test_self_of_multiline_and_empty(self):
        self.assertEqual(engine._self_of("<msg><tousr>\n  self_id_1 \n</tousr></msg>"), "self_id_1")
        self.assertEqual(engine._self_of("<tousr></tousr>"), "")
        self.assertEqual(engine._self_of(""), "")

    def test_find_pack_html_guard_and_found_layout(self):
        self.assertEqual(engine._find_pack_html(None, 1), ("", ""))
        self.assertEqual(engine._find_pack_html("", 1), ("", ""))
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(engine._find_pack_html(td, "not-an-int"), ("", ""))
            pack_dir = os.path.join(td, "张三", engine.CHAT_DIR, "000042_2026-01-01")
            os.makedirs(pack_dir)
            html_path = os.path.join(pack_dir, "index.html")
            with open(html_path, "w", encoding="utf-8") as f:
                f.write("<html></html>")
            self.assertEqual(engine._find_pack_html(td, 42), ("张三", html_path))

    def test_unique_batch_collides_with_regular_file(self):
        with tempfile.TemporaryDirectory() as td:
            fpath = os.path.join(td, "b")
            with open(fpath, "w", encoding="utf-8") as f:
                f.write("x")
            self.assertTrue(engine._unique_batch(td, "b").endswith("b-1"))
            os.makedirs(os.path.join(td, "b-1"))
            self.assertTrue(engine._unique_batch(td, "b").endswith("b-2"))

    def test_rel_abs_in_batch_none_blank_and_parent_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(engine._rel_in_batch(td, None), "")
            self.assertEqual(engine._rel_in_batch(td, "   "), "")
            outside = os.path.normpath(os.path.join(td, "..", "outside.bin"))
            self.assertEqual(engine._rel_in_batch(td, outside), outside)
            self.assertEqual(engine._abs_in_batch(td, None), "")
            self.assertEqual(engine._abs_in_batch(td, "sub/../a.jpg"),
                             os.path.normpath(os.path.join(os.path.abspath(td), "a.jpg")))

    def test_write_retry_state_kinds_order_and_optional_tables(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = engine.write_retry_state(
                td, frm="2026-01-01", to="2026-01-02",
                kinds=("video", "image"), include_text_links=False,
                pending_lids=[None, "bad", "9", 3.5],
            )
            self.assertEqual(os.path.basename(p1), engine.RETRY_STATE)
            st = engine.read_retry_state(td)
            self.assertEqual(st["kinds"], ["image", "video"])
            self.assertEqual(st["pending_lids"], [9, 3])  # int(3.5)=3，与既有 int 转换一致
            self.assertFalse(st["include_text_links"])
            self.assertNotIn("rows", st)
            self.assertNotIn("manifest", st)

            engine.write_retry_state(
                td, frm="2026-01-01", to="2026-01-02",
                kinds="video,image", include_text_links=True, pending_lids=[],
            )
            self.assertEqual(engine.read_retry_state(td)["kinds"], ["video", "image"])

    def test_read_state_table_skips_non_dict_and_stringifies(self):
        with tempfile.TemporaryDirectory() as td:
            engine._unhide_file(os.path.join(td, engine.RETRY_STATE))
            with open(os.path.join(td, engine.RETRY_STATE), "w", encoding="utf-8") as f:
                json.dump({"rows": ["not-dict", {"序号": 2, "输出路径": "甲/b.jpg", "体积": None}]}, f)
            rows = engine._read_state_table(td, "rows")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["序号"], "2")
            self.assertEqual(rows[0]["体积"], "")
            self.assertTrue(os.path.isabs(rows[0]["输出路径"]))

    def test_legacy_csv_fallback_for_rows_and_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            rpath = os.path.join(td, "_导出报告.csv")
            with open(rpath, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=sa.REPORT_HEADERS)
                w.writeheader()
                w.writerow({"序号": "5", "类型": "image", "状态": "完整", "local_id": "55"})
            # _补导状态.json 存在但没有 rows 键时，仍回退读旧 CSV
            engine.write_retry_state(td, frm="2026-01-01", to="2026-01-02",
                                     kinds="image", include_text_links=False, pending_lids=[])
            rows = engine.read_batch_rows(td)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["local_id"], "55")

            mpath = os.path.join(td, "_导出清单.csv")
            with open(mpath, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=el.MANIFEST_HEADERS)
                w.writeheader()
                w.writerow({"序号": "1", "类型": "文本", "状态": "已写入清单"})
            mrows = engine.read_batch_manifest(td)
            self.assertEqual(len(mrows), 1)
            self.assertEqual(mrows[0]["类型"], "文本")

    def test_pending_lids_edge_filtering(self):
        # _pending_lids 只按「完整 / 非 image·video / 所属收藏非空 / local_id 空或非整数」过滤，
        # 「仅元数据」image 行在该函数内未被排除（与 _items_from_report 失败口径不同，如实断言）。
        rows = [
            {"状态": "仅元数据", "类型": "image", "local_id": "10", "所属收藏": ""},
            {"状态": "头部缺失", "类型": "video", "local_id": "11", "所属收藏": None},
            {"状态": "未定位本体", "类型": "voice", "local_id": "12", "所属收藏": ""},
            {"状态": "未定位本体", "类型": "link", "local_id": "14", "所属收藏": ""},
            {"状态": "未定位本体", "类型": "image", "local_id": "13", "所属收藏": " 88 "},
            {"状态": "未定位本体", "类型": "image", "local_id": None, "所属收藏": ""},
        ]
        self.assertEqual(engine._pending_lids(rows), [10, 11])

    def test_items_from_report_group_and_existing_fallback(self):
        rows = [
            {"序号": "bad", "类型": "file", "状态": "未定位本体", "输出路径": "",
             "描述": "长" * 80, "local_id": "0"},
        ]
        items, failed, by_kind = engine._items_from_report(
            rows, existing_items=[{"i": 0, "name": "keep.bin", "when": "2026-01-01"}])
        self.assertEqual(items[0]["i"], 0)
        self.assertEqual(items[0]["group"], "other")
        self.assertEqual(items[0]["name"], "keep.bin")
        self.assertEqual(len(items[0]["desc"]), 60)
        self.assertEqual(len(failed), 1)
        self.assertEqual(by_kind["other"]["failed"], 1)

    def test_safe_call_passes_kwargs_and_captures_trace(self):
        self.assertEqual(engine.safe_call(lambda x, *, y=0: x + y, 3, y=4), 7)
        r = engine.safe_call(lambda: 1 / 0)
        self.assertFalse(r["ok"])
        self.assertIn("ZeroDivisionError", r["error"])
        self.assertIn("Traceback", r["trace"])

    def test_facade_helper_and_constant_monkeypatch_pierce(self):
        from engine_pkg import base as engine_base
        self.assertIs(engine_base._facade(), engine)
        with mock.patch.object(engine, "DEFAULT_KINDS", ("image",)):
            self.assertEqual(engine._kinds(None), {"image"})
        rows = [{"序号": "1", "类型": "image", "状态": "本地仅缩略图", "输出路径": "a.jpg"}]
        with mock.patch.object(engine, "REASONS", {"本地仅缩略图": "补丁原因"}):
            items, failed, _ = engine._items_from_report(rows)
            self.assertEqual(items[0]["reason"], "补丁原因")
            self.assertEqual(failed[0]["reason"], "补丁原因")

    def test_monkeypatch_retry_state_filename_pierces_write_and_read(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch("engine.RETRY_STATE", "_自定义补导状态.json"):
            p = engine.write_retry_state(
                td, frm="2026-03-01", to="2026-03-02", kinds="image",
                include_text_links=False, pending_lids=[8])
            self.assertTrue(p.endswith("_自定义补导状态.json"))
            self.assertTrue(os.path.isfile(os.path.join(td, "_自定义补导状态.json")))
            self.assertEqual(engine.read_retry_state(td)["pending_lids"], [8])

    def test_monkeypatch_module_dependency_sa_pierces_write_retry_state(self):
        fake_sa = mock.MagicMock()
        fake_sa.REPORT_HEADERS = ["序号", "输出路径", "状态"]
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(engine, "sa", fake_sa):
            p = engine.write_retry_state(
                td, frm="2026-01-01", to="2026-01-01", kinds="image",
                include_text_links=False, pending_lids=[],
                rows=[{"序号": 1, "输出路径": "x/a.jpg", "状态": "完整", "多余列": "忽略"}],
            )
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(set(data["rows"][0]), {"序号", "输出路径", "状态"})

    def test_monkeypatch_range_and_setup_pierce_into_preflight(self):
        fake_fe = mock.MagicMock()
        fake_fe.query.return_value = [
            {"kind": "image", "when": "2026-01-01 08:00:00", "fromusr": "u1"},
            {"kind": "video", "when": "2026-01-02 09:00:00", "fromusr": "u1"},
            {"kind": "image", "when": "2026-01-01 10:00:00", "fromusr": "u2"},
        ]
        fake_fe.R = os.path.join("virtual", "acct")
        with mock.patch("engine._range", return_value=(dt.date(2026, 1, 1), dt.date(2026, 1, 2), "2026-01-03")) as m_r, \
                mock.patch("engine._setup", return_value=fake_fe) as m_s, \
                mock.patch("engine._query_text_links", return_value=([{"a": 1}], [{"b": 2}, {"b": 3}])) as m_tl, \
                mock.patch("engine._census_types", return_value={"语音": 2}) as m_c:
            out_media = engine.preflight("2026-01-01", "2026-01-02", kinds="image")
            self.assertTrue(m_r.called and m_s.called)
            self.assertFalse(out_media["include_text_links"])
            self.assertEqual(out_media["total"], 3)  # fe.query 由 fake 返回全部行，preflight 按返回行统计
            self.assertEqual(out_media["kinds"], ["image"])

            out_default = engine.preflight("2026-01-01", "2026-01-02", kinds=None)
            self.assertTrue(out_default["include_text_links"])
            self.assertEqual(out_default["text_count"], 1)
            self.assertEqual(out_default["link_count"], 2)
            self.assertEqual(out_default["census"], {"语音": 2})
            self.assertTrue(m_tl.called and m_c.called)

    def test_preflight_aux_query_failure_degrades_to_none(self):
        fake_fe = mock.MagicMock()
        fake_fe.query.return_value = []
        fake_fe.R = "virtual"
        with mock.patch("engine._setup", return_value=fake_fe), \
                mock.patch("engine._query_text_links", side_effect=RuntimeError("locked")), \
                mock.patch("engine._census_types", side_effect=RuntimeError("locked")):
            out = engine.preflight("2026-01-01", "2026-01-01", kinds=None)
        self.assertTrue(out["ok"])
        self.assertIsNone(out["text_count"])
        self.assertIsNone(out["link_count"])
        self.assertIsNone(out["census"])

    def test_status_all_offline_branches_via_facade_patches(self):
        with tempfile.TemporaryDirectory() as td:
            fav_db = os.path.join(td, "db_storage", "favorite", "favorite.db")
            fav_base = os.path.join(td, "business", "favorite")
            os.makedirs(os.path.dirname(fav_db))
            os.makedirs(fav_base)
            with open(fav_db, "wb") as f:
                f.write(b"synthetic")
            keys_ok = {"db_keys": True, "image_key": True, "config_dir": os.path.join(td, "cfg")}
            with mock.patch("engine._keys_state", return_value=keys_ok), \
                    mock.patch("engine._load", return_value=(object(), object())), \
                    mock.patch("engine._resolve_root", return_value=td):
                st = engine.status()
                self.assertTrue(st["ready"])
                self.assertEqual(st["message"], "就绪")
                self.assertTrue(st["favorite_db"] and st["favorite_base"])

            keys_no_img = dict(keys_ok, image_key=False)
            with mock.patch("engine._keys_state", return_value=keys_no_img), \
                    mock.patch("engine._load", return_value=(object(), object())), \
                    mock.patch("engine._resolve_root", return_value=td):
                st2 = engine.status()
                self.assertFalse(st2["ready"])
                self.assertIn("图片密钥 image_aes_key", st2["message"])

            with mock.patch("engine._keys_state", return_value=keys_ok), \
                    mock.patch("engine._load", side_effect=RuntimeError("core missing")), \
                    mock.patch("engine._resolve_root", side_effect=AssertionError("不应走到")):
                st3 = engine.status()
                self.assertFalse(st3["ready"])
                self.assertIn("账号目录未就绪", st3["message"])

    def test_export_dest_validation_never_touches_setup(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch("engine._setup") as m_setup:
            file_dest = os.path.join(td, "not_a_dir.txt")
            with open(file_dest, "w", encoding="utf-8") as f:
                f.write("x")
            with self.assertRaises(engine.EngineError) as cm1:
                engine.export("2026-01-01", "2026-01-02", "")
            self.assertIn("请先选择目标文件夹", str(cm1.exception))
            with self.assertRaises(engine.EngineError) as cm2:
                engine.export("2026-01-01", "2026-01-02", file_dest)
            self.assertIn("目标路径不是文件夹", str(cm2.exception))
            m_setup.assert_not_called()

    def test_retry_missing_offline_guards_never_touch_setup(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch("engine._setup") as m_setup:
            with self.assertRaises(engine.EngineError):
                engine.retry_missing("   ")
            with self.assertRaises(engine.EngineError):
                engine.retry_missing(os.path.join(td, "no_such_batch"))
            with self.assertRaises(engine.EngineError) as cm:
                engine.retry_missing(td)
            self.assertIn("找不到补导状态", str(cm.exception))

            engine.write_retry_state(td, frm="2026-01-01", to="2026-01-02",
                                     kinds="image", include_text_links=False, pending_lids=[1])
            with self.assertRaises(engine.EngineError) as cm2:
                engine.retry_missing(td)
            self.assertIn("批次里没有导出记录", str(cm2.exception))
            m_setup.assert_not_called()

    def test_env_init_offline_validation_and_manual_hex_key(self):
        fake_wx = mock.MagicMock()
        fake_wx.CONFIG = "virtual_config.json"
        fake_wx.read_json.return_value = {"db_dir": "keep"}
        fake_wx.candidate_roots.return_value = []
        fake_wx.image_samples.return_value = []
        with mock.patch("engine._wxkeys", return_value=fake_wx):
            with tempfile.TemporaryDirectory() as td:
                r_bad_dir = engine.set_account_root(td)  # 无 db_storage 子目录
                self.assertFalse(r_bad_dir["ok"])
                self.assertIn("db_storage", r_bad_dir["error"])
            bad_key = engine.set_image_key_manual("not-a-key")
            self.assertFalse(bad_key["ok"])
            self.assertIn("16 个可见字符", bad_key["error"])
            visible16_hex = bytes(range(33, 49)).hex()  # 16 个可见 ASCII 字符的 32 位 hex
            ok = engine.set_image_key_manual(visible16_hex)
        self.assertEqual(ok, {"ok": True, "message": "已写入图片密钥"})
        saved_arg = fake_wx.save_image_key.call_args[0][0]
        self.assertEqual(saved_arg, bytes(range(33, 49)).decode("latin-1"))
        fake_wx.save_image_key.assert_called_once()

    def test_db_query_helpers_always_close_fake_connection(self):
        class FakeConn:
            def __init__(self, rows=(), fail=False):
                self._rows = list(rows)
                self._fail = fail
                self.closed = False

            def execute(self, *_a, **_kw):
                if self._fail:
                    raise RuntimeError("sql error")
                return self

            def cursor(self):
                return self

            def fetchall(self):
                return list(self._rows)

            def close(self):
                self.closed = True

        fe = mock.MagicMock()
        fe.ts.side_effect = lambda s: 1700000000
        c1 = FakeConn(fail=True)
        fe.open_fav_db.return_value = c1
        with self.assertRaises(RuntimeError):
            engine._chat_rows(fe, "2026-01-01", "2026-01-02")
        self.assertTrue(c1.closed, "_chat_rows 异常路径也必须关闭连接")

        c2 = FakeConn(rows=[(1, 1, 1700000000, "<desc>正文</desc>", "u1"),
                            (2, 5, 1700000000, "<pagetitle>标题</pagetitle>", "u2")])
        fe.open_fav_db.return_value = c2
        texts, links = engine._query_text_links(fe, "2026-01-01", "2026-01-02")
        self.assertTrue(c2.closed)
        self.assertEqual(texts[0]["body"], "正文")
        self.assertEqual(links[0]["title"], "标题")

        c3 = FakeConn(rows=[(1, 4), (5, 2)])
        fe.open_fav_db.return_value = c3
        census = engine._census_types(fe, "2026-01-01", "2026-01-02")
        self.assertTrue(c3.closed)
        self.assertIsInstance(census, dict)


if __name__ == "__main__":
    unittest.main()
