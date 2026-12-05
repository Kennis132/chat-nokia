#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""官方联网 / 图片链接 / 历史清理的离线测试。

运行：
    python -m unittest tests.test_features -v
"""

from __future__ import annotations

import importlib.util
import gzip
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import app  # noqa: E402


def base_cfg(default: str = "deepseek") -> dict:
    return {
        "api_key": "sk-test",
        "api_url": "https://api.deepseek.com/anthropic/v1/messages",
        "model": "deepseek-flash",
        "max_tokens": 600,
        "timeout": 25,
        "system_prompt": "测试",
        "web_search": True,
        "web_search_max_uses": 2,
        "image_result_max": 2,
        "image_thumb_px": 220,
        "image_fetch_timeout": 5,
        "image_search": "bing",
        "image_search_max": 2,
        "image_search_timeout": 6,
        "search_default": default,
        "search_providers": {
            "deepseek": {"type": "deepseek", "label": "官方"},
            "tavily": {"type": "tavily", "api_key": "tvly-test",
                       "base_url": "https://api.tavily.com"},
            "exa": {"type": "exa", "api_key": "", "base_url": "https://api.exa.ai"},
        },
        "proxy": "",
    }


def user_msg(text: str = "今天北京天气怎么样？") -> list:
    return [{"role": "user", "content": [{"type": "text", "text": text}]}]


class FeatureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_data = app.DATA_DIR
        self.old_image = app.IMAGE_DIR
        app.DATA_DIR = Path(self.tmp.name)
        app.IMAGE_DIR = app.DATA_DIR / "images"
        # 出口的「能下载才贴」闸门会真发 HTTP；单测里统一放行，
        # 它自己的行为由 test_verified_images_drops_dead_links 覆盖。
        self._orig_verify = app._verified_images
        self._verify = mock.patch.object(
            app, "_verified_images",
            side_effect=lambda cfg, items, deadline, limit: list(items or [])[:limit])
        self._verify.start()
        self.addCleanup(self._verify.stop)

    def tearDown(self) -> None:
        app.DATA_DIR = self.old_data
        app.IMAGE_DIR = self.old_image
        self.tmp.cleanup()

    def test_official_uses_server_tools_and_citations(self):
        calls = []
        blocks = [{
            "type": "text",
            "text": "今天晴。",
            "citations": [
                {"url": "https://example.com/a", "title": "A"},
                {"url": "https://example.com/b", "title": "B"},
                {"url": "https://example.com/c", "title": "C"},
            ],
        }]

        def fake_post(cfg, payload, label=""):
            calls.append(payload)
            return blocks, None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            reply, err, added = app.call_deepseek(
                base_cfg("deepseek"), user_msg(), source="deepseek")

        self.assertIsNone(err)
        self.assertEqual(reply, "今天晴。")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tools"], app.official_tool_definitions())
        self.assertEqual(calls[0]["thinking"], {"type": "disabled"})
        self.assertNotIn("web_search", [t.get("name") for t in calls[0]["tools"]])
        self.assertEqual(len(added[0]["sources"]), 2)
        self.assertNotIn("tool_use", [b.get("type") for b in added[0]["content"]])

    def test_official_history_drops_custom_tool_blocks(self):
        calls = []
        history = [
            {"role": "user", "content": [{"type": "text", "text": "旧问题"}]},
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "web_search",
                 "input": {"query": "旧"}},
            ]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "旧结果"},
            ]},
            {"role": "assistant", "content": [{"type": "text", "text": "旧回答"}]},
            {"role": "user", "content": [{"type": "text", "text": "新问题"}]},
        ]

        def fake_post(cfg, payload, label=""):
            calls.append(payload)
            return [{"type": "text", "text": "新回答"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            reply, err, _ = app.call_deepseek(base_cfg("deepseek"), history,
                                              source="deepseek")

        self.assertIsNone(err)
        self.assertEqual(reply, "新回答")
        flat = [b.get("type") for m in calls[0]["messages"] for b in m["content"]]
        self.assertNotIn("tool_use", flat)
        self.assertNotIn("tool_result", flat)
        self.assertIn("text", flat)

    def test_custom_provider_keeps_client_tool_loop(self):
        calls = []

        def fake_post(cfg, payload, label=""):
            calls.append(payload)
            if len(calls) == 1:
                return [{"type": "tool_use", "id": "t1", "name": "web_search",
                         "input": {"query": "北京天气"}}], None
            return [{"type": "text", "text": "晴。"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post), \
                mock.patch.object(app, "run_search", return_value=("搜索结果", None)):
            reply, err, added = app.call_deepseek(
                base_cfg("tavily"), user_msg(), source="tavily")

        self.assertIsNone(err)
        self.assertEqual(reply, "晴。")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["tools"][0]["name"], "web_search")
        self.assertEqual(calls[1]["messages"][-1]["content"][0]["type"], "tool_result")

    def test_custom_history_drops_official_blocks(self):
        history = [
            {"role": "user", "content": [{"type": "text", "text": "旧问题"}]},
            {"role": "assistant", "content": [
                {"type": "server_tool_use", "id": "s1", "name": "deepseek_web_search",
                 "input": {"action": "search", "queries": ["旧"]}},
                {"type": "web_search_tool_result", "tool_use_id": "s1", "content": []},
                {"type": "text", "text": "旧回答"},
            ]},
            {"role": "user", "content": [{"type": "text", "text": "新问题"}]},
        ]
        calls = []

        def fake_post(cfg, payload, label=""):
            calls.append(payload)
            return [{"type": "text", "text": "新回答"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            app.call_deepseek(base_cfg("tavily"), history, source="tavily")

        flat = [b.get("type") for m in calls[0]["messages"] for b in m["content"]]
        self.assertNotIn("server_tool_use", flat)
        self.assertNotIn("web_search_tool_result", flat)
        self.assertIn("text", flat)

    def test_selectable_and_resolve(self):
        cfg = base_cfg("deepseek")
        cfg["search_providers"]["exa"]["api_key"] = "exa-test"
        self.assertEqual(app.selectable_providers(cfg), ["deepseek", "tavily", "exa"])
        self.assertEqual(app.resolve_source(cfg, "exa"), "exa")
        self.assertEqual(app.resolve_source(cfg, "off"), "off")
        cfg["search_providers"]["tavily"]["api_key"] = ""
        self.assertEqual(app.selectable_providers(cfg), ["deepseek", "exa"])
        self.assertEqual(app.resolve_source(cfg, "tavily"), "deepseek")

    def test_image_url_and_short_ref(self):
        url = "https://example.com/pic.jpg"
        self.assertEqual(app.valid_image_url(url), url)
        self.assertIsNone(app.valid_image_url("javascript:alert(1)"))
        self.assertIsNone(app.valid_image_url("ftp://example.com/a.jpg"))
        ident = app.save_image_ref(url)
        self.assertRegex(ident, r"^[a-f0-9]{16}$")
        self.assertEqual(app.load_image_url(ident), url)
        self.assertIsNone(app.load_image_url("../../etc/passwd"))
        content = app.build_user_content("看看图", url)
        self.assertEqual(content[1]["type"], "image")
        self.assertEqual(content[1]["source"], {"type": "url", "url": url})

    def test_official_provider_needs_no_search_key(self):
        cfg = base_cfg("deepseek")
        for sp in cfg["search_providers"].values():
            sp["api_key"] = ""
        self.assertEqual(app.selectable_providers(cfg), ["deepseek"])
        self.assertEqual(app.resolve_source(cfg, ""), "deepseek")

    def test_official_search_ignores_max_uses(self):
        calls = []

        def fake_post(cfg, payload, label=""):
            calls.append(payload)
            return [{"type": "text", "text": "答"}], None

        cfg = base_cfg("deepseek")
        cfg["web_search_max_uses"] = 0
        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            app.call_deepseek(cfg, user_msg(), source="deepseek")

        self.assertEqual(calls[0]["tools"], app.official_tool_definitions())

    def test_official_history_keeps_official_blocks(self):
        history = [
            {"role": "user", "content": [{"type": "text", "text": "旧问题"}]},
            {"role": "assistant", "content": [
                {"type": "server_tool_use", "id": "s1", "name": "deepseek_web_search",
                 "input": {"action": "search", "queries": ["旧"]}},
                {"type": "web_search_tool_result", "tool_use_id": "s1", "content": []},
                {"type": "text", "text": "旧回答"},
            ]},
            {"role": "user", "content": [{"type": "text", "text": "新问题"}]},
        ]
        calls = []

        def fake_post(cfg, payload, label=""):
            calls.append(payload)
            return [{"type": "text", "text": "新回答"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            app.call_deepseek(base_cfg("deepseek"), history, source="deepseek")

        flat = [b.get("type") for m in calls[0]["messages"] for b in m["content"]]
        self.assertIn("server_tool_use", flat)
        self.assertIn("web_search_tool_result", flat)

    def test_render_image_and_sources(self):
        records = [
            {"role": "user", "content": [{"type": "text", "text": "看图"}],
             "image_id": "a" * 16},
            {"role": "assistant", "content": [{"type": "text", "text": "猫"}],
             "sources": [{"url": "https://example.com/ref", "title": "参考"}]},
        ]
        body, count = app.render_messages(records, 6)
        self.assertEqual(count, 2)
        self.assertIn('src="/i/' + "a" * 16, body)
        self.assertIn("来源：", body)
        self.assertIn("https://example.com/ref", body)

    def test_save_config_keeps_official_provider(self):
        cfg_path = app.DATA_DIR / "config.json"
        with mock.patch.object(app, "CONFIG_FILE", cfg_path):
            app.save_config("sk-new")
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["api_key"], "sk-new")
        self.assertEqual(saved["search_providers"]["deepseek"]["type"], "deepseek")
        self.assertEqual(saved["search_default"], "deepseek")

    # ------------------------------------------------ 搜索结果配图

    def test_extract_images_filters_and_limits(self):
        blocks = [
            {"type": "server_tool_use", "kind": "image_search",
             "name": "deepseek_web_search", "input": {"action": "search", "queries": []}},
            {"type": "web_search_tool_result", "kind": "image_search", "content": [
                {"type": "web_search_result", "title": "猫1",
                 "url": "https://a.com/1", "image_url": "https://img.example.com/1.jpg"},
                {"type": "web_search_result", "title": "坏链",
                 "url": "https://a.com/2", "image_url": "javascript:alert(1)"},
                {"type": "web_search_result", "title": "重复",
                 "url": "https://a.com/3", "image_url": "https://img.example.com/1.jpg"},
                {"type": "web_search_result", "title": "猫2",
                 "url": "https://a.com/4", "image_url": "https://img.example.com/2.jpg"},
                {"type": "web_search_result", "title": "猫3",
                 "url": "https://a.com/5", "image_url": "https://img.example.com/3.jpg"},
            ]},
            {"type": "web_search_tool_result", "kind": "search", "content": [
                {"type": "web_search_result", "title": "网页", "url": "https://a.com/x"},
            ]},
            {"type": "text", "text": "答"},
        ]
        urls = [i["url"] for i in app.extract_images(blocks, 2)]
        self.assertEqual(urls, ["https://img.example.com/1.jpg",
                                "https://img.example.com/2.jpg"])
        self.assertEqual(app.extract_images(blocks, 0), [])
        err = [{"type": "web_search_tool_result", "content": [
            {"type": "web_search_tool_result_error", "error_code": "unavailable"}]}]
        self.assertEqual(app.extract_images(err, 2), [])
        self.assertEqual(app.extract_images(
            [{"type": "web_search_tool_result", "content": {"a": 1}}], 2), [])

    def test_collect_result_images_saves_refs(self):
        blocks = [{"type": "web_search_tool_result", "kind": "image_search", "content": [
            {"type": "web_search_result", "title": "猫",
             "url": "https://a.com/1", "image_url": "https://img.example.com/1.jpg"},
        ]}]
        cfg = base_cfg("deepseek")
        with mock.patch.object(app, "queue_thumb") as queued:
            idents = app.collect_result_images(cfg, blocks)
        self.assertEqual(len(idents), 1)
        self.assertEqual(app.load_image_url(idents[0]), "https://img.example.com/1.jpg")
        queued.assert_called_once()
        cfg["image_result_max"] = 0
        self.assertEqual(app.collect_result_images(cfg, blocks), [])

    def test_image_switch_off_stops_all_images(self):
        """页面上的「图：关」必须连官方结果图一起停掉，且能再点回来。"""
        blocks = [
            {"type": "web_search_tool_result", "kind": "image_search", "content": [
                {"type": "web_search_result", "title": "猫",
                 "url": "https://a.com/1", "image_url": "https://img.example.com/1.jpg"},
            ]},
            {"type": "text", "text": "图来了"},
        ]
        cfg = base_cfg("deepseek")
        # 语义：空/on = 开，off = 关
        self.assertTrue(app.image_on(cfg, ""))
        self.assertTrue(app.image_on(cfg, "on"))
        self.assertFalse(app.image_on(cfg, "off"))

        with mock.patch.object(app, "post_messages", return_value=(blocks, None)), \
                mock.patch.object(app, "queue_thumb") as queued:
            reply, err, added = app.call_deepseek(cfg, user_msg(), source="deepseek",
                                                  want_images=False)
        self.assertIsNone(err)
        self.assertEqual(reply, "图来了")
        self.assertNotIn("images", added[0])
        queued.assert_not_called()
        self.assertEqual(app.collect_result_images(cfg, blocks, enabled=False), [])

        # 关掉时「开」是链接，开着时「关」是链接——否则关了就回不来
        bar_off = app.render_image_bar(cfg, "off")
        self.assertIn("<b>关</b>", bar_off)
        self.assertIn('href="/?img=on"', bar_off)
        bar_on = app.render_image_bar(cfg, "on")
        self.assertIn("<b>开</b>", bar_on)
        self.assertIn('href="/?img=off"', bar_on)

        # 一条配图能力都没配时不给假按钮
        cfg["image_search"] = "off"
        cfg["image_result_max"] = 0
        self.assertFalse(app.image_capable(cfg))
        self.assertEqual(app.render_image_bar(cfg, ""), "")

    def test_image_hint_reaches_system(self):
        """先搜后答：system 必须带「末尾会附 N 张图」，模型才不会否认能发图。"""
        cfg = base_cfg("deepseek")
        note = app.image_notice(2)
        self.assertIn("2 张", note)
        self.assertIn("搜索结果无关", note)
        self.assertIn("图在下面", note)
        self.assertEqual(app.image_notice(0), "")
        self.assertEqual(app.image_notice(-1), "")

        seen = {}

        def fake_post(cfg_, payload, label=""):
            seen["system"] = payload.get("system")
            return [{"type": "text", "text": "图在下面"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            reply, err, _ = app.call_deepseek(cfg, user_msg(), source="deepseek",
                                              system_suffix=note)
        self.assertIsNone(err)
        self.assertEqual(reply, "图在下面")
        self.assertIn(cfg["system_prompt"], seen["system"])
        self.assertIn("另行", seen["system"])
        self.assertIn("附在这条回答的末尾", seen["system"])

    def test_search_supplementary_respects_switch(self):
        """贴了图不补搜；没命中触发词不搜；命中且没贴图才搜。"""
        cfg = base_cfg("deepseek")
        cfg["image_query_plan"] = False
        hit = [{"url": "https://img.example.com/1.jpg", "title": "猫"}]
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search", return_value=hit) as bing:
            self.assertEqual(len(app.search_supplementary(cfg, "来几张猫的图片", False)), 1)
            self.assertEqual(app.search_supplementary(cfg, "来几张猫的图片", True), [])
            self.assertEqual(app.search_supplementary(cfg, "你好", False), [])
            self.assertEqual(bing.call_count, 1)

    def test_call_official_records_images(self):
        blocks = [
            {"type": "web_search_tool_result", "kind": "image_search", "content": [
                {"type": "web_search_result", "title": "猫",
                 "url": "https://a.com/1", "image_url": "https://img.example.com/1.jpg"},
            ]},
            {"type": "text", "text": "这看起来像一只猫。"},
        ]
        with mock.patch.object(app, "post_messages", return_value=(blocks, None)), \
                mock.patch.object(app, "queue_thumb"):
            reply, err, added = app.call_deepseek(base_cfg("deepseek"), user_msg(),
                                                  source="deepseek")
        self.assertIsNone(err)
        self.assertEqual(reply, "这看起来像一只猫。")
        self.assertEqual(added[0]["images"],
                         [app.image_id("https://img.example.com/1.jpg")])

    def test_image_query_strips_fillers(self):
        """整句丢给 Bing 会被带到推荐位，必须压成关键词。"""
        cfg = base_cfg("deepseek")
        self.assertEqual(app.image_query(cfg, "来几张柴犬的图片"), "柴犬")
        self.assertEqual(app.image_query(cfg, "给我找一些猫的照片"), "猫")
        self.assertEqual(app.image_query(cfg, "贴一张柯基的壁纸"), "柯基")
        self.assertEqual(app.image_query(cfg, "搜图：秋天的富士山"), "秋天的富士山")
        self.assertEqual(app.image_query(cfg, "你好"), "你好")

    def test_image_url_signature_with_access_code(self):
        """带口令时图片链接必须自带签名——Opera 转码抓 <img> 不带 Cookie。"""
        cfg = {"access_code": "abc123"}
        ident = "a" * 16
        url = app.image_url(cfg, ident)
        self.assertTrue(url.startswith("/i/" + ident + "?t="))
        token = url.split("?t=")[1]
        self.assertTrue(app.image_token_ok(cfg, ident, token))
        self.assertFalse(app.image_token_ok(cfg, ident, "0" * 16))
        self.assertFalse(app.image_token_ok(cfg, ident, ""))
        self.assertFalse(app.image_token_ok(cfg, "b" * 16, token))
        self.assertIn("?full=1&t=", app.image_url(cfg, ident, full=True))
        # 未启用口令时保持原样，不加参数
        self.assertEqual(app.image_url({}, ident), "/i/" + ident)
        self.assertEqual(app.image_url({}, ident, True), "/i/" + ident + "?full=1")

    def test_render_search_images(self):
        ident = "b" * 16
        records = [{"role": "assistant", "content": [{"type": "text", "text": "图来了"}],
                    "images": [ident]}]
        body, _ = app.render_messages(records, 6)
        self.assertIn('src="/i/' + ident, body)
        self.assertIn("?full=1", body)
        self.assertIn("搜索结果图", body)

    def test_thumb_shrink_makes_small_jpeg(self):
        if not app.imgproc.HAVE_PIL:
            self.skipTest("未安装 Pillow")
        import io

        from PIL import Image
        im = Image.new("RGB", (1600, 1200), (200, 40, 40))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        out = app.imgproc.shrink(buf.getvalue(), width=220)
        self.assertIsNotNone(out)
        self.assertLess(len(out), 60000)
        self.assertEqual(out[:2], b"\xff\xd8")
        thumb = Image.open(io.BytesIO(out))
        self.assertEqual(thumb.width, 220)
        self.assertFalse(thumb.info.get("progressive", False))
        self.assertIsNone(app.imgproc.shrink(b"not-an-image"))

    def test_no_pillow_degrades_without_crash(self):
        """装不上 Pillow 时必须安静退化，不能让服务报错。"""
        with mock.patch.object(app.imgproc, "HAVE_PIL", False):
            self.assertIsNone(app.fetch_and_thumb(
                "https://img.example.com/1.jpg", base_cfg("deepseek"), "a" * 16))
            with mock.patch.object(app, "_THUMB_QUEUE") as q:
                app.queue_thumb("a" * 16, "https://img.example.com/1.jpg",
                                base_cfg("deepseek"))
                q.put.assert_not_called()


    # ------------------------------------------------ 文字提问配图（Bing）
    def test_wants_images_keywords(self):
        cfg = base_cfg("deepseek")
        self.assertTrue(app.wants_images(cfg, "帮我找几张猫的图片"))
        self.assertTrue(app.wants_images(cfg, "来几张赛博朋克插画"))
        self.assertTrue(app.wants_images(cfg, "发一张海边壁纸"))
        self.assertFalse(app.wants_images(cfg, "今天北京天气怎么样"))
        # 「地图」「图书」不能因为含「图」字被误判
        self.assertFalse(app.wants_images(cfg, "帮我看看世界地图"))
        self.assertFalse(app.wants_images(cfg, "推荐几本图书"))

    def test_wants_images_config_union(self):
        """配置词表是**追加**不是覆盖：内置词表仍然生效。

        曾经它覆盖内置表，导致新增的「重找」「立绘」在用户配置存在时全部失效。
        """
        cfg = base_cfg("deepseek")
        cfg["image_search_keywords"] = ["猫"]
        self.assertTrue(app.wants_images(cfg, "来点猫"))       # 配置里的词
        self.assertTrue(app.wants_images(cfg, "发几张壁纸"))   # 内置词仍生效

    def test_wants_images_negation_wins(self):
        """「别贴图」不能被当成要贴图——曾经越说别贴，贴得越起劲。"""
        cfg = base_cfg("deepseek")
        for text in ("别贴图", "不是别乱贴图", "不用配图了", "别给我找图", "停止搜图"):
            self.assertFalse(app.wants_images(cfg, text), text)

    def test_wants_images_compound_forms(self):
        """「宣传图」「泳装图」这类构词要算；地图/图书/流程图不算。"""
        cfg = base_cfg("deepseek")
        for text in ("给我一张星塔旅人C108官方宣传图", "贴一张魔王新绘泳装图",
                     "来张风景图", "要立绘"):
            self.assertTrue(app.wants_images(cfg, text), text)
        for text in ("中国地图怎么画", "图书馆在哪", "画个流程图", "这是示意图"):
            self.assertFalse(app.wants_images(cfg, text), text)

    def test_image_query_history_fallback(self):
        """延续性指令没有实体时回退到上一轮实体；都没有就返回空，不搜垃圾。

        实测搜「重新」回来的是吉他价格图，用户当场说「这他妈的是小丑」。
        """
        cfg = base_cfg("deepseek")
        hist = [{"role": "user", "content": [
            {"type": "text", "text": "给一张魔王新绘泳装图，贴在回复里"}]}]
        self.assertEqual(app.image_query(cfg, "重新找图", hist), "魔王新绘泳装图")
        self.assertEqual(app.image_query(cfg, "换一个地方搜，能贴图就行", hist),
                         "魔王新绘泳装图")
        self.assertEqual(app.image_query(cfg, "重新找图"), "")
        self.assertEqual(app.image_query(cfg, "给我找一些猫的照片"), "猫")

    def test_system_prefix_precedes_persona(self):
        """能力声明必须拼在人设**之前**：放末尾压不过人设里的「此路不通」。"""
        cfg = base_cfg("deepseek")
        seen = {}

        def fake_post(cfg_, payload, label=""):
            seen["system"] = payload.get("system")
            return [{"type": "text", "text": "好"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            app.call_official(cfg, [{"role": "user", "content": "hi"}], False,
                              system_prefix=app.channel_capability())
        self.assertTrue(seen["system"].startswith("【通道能力·事实】"))
        self.assertIn(cfg["system_prompt"], seen["system"])

    def test_official_retries_empty_reply(self):
        """接口偶发返回空内容时重试一次，而不是把「空内容」直接丢给用户。"""
        cfg = base_cfg("deepseek")
        calls = []

        def fake_post(cfg_, payload, label=""):
            calls.append(1)
            if len(calls) == 1:
                return [], None
            return [{"type": "text", "text": "第二次有了"}], None

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            reply, err, _ = app.call_official(
                cfg, [{"role": "user", "content": "hi"}], False)
        self.assertIsNone(err)
        self.assertEqual(reply, "第二次有了")
        self.assertEqual(len(calls), 2)

    def _mock_bing(self, page: str):
        """把 build_opener 换成返回固定 HTML 的假 opener。"""
        class _Resp:
            def __init__(self, data: bytes):
                self._data = data

            def read(self, n: int = -1) -> bytes:
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class _Opener:
            def __init__(self, data: bytes):
                self._data = data
                self.urls: list[str] = []

            def open(self, req, timeout=None):
                self.urls.append(getattr(req, "full_url", ""))
                return _Resp(self._data)

        return _Opener(page.encode("utf-8"))

    def test_bing_parse_dedup_and_limit(self):
        cfg = base_cfg("deepseek")
        page = (
            '<a m="{&quot;murl&quot;:&quot;https://a.com/1.jpg&quot;}"></a>'
            '<a m="{&quot;murl&quot;:&quot;https://a.com/1.jpg&quot;}"></a>'
            '<a m="{&quot;murl&quot;:&quot;https://a.com/2.jpg&quot;}"></a>'
            '<a m="{&quot;murl&quot;:&quot;javascript:alert(1)&quot;}"></a>'
            '<a m="{&quot;murl&quot;:&quot;https://a.com/3.jpg&quot;}"></a>'
        )
        opener = self._mock_bing(page)
        with mock.patch.object(app, "build_opener", return_value=opener):
            hits = app.bing_image_search(cfg, "猫", 2)
        self.assertEqual([h["url"] for h in hits], ["https://a.com/1.jpg", "https://a.com/2.jpg"])
        self.assertIn("q=", opener.urls[0])

    def test_bing_disabled_and_failures(self):
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "off"
        self.assertEqual(app.bing_image_search(cfg, "猫", 2), [])

        cfg2 = base_cfg("deepseek")
        cfg2["image_search"] = "bing"
        with mock.patch.object(app, "build_opener", side_effect=OSError("boom")):
            self.assertEqual(app.bing_image_search(cfg2, "猫", 2), [])
        # 没有 murl 的页面 → 空列表，不抛错
        with mock.patch.object(app, "build_opener", return_value=self._mock_bing("<html></html>")):
            self.assertEqual(app.bing_image_search(cfg2, "猫", 2), [])

    def test_supplementary_gating(self):
        """补图门控：搜完落库走 attach_images；用户贴图 / 无触发词都不搜。"""
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "bing"
        cfg["image_query_plan"] = False
        fake = [{"url": "https://a.com/1.jpg", "title": "猫"}]
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search", return_value=fake), \
             mock.patch.object(app, "save_image_ref", return_value="c" * 16), \
             mock.patch.object(app, "queue_thumb") as q:
            items = app.search_supplementary(cfg, "帮我找几张猫的图片", False)
            self.assertEqual(app.attach_images(cfg, items), ["c" * 16])
            q.assert_called_once()
            # 用户已贴图 → 不补
            self.assertEqual(app.search_supplementary(cfg, "帮我找几张猫的图片", True), [])
            # 没命中触发词 → 不搜
            self.assertEqual(app.search_supplementary(cfg, "今天天气", False), [])

    # ------------------------------------------------ 官方检索 → 来源页 og:image
    @staticmethod
    def _result_blocks(*items) -> list:
        """造一批官方搜索结果块（*items 是 (url, title, snippet) 三元组）。"""
        return [{
            "type": "web_search_tool_result", "kind": "search",
            "content": [{"type": "web_search_result", "url": u, "title": t, "snippet": s}
                        for u, t, s in items],
        }]

    def test_og_meta_image_patterns(self):
        cases = [
            ('<meta property="og:image" content="https://a.com/1.jpg">', "https://a.com/1.jpg"),
            ("<meta content='https://a.com/2.jpg' property='og:image'>", "https://a.com/2.jpg"),
            ('<meta property="og:image:secure_url" content="https://a.com/s.jpg">',
             "https://a.com/s.jpg"),
            ('<meta name="twitter:image" content="https://a.com/3.jpg">', "https://a.com/3.jpg"),
            ('<link rel="image_src" href="https://a.com/4.jpg">', "https://a.com/4.jpg"),
            # 属性里有 HTML 实体必须先还原，否则 URL 带着 &amp; 去下载必然 404
            ('<meta property="og:image" content="https://a.com/5.jpg?a=1&amp;b=2">',
             "https://a.com/5.jpg?a=1&b=2"),
        ]
        for page, want in cases:
            self.assertEqual(app._og_meta_image(page), want, page)
        self.assertEqual(app._og_meta_image("<html>没有任何 meta</html>"), "")

    def test_og_junk_and_skipped(self):
        for bad in ("https://a.com/favicon.ico", "https://a.com/logo.png",
                    "https://a.com/x/avatar.jpg", "https://a.com/a.svg",
                    "https://a.com/placeholder.png"):
            self.assertTrue(app._og_junk(bad), bad)
        for good in ("https://a.com/photo/2026/07/x.jpg", "https://a.com/a.png"):
            self.assertFalse(app._og_junk(good), good)
        # 403 站点与分类/列表页都不占抓取名额
        self.assertTrue(app._og_skipped("https://www.zhihu.com/question/1"))
        self.assertTrue(app._og_skipped("https://m.moehui.com/category/freepack/x"))
        self.assertFalse(app._og_skipped("https://www.moehui.com/311234.html"))

    def test_page_image_candidates_layers(self):
        body = (
            '<meta property="og:image" content="/hero.jpg">'
            '<img src="/icon.png" width="16">'
            '<img src="/big.jpg" width="1200">'
            '<img data-src="/lazy.jpg">'
            '<img src="data:image/gif;base64,AAA">'
        )
        got = app.page_image_candidates(body, "https://site.com/news/1.html")
        self.assertEqual(got[0], "https://site.com/hero.jpg")
        self.assertIn("https://site.com/big.jpg", got)
        self.assertIn("https://site.com/lazy.jpg", got)
        self.assertNotIn("https://site.com/icon.png", got)          # 声明 16px = 图标
        self.assertFalse(any(u.startswith("data:") for u in got))
        self.assertLess(got.index("https://site.com/big.jpg"),
                        got.index("https://site.com/lazy.jpg"))
        # 没有 og:image 时，正文 <img> 就是唯一来源（中文站点大多数如此）
        self.assertEqual(app.page_image_candidates(
            '<img src="/only.jpg" width="800">', "https://site.com/a.html"),
            ["https://site.com/only.jpg"])
        # 关掉正文图兜底：只认作者指定的 og:image（要精度不要召回）
        self.assertEqual(app.page_image_candidates(
            '<meta property="og:image" content="/x.jpg">'
            '<img src="/big.jpg" width="1200">',
            "https://site.com/a.html", include_body=False), ["https://site.com/x.jpg"])

    def test_official_search_pages_parses_ranks_and_retries(self):
        cfg = base_cfg("deepseek")
        blocks = self._result_blocks(
            ("https://www.zhihu.com/q/1", "柴犬怎么养", "摘要"),
            ("https://site.com/a", "柴犬 品种", "柴犬 介绍"),
            ("https://site.com/a", "重复", "重复"),
            ("https://site.com/b", "无关标题", "无关"),
        )
        with mock.patch.object(app, "post_messages", return_value=(blocks, None)):
            pages = app.official_search_pages(cfg, "柴犬", 5, 5)
        self.assertEqual([p["url"] for p in pages],
                         ["https://site.com/a", "https://site.com/b"])

        # 第一次没触发搜索 → 补一次（实测同一条查询两次结果差别很大）
        calls = []

        def fake_post(c, payload, label=""):
            calls.append(payload)
            return ([], None) if len(calls) == 1 else (blocks, None)

        with mock.patch.object(app, "post_messages", side_effect=fake_post):
            pages = app.official_search_pages(cfg, "柴犬", 5, 5)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(pages), 2)
        self.assertTrue(app._og_has_results(blocks))
        self.assertFalse(app._og_has_results([{"type": "text", "text": "x"}]))

    def test_og_image_search_picks_first_usable_and_caches(self):
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "official"
        pages = [
            {"url": "https://site.com/1.html", "title": "a", "snippet": ""},
            {"url": "https://site.com/2.html", "title": "b", "snippet": ""},
        ]

        def fake_page(url, c, timeout):
            return ('<meta property="og:image" content="/p.jpg">'
                    if url.endswith("2.html") else "<html>没有图</html>")

        with mock.patch.object(app, "official_search_pages", return_value=pages) as sp, \
             mock.patch.object(app, "_page_fetch", side_effect=fake_page), \
             mock.patch.object(app, "_probe_image", return_value=b"\xff\xd8data"):
            app._OG_CACHE.clear()
            items = app.og_image_search(cfg, "柴犬", 2)
            again = app.og_image_search(cfg, "柴犬", 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://site.com/p.jpg")
        self.assertEqual(items[0]["page"], "https://site.com/2.html")
        self.assertEqual(items[0]["data"], b"\xff\xd8data")
        self.assertEqual(again[0]["url"], "https://site.com/p.jpg")
        self.assertEqual(sp.call_count, 1)          # 第二次命中缓存，不再检索

    def test_supplementary_official_prefers_og_then_bing(self):
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "official"
        cfg["image_query_plan"] = False
        og = [{"url": "https://a.com/og.jpg", "title": "", "data": b"x",
               "page": "https://p/1"}]
        bing = [{"url": "https://b.com/1.jpg", "title": "猫"}]
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "og_image_search", return_value=og), \
             mock.patch.object(app, "bing_image_search", return_value=bing):
            got = app.search_supplementary(cfg, "来一张猫的图片", False, [], "deepseek")
        self.assertEqual(got, og)                   # 官方拿到图就用官方
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "og_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search", return_value=bing) as b:
            got = app.search_supplementary(cfg, "来一张猫的图片", False, [], "deepseek")
        self.assertEqual(got, bing)                 # 官方没图则用并行跑完的 Bing
        b.assert_called_once()
        # 来源切到 tavily 时没有官方检索能力，只剩 Bing
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "og_image_search") as og_call, \
             mock.patch.object(app, "bing_image_search", return_value=bing):
            app.search_supplementary(cfg, "来一张猫的图片", False, [], "tavily")
        og_call.assert_not_called()

    def test_attach_images_uses_prefetched_bytes(self):
        cfg = base_cfg("deepseek")
        with mock.patch.object(app, "save_image_ref", return_value="d" * 16), \
             mock.patch.object(app.imgproc, "shrink", return_value=b"\xff\xd8thumb"), \
             mock.patch.object(app, "_save_thumb") as saved, \
             mock.patch.object(app, "queue_thumb") as queued:
            idents = app.attach_images(cfg, [{"url": "https://a.com/1.jpg",
                                              "data": b"\xff\xd8xx"}])
        self.assertEqual(idents, ["d" * 16])
        saved.assert_called_once()                  # 字节在手就直接落盘
        queued.assert_not_called()
        with mock.patch.object(app, "save_image_ref", return_value="e" * 16), \
             mock.patch.object(app, "queue_thumb") as queued2:
            app.attach_images(cfg, [{"url": "https://a.com/2.jpg"}])
        queued2.assert_called_once()                # 没有字节才排队

    def test_probe_image_rejects_tiny(self):
        if not app.imgproc.HAVE_PIL:
            self.skipTest("未安装 Pillow")
        import io

        from PIL import Image
        cfg = base_cfg("deepseek")

        def make(w, h):
            buf = io.BytesIO()
            Image.new("RGB", (w, h), (10, 120, 200)).save(buf, "JPEG")
            return buf.getvalue()

        with mock.patch.object(app, "_download_image", return_value=make(32, 32)):
            self.assertIsNone(app._probe_image(cfg, "https://a.com/i.png", 2))
        big = make(800, 600)
        with mock.patch.object(app, "_download_image", return_value=big):
            self.assertEqual(app._probe_image(cfg, "https://a.com/b.jpg", 2), big)
        # 磁盘上一张都没有时也必须能出结果（下载失败）
        with mock.patch.object(app, "_download_image", return_value=None):
            self.assertIsNone(app._probe_image(cfg, "https://a.com/c.jpg", 2))

    def test_source_bar_visible_with_single_provider(self):
        """只有一个来源时也必须显示「官方 / 关」，否则用户看不到搜索方式。"""
        cfg = base_cfg("deepseek")
        for sp in cfg["search_providers"].values():
            sp["api_key"] = ""
        bar = app.render_source_bar(cfg, "")
        self.assertIn("搜：", bar)
        self.assertIn("/?src=off", bar)
        self.assertIn("<b>", bar)

    # ---------------- 识图模型（GLM-4.6V-Flash） ----------------

    def _vision_cfg(self):
        cfg = base_cfg("deepseek")
        cfg["vision_api_url"] = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
        cfg["vision_model"] = "glm-4.6v-flash"
        cfg["vision_api_key"] = "test-vision-key"
        return cfg

    def test_vision_ready_requires_key(self):
        """vision_api_key 为空 = 整体不启用（两类识图操作退回原行为）。"""
        cfg = base_cfg("deepseek")
        self.assertFalse(app.vision_ready(cfg))

    def test_query_valid_rejects_pronoun_only(self):
        """清洗后整句只有代词/否定字（「你没有」「那是啥」）不算有效查询。"""
        self.assertFalse(app._query_valid("你没有"))
        self.assertFalse(app._query_valid("那是啥"))
        self.assertFalse(app._query_valid(""))
        self.assertFalse(app._query_valid("重"))
        self.assertTrue(app._query_valid("歼-20"))
        self.assertTrue(app._query_valid("天童爱丽丝"))
        self.assertTrue(app.vision_ready(self._vision_cfg()))
        cfg2 = self._vision_cfg()
        cfg2["vision_api_key"] = "  "
        self.assertFalse(app.vision_ready(cfg2))

    def test_search_supplementary_exclude_session_images(self):
        """本会话已贴过的 URL 必须被排除：换措辞重问不该捞回同一张图。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_query_plan"] = False
        old_url = "https://old.com/same.jpg"
        new_url = "https://new.com/fresh.jpg"
        app._OG_CACHE.clear()
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search",
                               return_value=[{"url": old_url, "title": "t"},
                                             {"url": new_url, "title": "t",
                                              "data": b"img"}]), \
             mock.patch.object(app, "_download_image", return_value=None), \
             mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="天童爱丽丝"):
            out = app.search_supplementary(cfg, "天童爱丽丝的图片", False, [],
                                           exclude={old_url})
        self.assertEqual([it["url"] for it in out], [new_url],
                         "已贴过的 URL 必须被排除，不能原样捞回")

    def test_search_supplementary_uses_one_query_everywhere(self):
        """新链路：LLM 检索词贯穿 ddgs/safebooru/og，不再各源各词。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_search_max"] = 2
        cfg["image_query_plan"] = True
        plan = {"web_query": "Pomeranian dog in snow", "acg": False,
                "booru_tags": "", "query": "柴犬", "fallback": False}
        seen: list = []
        with mock.patch.object(app, "image_plan", return_value=plan), \
             mock.patch.object(app, "ddgs_image_search",
                               side_effect=lambda c, q, n, e: (
                                   seen.append("ddgs:" + q) or
                                   [{"url": "https://a.com/1.jpg", "title": "t"}])), \
             mock.patch.object(app, "wants_images", return_value=True):
            out = app.search_supplementary(cfg, "雪地里的柴犬照片", False, [])
        self.assertEqual(out[0]["url"], "https://a.com/1.jpg")
        self.assertEqual(seen, ["ddgs:Pomeranian dog in snow"],
                         "搜索必须用语言模型给的检索词，不能退回正则词")

    def test_verified_images_drops_dead_links(self):
        """出口闸门：下不动 / 过小的图直接丢——贴出去只是破图。"""
        items = [{"url": "https://dead.example/a.jpg"},
                 {"url": "https://ok.example/b.jpg"}]

        def probe(cfg, url, timeout):
            return b"img" if "ok.example" in url else None

        with mock.patch.object(app, "_probe_image", side_effect=probe):
            out = self._orig_verify(app.DEFAULT_CONFIG, items, time.time() + 5, 2)
        self.assertEqual([it["url"] for it in out], ["https://ok.example/b.jpg"])
        self.assertEqual(out[0]["data"], b"img")

    def test_pixiv_cdn_rewritten_to_reachable_mirror(self):
        """pixiv 官方 CDN / i.pixiv.cat 本机超时，统一换 i.pixiv.re 并压成 540px。"""
        src = "https://i.pximg.net/img-original/img/2025/11/29/16/47/27/138023288_p0.png"
        self.assertEqual(
            app._pixiv_mirror(src),
            "https://i.pixiv.re/c/540x540_70/img-master/img/"
            "2025/11/29/16/47/27/138023288_p0_master1200.jpg")
        self.assertEqual(
            app._pixiv_mirror("https://i.pixiv.cat/img-original/img/a/1_p3.jpg"),
            "https://i.pixiv.re/c/540x540_70/img-master/img/a/1_p3_master1200.jpg")
        # 非 pixiv 图床原样返回，避免误伤 bilibili 等可用源
        keep = "https://i0.hdslb.com/bfs/new_dyn/x.jpg"
        self.assertEqual(app._pixiv_mirror(keep), keep)

    def test_page_fetch_decodes_gzip(self):
        """来源页会无视 Accept-Encoding 直接压，不解压就抽不出 og:image。"""
        raw = gzip.compress(
            b"<html><meta property='og:image' content='https://x/a.jpg'></html>")
        self.assertIn("og:image", app._decode_body(raw, "gzip").decode("utf-8"))
        self.assertEqual(app._decode_body(b"plain", ""), b"plain")

    def test_web_first_falls_back_to_image_search(self):
        """通用搜索优先：有图直接交付，不调用图搜；0 张才兜底图搜。"""
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "official"
        cfg["image_search_max"] = 2
        cfg["image_query_plan"] = False
        cfg["image_web_first"] = True
        web = [{"url": "https://i.pixiv.re/a.jpg", "title": "魔王", "data": b"x"}]
        with mock.patch.object(app, "og_source_available", return_value=True), \
             mock.patch.object(app, "og_image_search", return_value=web) as og, \
             mock.patch.object(app, "ddgs_image_search",
                               side_effect=AssertionError("有图时不该调用图搜")), \
             mock.patch.object(app, "wants_images", return_value=True):
            out = app.search_supplementary(cfg, "星塔旅人的同人图", False, [])
        self.assertTrue(og.called)
        self.assertEqual([it["url"] for it in out], ["https://i.pixiv.re/a.jpg"])
        with mock.patch.object(app, "og_source_available", return_value=True), \
             mock.patch.object(app, "og_image_search", return_value=[]), \
             mock.patch.object(app, "ddgs_image_search",
                               return_value=[{"url": "https://a.com/1.jpg", "title": "t"}]), \
             mock.patch.object(app, "wants_images", return_value=True):
            out2 = app.search_supplementary(cfg, "星塔旅人的同人图", False, [])
        self.assertEqual([it["url"] for it in out2], ["https://a.com/1.jpg"])

    def test_web_first_default_on(self):
        self.assertTrue(app.DEFAULT_CONFIG.get("image_web_first"))

    def test_deterministic_filter_blocks_junk(self):
        """确定性过滤：黑名单站点 / 图标 / 过小尺寸 / 重复，全部机械判断。"""
        cfg = base_cfg("deepseek")
        items = [
            {"url": "https://cdn.wallpapersafari.com/38/9/xolqng.jpg", "title": "a"},
            {"url": "https://a.9game.cn/bilandangan/1.html", "title": "b"},
            {"url": "https://x.com/favicon.ico", "title": "c"},
            {"url": "https://x.com/tiny.jpg", "title": "d", "width": 120, "height": 90},
            {"url": "https://good.com/a.jpg", "title": "ok", "width": 800, "height": 600},
            {"url": "https://good.com/a.jpg", "title": "dup", "width": 800, "height": 600},
            {"url": "https://good.com/b.jpg", "title": "ok2"},
        ]
        kept = app.deterministic_filter(items, cfg, set(), 5)
        self.assertEqual([it["url"] for it in kept],
                         ["https://good.com/a.jpg", "https://good.com/b.jpg"])
        # 自定义黑名单（配置项可追加）
        cfg["image_blocked_hosts"] = ["good.com"]
        self.assertEqual(app.deterministic_filter(items, cfg, set(), 5), [])

    def test_transcript_limits_history_keeps_first_user(self):
        """历史超上限只留首轮 user + 最近 N 条，长会话输入不再线性膨胀。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            recs = []
            for i in range(12):
                recs.append({"role": "user",
                             "content": [{"type": "text", "text": "问题%d" % i}]})
                recs.append({"role": "assistant",
                             "content": [{"type": "text", "text": "回答%d" % i}]})
            app.append_records(path, recs)
            tr = app.transcript(path, {"history_limit": 6})
            full = app.transcript(path, {"history_limit": 0})
        self.assertLessEqual(len(tr), 7, "首轮锚 + 最近 N 条")
        self.assertEqual(tr[0]["content"][0]["text"], "问题0",
                         "首轮 user 必须保留为话题锚")
        self.assertEqual(tr[-1]["content"][0]["text"], "回答11")
        self.assertEqual(len(full), 24, "history_limit=0 表示不限制")

    def test_transcript_downgrades_old_image_blocks(self):
        """历史图片只留最新一张，更早的换成文字占位（每张每轮 400~800 token）。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            app.append_records(path, [
                {"role": "user", "content": [
                    {"type": "text", "text": "看图1"},
                    {"type": "image", "source": {"type": "url",
                                                 "url": "https://a.com/1.jpg"}}]},
                {"role": "assistant",
                 "content": [{"type": "text", "text": "好"}]},
                {"role": "user", "content": [
                    {"type": "text", "text": "再看这张"},
                    {"type": "image", "source": {"type": "url",
                                                 "url": "https://a.com/2.jpg"}}]},
            ])
            tr = app.transcript(path, {})
        first = [b.get("type") for b in tr[0]["content"]]
        last = [b.get("type") for b in tr[2]["content"]]
        self.assertEqual(first, ["text", "text"], "旧图必须降级为文字")
        self.assertIn("此前贴过", tr[0]["content"][1]["text"])
        self.assertEqual(last, ["text", "image"], "最新一张保留原始 image 块")

    def test_plan_prompt_is_compact(self):
        """改写 prompt 保持精简（token 审计项），且五个输出字段都不能少。"""
        self.assertLess(len(app._PLAN_PROMPT), 520)
        for key in ("entity", "web_query", "web_queries", "acg", "booru_tags"):
            self.assertIn(key, app._PLAN_PROMPT)

    def test_post_messages_logs_usage(self):
        """每次调用都记 usage：没有这行就无法证明 token 优化是否生效。"""
        cfg = base_cfg("deepseek")
        body = json.dumps({
            "content": [{"type": "text", "text": "hi"}],
            "usage": {"input_tokens": 1234, "output_tokens": 56,
                      "cache_read_input_tokens": 1000},
        })

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=None):
                return body.encode("utf-8")

        class _Opener:
            def open(self, req, timeout=None):
                return _Resp()

        buf = io.StringIO()
        with mock.patch.object(app, "build_opener", return_value=_Opener()), \
             mock.patch("sys.stdout", buf):
            blocks, err = app.post_messages(cfg, {"model": "m", "messages": []},
                                            label="main")
        self.assertIsNone(err)
        self.assertEqual(blocks[0]["text"], "hi")
        out = buf.getvalue()
        self.assertIn("[用量]", out)
        self.assertIn("in=1234", out)
        self.assertIn("cached=1000", out)

    def test_transcript_injects_image_desc(self):
        """识图桥的图片描述只在 transcript 里拼给模型，原样回放其他记录。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            rec = {"role": "user",
                   "content": [{"type": "text", "text": "这是什么"}],
                   "image_desc": "一只柴犬坐在雪地里"}
            app.append_records(path, [rec])
            hist = app.transcript(path)
            records = app.read_records(path)
        self.assertEqual(len(hist[0]["content"]), 2)
        self.assertEqual(hist[0]["content"][0]["text"], "这是什么")
        self.assertIn("柴犬", hist[0]["content"][1]["text"])
        # 页面渲染不应出现描述（display_items 只读 content 块）
        shown = app.display_items(records)
        self.assertEqual(shown[0]["text"], "这是什么")

    def test_package_config_covers_vision(self):
        """发布包的示例配置与凭据收集清单都必须覆盖 vision_api_key。"""
        self.assertIn("vision_api_key", app.DEFAULT_CONFIG)
        spec = importlib.util.spec_from_file_location(
            "bp", Path(__file__).resolve().parent.parent / "tools" / "build_package.py")
        bp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bp)
        self.assertIn("vision_api_key", bp.CONFIG_EXAMPLE)
        self.assertEqual(bp.CONFIG_EXAMPLE["vision_api_key"], "")
        vals = list(bp._iter_secret_values(
            {"vision_api_key": "VKEY77777", "api_key": "DKEY45678"}))
        self.assertTrue(any(v.startswith("VKEY") for v in vals),
                        "collect_local_secrets 必须能收集 vision_api_key")

    def test_vision_bridge_defaults_off(self):
        """识图桥默认必须关：贴图走主模型原生多模态（DeepSeek）。

        桥只在 vision_bridge=True 且配了识图 Key 时才接管贴图；
        示例配置同样必须默认 false，保证首次部署行为与预期一致。
        """
        self.assertIs(app.DEFAULT_CONFIG.get("vision_bridge"), False)
        spec = importlib.util.spec_from_file_location(
            "bp", Path(__file__).resolve().parent.parent / "tools" / "build_package.py")
        bp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bp)
        self.assertIs(bp.CONFIG_EXAMPLE.get("vision_bridge"), False)

    def test_vision_bridge_cookie_overrides_config(self):
        """?vis= 切换的 Cookie 优先于配置；没配识图模型时永远不走桥。"""
        cfg = base_cfg()
        cfg.update({"vision_api_url": "https://v.example/api",
                    "vision_model": "glm-4.6v-flash",
                    "vision_api_key": "vk-test"})
        # Cookie 明确选择优先
        self.assertTrue(app.vision_bridge_on(cfg, "bridge"))
        self.assertFalse(app.vision_bridge_on(cfg, "native"))
        # 没写 Cookie → 跟随配置
        self.assertFalse(app.vision_bridge_on(cfg, ""))
        cfg["vision_bridge"] = True
        self.assertTrue(app.vision_bridge_on(cfg, ""))
        # 识图模型没配齐 → 无论如何都是 False
        cfg2 = base_cfg()
        self.assertFalse(app.vision_bridge_on(cfg2, "bridge"))

    def test_render_vision_bar(self):
        """识图切换条：没配识图不渲染；配了渲染当前态加粗、另一态是链接。"""
        self.assertEqual(app.render_vision_bar(base_cfg(), ""), "")
        cfg = base_cfg()
        cfg.update({"vision_api_url": "https://v.example/api",
                    "vision_model": "glm-4.6v-flash",
                    "vision_api_key": "vk-test"})
        bar_native = app.render_vision_bar(cfg, "")   # 默认配置 → 原生加粗
        self.assertIn("识图：", bar_native)
        self.assertIn("<b>原生</b>", bar_native)
        self.assertIn('/?vis=bridge', bar_native)
        self.assertNotIn("<b>模型桥</b>", bar_native)
        bar_bridge = app.render_vision_bar(cfg, "bridge")
        self.assertIn("<b>模型桥</b>", bar_bridge)
        self.assertIn('/?vis=native', bar_bridge)

    # ------------------------------------------------ 查询理解层
    def test_image_plan_parses_acg_and_tags(self):
        """LLM 产实体 + 检索词 + 多候选 + ACG/标签；缓存不重问。"""
        cfg = base_cfg("deepseek")
        app._PLAN_CACHE.clear()
        answer = json.dumps({"entity": "天童爱丽丝",
                             "web_query": "Arisu Tendo Blue Archive art",
                             "web_queries": ["Arisu Tendo Blue Archive art",
                                             "Tendou Arisu illustration"],
                             "acg": True, "booru_tags": "aris_(blue_archive) solo"},
                            ensure_ascii=False)
        with mock.patch.object(app, "post_messages",
                               return_value=([{"type": "text", "text": answer}], None),
                               ) as post:
            plan = app.image_plan(cfg, "天童爱丽丝的立绘", [])
            self.assertTrue(plan["acg"])
            self.assertEqual(plan["web_query"], "Arisu Tendo Blue Archive art")
            self.assertEqual(plan["entity"], "天童爱丽丝")
            self.assertIn("Tendou Arisu illustration", plan["web_queries"])
            self.assertFalse(plan["fallback"])
            plan2 = app.image_plan(cfg, "天童爱丽丝的立绘", [])
            self.assertEqual(plan2, plan)
            self.assertEqual(post.call_count, 1, "同一句查询不能重复调用模型")
        app._PLAN_CACHE.clear()

    def test_image_plan_fallback_on_bad_json(self):
        """模型返回坏 JSON / 调用失败 → 退回老正则查询，不影响配图。"""
        cfg = base_cfg("deepseek")
        app._PLAN_CACHE.clear()
        for answer in ("这不是 JSON", None):
            with mock.patch.object(app, "post_messages",
                                   side_effect=RuntimeError("429") if answer is None
                                   else None,
                                   return_value=(None, None) if answer is None
                                   else ([{"type": "text", "text": answer}], None)):
                plan = app.image_plan(cfg, "来几张歼20的图片", [])
            self.assertTrue(plan["fallback"])
            self.assertFalse(plan["acg"])
            self.assertEqual(plan["query"], "歼20")
            self.assertTrue(plan["web_query"])
        app._PLAN_CACHE.clear()

    def test_acg_uses_safebooru_and_ddgs(self):
        """ACG 请求：safebooru（带 LLM 标签）+ ddgs 动漫限定词，两路并行。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_search_max"] = 2
        plan = {"web_query": "Arisu Tendo art", "acg": True,
                "booru_tags": "aris_(blue_archive) solo",
                "query": "天童爱丽丝", "fallback": False}
        calls = []
        with mock.patch.object(app, "image_plan", return_value=plan), \
             mock.patch.object(app, "ddgs_image_search",
                               side_effect=lambda c, q, n, e: (
                                   calls.append(q) or
                                   ([{"url": "https://ddgs/a.jpg", "title": "a"}]))), \
             mock.patch.object(app, "safebooru_candidates",
                               side_effect=lambda c, q, n: (
                                   calls.append("booru:" + q) or
                                   [{"url": "https://booru/b.jpg", "title": "b"}])), \
             mock.patch.object(app, "_download_image", return_value=b"img"), \
             mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="天童爱丽丝"):
            out = app.search_supplementary(cfg, "天童爱丽丝的立绘", False, [])
        self.assertIn("Arisu Tendo art anime illustration", calls)
        self.assertIn("booru:aris_(blue_archive) solo", calls)
        self.assertTrue(any("ddgs" in it["url"] for it in out))
        self.assertTrue(any("booru" in it["url"] for it in out))

    def test_plan_followup_keeps_anchor(self):
        """「再换一张」不得直译成 another different image：丢实体必须回退历史。"""
        cfg = base_cfg("deepseek")
        app._PLAN_CACHE.clear()
        hist = [{"role": "user", "content": [{"type": "text",
                 "text": "搜索一张《星塔旅人》魔王的同人图"}]}]
        bad = json.dumps({"entity": "", "web_query": "another different image",
                          "web_queries": ["another different image"], "acg": True},
                         ensure_ascii=False)
        with mock.patch.object(app, "post_messages",
                               return_value=([{"type": "text", "text": bad}], None)) as post:
            plan = app.image_plan(cfg, "再换一张", hist)
        self.assertTrue(plan["fallback"], "丢实体的改写必须作废")
        self.assertIn("星塔旅人", plan["web_query"])
        prompt = post.call_args.args[1]["messages"][0]["content"]
        self.assertIn("星塔旅人", prompt, "历史锚点必须进 prompt")
        app._PLAN_CACHE.clear()

    def test_plan_cache_isolated_by_anchor(self):
        """同一句「再换一张」在不同实体下不能串缓存。"""
        cfg = base_cfg("deepseek")
        app._PLAN_CACHE.clear()
        hist_a = [{"role": "user", "content": [{"type": "text",
                   "text": "搜柴犬的照片"}]}]
        hist_b = [{"role": "user", "content": [{"type": "text",
                   "text": "搜歼20的照片"}]}]
        answers = [
            json.dumps({"entity": "柴犬", "web_query": "Shiba Inu dog",
                        "web_queries": ["Shiba Inu dog"], "acg": False}, ensure_ascii=False),
            json.dumps({"entity": "歼20", "web_query": "J-20 fighter jet",
                        "web_queries": ["J-20 fighter jet"], "acg": False}, ensure_ascii=False),
        ]
        with mock.patch.object(app, "post_messages",
                               side_effect=[([{"type": "text", "text": a}], None)
                                            for a in answers]):
            pa = app.image_plan(cfg, "再换一张", hist_a)
            pb = app.image_plan(cfg, "再换一张", hist_b)
        self.assertEqual(pa["web_query"], "Shiba Inu dog")
        self.assertEqual(pb["web_query"], "J-20 fighter jet")
        app._PLAN_CACHE.clear()

    def test_rrf_merge_dedup_and_rank(self):
        """两源都命中的 URL 融合后排最前，重复 URL 只留一份。"""
        a = [{"url": "https://a.com/1.jpg"}, {"url": "https://a.com/2.jpg"}]
        b = [{"url": "https://a.com/2.jpg"}, {"url": "https://b.com/1.jpg"}]
        merged = app._rrf_merge(a, b)
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[0]["url"], "https://a.com/2.jpg")

    def test_ddgs_uses_explicit_bing_backend(self):
        """ddgs 必须显式传 bing 后端：本机 DuckDuckGo 直连必超时，auto 会白等 5 秒。"""
        cfg = base_cfg("deepseek")
        calls: list = []

        class _FakeDDGS:
            def __init__(self, proxy=None, timeout=None):
                calls.append({"proxy": proxy, "timeout": timeout})

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def images(self, query, **kw):
                calls.append(dict(kw, query=query))
                return [{"image": "https://a.com/1.jpg", "title": "cat",
                         "width": 800, "height": 600}]

        with mock.patch("ddgs.DDGS", _FakeDDGS):
            out = app.ddgs_image_search(cfg, "cat", 2)
        self.assertEqual(len(out), 1)
        self.assertEqual(calls[0]["timeout"], 4, "超时必须交给 DDGS 构造器")
        self.assertEqual(calls[1]["backend"], "bing", "默认后端必须是 bing")
        self.assertEqual(app.ddgs_image_search(cfg, "", 2), [])

    def test_relevance_rank_prefers_title_hits(self):
        """标题命中检索词的候选提前，保持稳定排序（不引入模型判定）。"""
        items = [{"url": "u1", "title": "wallpaper download"},
                 {"url": "u2", "title": "J-20 fighter jet taking off"},
                 {"url": "u3", "title": "airshow"}]
        ranked = app._relevance_rank(items, "J-20 fighter jet")
        self.assertEqual([i["url"] for i in ranked], ["u2", "u1", "u3"])
        self.assertEqual(app._relevance_rank([], "x"), [])

    def test_wallpaper_hosts_blocked_watermark_libs_kept(self):
        """壁纸站拉黑；水印图库必须保留，否则通用查询会 0 图。"""
        cfg = base_cfg("deepseek")
        items = [
            {"url": "https://wallpaperaccess.com/full/1.jpg", "title": "a"},
            {"url": "https://images.hdqwalls.com/1.jpg", "title": "b"},
            {"url": "https://imgs.699pic.com/1.jpg", "title": "c"},
        ]
        kept = app.deterministic_filter(items, cfg, set(), 5)
        self.assertEqual([it["url"] for it in kept],
                         ["https://imgs.699pic.com/1.jpg"])

    def test_early_exit_skips_supplementary_sources(self):
        """主源够图就立刻返回，不再等 og/safebooru（后者实测 20 秒）。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_query_plan"] = False
        cfg["image_search_max"] = 2

        def _boom(*a, **k):
            raise AssertionError("够图后不应再调用慢速补充源")

        with mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="柴犬"), \
             mock.patch.object(app, "ddgs_image_search", return_value=[
                 {"url": "https://a.com/1.jpg", "title": "柴犬",
                  "width": 800, "height": 600},
                 {"url": "https://a.com/2.jpg", "title": "柴犬",
                  "width": 800, "height": 600}]), \
             mock.patch.object(app, "og_image_search", side_effect=_boom), \
             mock.patch.object(app, "bing_image_search", side_effect=_boom), \
             mock.patch.object(app, "safebooru_candidates", side_effect=_boom):
            out = app.search_supplementary(cfg, "柴犬的图片", False, [])
        self.assertEqual([it["url"] for it in out],
                         ["https://a.com/1.jpg", "https://a.com/2.jpg"])

    def test_parallel_image_search_off_by_default(self):
        """没配 provider/key 时零调用，不消耗额度。"""
        self.assertEqual(
            app.parallel_image_search(base_cfg("deepseek"), ["cat"], "", 2), [])

    def test_parallel_image_search_maps_results(self):
        """按官方文档映射 image_url/title/source_page_url/尺寸，并带 objective。"""
        cfg = base_cfg("deepseek")
        cfg["image_search_api"] = {"provider": "parallel", "api_key": "k-test",
                                   "mode": "fast", "timeout": 3, "max_results": 5}
        body = json.dumps({"results": [
            {"title": "Shiba", "image_url": "https://img.example/1.jpg",
             "source_page_url": "https://site.example/1", "width": 1200, "height": 800}]})

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n):
                return body.encode("utf-8")

        class _Opener:
            def open(self, req, timeout=None):
                self.req = req
                return _Resp()

        opener = _Opener()
        with mock.patch.object(app, "build_opener", return_value=opener):
            out = app.parallel_image_search(
                cfg, ["Shiba in snow", "柴犬"], "雪地柴犬照片", 2)
        self.assertEqual(out[0]["url"], "https://img.example/1.jpg")
        self.assertEqual(out[0]["width"], 1200)
        self.assertEqual(out[0]["source"], "https://site.example/1")
        payload = json.loads(opener.req.data.decode("utf-8"))
        self.assertEqual(payload["search_queries"], ["Shiba in snow", "柴犬"])
        self.assertEqual(payload["objective"], "雪地柴犬照片")
        self.assertEqual(payload["mode"], "fast")
        self.assertEqual(opener.req.get_header("X-api-key"), "k-test")

    def test_multiquery_search_uses_second_candidate(self):
        """LLM 给多条候选时，两条都并行搜，不是只搜第一条。"""
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "bing"
        cfg["image_search_max"] = 2
        plan = {"web_query": "Shiba Inu dog",
                "web_queries": ["Shiba Inu dog", "柴犬 雪地"],
                "entity": "柴犬", "acg": False, "booru_tags": "",
                "query": "柴犬", "fallback": False}
        seen = []
        with mock.patch.object(app, "image_plan", return_value=plan), \
             mock.patch.object(app, "ddgs_image_search",
                               side_effect=lambda c, q, n, e: (
                                   seen.append(q) or
                                   [{"url": "https://a.com/%d.jpg" % len(seen)}])), \
             mock.patch.object(app, "wants_images", return_value=True):
            app.search_supplementary(cfg, "雪地柴犬照片", False, [])
        self.assertIn("Shiba Inu dog", seen)
        self.assertIn("柴犬 雪地", seen)


if __name__ == "__main__":
    unittest.main()
