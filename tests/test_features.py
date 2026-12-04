#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""官方联网 / 图片链接 / 历史清理的离线测试。

运行：
    python -m unittest tests.test_features -v
"""

from __future__ import annotations

import importlib.util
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

        def fake_post(cfg, payload):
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

        def fake_post(cfg, payload):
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

        def fake_post(cfg, payload):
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

        def fake_post(cfg, payload):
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

        def fake_post(cfg, payload):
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

        def fake_post(cfg, payload):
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

        def fake_post(cfg_, payload):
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
        cfg["image_qc"] = False  # 本测试只看搜索侧开关，不测质检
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

        def fake_post(cfg_, payload):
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

        def fake_post(cfg_, payload):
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

    def test_supplementary_images_gating(self):
        cfg = base_cfg("deepseek")
        cfg["image_search"] = "bing"
        cfg["image_qc"] = False  # 本测试只看补图门控，不测质检
        cfg["image_query_plan"] = False
        fake = [{"url": "https://a.com/1.jpg", "title": "猫"}]
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search", return_value=fake), \
             mock.patch.object(app, "save_image_ref", return_value="c" * 16), \
             mock.patch.object(app, "queue_thumb") as q:
            self.assertEqual(app.supplementary_images(cfg, "帮我找几张猫的图片", False), ["c" * 16])
            q.assert_called_once()
            # 用户已贴图 → 不补
            self.assertEqual(app.supplementary_images(cfg, "帮我找几张猫的图片", True), [])
            # 没命中触发词 → 不搜
            self.assertEqual(app.supplementary_images(cfg, "今天天气", False), [])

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

        def fake_post(c, payload):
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
        cfg["image_qc"] = False  # 本测试只看 og/Bing 调度，不测质检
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

    def test_qc_backend_default_deepseek(self):
        """QC 默认后端必须是主模型（DeepSeek）：不依赖免费识图、无 429 单点故障。"""
        cfg = base_cfg("deepseek")
        self.assertEqual(app._qc_backend(cfg), "deepseek")
        # 主模型配齐 → 质检可用，即使识图三件套全空
        self.assertTrue(app.qc_available(cfg))
        cfg["qc_backend"] = "vision"
        self.assertFalse(app.qc_available(cfg),
                         "vision 后端必须有识图三件套才可用")
        cfg.update({"vision_api_url": "u", "vision_model": "m",
                    "vision_api_key": "k"})
        self.assertTrue(app.qc_available(cfg))

    def test_vision_qc_filter_judge_down_falls_back(self):
        """判定后端整体不可用（全部未判定）→ 未验证直贴前 N 张，保证有图。"""
        cfg = base_cfg("deepseek")
        cfg["qc_backend"] = "deepseek"
        items = [{"url": "https://a.com/%d.jpg" % i, "title": "t",
                  "data": b"img%d" % i} for i in range(3)]
        app._VISION_QC_CACHE.clear()
        with mock.patch.object(app, "_deepseek_qc_check",
                               side_effect=RuntimeError("接口返回 502")):
            ok = app._vision_qc_filter(cfg, items, "歼-20", time.time() + 30,
                                       want=2)
        self.assertEqual(len(ok), 2, "后端全挂时必须兜底直贴，不能一张没有")
        self.assertEqual([it["url"] for it in ok],
                         ["https://a.com/0.jpg", "https://a.com/1.jpg"],
                         "兜底按检索相关度顺序取前 N 张")
        self.assertEqual(app._VISION_QC_CACHE.get("https://a.com/0.jpg"), None,
                         "未判定结果不能进缓存")
        app._VISION_QC_CACHE.clear()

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

    def test_vision_score_image_parsing(self):
        """打分制质检：回答解析成 0~10 整数；解析不出与调用失败 = 未判定（丢弃）。

        vision 后端走 _vision_post；deepseek 后端（默认）走 _deepseek_qc_check。
        """
        cfg = self._vision_cfg()
        cfg["qc_backend"] = "vision"
        cases = [("8", 8), (" 7 ", 7), ("10", 10), ("0", 0), ("分数：9", 9),
                 ("8/10", 8), ("很高", None), ("", None), ("12", None),
                 ("无法判断", None)]
        for answer, expect in cases:
            with mock.patch.object(app, "_vision_post", return_value=answer):
                self.assertEqual(app.vision_score_image(cfg, b"x", "柴犬"),
                                 expect, "回答 %r" % answer)
            with mock.patch.object(app, "_vision_post",
                                   side_effect=RuntimeError("boom")):
                self.assertIsNone(app.vision_score_image(cfg, b"x", "柴犬"),
                                  "调用失败必须未判定（宁缺毋滥，不放行）")
        # deepseek 后端：同样语义，拦截点换成 _deepseek_qc_check
        cfg2 = base_cfg("deepseek")
        cfg2["qc_backend"] = "deepseek"
        with mock.patch.object(app, "_deepseek_qc_check", return_value="8"):
            self.assertEqual(app.vision_score_image(cfg2, b"x", "柴犬"), 8)
        with mock.patch.object(app, "_deepseek_qc_check", return_value="不合格"):
            self.assertIsNone(app.vision_score_image(cfg2, b"x", "柴犬"))
        with mock.patch.object(app, "_deepseek_qc_check",
                               side_effect=RuntimeError("接口返回 502")):
            self.assertIsNone(app.vision_score_image(cfg2, b"x", "柴犬"))

    def test_vision_qc_filter_top_score_selected(self):
        """打分制：预算内全部候选都打分，只贴最高分的图（平分并列）；
        同一 URL 的分数缓存后不再问第二次。"""
        cfg = self._vision_cfg()
        items = [{"url": "https://a.com/%d.jpg" % i, "title": "t",
                  "data": b"img%d" % i} for i in range(5)]
        scores = {b"img0": 6, b"img1": 9, b"img2": 3, b"img3": 9, b"img4": 7}
        app._VISION_QC_CACHE.clear()
        calls = []

        def fake_score(cfg_, data, query, rubric=None):
            calls.append(data)
            return scores[data]

        with mock.patch.object(app, "vision_score_image", side_effect=fake_score):
            ok = app._vision_qc_filter(cfg, items, "柴犬", time.time() + 30, want=2)
        self.assertEqual(len(calls), 5, "打分制要把候选都问一遍才能比出最高")
        self.assertEqual([it["url"] for it in ok],
                         ["https://a.com/1.jpg", "https://a.com/3.jpg"],
                         "只贴最高分（9 分）的图，平分并列，7 分的也不贴")
        # 缓存生效：再过滤一次同一批，零次真实调用，结果一致
        calls.clear()
        with mock.patch.object(app, "vision_score_image", side_effect=fake_score):
            ok2 = app._vision_qc_filter(cfg, items, "柴犬", time.time() + 30, want=2)
        self.assertEqual(len(calls), 0, "命中缓存时不应再调识图模型")
        self.assertEqual([it["url"] for it in ok2],
                         ["https://a.com/1.jpg", "https://a.com/3.jpg"])
        app._VISION_QC_CACHE.clear()

    def test_vision_qc_filter_below_threshold_returns_empty(self):
        """最高分低于 image_qc_min_score → 返回空（触发上层重搜），一张不贴。"""
        cfg = self._vision_cfg()
        cfg["image_qc_min_score"] = 6
        items = [{"url": "https://a.com/x.jpg", "title": "t", "data": b"img"}]
        app._VISION_QC_CACHE.clear()
        with mock.patch.object(app, "vision_score_image", return_value=5):
            ok = app._vision_qc_filter(cfg, items, "柴犬", time.time() + 30, want=2)
        self.assertEqual(ok, [], "最高分 5 < 阈值 6：不能贴，返回空触发重搜")
        self.assertEqual(app._VISION_QC_CACHE.get("https://a.com/x.jpg")[1], 5,
                         "明确解析出的分数要缓存")
        app._VISION_QC_CACHE.clear()

    def test_search_supplementary_exclude_session_images(self):
        """本会话已贴过的 URL 必须被排除：换措辞重问不该捞回同一张图。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_query_plan"] = False
        old_url = "https://old.com/same.jpg"
        new_url = "https://new.com/fresh.jpg"
        app._VISION_QC_CACHE.clear(); app._OG_CACHE.clear()
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search",
                               return_value=[{"url": old_url, "title": "t"},
                                             {"url": new_url, "title": "t",
                                              "data": b"img"}]), \
             mock.patch.object(app, "_download_image", return_value=None), \
             mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="天童爱丽丝"), \
             mock.patch.object(app, "vision_score_image", return_value=10):
            out = app.search_supplementary(cfg, "天童爱丽丝的图片", False, [],
                                           exclude={old_url})
        self.assertEqual([it["url"] for it in out], [new_url],
                         "已贴过的 URL 必须被排除，不能原样捞回")

    def test_search_supplementary_qc_retries_next_round(self):
        """第一轮候选全不合格 → 触发重搜（排除已试 URL）→ 第二轮合格才贴。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_search_max"] = 2
        cfg["image_qc_rounds"] = 2
        cfg["image_query_plan"] = False
        round1 = [{"url": "https://a.com/bad1.jpg", "title": "t"},
                  {"url": "https://a.com/bad2.jpg", "title": "t"}]
        round2 = [{"url": "https://a.com/good.jpg", "title": "t",
                   "data": b"img"}]
        seen: list = []

        def fake_bing(cfg_, query, limit, history=None, exclude=None):
            seen.append(set(exclude or ()))
            return round2 if seen[-1] else round1

        app._OG_CACHE.clear()
        with mock.patch.object(app, "ddgs_image_search", return_value=[]), \
             mock.patch.object(app, "bing_image_search", side_effect=fake_bing), \
             mock.patch.object(app, "_download_image", return_value=None), \
             mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="柴犬"), \
             mock.patch.object(app, "vision_score_image",
                               side_effect=lambda c, d, q: 9 if d == b"img" else 2):
            out = app.search_supplementary(cfg, "来几张柴犬的图片", False, [])
        self.assertEqual([it["url"] for it in out], ["https://a.com/good.jpg"])
        self.assertEqual(seen[0], set(), "第一轮不带排除")
        self.assertEqual(seen[1], {it["url"] for it in round1},
                         "第二轮必须排除第一轮不合格的 URL")

    def test_search_supplementary_qc_all_rejected_returns_empty(self):
        """两轮都全不合格：宁可没图，不贴不符合描述的图。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_search_max"] = 2
        cfg["image_qc_rounds"] = 2

        def fake_bing(cfg_, query, limit, history=None, exclude=None):
            return [{"url": "https://a.com/x%d.jpg" % len(exclude or ()),
                     "title": "t"}]

        app._OG_CACHE.clear()
        with mock.patch.object(app, "bing_image_search", side_effect=fake_bing), \
             mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="柴犬"), \
             mock.patch.object(app, "vision_score_image", return_value=1):
            out = app.search_supplementary(cfg, "来几张柴犬的图片", False, [])
        self.assertEqual(out, [])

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

    # ------------------------------------------------ 查询理解层 + LLM 评分依据
    def test_image_plan_parses_acg_and_rubric(self):
        """LLM 计划：口语 → 英文检索词 + ACG 判定 + 标签 + 评分依据；缓存不重问。"""
        cfg = base_cfg("deepseek")
        app._PLAN_CACHE.clear()
        answer = json.dumps({"web_query": "Arisu Tendo Blue Archive art",
                             "acg": True, "booru_tags": "aris_(blue_archive) solo",
                             "rubric": ["必须是爱丽丝本人", "必须是立绘不是截图"]},
                            ensure_ascii=False)
        with mock.patch.object(app, "post_messages",
                               return_value=([{"type": "text", "text": answer}], None),
                               ) as post:
            plan = app.image_plan(cfg, "天童爱丽丝的立绘", [])
            self.assertTrue(plan["acg"])
            self.assertEqual(plan["web_query"], "Arisu Tendo Blue Archive art")
            self.assertEqual(len(plan["rubric"]), 2)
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
            self.assertEqual(plan["rubric"], [])
            self.assertEqual(plan["query"], "歼20")
            self.assertTrue(plan["web_query"])
        app._PLAN_CACHE.clear()

    def test_qc_prompt_uses_rubric(self):
        """有评分依据时提示词逐条列出，且不含原先的通用打分模板。"""
        prompt = app._qc_prompt("歼20", ["必须是歼-20 本体", "不是游戏图标"])
        self.assertIn("必须是歼-20 本体", prompt)
        self.assertIn("评分依据供参考", prompt)
        self.assertIn("只输出一个整数分数", prompt)
        self.assertNotIn("画面主体必须是描述所指", prompt)

    def test_qc_cache_key_isolated_by_rubric(self):
        """同一张图 + 不同评分依据 → 缓存键不同，分数不会串。"""
        url = "https://a.com/same.jpg"
        app._VISION_QC_CACHE.clear()
        a = app._qc_cache_key(url, ["必须是歼-20"])
        b = app._qc_cache_key(url, ["必须是柴犬"])
        self.assertNotEqual(a, b)
        self.assertEqual(app._qc_cache_key(url), url)
        app._VISION_QC_CACHE.clear()

    def test_acg_uses_safebooru_and_ddgs(self):
        """ACG 请求：safebooru（带 LLM 标签）+ ddgs 动漫限定词，两路并行。"""
        cfg = self._vision_cfg()
        cfg["image_search"] = "bing"
        cfg["image_search_max"] = 2
        plan = {"web_query": "Arisu Tendo art", "acg": True,
                "booru_tags": "aris_(blue_archive) solo",
                "rubric": ["必须是爱丽丝"], "query": "天童爱丽丝", "fallback": False}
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
             mock.patch.object(app, "vision_score_image", return_value=9), \
             mock.patch.object(app, "_download_image", return_value=b"img"), \
             mock.patch.object(app, "wants_images", return_value=True), \
             mock.patch.object(app, "image_query", return_value="天童爱丽丝"):
            out = app.search_supplementary(cfg, "天童爱丽丝的立绘", False, [])
        self.assertIn("Arisu Tendo art anime illustration wallpaper", calls)
        self.assertIn("booru:aris_(blue_archive) solo", calls)
        self.assertTrue(any("ddgs" in it["url"] for it in out))
        self.assertTrue(any("booru" in it["url"] for it in out))



if __name__ == "__main__":
    unittest.main()
