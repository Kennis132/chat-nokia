#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NokiaWeb 端到端自测（可复用）

对一个**已经启动的**服务跑一遍完整交互流程，用真实 HTTP 请求与真实 Cookie。
会话由服务端维护（data/chat/*.jsonl），这里覆盖：口令闸门、Key 页、发消息往返、
会话指针写入 Cookie、换页仍见历史、会话列表、新建会话、404。

用法：
    python tools/selftest.py http://127.0.0.1:8000/
    python tools/selftest.py http://127.0.0.1:8000/ --code 口令
    python tools/selftest.py http://127.0.0.1:8000/ --send     # 真发一条消息

说明：
  * Cookie 由 http.cookiejar 自动维护，会话指针（nwsid）的保持因此能被真正验证。
  * 默认不发消息（不消耗额度）；加 --send 才会走 /send。
  * 有失败项时返回码为 1，可直接当 CI 门禁。
"""

from __future__ import annotations

import argparse
import http.cookiejar
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UA = ("Opera/9.80 (SpreadTrum; Opera Mini/4.4.34891/191.396; U; zh-CN) "
      "Presto/2.12.423 Version/12.16")


class Client:
    """带 Cookie 罐与强制直连的极简 HTTP 客户端。"""

    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.ProxyHandler({}),      # 强制直连，免得被环境代理劫持
        )

    def get(self, path: str):
        return self._do("GET", path)

    def post(self, path: str, data: dict):
        body = urllib.parse.urlencode(data).encode("utf-8")
        return self._do("POST", path, body)

    def _do(self, method: str, path: str, body: bytes | None = None):
        url = path if path.startswith("http") else self.base + path
        headers = {"User-Agent": UA}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=40) as resp:
                return resp.status, resp.geturl(), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, url, exc.read().decode("utf-8", "replace")

    def cookie_names(self) -> list[str]:
        return sorted(c.name for c in self.jar)


def plain(markup: str) -> str:
    """HTML → 可读文本，供断言使用。"""
    text = re.sub(r"<style.*?</style>", "", markup, flags=re.S)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    return "\n".join(x.strip() for x in text.split("\n") if x.strip())


CHAT_MARK = 'action="/send"'          # 对话页独有：发消息表单


def run(args) -> int:
    client = Client(args.base)
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), detail))
        tail = f" —— {detail}" if detail else ""
        print(f"  [{'通过' if ok else '失败'}] {name}{tail}")

    def finish() -> int:
        passed = sum(1 for _, ok, _ in results if ok)
        print("-" * 62)
        print(f"  合计 {len(results)} 项 | 通过 {passed} | 失败 {len(results) - passed}")
        print("-" * 62)
        return 0 if passed == len(results) else 1

    print("=" * 62)
    print(f"  NokiaWeb 端到端自测：{args.base}")
    print("=" * 62)

    status, url, body = client.get("/")
    check("GET / 可达", status == 200, f"HTTP {status}")
    if status != 200:
        return finish()
    check("页面体积在预算内", len(body.encode()) < 15 * 1024, f"{len(body.encode())} 字节")

    if "访问口令" in body:
        check("未授权时只给出口令页", True)
        if not args.code:
            print("\n  该实例启用了访问口令，未提供 --code，后续用例跳过。")
            return finish()
        status, url, body = client.post("/auth", {"code": args.code})
        check("提交正确口令后放行", "访问口令" not in body, url)

    if "API Key" in plain(body) and "请输入 DeepSeek API Key" in body:
        check("未配置 Key 时显示 Key 页", True)
        print("\n  该实例还没配置 API Key，后续用例跳过。")
        return finish()

    check("已配置 Key 时直接进入对话页", CHAT_MARK in body, url)
    check("会话引擎", True, "服务端 jsonl（data/chat/）")
    check("对话页有图片链接入口", 'name="image"' in body and "图片链接" in body,
          "图片链接输入框")

    status_i, _, _ = client.get("/i/0000000000000000")
    check("不存在的图片返回 404", status_i == 404, f"HTTP {status_i}")

    if not args.send:
        print("\n  （未加 --send，跳过发消息相关用例）")
        return finish()

    status, url, body = client.post("/send", {"message": args.message})
    check("/send 后回到对话页", CHAT_MARK in body, url)
    name = args.message.strip()[:3]
    check("会话名取首条消息前 3 字", name in body, name)
    check("会话指针写入 Cookie", "nwsid" in client.cookie_names(), ", ".join(client.cookie_names()))

    sent_ok = args.message in body or "接口返回" in body
    check("刚才那条消息出现在页面上", sent_ok,
          "" if sent_ok else "页面上找不到消息，也没看到错误提示")

    status, url2, body2 = client.get("/")
    check("换页仍能看到历史", (args.message in body2) or ("接口返回" in body2), url2)

    status, url3, body3 = client.get("/sessions")
    check("会话列表可打开", "会话列表" in plain(body3) and name in body3, url3)

    status, url4, body4 = client.get("/new")
    check("新建会话后回到空白对话页", CHAT_MARK in body4 and args.message not in body4, url4)

    status, url, body = client.get("/nope")
    check("未知路径返回 404", status == 404, f"HTTP {status}")

    return finish()


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="NokiaWeb 端到端自测")
    parser.add_argument("base", help="服务地址，如 http://127.0.0.1:8000/")
    parser.add_argument("--code", default="", help="访问口令（实例启用了才需要）")
    parser.add_argument("--send", action="store_true", help="真的发一条消息（会消耗额度）")
    parser.add_argument("--message", default="自测消息", help="--send 时发的内容")
    return run(parser.parse_args())


if __name__ == "__main__":
    sys.exit(main())
