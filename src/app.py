#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NokiaWeb · 极简 AI 对话页（Opera Mini / Nokia 220 4G 兼容版）

设计要点（勿改，改则可能失去兼容性）：
  * 零 JavaScript、纯表单 POST、整页刷新（PRG 模式）、服务端渲染。
  * 只用 Python 3 标准库，无需 pip install。
  * CSS 运行时内联进 HTML，省掉一次资源请求往返。
  * 页面宽度按 240px 设计，禁用圆角/渐变/动画/line-height/图片/web 字体。

启动：
    python app.py                 # 默认 0.0.0.0:8000
    python app.py --port 8080
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import copy
import gzip
import hashlib
import hmac
import html
import json
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from email.utils import formatdate
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlparse

import imgproc            # 同目录：可选依赖 Pillow 的缩图模块，功能机必须缩图才能显示

# ---------------------------------------------------------------- 路径与常量

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
DATA_DIR = ROOT_DIR / "data"
CHAT_DIR = DATA_DIR / "chat"        # 会话 jsonl 存放目录
CONFIG_FILE = DATA_DIR / "config.json"
TEMPLATE_DIR = BASE_DIR / "templates"
STYLE_FILE = BASE_DIR / "static" / "style.css"

MIN_ACCESS_CODE = 6      # 启用访问口令时的最小长度
SESSION_NAME_CHARS = 3   # 会话名取首条用户消息的前几个字符
MAX_INPUT = 200          # 输入框上限
MAX_IMAGE_URL = 2048     # 图片链接上限（官方允许 8192，这里收紧到页面可承受）
MAX_TOKEN_RUN = 40       # 连续无空白长串的硬折行阈值（字符）

IMAGE_DIR = DATA_DIR / "images"          # <id>.url = 原图地址；<id>.jpg = 服务端缩好的图
IMAGE_ID_RE = re.compile(r"[a-f0-9]{16}")
MAX_IMAGE_BYTES = 6 * 1024 * 1024        # 下载原图的体积上限，防超大文件拖死进程
MAX_BING_BYTES = 2 * 1024 * 1024         # Bing 图片搜索页的读取上限（实测约 240KB）
MAX_PAGE_BYTES = 512 * 1024              # 抓来源页 HTML 的读取上限：og:image 在 <head> 里
                                         # （实测 331KB 的页面已足够拿到 banner.jpg）
IMAGE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# 切换搜索来源时，历史里属于另一条链路的工具块必须剔除：
# 官方工具不允许和自定义工具同时出现在请求里。
CUSTOM_TOOL_BLOCKS = {"tool_use", "tool_result"}
OFFICIAL_TOOL_BLOCKS = {"server_tool_use", "web_search_tool_result", "web_fetch_tool_result"}

COOKIE_AUTH = "nwauth"   # 存口令校验通过的通行标记
COOKIE_SRC = "nwsrc"     # 存当前选用的搜索来源（网页上的 ?src= 切换写这里）
COOKIE_IMG = "nwimg"     # 存配图总开关（网页上的 ?img= 切换写这里；空 = 跟随配置）
COOKIE_VIS = "nwvis"     # 存识图方式（网页上的 ?vis= 切换写这里；空 = 跟随配置 vision_bridge）
COOKIE_SID = "nwsid"     # 存当前会话的 hash（= jsonl 文件名）
COOKIE_MAX_AGE = 60 * 60 * 24 * 365

DEFAULT_CONFIG = {
    "api_key": "",
    # 沿用 Anthropic 兼容接口（官方 Messages / Responses / Chat Completions 都支持联网工具）
    "api_url": "https://api.deepseek.com/anthropic/v1/messages",
    # deepseek-chat / deepseek-reasoner 已于 2026-07-24 退役，传旧名会直接失败
    "model": "deepseek-flash",
    "max_tokens": 600,
    "timeout": 25,
    "visible_messages": 6,
    # 回放给模型的历史消息条数上限（0 = 不限）。整段历史原样重发会让长会话的
    # 输入 token 线性膨胀（18 条已 2.7 万 token），首 token 延迟跟着涨。
    # 超出时保留「首轮 user（话题锚）+ 最近 N 条」。
    "history_limit": 20,
    # 联网搜索有两条互斥链路：
    #   * 官方来源：声明 deepseek_web_search / deepseek_read_url，服务端自己执行；
    #   * tavily / exa：声明自定义 web_search 工具，本进程执行后回填 tool_result。
    # 官方工具不允许和自定义工具同时声明，所以 call_deepseek 按来源分支。
    "web_search": True,
    "web_search_max_uses": 2,      # 单条回答最多触发几次搜索（即最多几轮工具调用）
    # 搜索结果配图：官方图片搜索（用户消息带图时触发）会在结果里带 image_url，
    # 这里控制最多显示几张。0 = 不显示。原图必须先在服务端缩，否则功能机上是一个色块。
    "image_result_max": 2,
    "image_thumb_px": 220,         # 缩略图宽度，对齐页面 <img width="220">
    "image_fetch_timeout": 5,      # 下载原图的超时（秒）；失败就退回直接跳原图
    # 文字提问配图（官方图片搜索只认「用户消息带图」，纯文字驱动不了，所以另走一条路）：
    # 问句命中 image_search_keywords 里的词才补搜一次，图挂在同一条回答记录上。
    # image_search：
    #   official = 完整链路（默认）：**通用搜索取图优先**（image_web_first）→
    #              取不到才用 ddgs 图搜兜底 + safebooru 补充，Bing 最后兜底；
    #              所有源共用同一个 LLM 改写后的检索词。
    #   bing     = 跳过 og，其余同上
    #   off      = 关闭
    # 解析失败一律静默降级为无图，绝不影响文字回答。
    "image_search": "official",
    "image_search_max": 2,         # 单条回答最多补几张
    "image_search_timeout": 6,     # 抓 Bing 图片结果的超时（秒，仅兜底）
    "image_query_plan": True,      # 查询理解层：LLM 只把口语改写成检索词 + ACG 判定
    "image_web_first": True,       # 先走「通用搜索→来源页 og:image」，0 张才用图搜兜底
                                   # （2026-12-05 实测：图搜对 ACG 只返回官网/攻略站配图）
    "image_search_budget": 10,     # 补图整体硬预算（秒）—— 绝不击穿功能机 25 秒
    # ddgs 图搜后端：本机实测 DuckDuckGo 直连必超时（5s 白等），bing 后端
    # 0.6~0.9s 稳定返回；auto 会并发两个引擎，任一失败整单抛错，等于每次先赔 5 秒。
    "image_ddgs_backend": "bing",  # bing / duckduckgo / auto（auto 仅网络全通时可用）
    "image_ddgs_timeout": 4,       # 单个 ddgs 后端的超时（秒），超了就让调用方降级
    "image_safebooru_timeout": 2.5,  # safebooru 实测 20s+ 才响应，只当最后的补充
    "image_blocked_hosts": [],     # 追加的图源黑名单域名（内置壁纸/攻略站已屏蔽）
    # 可选付费图搜：Parallel Images API（官方 REST，fast 约 1 秒 / $1 每千次，
    # 新账号每月有免费额度）。provider=parallel 且填 api_key 才启用；
    # 留空自动跳过，免费图源的行为完全不变。api_key 首次部署手填，不入库。
    "image_search_api": {
        "provider": "off",         # off / parallel
        "api_key": "",
        "mode": "fast",            # fast（快且便宜）/ advanced（慢但更准）
        "timeout": 5,
        "max_results": 10,
    },
    # og:image 链路参数：官方检索能一次给出 5~15 个结果页，逐页抓 og:image 再验尺寸。
    "image_og_pages": 12,          # 最多抓几个来源页（按相关度排序取前 N）
                                   # 2026-12-05 实测：6 页常全是反爬/被墙页，10 页才够
    "image_og_timeout": 8,         # 整段预算（官方检索 + 抓页 + 下图）硬上限，秒
    "image_og_search_timeout": 8,  # 官方检索这一次请求本身的超时（秒）
    "image_og_min_width": 300,     # og:image 最小宽度；小于它的多是站点图标
    "image_og_min_height": 160,    # og:image 最小高度
    # 来源页上没有 og:image 时，是否退而取正文里最大的那张 <img>。
    # 关掉 = 只要作者指定的封面（更准，但中文站大多没有，命中率会接近 0）。
    "image_og_page_images": True,
    "image_og_bing_fallback": True,  # 官方链路一张都没拿到时，是否退回 Bing
    "image_search_keywords": [
    "图片", "照片", "壁纸", "头像", "插画", "海报", "表情包",
    "搜图", "找图", "贴图", "来几张", "配图", "图集", "动图", "摄影",
],
    # 多个搜索来源：键是内部名（也用于网页上的 ?src= 切换），type 决定走哪条链路。
    # 所有参数都在这里，**不硬编码进代码**；环境变量可覆盖，见 apply_search_env。
    # 内置来源：deepseek（官方服务端工具，无需搜索 Key）/ tavily / exa。
    # search_default 是未选择时的默认来源；官方不额外计费，所以默认用它。
    "search_default": "deepseek",
    "search_providers": {
        "deepseek": {
            "type": "deepseek",
            "label": "官方",
        },
        "tavily": {
            "type": "tavily",
            "base_url": "https://api.tavily.com",
            "api_key": "",
            "model": "tavily",
            "timeout_s": 20,
            "max_results": 5,
            "search_depth": "basic",
        },
        "exa": {
            "type": "exa",
            "base_url": "https://api.exa.ai",
            "api_key": "",
            "model": "exa",
            "timeout_s": 20,
            "max_results": 5,
            "search_type": "auto",
            "max_characters": 1000,
        },
    },
    # 访问口令：留空 = 不启用。填入至少 6 位后，首次访问须输入口令才能创建会话。
    # 用途：隧道暴露到公网后，防止陌生人拿到域名就用掉你的 DeepSeek 额度。
    "access_code": "",
    # 会话存服务端 data/chat/*.jsonl（每个会话一个文件，完整上下文，只追加不重写）；
    # 无相关配置项，详见 README 第四节。
    "proxy": "",          # 留空 = 强制直连；需要代理时填 http://127.0.0.1:7890
    # 识图模型（默认 glm-4.6v-flash，智谱免费；换别家 OpenAI 兼容视觉模型只需改
    # vision_api_url / vision_model / vision_api_key 三个字段）。负责配图质检；
    # 贴图识图桥（vision_bridge 开）也用它。默认关桥 = 贴图直接走主模型原生多模态。
    # vision_api_key 留空 = 不启用识图（贴图走原生多模态，配图不质检）。
    "vision_api_url": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    "vision_model": "glm-4.6v-flash",
    "vision_api_key": "",
    "vision_timeout": 15,        # 单次识图调用超时（秒）
    "vision_max_image_px": 448,  # 送去识图前先缩到这个宽度（省流量、省时间）
    "vision_bridge": False,      # 贴图识图桥开关：True = 贴图先转文字描述再进上下文；
                                 # False（默认）= 贴图以 image 块直接给主模型
    "system_prompt": (
        "你是一个运行在功能手机上的助手的后端。请严格遵守："
        "1) 用简体中文回答；"
        "2) 只输出纯文本，不要使用任何 Markdown 标记，不要用 #、*、`、表格、代码块；"
        "3) 回答尽量简短，控制在 150 字以内；"
        "4) 不要反问、不要追问，直接给答案；"
        "5) 不要列出参考来源、网址或链接。"
    ),
}

# ---------------------------------------------------------------- 文本处理


def hard_wrap(text: str, limit: int = MAX_TOKEN_RUN) -> str:
    """只对超长的连续无空白串（URL、代码 token）插入硬换行。

    中文段落交给浏览器按字符自然折行，不做人工干预。
    """
    out_lines = []
    for line in text.split("\n"):
        buf = ""
        for part in re.split(r"(\s+)", line):
            if len(part) > limit and not part.isspace():
                part = "\n".join(
                    part[i : i + limit] for i in range(0, len(part), limit)
                )
            buf += part
        out_lines.append(buf)
    return "\n".join(out_lines)


_FENCE = re.compile(r"^\s*```[A-Za-z0-9_+-]*\s*$", re.M)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_HEAD = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_IMG = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_HR = re.compile(r"^\s*([-*_])\1{2,}\s*$", re.M)
_QUOTE = re.compile(r"^\s*>\s?", re.M)
_BULLET = re.compile(r"^(\s*)[-+]\s+", re.M)


def markdown_to_plain(text: str) -> str:
    """把模型返回的 Markdown 转成纯文本。

    Opera Mini 无 JS 且代理端也不做 Markdown 渲染，星号井号会原样显示出来，
    所以必须在服务端剥掉。
    """
    text = _FENCE.sub("", text)
    text = _IMG.sub(r"\1", text)
    text = _LINK.sub(r"\1 (\2)", text)
    text = _HEAD.sub("", text)
    text = _HR.sub("", text)
    text = _QUOTE.sub("", text)
    text = _BULLET.sub(r"\1· ", text)
    text = _BOLD.sub(r"\1", text)
    text = _ITALIC.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def to_html(text: str) -> str:
    """转义后把换行变成 <br>（HTML 会吞掉换行符）。"""
    return html.escape(text, quote=False).replace("\n", "<br>")


# ---------------------------------------------------------------- 配置读写


# 搜索来源字段名：环境变量后缀 -> 配置键
SEARCH_FIELD_MAP = {
    "TYPE": "type",
    "BASE_URL": "base_url",
    "API_KEY": "api_key",
    "MODEL": "model",
    "TIMEOUT_S": "timeout_s",
    "MAX_RESULTS": "max_results",
    "SEARCH_DEPTH": "search_depth",
    "SEARCH_TYPE": "search_type",
    "MAX_CHARACTERS": "max_characters",
}


def apply_search_env(cfg: dict) -> None:
    """搜索来源配置可被环境变量覆盖，两种写法都支持：

    * 按来源名：_SEARCH_PROVIDERS__TAVILY__API_KEY（NAME 取自 search_providers 的键）
    * 旧式单提供方：_SEARCH_PROVIDER__API_KEY —— 应用到 search_default 那一个

    与顶层配置一致，环境变量优先级最高，便于无界面 / 容器化部署时不落盘 Key。
    同时兼容不带前导下划线的写法。
    """
    providers = cfg.setdefault("search_providers", {})

    def _first_env(*names: str):
        for name in names:
            val = os.environ.get(name)
            if val:
                return val.strip()
        return None

    for name, sp in providers.items():
        for suffix, field in SEARCH_FIELD_MAP.items():
            val = _first_env(f"_SEARCH_PROVIDERS__{name.upper()}__{suffix}",
                             f"SEARCH_PROVIDERS__{name.upper()}__{suffix}")
            if val is not None:
                sp[field] = val

    env_default = _first_env("_SEARCH_DEFAULT", "SEARCH_DEFAULT")
    if env_default:
        cfg["search_default"] = env_default
    current = (cfg.get("search_default") or "").strip()
    if current in providers:
        for suffix, field in SEARCH_FIELD_MAP.items():
            val = _first_env(f"_SEARCH_PROVIDER__{suffix}", f"SEARCH_PROVIDER__{suffix}")
            if val is not None:
                providers[current][field] = val


def load_config() -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            with CONFIG_FILE.open("r", encoding="utf-8") as fh:
                stored = json.load(fh)
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict):
            # 旧版单提供方配置 search_provider —— 自动迁到 search_providers 里，键用它的 type
            legacy = stored.get("search_provider")
            if isinstance(legacy, dict) and "search_providers" not in stored:
                stored = dict(stored)
                stored["search_providers"] = {(legacy.get("type") or "tavily"): legacy}
                stored.pop("search_provider", None)
            for key, val in stored.items():
                if key == "search_providers" and isinstance(val, dict):
                    for name, prov in val.items():
                        if isinstance(prov, dict):
                            base = cfg["search_providers"].get(name, {})
                            cfg["search_providers"][name] = {**base, **prov}   # 逐来源合并
                elif key in cfg:
                    cfg[key] = val
    # 环境变量优先，便于无界面部署
    if os.environ.get("DEEPSEEK_API_KEY"):
        cfg["api_key"] = os.environ["DEEPSEEK_API_KEY"].strip()
    apply_search_env(cfg)
    return cfg


def save_config(api_key: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            with CONFIG_FILE.open("r", encoding="utf-8") as fh:
                stored = json.load(fh)
        except (OSError, ValueError):
            stored = None
        if isinstance(stored, dict):
            for key, val in stored.items():
                if key == "search_providers" and isinstance(val, dict):
                    for name, prov in val.items():
                        if isinstance(prov, dict):
                            base = cfg["search_providers"].get(name, {})
                            cfg["search_providers"][name] = {**base, **prov}
                else:
                    cfg[key] = val
    cfg["api_key"] = api_key.strip()
    tmp = CONFIG_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    tmp.replace(CONFIG_FILE)          # 原子写入，避免写坏配置
    try:
        os.chmod(CONFIG_FILE, 0o600)  # 尽力收紧权限（Windows 上为近似效果）
    except OSError:
        pass


# ---------------------------------------------------------------- 会话存储（服务端 jsonl）
#
# 会话完全由服务端维护：一个会话一个 jsonl 文件，一行一条记录，**只追加、不重写**。
# 存的是发给/收自模型的原始消息（含工具调用的 tool_use / tool_result 块），
# 下一轮把完整上下文原样回放——保真，且有利于服务端前缀缓存命中。
#
# 文件名 = MD5(会话名) + "-" + 创建时间戳 + ".jsonl"；会话名 = 首条用户消息的前 3 个字符。
# 时间戳用来防止同名（前 3 字相同）的会话互相覆盖。
# 第一行是 meta（name / created），其余是消息记录。
#
# 已知取舍（对应需求「暂不考虑多用户 / 上下文满」）：不裁剪上下文，历史一直追加。


def session_name(text: str) -> str:
    """会话名：首条用户消息的前 SESSION_NAME_CHARS 个字符。"""
    return (text or "").strip()[:SESSION_NAME_CHARS]


def session_hash(name: str) -> str:
    """会话名 → MD5（文件名前缀）。"""
    return hashlib.md5(name.encode("utf-8")).hexdigest()


def session_stem(name: str, ts: float) -> str:
    """文件名主体 = MD5(会话名) + 创建时间戳，避免同名会话互相覆盖。"""
    return f"{session_hash(name)}-{time.strftime('%Y%m%d%H%M%S', time.localtime(ts))}"


def session_path(stem: str) -> Path:
    return CHAT_DIR / (stem + ".jsonl")


def new_session(name: str, created: float | None = None) -> Path:
    """创建会话文件（写 meta 行），返回路径。

    文件名带时间戳；若该时刻已被占用（同一秒内开了同名会话），往后顺延一秒再试。
    """
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    ts = float(created if created is not None else time.time())
    for _ in range(120):
        path = session_path(session_stem(name, ts))
        if not path.exists():
            rec = {"type": "meta", "name": name, "created": int(ts)}
            path.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
            return path
        ts += 1
    # 理论上到不了这里；兜底也保证不覆盖
    path = session_path(session_stem(name, ts) + "-" + secrets.token_hex(2))
    path.write_text(json.dumps({"type": "meta", "name": name, "created": int(ts)},
                               ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def append_records(path: Path, records: list) -> None:
    """按行追加记录。"""
    if not records:
        return
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_records(path: Path) -> list:
    """读全部记录；坏行直接跳过，绝不让页面 500。"""
    out = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return []
    return out


def meta_of(path: Path) -> dict:
    for rec in read_records(path):
        if rec.get("type") == "meta":
            return rec
    return {}


def transcript(path: Path, cfg: dict | None = None) -> list:
    """回放给模型的消息：只保留 user/assistant，且 content 是块列表（原样回放）。

    用户贴图若走了识图桥，记录里会带 image_desc（模型看的文字描述，页面不显示）——
    在这里把它作为独立 text 块拼进消息，主模型就能「看懂」图，
    而不需要 DeepSeek 自己的多模态能力。

    2026-12-04 token 审计：原实现全量回放，18 条消息的会话单次请求已达
    2.7 万 token，历史占 97.5%，且随轮次线性增长（首 token 延迟跟着涨）。
    现在两处收敛：
    - `history_limit` 截断到最近 N 条，并保留首轮 user 作为话题锚；
    - 历史里的 image 块只留最新一张，更早的换文字占位——每张图每轮约
      400~800 token，模型即使看不到原图，也还有 image_desc 文字兜底。
    """
    out: list = []
    for r in read_records(path):
        if r.get("role") not in ("user", "assistant"):
            continue
        if not isinstance(r.get("content"), list):
            continue
        content = r["content"]
        desc = str(r.get("image_desc") or "").strip()
        if desc:
            content = list(content) + [{"type": "text",
                                        "text": "[用户贴的图片内容] " + desc}]
        out.append({"role": r["role"], "content": content})
    if not out:
        return out

    # ① 图片降级：只保留最新一张的 image 块
    last_img = -1
    for i, msg in enumerate(out):
        if any(isinstance(b, dict) and b.get("type") == "image"
               for b in msg["content"]):
            last_img = i
    if last_img >= 0:
        for i, msg in enumerate(out):
            if i == last_img:
                continue
            msg["content"] = [
                {"type": "text", "text": "[用户此前贴过一张图片]"}
                if isinstance(b, dict) and b.get("type") == "image" else b
                for b in msg["content"]
            ]

    # ② 历史窗口：保留首轮 user（话题锚）+ 最近 N 条
    limit = 0
    if cfg:
        try:
            limit = max(0, int(cfg.get("history_limit") or 0))
        except (TypeError, ValueError):
            limit = 0
    if limit and len(out) > limit:
        start = max(0, len(out) - limit)
        # 裁到以 user 开头，别让请求的第一条是 assistant。
        while start < len(out) - 1 and out[start]["role"] != "user":
            start += 1
        head = next((i for i, m in enumerate(out) if m["role"] == "user"), None)
        tail = out[start:]
        if head is not None and head < start:
            out = [out[head]] + tail
        else:
            out = tail
    return out


def list_sessions() -> list:
    """→ [{hash, name, path, mtime, asks}]，按最后修改时间倒序。"""
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for path in CHAT_DIR.glob("*.jsonl"):
        recs = read_records(path)
        name = next((r.get("name") for r in recs if r.get("type") == "meta"), "") or ""
        asks = sum(1 for r in recs if r.get("role") == "user")
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0
        out.append({"hash": path.stem, "name": name, "path": path, "mtime": mtime, "asks": asks})
    out.sort(key=lambda s: s["mtime"], reverse=True)
    return out


def find_session(stem: str) -> Path | None:
    """会话标识（md5-时间戳）→ 文件路径（严格校验，防目录穿越）。"""
    if not stem or not re.fullmatch(r"[a-f0-9]{32}-\d{14}", stem):
        return None
    path = CHAT_DIR / (stem + ".jsonl")
    return path if path.exists() else None


def delete_session(h: str) -> bool:
    path = find_session(h)
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except OSError:
        return False


@lru_cache(maxsize=4)
def auth_token(code: str) -> str:
    """由访问口令推导出的通行标记（放在 Cookie 里当凭证）。

    用 PBKDF2 而不是明文、也不是单次哈希：Cookie 在客户端可见，若只存 sha256(口令)，
    拿到 Cookie 的人可以离线暴力猜解。PBKDF2 把每次猜测的成本抬到约 0.1 秒，
    而结果缓存在内存里，正常请求只付一次代价。
    """
    return hashlib.pbkdf2_hmac(
        "sha256", code.encode("utf-8"), b"nokiaweb-auth-v1", 100_000
    ).hex()[:40]


def image_token(cfg: dict, ident: str) -> str:
    """图片 URL 的签名，解决「带口令时真机看不到图」。

    Opera Mini 的图片是转码服务器去抓的，**不带本站 Cookie**；`/i/` 又要鉴权，
    于是 `<img>` 收到的是口令页 HTML，屏上一个破图/色块。
    所以渲染时把 HMAC(口令, 图片 ID) 拼进 URL，让服务端认链接本身。
    未启用口令时返回空串，URL 保持原样。
    """
    secret = (cfg.get("access_code") or "").strip()
    if not secret:
        return ""
    return hmac.new(secret.encode("utf-8"), ident.encode("utf-8"),
                    hashlib.sha256).hexdigest()[:16]


def image_token_ok(cfg: dict, ident: str, token: str) -> bool:
    """校验图片 URL 上的签名；未启用口令时没有签名，直接拒绝。"""
    want = image_token(cfg, ident)
    return bool(want) and bool(token) and hmac.compare_digest(want, token)


def image_url(cfg: dict, ident: str, full: bool = False) -> str:
    """图片地址：/i/<id>[?full=1][&t=签名]。链接属性里的 & 写裸 &（Mini 不解码实体）。"""
    query = "full=1" if full else ""
    token = image_token(cfg, ident)
    if token:
        query = (query + "&" if query else "") + "t=" + token
    return f"/i/{ident}" + ("?" + query if query else "")


def build_cookie(name: str, value: str, max_age: int = COOKIE_MAX_AGE) -> str:
    """拼 Set-Cookie 头。

    同时带 Expires 和 Max-Age：老浏览器（Opera Mini 这类）对 Max-Age 支持不稳，
    Expires 是兜底。**不加 Secure** —— frp 场景常是明文 HTTP，加了 Cookie 就不会回传。
    """
    expires = formatdate(time.time() + max_age, usegmt=True)
    return (
        f"{name}={value}; Path=/; Expires={expires}; Max-Age={max_age}"
        "; HttpOnly; SameSite=Lax"
    )


def parse_cookies(header: str | None) -> dict:
    out: dict[str, str] = {}
    for item in (header or "").split(";"):
        if "=" in item:
            key, _, val = item.partition("=")
            out[key.strip()] = val.strip()
    return out


# ---------------------------------------------------------------- DeepSeek


def build_opener(proxy: str) -> urllib.request.OpenerDirector:
    """显式决定是否走代理，**不继承**任何环境变量或系统代理设置。

    必须这样做：urllib 默认会读取 HTTP_PROXY / HTTPS_PROXY 环境变量，也会读
    Windows 注册表里的系统代理。用户机器上若存在一个指向未运行的本机代理
    （典型是 Clash 的 127.0.0.1:7890），请求会直接失败于 WinError 10061
    「由于目标计算机积极拒绝，无法连接」，而报错信息完全看不出是代理造成的。
    显式构造 opener 后行为才可预测。
    """
    proxy = (proxy or "").strip()
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})     # 空字典 = 强制直连
    return urllib.request.build_opener(handler)


def safe_link_url(value: str) -> str:
    """只允许 http(s) 链接进入 href/src，挡掉 javascript: 之类。"""
    value = (value or "").strip()
    if not value or len(value) > 8192:
        return ""
    if any(ch.isspace() for ch in value) or any(ord(ch) < 32 for ch in value):
        return ""
    try:
        parsed = urlparse(value)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    return value


def valid_image_url(value: str) -> str | None:
    """校验图片链接；只接受 http/https，长度按页面预算收紧。"""
    value = (value or "").strip()
    if not value or len(value) > MAX_IMAGE_URL:
        return None
    return safe_link_url(value) or None


def image_id(url: str) -> str:
    """图片链接 → 16 位短 ID；同一链接稳定复用。"""
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def save_image_ref(url: str) -> str:
    """把链接写进 data/images/<id>.url；不下载图片本体，避免依赖与存储膨胀。"""
    ident = image_id(url)
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    path = IMAGE_DIR / (ident + ".url")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(url, encoding="utf-8")
    tmp.replace(path)
    return ident


def load_image_url(ident: str) -> str | None:
    """短 ID → 原始链接；ID 非法或文件不存在返回 None。"""
    if not IMAGE_ID_RE.fullmatch(ident or ""):
        return None
    path = IMAGE_DIR / (ident + ".url")
    try:
        url = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return valid_image_url(url)


def thumb_path(ident: str) -> Path:
    return IMAGE_DIR / (ident + ".jpg")


def load_thumb(ident: str) -> bytes | None:
    """读本地缩好的 JPEG；没有就返回 None（调用方决定要不要现缩）。"""
    if not IMAGE_ID_RE.fullmatch(ident or ""):
        return None
    try:
        return thumb_path(ident).read_bytes()
    except OSError:
        return None


def referer_of(url: str) -> str:
    """图片 URL → 同源 Referer。图床普遍校验 Referer，裸请求会被 418/403 挡掉。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme and parsed.netloc:
        return "%s://%s/" % (parsed.scheme, parsed.netloc)
    return ""


def _download_image(url: str, cfg: dict, timeout: float, referer: str) -> bytes | None:
    headers = {"User-Agent": IMAGE_UA, "Accept": "image/*,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    opener = build_opener(cfg.get("proxy") or "")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read(MAX_IMAGE_BYTES + 1)
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError):
        return None


# 缩图失败记忆：同一个坏链不要每次翻页都重试 5 秒，否则页面会一直卡。
_THUMB_FAILED: dict = {}
_THUMB_FAILED_TTL = 3600
_THUMB_FAIL_LOCK = threading.Lock()


def _thumb_recently_failed(ident: str) -> bool:
    with _THUMB_FAIL_LOCK:
        ts = _THUMB_FAILED.get(ident)
        if ts is None:
            return False
        if time.time() - ts > _THUMB_FAILED_TTL:
            _THUMB_FAILED.pop(ident, None)
            return False
        return True


def _mark_thumb_failed(ident: str) -> None:
    with _THUMB_FAIL_LOCK:
        _THUMB_FAILED[ident] = time.time()
        if len(_THUMB_FAILED) > 200:                 # 别让它无限增长
            for key, _ in sorted(_THUMB_FAILED.items(), key=lambda kv: kv[1])[:100]:
                _THUMB_FAILED.pop(key, None)


def thumb_width(cfg: dict) -> int:
    """缩略图目标宽度（页面 <img width="220">，留 20px 给边距）。"""
    try:
        return int(cfg.get("image_thumb_px") or 220)
    except (TypeError, ValueError):
        return 220


def _build_thumb(url: str, cfg: dict) -> bytes | None:
    if not imgproc.HAVE_PIL:
        return None
    try:
        timeout = float(cfg.get("image_fetch_timeout") or 5)
    except (TypeError, ValueError):
        timeout = 5.0
    width = thumb_width(cfg)
    # 先带同源 Referer（豆瓣这类图床裸请求返 418）；仍失败再裸试一次，个别站点反着来
    raw = _download_image(url, cfg, timeout, referer_of(url))
    if raw is None:
        raw = _download_image(url, cfg, max(2.0, timeout / 2), "")
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    return imgproc.shrink(raw, width=width)


def _save_thumb(ident: str, data: bytes) -> None:
    try:
        IMAGE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = thumb_path(ident).with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(thumb_path(ident))
    except OSError:
        pass                    # 落盘失败也照样把数据给这次请求，只是下次要重缩


def fetch_and_thumb(url: str, cfg: dict, ident: str) -> bytes | None:
    """下载原图 → 缩成小 JPEG → 落盘；失败返回 None（调用方退回 302 原图）。"""
    if not imgproc.HAVE_PIL:
        return None
    if _thumb_recently_failed(ident):
        return None
    data = _build_thumb(url, cfg)
    if not data:
        _mark_thumb_failed(ident)
        return None
    _save_thumb(ident, data)
    if ident in _THUMB_FAILED:
        with _THUMB_FAIL_LOCK:
            _THUMB_FAILED.pop(ident, None)
    return data


# 缩图预热：/send 里不能等图下载（会吃掉 25 秒预算），先入库返回页面，
# 后台单线程慢慢缩；用户翻页时通常已命中快路径。
_THUMB_QUEUE: "queue.Queue" = queue.Queue()
_THUMB_STARTED = False
_THUMB_LOCK = threading.Lock()


def _thumb_worker() -> None:
    while True:
        ident, url, cfg = _THUMB_QUEUE.get()
        try:
            if load_thumb(ident) is None:
                fetch_and_thumb(url, cfg, ident)
        except Exception:
            pass
        finally:
            _THUMB_QUEUE.task_done()


def start_thumb_worker() -> None:
    global _THUMB_STARTED
    with _THUMB_LOCK:
        if _THUMB_STARTED:
            return
        _THUMB_STARTED = True
    threading.Thread(target=_thumb_worker, name="thumb", daemon=True).start()


def queue_thumb(ident: str, url: str, cfg: dict) -> None:
    if not imgproc.HAVE_PIL:
        return
    if _THUMB_QUEUE.qsize() > 32:      # 积压太多说明出图网络很差，丢掉新的别无限排队
        return
    start_thumb_worker()
    _THUMB_QUEUE.put((ident, url, cfg))


def extract_images(blocks: list, limit: int = 2) -> list:
    """从官方图片搜索结果里抽 image_url。

    只有 kind 为 image_search / deep_image_search 的结果才带 image_url，
    这里不认 kind 而认字段本身：普通搜索结果没有这个字段，天然被过滤掉。
    官方明说该地址「可能不存在、不保证能访问」，所以只用于展示，取不到就退回原图。
    """
    out, seen = [], set()
    if limit <= 0:
        return out
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "web_search_tool_result":
            continue
        items = block.get("content")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            url = valid_image_url(item.get("image_url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            out.append({"url": url, "title": (item.get("title") or "").strip()[:60]})
            if len(out) >= limit:
                return out
    return out


def collect_result_images(cfg: dict, blocks: list, enabled: bool = True) -> list:
    """把搜索结果图存成短 ID 并丢进后台缩图队列，返回 [id]。

    enabled=False 对应页面上的「图：关」——官方结果里带的 image_url 也一并不收，
    保证关掉之后回答里不再冒出任何图片（用户自己贴的图识图不受影响）。
    """
    if not enabled:
        return []
    try:
        limit = int(cfg.get("image_result_max") or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        return []
    idents = []
    for item in extract_images(blocks, limit):
        try:
            ident = save_image_ref(item["url"])
        except OSError:
            continue
        idents.append(ident)
        queue_thumb(ident, item["url"], cfg)
    return idents


BING_IMAGE_URL = "https://cn.bing.com/images/search"

# Bing 中国站会把某些整句查询带进自家推荐位，返回 bcebos 上的装饰图/图标，
# 与查询毫无关系。这几个域名下的结果一律丢掉。
BAD_IMAGE_HOSTS = ("selfpage-gips.cdn.bcebos.com",)

# 文字提问配图的触发词。精确词之外还有「X图」构词兜底（见 wants_images）。
# 可用配置 image_search_keywords 覆盖。
IMAGE_INTENT_WORDS = (
    "图片", "照片", "壁纸", "头像", "插画", "海报", "表情包", "立绘", "原图",
    "搜图", "找图", "贴图", "来几张", "配图", "图集", "动图", "摄影",
    "重找", "再找", "重新找", "换一张", "再来一张",
)

# 「X图」里明显不是在要图的词：先整词涂掉，再看句子里还剩不剩「图」。
# 这样「宣传图」「泳装图」「风景图」都算要图，而「地图」「图书」「示意图」不算。
_NON_IMAGE_COMPOUNDS = (
    "地图", "图书", "图表", "图纸", "图例", "图案", "图鉴",
    "示意图", "流程图", "思维导图", "关系图", "拓扑图", "结构图",
    "架构图", "剖面图", "平面图", "折线图", "柱状图", "饼图", "甘特图",
)

# 否定指令：「别贴图」「不是别乱贴图」「不用配图」。
# 只看否定词之后 6 个字内有没有图意图词，不做长距离语义判断。
_NEGATE_WORDS = ("别", "不要", "不用", "甭", "停止", "关掉", "关了", "不想", "不是")
_NEGATE_IMAGE = ("贴图", "配图", "搜图", "找图", "图片", "照片", "壁纸", "插图", "图")


def _negates_images(text: str) -> bool:
    """是不是在拒绝配图。**必须先于 wants_images 判定**。

    「别贴图」曾经命中「贴图」触发词，结果用户越说别贴、系统贴得越起劲。
    """
    for neg in _NEGATE_WORDS:
        start = text.find(neg)
        while start >= 0:
            tail = text[start + len(neg): start + len(neg) + 6]
            if any(w in tail for w in _NEGATE_IMAGE):
                return True
            start = text.find(neg, start + 1)
    return False


def _compound_image_hit(text: str) -> bool:
    """含「图」就算要图，除非那个「图」属于地图/图书/示意图这类词。"""
    stripped = text or ""
    for bad in _NON_IMAGE_COMPOUNDS:
        stripped = stripped.replace(bad, "")
    return "图" in stripped


def _intent_words(cfg: dict) -> list:
    """内置词表 + 配置词表取并集。

    配置里的 image_search_keywords 是**追加**，不是覆盖：曾经因为它覆盖了内置表，
    新加的「重找」「立绘」在用户配置存在时全部失效（排查了半天）。
    """
    words = list(IMAGE_INTENT_WORDS)
    extra = cfg.get("image_search_keywords")
    if isinstance(extra, list):
        words += [w for w in extra if isinstance(w, str) and w]
    return words


def wants_images(cfg: dict, text: str) -> bool:
    """问句是不是在要图。否定优先，其次精确词，最后「X图」构词。"""
    text = text or ""
    if not text or _negates_images(text):
        return False
    if any(w in text for w in _intent_words(cfg)):
        return True
    return _compound_image_hit(text)


# 口语填充词：整句丢给 Bing 会被带到推荐位（实测「来几张柴犬的图片」返回的是
# bcebos 上的装饰图，只有「柴犬」才返回真狗图）。动作词也要清，
# 否则「重新找图」「换一个地方搜」会各自变成「重新」「能 就行」，搜回完全无关的图。
_FILLER_WORDS = (
    "换一个地方搜", "换一个地方", "换地方", "换个地方", "换个",
    "能贴图就行", "贴图就行", "就行",
    "贴在回复里", "贴在回复", "贴到回复", "放回复里", "塞进回复",
    "贴出来", "发出来", "贴上来", "发给我",
    "重新找", "再找", "重新搜", "再搜", "重找", "重新", "重来",
    "来几张", "来一张", "再来一张", "换一张", "给我", "帮我", "麻烦", "请",
    "想看看", "想看", "看看", "找一下", "找找", "搜一下", "搜索一下", "搜索",
    "一些", "几张", "一张", "一下",
)

# 清洗后可能剩下的孤立单字（只在被空格隔开时删，不会碰词内的字）
_SOLO_STOP = {"找", "贴", "搜", "看", "要", "给", "来", "弄", "发", "上", "换",
              "张", "的", "一", "些", "几", "吧", "呢", "啊", "能", "就", "行",
              "重", "新", "地", "方", "个", "别", "不", "图"}
# 代词/否定/语气字全集：查询清洗后整句只由这些字组成 = 没有实体，别拿去搜
_PRONOUN_CHARS = set("你我他她它没点这那是就都也再还又很真有吗呢吧啊呗啦么啥什")


def _clean_query(cfg: dict, text: str) -> str:
    """把一句口语压成搜索关键词（不判断有效性）。"""
    words = _intent_words(cfg)
    query = text or ""
    for word in sorted([w for w in words if isinstance(w, str) and w],
                       key=len, reverse=True):
        query = query.replace(word, " ")
    for word in _FILLER_WORDS:
        query = query.replace(word, " ")
    query = re.sub(r"[\s，。！？、,.!?~～:：;；\"'“”‘’()（）]+", " ", query)
    query = " ".join(p for p in query.split() if p not in _SOLO_STOP)
    query = query.strip(" 的")
    query = re.sub(r"\s+", " ", query).strip()
    return query[:60]


def _query_valid(query: str) -> bool:
    """清洗结果能不能拿去搜。单字可以（「猫」「狗」是真查询），
    只有停用单字（重/别/能）、纯数字、空串不算。
    另外：整句全是代词/否定/语气字（「你没有」「那是啥」）也不算——
    实测这种残句拿去搜完全无关（「你没有贴图」→ 搜「你没有」）。"""
    if not query:
        return False
    if query in _SOLO_STOP or query.isdigit():
        return False
    if all(ch in _PRONOUN_CHARS for ch in query):
        return False
    return True


def _text_of(rec: dict) -> str:
    """取一条消息里的纯文本（块列表或字符串都吃）。"""
    content = rec.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return extract_text(content)
    return ""


def image_query(cfg: dict, text: str, history: list | None = None) -> str:
    """压成图片搜索关键词；本轮没有实体就**回退到历史里最近一具体实体**。

    「重新找图」「换一个地方搜」本来不含任何实体，清洗后只剩动作残留，
    直接拿去搜会返回完全无关的图（实测搜「重新」回来的是吉他价格图）。
    这类延续性指令，真正的搜索对象在上一轮，所以往回找。
    找不到有效实体就返回空串——**宁可这一轮不配图，也不贴错图**。
    """
    query = _clean_query(cfg, text)
    if _query_valid(query):
        return query
    for rec in reversed(history or []):
        if not isinstance(rec, dict) or rec.get("role") != "user":
            continue
        cand = _clean_query(cfg, _text_of(rec))
        if _query_valid(cand):
            return cand
    return ""


# —— 查询理解层：语言模型只把口语改写成「通用搜索引擎的检索词」——
# 2026-12-04 重写：原先还让模型产 rubric、再让视觉模型按 rubric 打分，
# 两个模型互相认证——搜索源没命中时照样能把壁纸站图打出 10 分，且耗时 42 秒。
# 现在模型只负责「改写检索词」这一件它擅长的事；图对不对由搜索源与机械过滤决定。
_PLAN_CACHE: dict = {}
_PLAN_TTL = 3600
_PLAN_LOCK = threading.Lock()
# 2026-12-04 二次修复：只把当前一句交给模型时，「再换一张」会被直译成
# "another different image"，实体全丢；缓存 key 只有 text 还会跨会话串味。
# 参考 ReCQR / LLM4CS：首轮锚定 + 窗口化历史 + 先改写后检索，改写层独立可评估。
_PLAN_PROMPT = """把用户的图片请求改写成图搜检索词，只输出 JSON（无代码块、无解释）：
{"entity":"核心实体，保留原文作品/角色名，不翻译","web_query":"英文主检索词，≤12 词，含全部限定词","web_queries":["主词","换个措辞","中文原词"],"acg":false,"booru_tags":""}

历史锚点（延续请求必须沿用）：「%s」；最近对话：「%s」
规则：
- 「再换一张/换一个/同款」这类延续请求本身没有实体：entity 用锚点实体、只改角度，
  禁止把动作词译成 another different image 这类泛词。
- entity 不能为空；web_queries 2~3 条且每条都含实体；web_query 保留机型/颜色/场景/作品名等限定词。
- acg 仅在找动漫/游戏角色、插画、立绘时为 true；照片/实物/动物/景点为 false，且 booru_tags 留空。

当前请求：「%s」"""

_GENERIC_QUERIES = (
    "another different image", "another image", "different image",
    "more images", "other images", "new image", "some pictures",
)


def _entity_tokens(value: str) -> set:
    """实体串里抽可比较片段：中文串（含单字）/ 英数串，去掉停用字。

    必须允许「歼20」这类中文+数字混合实体——只认 >=2 字中文会把
    model 返回的「歼20」抽成空集，明明保留了实体却被闸门误杀。
    """
    tokens = re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9][A-Za-z0-9_-]*",
                        (value or "").lower())
    return {t for t in tokens if t not in _SOLO_STOP}


def _anchor_kept(entity: str, anchor: str) -> bool:
    """模型给的实体必须和历史锚点有交集——丢实体的改写一律作废。"""
    have, got = _entity_tokens(anchor), _entity_tokens(entity)
    if not have or not got:
        return False
    if have & got:
        return True
    return any((a in b or b in a) and min(len(a), len(b)) >= 2
               for a in have for b in got)


def _plan_fallback(cfg: dict, text: str, history: list | None) -> dict:
    """模型不可用 / 改写丢实体时的兜底：老正则查询（含历史回退）。"""
    q = image_query(cfg, text, history)
    return {"web_query": q, "web_queries": [q] if q else [], "entity": q,
            "acg": False, "booru_tags": "", "query": q, "fallback": True}


def image_plan(cfg: dict, text: str, history: list | None = None) -> dict:
    """一次模型调用产出检索计划；历史锚点进 prompt，丢实体的改写一律作废。

    返回 dict：entity / web_query / web_queries / acg / booru_tags / query / fallback。
    query 是含历史回退的清洗串，与 text 一起组成缓存键——同句不同实体不串味。
    """
    text = (text or "").strip()
    anchor = image_query(cfg, text, history)   # 本轮无实体时已回退到历史
    if not text or not anchor:
        return _plan_fallback(cfg, text, history)
    recent: list = []
    for rec in reversed(history or []):
        if isinstance(rec, dict) and rec.get("role") == "user":
            t = _text_of(rec).strip()
            if t and t not in recent:
                recent.append(t[:80])
        if len(recent) >= 2:
            break
    context = " | ".join(recent) or "无"
    key = (anchor, text)
    now = time.time()
    with _PLAN_LOCK:
        hit = _PLAN_CACHE.get(key)
        if hit and now - hit[1] < _PLAN_TTL:
            return hit[0]
    try:
        blocks, err = post_messages(dict(cfg, timeout=8, max_tokens=420), {
            "model": cfg.get("model"),
            "max_tokens": 240,
            "thinking": {"type": "disabled"},
            "messages": [{"role": "user", "content":
                          _PLAN_PROMPT % (anchor[:80], context, text[:200])}],
        }, label="plan")
        if err or not blocks:
            raise RuntimeError(str(err or "空回答"))
        answer = "".join(b.get("text", "") for b in blocks
                         if isinstance(b, dict) and b.get("type") == "text")
        data = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "",
                                 answer.strip(), flags=re.I))
        if not isinstance(data, dict):
            raise ValueError("计划不是对象")
        wq = str(data.get("web_query") or "").strip()[:180]
        entity = str(data.get("entity") or "").strip()[:120]
        if not wq:
            raise ValueError("web_query 为空")
        if (not _anchor_kept(entity, anchor)
                or any(g in wq.lower() for g in _GENERIC_QUERIES)):
            raise ValueError("改写丢了实体：entity=%r query=%r"
                             % (entity[:30], wq[:40]))
        queries = [wq]
        for q in (data.get("web_queries") or []):
            q = str(q or "").strip()[:180]
            if q and q not in queries:
                queries.append(q)
        if anchor not in queries:
            queries.append(anchor)              # 中文原词兜底，保证原词源命中
        acg = bool(data.get("acg"))
        tags = str(data.get("booru_tags") or "").strip()[:180] if acg else ""
        plan = {"web_query": wq, "web_queries": queries[:3], "entity": entity,
                "acg": acg, "booru_tags": tags,
                "query": anchor, "fallback": False}
    except Exception as exc:                    # noqa: BLE001 计划失败不影响配图主流程
        print("[配图] 查询理解失败/丢实体，退回关键词清洗：%s" % str(exc)[:90],
              flush=True)
        plan = _plan_fallback(cfg, text, history)
    with _PLAN_LOCK:
        _PLAN_CACHE[key] = (plan, now)
        if len(_PLAN_CACHE) > 400:
            for old in sorted(_PLAN_CACHE.items(), key=lambda kv: kv[1][1])[:200]:
                _PLAN_CACHE.pop(old[0], None)
    return plan


# —— Safebooru 动漫图源（免费、标签制；动漫角色立绘的命中率远高于 og/Bing）——
_BOORU_TAG_CACHE: dict = {}
_BOORU_TAG_TTL = 3600
_BOORU_TAG_LOCK = threading.Lock()


def _booru_tags_for_query(cfg: dict, query: str) -> str:
    """中文图片描述 → safebooru 英文标签串；按查询缓存 1 小时。

    用主模型做一次纯文本翻译（几十 token，与配图质检同一个已付费链路）。
    翻译失败返回空串——booru 源是加分项，绝不能拖垮主链路。
    """
    query = (query or "").strip()
    if not query:
        return ""
    now = time.time()
    with _BOORU_TAG_LOCK:
        hit = _BOORU_TAG_CACHE.get(query)
        if hit and now - hit[1] < _BOORU_TAG_TTL:
            return hit[0]
    prompt = ("把下面的中文图片描述翻译成 safebooru 图站可用的英文标签组合。"
              "每行一个组合，2~4 个标签、空格分隔；第一行是你最有把握的组合，"
              "后面几行给出角色名/IP 的常见拼写变体（罗马音、英文名都试试）。"
              "角色名用「角色名_(作品名)」格式，只输出标签行，不要任何解释。"
              "中文描述：「%s」" % query)
    try:
        blocks, err = post_messages(dict(cfg, timeout=8), {
            "model": cfg.get("model"),
            "max_tokens": 120,
            "thinking": {"type": "disabled"},
            "messages": [{"role": "user", "content": prompt}],
        }, label="booru")
        text = "".join(b.get("text", "") for b in blocks or []
                       if isinstance(b, dict) and b.get("type") == "text")
    except Exception:                           # noqa: BLE001
        return ""
    if err or not (text or "").strip():
        return ""
    # 逐行解析并验证：只保留 safebooru 标签索引里真实存在的 token
    op = build_opener(cfg.get("proxy") or "")
    resolved: list = []                         # [组合字符串]，已验证存在
    seen_tokens: set = set()
    for line in text.lower().splitlines():
        toks = re.findall(r"[a-z0-9_]+(?:\([^)]*\))?", line.strip())
        toks = [t.replace("（", "(").replace("）", ")") for t in toks]
        if not toks:
            continue
        good = [t for t in toks
                if t not in seen_tokens and _safebooru_tag_exists(op, t)]
        if not good:
            continue
        seen_tokens.update(good)
        resolved.append(" ".join(good))
    if not resolved:
        return ""
    tags = "\n".join(resolved)
    with _BOORU_TAG_LOCK:
        _BOORU_TAG_CACHE[query] = (tags, now)
    return tags


def _safebooru_tag_exists(op, tag: str) -> bool:
    """标签在 safebooru 的标签索引里存在且有帖子吗？失败视为存在不了。"""
    url = ("https://safebooru.org/index.php?page=dapi&s=tag&q=index"
           "&name=%s&limit=1" % urllib.parse.quote(tag))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        xml = op.open(req, timeout=5).read().decode("utf-8", "replace")
        m = re.search(r'<tag[^>]*?count="([1-9]\d*)"', xml)
        return bool(m)
    except Exception:                           # noqa: BLE001
        return False


def safebooru_candidates(cfg: dict, query: str, limit: int) -> list:
    """safebooru 标签检索，返回 [{"url","title"}]；失败返回空列表。

    精确标签组合查不到就退回第一个（IP 级）标签——角色标签可能没人建，
    IP 级结果交给配图质检挑出真正符合描述的那张。
    """
    # 查询理解层已给出标签时直接用（但下面仍逐 token 验证存在）；
    # 否则退回老的「中文描述 → LLM 翻译」路径。
    tags = str(cfg.get("_booru_tags_override") or "").strip() \
        or _booru_tags_for_query(cfg, query)
    if not tags:
        return []
    op = build_opener(cfg.get("proxy") or "")
    lines = [l.strip() for l in tags.split("\n") if l.strip()]
    parts = tags.replace("\n", " ").split()
    # 依次尝试：已验证的组合行 → 各单标签（IP 级标签几乎必有图，挑对的那张
    # 是质检的活）
    combos = lines + parts
    for attempt in combos:
        if not attempt:
            continue
        url = ("https://safebooru.org/index.php?page=dapi&s=post&q=index"
               "&tags=%s&limit=%d" % (urllib.parse.quote(attempt),
                                      max(4, int(limit or 4) + 2)))
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            xml = op.open(req, timeout=6).read().decode("utf-8", "replace")
        except Exception:                       # noqa: BLE001 图站抖动不拖垮主链路
            continue
        out: list = []
        for pm in re.finditer(r'<post[^>]*?/>', xml):
            tag = pm.group(0)
            ident = re.search(r' id="(\d+)"', tag)
            furl = re.search(r' sample_url="([^"]+)"', tag) or \
                re.search(r' file_url="([^"]+)"', tag)
            if not ident or not furl:
                continue
            u = furl.group(1)
            if u.startswith("//"):
                u = "https:" + u
            elif not u.startswith("http"):
                u = "https://safebooru.org/images/" + u
            out.append({"url": u, "title": attempt})
            if len(out) >= max(4, int(limit or 4)):
                break
        if out:
            return out
    return []


def ddgs_image_search(cfg: dict, query: str, limit: int,
                      exclude: set | None = None) -> list:
    """免费图搜主源：ddgs（原 duckduckgo_search）的 images()。

    可选依赖：未安装 ddgs 时返回空列表，由 og/Bing 兜底（不拖垮服务）。
    实测本机 0.8 秒返回 8 张相关图，远快于自抓 Bing 页面（6 秒 + 大量 403）。
    返回 [{"url","title","data"}]；ddgs 自带缩略图，但功能机需要服务端缩原图，
    所以这里只交 URL，由 _download_image 取字节再缩。
    """
    if not query:
        return []
    try:
        from ddgs import DDGS                   # 可选依赖，缺失直接降级
    except ImportError:
        print("[配图] ddgs 未安装，跳过免费图搜源", flush=True)
        return []
    excl = exclude or ()
    # 后端必须显式指定：本机 DuckDuckGo 直连必超时，auto 会并发两引擎、
    # 任一失败整单抛错，等于每次先白赔 5 秒。bing 后端实测 0.6~0.9 秒稳定。
    backend = str(cfg.get("image_ddgs_backend") or "bing").strip().lower() or "bing"
    try:
        timeout = max(1.0, float(cfg.get("image_ddgs_timeout") or 4))
    except (TypeError, ValueError):
        timeout = 4.0
    proxy = (cfg.get("proxy") or "").strip() or None
    out: list = []
    try:
        with DDGS(proxy=proxy, timeout=timeout) as ddgs:
            for r in ddgs.images(query, max_results=max(limit * 2, 8),
                                 backend=backend):
                u = valid_image_url(str(r.get("image") or ""))
                if not u or u in excl:
                    continue
                out.append({"url": u, "title": str(r.get("title") or "")[:80],
                            "width": r.get("width") or 0,
                            "height": r.get("height") or 0})
                if len(out) >= limit:
                    break
    except Exception as exc:                    # noqa: BLE001 图搜失败静默降级
        print("[配图] ddgs 图搜异常（backend=%s）：%s: %s"
              % (backend, type(exc).__name__, str(exc)[:70]), flush=True)
    return out


# —— 可选图搜 API：Parallel Images（官方文档 2026-11-16 上线）——
# POST https://api.parallel.ai/v1/images/search，x-api-key 鉴权；
# search_queries 最多 3 条短关键词，objective 用自然语言描述画面消歧，
# mode=fast 约 1 秒 / $1 每千次，advanced 约 3 秒 / $5 每千次。
# 没配 provider/key 时整段跳过，不消耗额度也不影响免费图源。
PARALLEL_IMAGE_URL = "https://api.parallel.ai/v1/images/search"


def parallel_image_search(cfg: dict, queries: list, objective: str,
                          limit: int, exclude: set | None = None) -> list:
    api_cfg = cfg.get("image_search_api") or {}
    if str(api_cfg.get("provider") or "").strip().lower() != "parallel":
        return []
    key = str(api_cfg.get("api_key") or "").strip()
    if not key:
        return []
    qs = [str(q or "").strip()[:200] for q in (queries or [])]
    qs = [q for q in qs if q][:3]
    if not qs:
        return []
    try:
        timeout = max(1.0, float(api_cfg.get("timeout") or 5))
        max_results = max(1, min(20, int(api_cfg.get("max_results") or limit or 10)))
    except (TypeError, ValueError):
        timeout, max_results = 5.0, 10
    payload = {
        "search_queries": qs,
        "objective": (objective or "")[:5000],
        "mode": str(api_cfg.get("mode") or "fast"),
        "advanced_settings": {"max_results": max_results},
    }
    req = urllib.request.Request(
        PARALLEL_IMAGE_URL, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-api-key": key},
        method="POST")
    try:
        with build_opener(str(cfg.get("proxy") or "")).open(
                req, timeout=timeout) as resp:
            body = json.loads(resp.read(1024 * 1024).decode("utf-8", "replace"))
    except Exception as exc:                    # noqa: BLE001 付费源失败不能拖垮配图
        print("[配图] Parallel 图搜异常：%s: %s"
              % (type(exc).__name__, str(exc)[:70]), flush=True)
        return []
    out: list = []
    for r in (body.get("results") or []):
        if not isinstance(r, dict):
            continue
        url = str(r.get("image_url") or "").strip()
        if not url or url in (exclude or ()):
            continue
        out.append({"url": url, "title": str(r.get("title") or "")[:120],
                    "source": str(r.get("source_page_url") or ""),
                    "width": r.get("width"), "height": r.get("height")})
    return out[:limit]


def _rrf_merge(*streams: list) -> list:
    """Reciprocal Rank Fusion：多路结果按各自排名融合，同一 URL 累加分数。"""
    scores: dict = {}
    items: dict = {}
    for stream in streams:
        for rank, item in enumerate(stream or []):
            url = item.get("url") if isinstance(item, dict) else None
            if not url:
                continue
            scores[url] = scores.get(url, 0.0) + 1.0 / (60.0 + rank + 1)
            items.setdefault(url, item)
    return sorted(items.values(),
                  key=lambda it: -scores.get(it.get("url"), 0.0))


def bing_image_search(cfg: dict, query: str, limit: int,
                      history: list | None = None,
                      exclude: set | None = None) -> list:
    """抓 Bing 图片搜索结果，返回 [{"url","title"}]，最多 limit 条。

    exclude：上一轮质检淘汰过的 URL，重搜时跳过（同一查询 Bing 结果几乎不变，
    不排除会原样捞回同一批，白跑一轮）。

    为什么不用官方：官方图片搜索必须「用户消息带图」且 queries 恒为空数组，
    纯文字驱动不了；独立 Search API 文档明说「暂不支持图片搜索」。
    所以这里退一步用 Bing 的图片搜索页（无需 Key），**解析失败一律返回空**，
    不让配图失败影响文字回答。
    """
    if limit <= 0:
        return []
    # 既是主链路（image_search=bing）也是官方链路失败后的退路，
    # 所以 "official" 也必须放行；只有 "off" 才真不搜。
    if str(cfg.get("image_search") or "off").strip().lower() not in ("bing", "official"):
        return []
    query = image_query(cfg, query, history).strip()
    if not query:
        return []
    try:
        timeout = float(cfg.get("image_search_timeout") or 6)
    except (TypeError, ValueError):
        timeout = 6.0
    url = f"{BING_IMAGE_URL}?q={quote(query[:200])}&first=1&count=35"
    req = urllib.request.Request(url, headers={
        "User-Agent": IMAGE_UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    # Bing 会偶发返回不含 murl 的空壳页（实测同一查询重试即有结果），
    # 所以取不到就再取一次；两次都没有才算真的没有。
    page = ""
    for attempt in range(2):
        try:
            with build_opener(cfg.get("proxy") or "").open(req, timeout=timeout) as resp:
                page = resp.read(MAX_BING_BYTES).decode("utf-8", "replace")
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError):
            page = ""
        if "murl&quot;" in page or '"murl"' in page:
            break
        if attempt == 0:
            print("[配图] Bing 返回空壳页，重试一次（查询：%s）" % query[:30], flush=True)
    if not page:
        return []
    # 图片直链在页面里的 m 属性中，形如 murl&quot;:&quot;https://...&quot;
    raws = re.findall(r"murl&quot;:&quot;(.*?)&quot;", page)
    if not raws:
        raws = re.findall(r'"murl":"(.*?)"', page)
    out, seen = [], set()
    excl = {e for e in (exclude or ()) if e}
    for raw in raws:
        cand = html.unescape(raw).replace("\\/", "/").strip()
        link = valid_image_url(cand)
        if not link or link in seen or link in excl \
                or any(bad in link for bad in BAD_IMAGE_HOSTS):
            continue
        seen.add(link)
        out.append({"url": link, "title": query[:40]})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 官方检索 → 来源页 og:image

OG_SEARCH_SYSTEM = "你只负责网页检索，不要展开回答，用一句话确认检索完成。"

# og:image 的写法很杂：property/name 都有，属性顺序不固定，还有 image_src 的老写法。
# 逐条正则比引 HTMLParser 省事，抓错了最坏结果也只是抽不到图（有尺寸校验兜底）。
_OG_META_PATTERNS = (
    r'<meta[^>]+(?:property|name)\s*=\s*["\']og:image(?::url|:secure_url)?["\'][^>]*?'
    r'content\s*=\s*["\']([^"\']+)["\']',
    r'<meta[^>]+content\s*=\s*["\']([^"\']+)["\'][^>]*?'
    r'(?:property|name)\s*=\s*["\']og:image(?::url|:secure_url)?["\']',
    r'<meta[^>]+(?:property|name)\s*=\s*["\']twitter:image(?::src)?["\'][^>]*?'
    r'content\s*=\s*["\']([^"\']+)["\']',
    r'<meta[^>]+content\s*=\s*["\']([^"\']+)["\'][^>]*?'
    r'(?:property|name)\s*=\s*["\']twitter:image(?::src)?["\']',
    r'<link[^>]+rel\s*=\s*["\']image_src["\'][^>]*?href\s*=\s*["\']([^"\']+)["\']',
)

# 站点图标 / 占位图 / 二维码：都是合法图片，但和查询内容无关。
# 实测 bilibili 个人空间页的 og:image 是 //www.bilibili.com/favicon.ico；
# 科普中国的正文图里混着 code_wx.jpg（公众号二维码），还排在正文图前面。
_OG_JUNK_PARTS = ("favicon", "sprite", "placeholder", "spacer", "blank.",
                  "/logo", "logo.", "avatar", "default-", "loading.", "1x1",
                  "barcode", "erweima", "gongzhonghao", "code_wx", "code_wb", "wx_code")

# 二维码名字五花八门（qr-wechat.jpg / qrcode.png / ewm_01.jpg / gzh.png），
# 用分隔符界定 "qr" 这个词，避免把 square/faq 之类误杀。
_OG_QR_RE = re.compile(
    r"(?:^|[/_.\-])qr(?:[/_.\-]|$)|qrcode|erweima|gongzhonghao|code_w[xb]|wx_code|"
    r"(?:^|[/_.\-])ewm(?:[/_.\-]|$)", re.I)


def og_source_available(cfg: dict, source: str = "") -> bool:
    """能不能用官方服务端搜索跑配图这一步。

    只有官方来源有 deepseek_web_search；tavily/exa 走的是客户端工具循环，
    没有「一次检索拿一堆结果页」的能力，直接让上层退回 Bing。
    """
    active = resolve_source(cfg, source)
    sp = (cfg.get("search_providers") or {}).get(active) or {}
    return provider_type(sp, active) == "deepseek"


def _og_budget(cfg: dict) -> float:
    try:
        return max(2.0, float(cfg.get("image_og_timeout") or 8))
    except (TypeError, ValueError):
        return 8.0


def _og_junk(url: str) -> bool:
    low = (url or "").lower().split("?")[0]
    if low.endswith((".ico", ".svg", ".gif")):
        return True
    if _OG_QR_RE.search(low):
        return True
    return any(part in low for part in _OG_JUNK_PARTS)


# —— 确定性配图过滤（2026-12-04 取代视觉打分）——
# 视觉模型按语言模型给的 rubric 打分 = 两个模型互相认证：搜索源根本没命中时，
# 壁纸/攻略图照样打 10 分（实测《星塔旅人》请求贴出 wallpapersafari 的壁纸，
# 还花 42.8 秒）。现在只做机械、可复现的判断：黑名单站点 / 过小尺寸 /
# 图标二维码 / URL 去重。图对不对交给搜索源的相关度排序，不再自我认证。
_IMAGE_BLOCKED_HOSTS = (
    "wallpapersafari.com",   # 壁纸农场：标题党，图片与查询常无关
    "wallpaperaccess.com",   # 壁纸站：实测搜「cyberpunk city」返回的全是宽幅壁纸
    "wallpapercave.com",
    "hdqwalls.com",
    "peakpx.com",
    "alphacoders.com",
    "wallpaperengine.space",
    "9game.cn",              # 九游：技能数值表冒充角色立绘（2026-11-29 实测）
    "gamersky.com",          # 攻略站：图多为教程截图
    "ali213.net",
)
# 注意：**不拉黑水印图库**（699pic / freepik / dreamstime / pngtree 等）。
# 「雪地里的柴犬」这类通用查询，bing 返回的前 8 张几乎全来自这些站，
# 拉黑后直接 0 图；220px 下带水印远好过没有图。

def _relevance_rank(items: list, *keywords: str) -> list:
    """机械相关性排序：标题/来源命中检索词的候选提前，其余保持原序。

    纯字符串匹配，不调模型、不引入视觉质检——2026-12-04 已证明视觉打分
    会让壁纸图互相认证出 10 分。这里只回答「标题里有没有出现要找的词」。
    中文实体配英文标题时命中数为 0，此时稳定排序 → 等价于原顺序。
    """
    tokens: set = set()
    for kw in keywords:
        tokens |= _entity_tokens(kw)
    if not tokens or not items:
        return items
    def hits(item: dict) -> int:
        blob = ("%s %s" % (item.get("title") or "",
                           item.get("source") or "")).lower()
        return sum(1 for t in tokens if len(t) >= 2 and t in blob)
    return [it for _, it in sorted(enumerate(items),
                                   key=lambda p: (-hits(p[1]), p[0]))]


def _image_junk(item: dict, cfg: dict | None = None) -> bool:
    """机械判断这张候选图是否该丢：黑名单域名 / 图标二维码 / 尺寸过小。"""
    url = str(item.get("url") or "")
    if not url or _og_junk(url):
        return True
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return True
    blocked = set(_IMAGE_BLOCKED_HOSTS)
    for h in ((cfg or {}).get("image_blocked_hosts") or ()):
        if str(h).strip():
            blocked.add(str(h).strip().lower())
    if any(host == b or host.endswith("." + b) for b in blocked):
        return True
    # 图搜源给了尺寸时，过小的基本是缩略图/头像/装饰图
    try:
        w = int(item.get("width") or 0)
        h = int(item.get("height") or 0)
        if w and h and (w < 200 or h < 140):
            return True
    except (TypeError, ValueError):
        pass
    return False


def deterministic_filter(items: list, cfg: dict | None = None,
                         exclude: set | None = None, limit: int = 2) -> list:
    """通用搜索引擎结果的确定性过滤：保序去重 + 机械黑名单，不做模型判定。"""
    excl = exclude or ()
    seen, out = set(), []
    for it in items or []:
        url = str(it.get("url") or "")
        if not url or url in seen or url in excl:
            continue
        seen.add(url)
        if _image_junk(it, cfg):
            continue
        out.append(it)
        if len(out) >= limit:
            break
    return out


def _og_has_results(blocks: list | None) -> bool:
    """这批块里到底有没有搜索结果（有才算这次检索真的跑了）。"""
    for block in blocks or []:
        if isinstance(block, dict) and block.get("type") == "web_search_tool_result":
            if isinstance(block.get("content"), list) and block["content"]:
                return True
    return False


def official_search_pages(cfg: dict, query: str, pages: int = 6,
                          timeout: float = 8.0) -> list:
    """官方服务端搜索**只跑检索**，返回按相关度排序的来源页列表。

    实测（2026-11-29）：一次请求就能拿回 5 + 15 条 web_search_result，
    每条带 url/title/snippet —— 比 citations 全得多（后者只覆盖模型真正引用到的页）。
    这里只要 URL，模型说了什么一概不看。
    """
    if not query:
        return []
    payload = {
        "model": cfg["model"],
        "max_tokens": 300,           # 只为拿到工具结果，不要长回答
        "thinking": {"type": "disabled"},
        "system": OG_SEARCH_SYSTEM,
        "messages": [{"role": "user",
                      "content": [{"type": "text", "text": "请搜索：" + query}]}],
        "tools": official_tool_definitions(),
    }
    blocks, err = post_messages(dict(cfg, timeout=timeout), payload,
                                label="og-search")
    # 偶发：这一次模型没调搜索工具（同一条查询两次返回的结果差别很大）。
    # 补一次，但把超时压到 4 秒，别把后面的抓页时间挤没了。
    if err or not _og_has_results(blocks):
        blocks, err = post_messages(dict(cfg, timeout=min(4.0, timeout)), payload,
                                    label="og-retry")
    if err or not blocks:
        return []

    items, seen = [], set()
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "web_search_tool_result":
            continue
        content = block.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            url = safe_link_url(item.get("url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            items.append({
                "url": url,
                "title": (item.get("title") or "").strip()[:120],
                "snippet": (item.get("snippet") or "").strip()[:200],
            })
    if not items:
        return []

    # 相关度：标题/摘要命中查询词越多越靠前。官方的顺序本身就不错，
    # 这里只做轻量加权，同分保持原有先后（sort 是稳定的）。
    tokens = [t for t in re.split(r"\s+", query) if len(t) >= 2]

    def weight(item: dict) -> int:
        hay = (item["title"] + " " + item["snippet"]).lower()
        return -sum(3 for t in tokens if t.lower() in hay)

    usable = [it for it in items if not _og_skipped(it["url"])]
    items = usable or items          # 全被跳过时宁可按原样试，也别一张都不试
    items.sort(key=weight)
    return items[:max(1, pages)]


def _decode_body(raw: bytes, encoding: str = "") -> bytes:
    """解 gzip / deflate 响应体。

    2026-12-05 实测：不少来源页会无视 Accept-Encoding 直接压（bobopic 返回
    gzip 流），旧实现把压缩字节当 HTML 解，og:image 永远抽不出来。
    """
    if not raw:
        return raw
    low = (encoding or "").lower()
    try:
        if raw[:2] == b"\x1f\x8b" or "gzip" in low:
            return gzip.decompress(raw)
        if "deflate" in low:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
    except (OSError, EOFError, zlib.error):
        return raw
    return raw


def _page_fetch(url: str, cfg: dict, timeout: float) -> str:
    """抓来源页 HTML（只要 <head> 里的 meta，读满 MAX_PAGE_BYTES 就停）。"""
    headers = {
        "User-Agent": IMAGE_UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.7,en;q=0.6",
    }
    referer = referer_of(url)
    if referer and referer.rstrip("/") != "%s://%s" % (urlparse(url).scheme, urlparse(url).netloc):
        headers["Referer"] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with build_opener(cfg.get("proxy") or "").open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_PAGE_BYTES)
            enc = resp.headers.get("Content-Encoding") or ""
        return _decode_body(raw, enc).decode("utf-8", "replace")
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError):
        return ""


def _og_meta_image(page: str) -> str:
    """从页面里抽出 og:image（含 twitter:image / image_src 两种等价写法）。"""
    if not page:
        return ""
    for pattern in _OG_META_PATTERNS:
        m = re.search(pattern, page, re.I)
        if m:
            return html.unescape(m.group(1)).strip()
    return ""


_PIXIV_CDN_HOSTS = ("i.pximg.net", "i.pixiv.cat", "i-pximg.pixiv.re", "pixiv.cat")
_PIXIV_ORIG_RE = re.compile(r"/img-original/img/(.+?)_p(\d+)\.(?:png|jpg|jpeg|gif)$", re.I)


def _pixiv_mirror(url: str) -> str:
    """pixiv 图床换到本机可达的镜像，并把原图路径压成 540px master。

    2026-12-05 实测（本机网络）：
      i.pximg.net（官方 CDN）12 秒超时、www.pixiv.net 12 秒超时、
      i.pixiv.cat 24 秒超时；**i.pixiv.re 200 / 52KB / 4.2 秒可用**。
    通用搜索命中的来源页（pttcomics 等）og:image 正指向被墙的那些域名，
    这正是旧逻辑「ACG 的来源页 og 恒 0 命中」的真正原因。
    原图常 3~10MB，功能机端只要 540px，顺带省流量。
    """
    u = (url or "").strip()
    if not u:
        return u
    host = urlparse(u).netloc.lower().split(":")[0]
    if host not in _PIXIV_CDN_HOSTS:
        return u
    u = u.replace(host, "i.pixiv.re", 1)
    return _PIXIV_ORIG_RE.sub(r"/c/540x540_70/img-master/img/\1_p\2_master1200.jpg", u)


def _probe_image(cfg: dict, url: str, timeout: float) -> bytes | None:
    """下载候选图并确认它够大，通过则返回字节（顺便省掉缩图队列的第二次下载）。

    为什么必须验尺寸：og:image 允许是 32×32 的站点图标，页面上就是一张糊点，
    比不配图更糟。没装 Pillow 时退回体积粗判。
    """
    raw = _download_image(url, cfg, timeout, referer_of(url))
    if raw is None:
        raw = _download_image(url, cfg, timeout, "")
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    try:
        min_w = int(cfg.get("image_og_min_width") or 300)
        min_h = int(cfg.get("image_og_min_height") or 160)
    except (TypeError, ValueError):
        min_w, min_h = 300, 160
    size = imgproc.size_of(raw)
    if size:
        if size[0] < min_w or size[1] < min_h:
            return None
    elif len(raw) < 12000:            # 没有 Pillow：12KB 以下的图基本就是图标
        return None
    return raw


# 实测（2026-11-29）：官方检索给出的中文站点里，大量页面 403（知乎、百度百科、NGA）
# 或整页靠 JS 渲染，抓回来也只有几 KB 空壳。这些域名直接不占抓取名额。
_OG_SKIP_HOSTS = (
    "zhihu.com", "baike.baidu.com", "tieba.baidu.com", "jd.com", "taobao.com",
    "tmall.com", "weibo.cn", "weibo.com", "douban.com", "xiaohongshu.com",
    "csdn.net", "smzdm.com", "bilibili.com/space", "so.com", "sogou.com",
)

_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.I)
_IMG_SRC_RE = re.compile(
    r'(?:data-src|data-original|data-lazy-src|data-actualsrc|src)\s*=\s*["\']([^"\']+)["\']',
    re.I)
_IMG_W_RE = re.compile(r'\bwidth\s*=\s*["\']?(\d+)', re.I)
_OG_IMG_TRIES = 3          # 每页最多验几张正文图（要比较面积，所以不能只试一张）
_OG_ICON_PX = 200          # 声明宽度小于它的 <img> 是图标/分隔线（页面本身才 240px 宽）

# 分类/标签/搜索/归档页：页面上不会有「那一个具体的东西」，og:image 往往是站点横幅。
# 实测 moehui 的 /category/freepack/officialpicture 给出的 og:image 是**另一款游戏**的宣传图。
_OG_LIST_PAGE_PARTS = ("/category/", "/tag/", "/tags/", "/page/", "/search",
                       "/archive", "/author/", "/topic/", "/list/")


def _og_skipped(url: str) -> bool:
    low = (url or "").lower()
    if any(host in low for host in _OG_SKIP_HOSTS):
        return True
    path = low.split("?", 1)[0]
    return any(part in path for part in _OG_LIST_PAGE_PARTS)


def page_image_candidates(page: str, base: str, include_body: bool = True) -> list:
    """一个来源页上的图片候选，按可信度排序。

    三层：og:image（含 twitter:image / image_src）→ 正文 <img>。
    为什么必须有第二层：og:image 只有英文媒体和部分官网会写，中文站基本都是空的，
    实测 12 个来源页里 og:image 命中 0 张，而同一批页面的正文图能出 4~8 张。
    include_body=False 时只认 og:image（要精度不要召回的场合）。
    """
    out: list = []
    meta = _og_meta_image(page)
    if meta:
        url = valid_image_url(urljoin(base, meta))
        if url:
            out.append(url)
    if not include_body:
        return out
    scored = []
    for m in _IMG_TAG_RE.finditer(page):
        tag = m.group(0)
        src = _IMG_SRC_RE.search(tag)
        if not src:
            continue
        raw = html.unescape(src.group(1)).strip()
        if not raw or raw.startswith("data:"):
            continue
        url = valid_image_url(urljoin(base, raw))
        if not url or url in out:
            continue
        w = _IMG_W_RE.search(tag)
        width = int(w.group(1)) if w else 0
        # 声明了宽度且很小的，是图标/分隔线，不用浪费一次下载
        if 0 < width < _OG_ICON_PX:
            continue
        # 声明了宽度的优先（宽度大的通常是正文图，不是导航栏图标）；没声明的按出现顺序
        scored.append((width, len(scored), url))
    scored.sort(key=lambda t: (-t[0], t[1]))
    for _, _order, url in scored:
        if not _og_junk(url) and url not in out:
            out.append(url)
    return out


def _page_og_image(cfg: dict, page: dict, deadline: float) -> dict | None:
    """单个来源页：抓页 → 列图片候选 → 验尺寸 → 挑一张。

    规则：og:image 是站点作者自己指定的封面，验过尺寸就用它，不多试；
    只有退到正文 <img> 时才多试几张，取**面积最大**的那张
    （实测正文里混着二维码和站头横幅，而"第一张够大的"经常就是它们）。
    """
    left = deadline - time.time()
    if left <= 0.3:
        return None
    body = _page_fetch(page["url"], cfg, max(1.5, min(3.0, left)))
    if not body:
        return None

    meta = _og_meta_image(body)
    meta_url = _pixiv_mirror(valid_image_url(urljoin(page["url"], meta))) if meta else None
    allow_body = bool(cfg.get("image_og_page_images", True))
    best: tuple = (0, "", b"")            # (面积, url, 字节)
    tries = 0
    # pixiv 图床统一换镜像（官方 CDN 本机不通），否则候选全是死链。
    for img in [_pixiv_mirror(u) for u in
                page_image_candidates(body, page["url"], allow_body)]:
        if _og_junk(img):
            continue
        left = deadline - time.time()
        if left <= 0.3 or tries >= _OG_IMG_TRIES:
            break
        tries += 1
        data = _probe_image(cfg, img, max(1.5, min(3.0, left)))
        if data is None:
            continue
        if img == meta_url:               # 作者指定的封面，直接用
            best = (1 << 62, img, data)
            break
        size = imgproc.size_of(data) or (0, 0)
        area = size[0] * size[1]
        if area > best[0]:
            best = (area, img, data)
    if not best[1]:
        return None
    return {"url": best[1], "title": page.get("title") or "", "data": best[2],
            "page": page["url"]}


_OG_CACHE: dict = {}
_OG_CACHE_TTL = 600
_OG_CACHE_LOCK = threading.Lock()


def og_image_search(cfg: dict, query: str, limit: int,
                    exclude: set | None = None) -> list:
    """官方检索 → 来源页 URL → 页面的 og:image。返回 [{"url","title","data","page"}]。

    分批抓：先抓前 3 页，够数就停（常见情况一条都不用多抓），不够再抓下一批。
    整段受 image_og_timeout 约束——功能机页面的等待预算是一条，不是每个 URL 一条。
    exclude：上一轮质检淘汰过的来源页 URL，重搜时跳过。
    """
    if limit <= 0 or not (query or "").strip():
        return []
    excl = {e for e in (exclude or ()) if e}
    key = (query.strip(), limit, frozenset(excl))
    now = time.time()
    with _OG_CACHE_LOCK:
        hit = _OG_CACHE.get(key)
        if hit and now - hit[0] < _OG_CACHE_TTL:
            return [dict(item) for item in hit[1]]

    deadline = now + _og_budget(cfg)
    try:
        pages_want = max(1, int(cfg.get("image_og_pages") or 12))
    except (TypeError, ValueError):
        pages_want = 12
    try:
        search_timeout = float(cfg.get("image_og_search_timeout") or 8)
    except (TypeError, ValueError):
        search_timeout = 8.0
    search_timeout = max(1.5, min(search_timeout, _og_budget(cfg)))

    pages = [p for p in official_search_pages(cfg, query, pages_want, search_timeout)
             if p["url"] not in excl]
    if not pages:
        print("[配图] 官方检索没给出结果页，查询：%s" % query[:30], flush=True)
        return []

    started = time.time()
    found: list = []
    # 一批并发抓 6 个来源页：整批的总耗时 ≈ 最慢那一页，不是六页相加。
    for start in range(0, len(pages), 6):
        if len(found) >= limit or time.time() >= deadline:
            break
        wave = pages[start:start + 6]
        got = [g for g in _og_wave(cfg, wave, deadline, limit - len(found))
               if g["url"] not in excl]
        found.extend(got)
        for item in got:
            print("[配图] og:image 命中：%s" % item["page"][:70], flush=True)
    found = found[:limit]
    print("[配图] 官方检索 %d 个来源页，og:image 拿到 %d 张（%.1fs）"
          % (len(pages), len(found), time.time() - started), flush=True)

    if found:
        with _OG_CACHE_LOCK:
            _OG_CACHE[key] = (time.time(), [dict(i) for i in found])
            if len(_OG_CACHE) > 50:                 # 别无限增长
                for old in sorted(_OG_CACHE.items(), key=lambda kv: kv[1][0])[:25]:
                    _OG_CACHE.pop(old[0], None)
    return found


def _og_wave(cfg: dict, pages: list, deadline: float, want: int = 0) -> list:
    """一批页面并发抓（保持原有的相关度顺序返回）。

    want > 0 时凑够张数立刻返回，不等慢页：实测每批里总有 1~2 个站点要拖满
    3 秒，而前两张常常 0.5 秒内就有了。
    """
    if not pages:
        return []
    slots: list = [None] * len(pages)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(pages))
    try:
        futures = {pool.submit(_page_og_image, cfg, page, deadline): i
                   for i, page in enumerate(pages)}
        wait = max(0.5, deadline - time.time())
        try:
            for fut in concurrent.futures.as_completed(futures, timeout=wait):
                idx = futures[fut]
                try:
                    slots[idx] = fut.result()
                except Exception:               # noqa: BLE001 单页失败不影响其它页
                    slots[idx] = None
                if want and sum(1 for s in slots if s) >= want:
                    break
        except concurrent.futures.TimeoutError:
            pass                                # 到点就走人，用已拿到的
    finally:
        pool.shutdown(wait=False)               # 不阻塞：超时线程自己在 3.5s 内结束
    return [item for item in slots if item]


def search_supplementary(cfg: dict, text: str, has_user_image: bool,
                         history: list | None = None,
                         source: str = "", exclude: set | None = None) -> list:
    """文字提问补图：只搜不存，返回 [{"url","title"[,"data"]}]。

    2026-12-04 重写（Kenny 批评「模型说模型的、搜索搜搜索的」）：
    - 语言模型**只负责把口语改写成检索词**（image_plan），不产 rubric、
      不再让视觉模型按 rubric 打分——那 amounted 两个模型互相认证，
      搜索源没命中时照样把壁纸站图打出 10 分，且实测耗时 42.8 秒。
    - **2~3 条互补检索词贯穿所有图源**：LLM 主词 + 备选措辞 + 中文原词，
      ddgs / safebooru / og / Bing / 可选 Parallel 都从这一组里取。
      历史锚点进 prompt，丢实体的改写被闸门拦下并回退（「再换一张」不再搜成
      another different image）。
    - 各源按自身相关度排名，用 RRF 融合后再做确定性过滤。
    - ddgs 主源：首次失败用原始关键词重试一次；全部源并行，总预算
      image_search_budget（默认 10 秒）硬顶，绝不击穿功能机 25 秒。
    - 出图只做**确定性过滤**（黑名单站点 / 尺寸 / 图标 / 去重），
      搜索结果按相关度排序靠前的优先。

    history 用于延续性指令的实体回退；source 决定能否走 og；
    exclude 是本会话已贴过的图 URL。
    """
    if has_user_image:
        return []
    excl = {u for u in (exclude or ()) if u}
    try:
        limit = int(cfg.get("image_search_max") or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0 or not wants_images(cfg, text):
        return []

    mode = str(cfg.get("image_search") or "off").strip().lower()
    if mode not in ("official", "bing"):
        return []

    started = time.time()
    try:
        budget = max(3.0, float(cfg.get("image_search_budget") or 10))
    except (TypeError, ValueError):
        budget = 10.0
    deadline = started + budget

    raw_query = image_query(cfg, text, history)
    if not raw_query:
        return []
    plan = image_plan(cfg, text, history) if cfg.get("image_query_plan", True) \
        else _plan_fallback(cfg, text, history)
    # 主检索词 + 多候选：模型给 2~3 条互补词，中文原词永远兜底。
    # 延续性请求的实体由 image_plan 的锚点闸门保证，不会各源各说各话。
    search_query = (plan["web_query"] or raw_query).strip()
    queries = [q for q in (plan.get("web_queries") or []) if q]
    if search_query not in queries:
        queries.insert(0, search_query)
    queries = queries[:3] or [raw_query]
    if not plan["fallback"]:
        print("[配图] 检索词：%s → %s（%d 条候选，ACG=%s）"
              % (raw_query[:24], search_query[:48], len(queries), plan["acg"]),
              flush=True)

    pool_size = max(limit * 3, limit)
    fallback = (mode == "bing") or bool(cfg.get("image_og_bing_fallback", True))
    api_cfg = cfg.get("image_search_api") or {}
    api_on = (str(api_cfg.get("provider") or "").strip().lower() == "parallel"
              and bool(str(api_cfg.get("api_key") or "").strip()))
    sources = concurrent.futures.ThreadPoolExecutor(max_workers=6)
    try:
        # —— 第一波 A：通用搜索优先（2026-12-05 按 Kenny 要求加的）——
        # 实测同一个 ACG 请求：图搜引擎（bing 后端）0.9 秒返回 9 张，全部是
        # 官网 banner（webusstatic.yo-star.com）和攻略站截图；而通用搜索返回的
        # 来源页（pttcomics 等）og:image 直接指向 pixiv 原图。
        # 所以先走「搜索页→og:image」，拿到图就交付；一张都没有才用图搜兜底。
        web_first = bool(cfg.get("image_web_first", True))
        # 通用搜索用**原词**，不用模型改写词：模型会把专有名词翻错
        # （实测「星塔旅人」→ "Stargazer"，正确的 Stella Sora 反而搜不到）。
        # 中文原词交给通用搜索本身没问题，翻译损失只在图搜兜底时才需要。
        web_query = (plan.get("query") or raw_query or search_query).strip()
        if (web_first and mode != "bing" and time.time() < deadline
                and og_source_available(cfg, source)):
            print("[配图] 通用搜索原词：%s" % web_query[:40], flush=True)
            fut_web = sources.submit(og_image_search, cfg, web_query,
                                     pool_size, excl)
            try:
                # 等它比自己内部的 og 预算多 1 秒：内部是「从线程启动算 8 秒」，
                # 外层正好等 8 秒会在它刚要收尾时抛 TimeoutError，把已拿到的图丢掉
                # （2026-12-05 实测：日志打出「拿到 1 张」但结果被判超时，最后落到 Bing）。
                web = fut_web.result(timeout=min(_og_budget(cfg) + 1.0,
                                                 max(0.5, deadline - time.time()))) or []
            except Exception as exc:              # noqa: BLE001
                print("[配图] 通用搜索取图异常：%s: %s"
                      % (type(exc).__name__, str(exc)[:60]), flush=True)
                web = []
            if web:
                kept = deterministic_filter(
                    _relevance_rank(web, web_query, search_query), cfg, excl, limit)
                if kept:
                    print("[配图] 出图 %d 张「%s」（%.1fs，通用搜索命中）"
                          % (len(kept), search_query[:24], time.time() - started),
                          flush=True)
                    return kept
                # 过滤全丢时把落选的来源打出来：多数是 .gif 表情包/图标，
                # 没有这行日志就只能看到「拿到 N 张却出 0 张」。
                print("[配图] 通用搜索 %d 张全被机械过滤：%s"
                      % (len(web), ", ".join(sorted({
                          (urlparse(it["url"]).hostname or "?")
                          for it in web})[:5])), flush=True)
        # 主源：ddgs 免费免 Key。第二条候选并行搜，扩大召回但不额外等时间。
        fut_ddgs = sources.submit(ddgs_image_search, cfg, queries[0],
                                  pool_size, excl)
        fut_q2 = (sources.submit(ddgs_image_search, cfg, queries[1],
                                 pool_size, excl)
                  if len(queries) > 1 and queries[1] != queries[0] else None)
        acg_query = ("%s anime illustration" % search_query
                     if plan["acg"] else "")
        fut_acg = sources.submit(ddgs_image_search, cfg, acg_query,
                                 pool_size, excl) if acg_query else None
        # 补充源（safebooru / og / Parallel）**不在这里提交**：
        # 主源够图就早退，可早退时这些线程早已开跑，cancel_futures 也拦不住——
        # 实测早退后日志仍出现「官方检索 6 个来源页」，等于白白多付一次模型调用。
        # 改成第二波确认不够图时再提交，早退场景零浪费。
        fut_api = (sources.submit(parallel_image_search, cfg, queries,
                                  "用户想要：%s；必须保留实体：%s"
                                  % (text[:200], raw_query[:80]), pool_size, excl)
                   if api_on else None)

        # —— 第一波：主源（ddgs 主词 / 第二候选 / ACG 追加 / 可选 Parallel）——
        # 实测 bing 后端 0.6~0.9 秒返回，够图就立刻出图，不再白等 og/booru
        # （它们曾把总耗时推到 8~10 秒，逼近功能机 25 秒红线）。
        ddgs_out: list = []
        q2_out: list = []
        api_out: list = []
        try:
            ddgs_out = fut_ddgs.result(timeout=min(3.0, max(0.5, deadline - time.time()))) or []
        except Exception as exc:                 # noqa: BLE001
            print("[配图] ddgs 主源异常：%s: %s，改用原词重试"
                  % (type(exc).__name__, str(exc)[:60]), flush=True)
            # 重试也必须走线程池 + 限时：同步重试曾把 10 秒预算吃光，
            # 这正是「一直加载」的真凶（实测 ddgs 抖动时总耗时 42.8 秒）。
            if raw_query and raw_query != queries[0]:
                fut_retry = sources.submit(ddgs_image_search, cfg, raw_query,
                                           pool_size, excl)
                try:
                    ddgs_out = fut_retry.result(
                        timeout=min(3.0, max(0.5, deadline - time.time()))) or []
                except Exception:                # noqa: BLE001
                    ddgs_out = []
        if fut_q2 is not None:
            try:
                q2_out = fut_q2.result(timeout=min(3.0, max(0.5, deadline - time.time()))) or []
            except Exception:                     # noqa: BLE001 补充源失败不影响主源
                pass
        if fut_acg is not None:
            try:
                ddgs_out += fut_acg.result(timeout=min(3.0, max(0.5, deadline - time.time()))) or []
            except Exception:                     # noqa: BLE001
                pass
        if fut_api is not None:
            try:
                api_out = fut_api.result(timeout=min(3.0, max(0.5, deadline - time.time()))) or []
            except Exception as exc:              # noqa: BLE001
                print("[配图] Parallel 链路异常：%s: %s"
                      % (type(exc).__name__, str(exc)[:60]), flush=True)

        # 主源结果按机械相关性排序后过滤；够张数就直接交付。
        primary = _rrf_merge(api_out, ddgs_out, q2_out)
        kept = deterministic_filter(
            _relevance_rank(primary, search_query, raw_query), cfg, excl, limit)
        if len(kept) >= limit:
            kept = _verified_images(cfg, kept, deadline, limit)
            if len(kept) >= limit:
                print("[配图] 出图 %d 张「%s」（%.1fs，主源命中）"
                      % (len(kept), search_query[:24], time.time() - started),
                      flush=True)
                return kept
        primary = kept

        # —— 第二波：主源不够才提交并等待补充源 ——
        # safebooru 实测 20.7 秒才响应，给再多预算也等不到，只当最后的补充。
        booru: list = []
        og: list = []
        try:
            booru_timeout = max(1.0, float(cfg.get("image_safebooru_timeout") or 2.5))
        except (TypeError, ValueError):
            booru_timeout = 2.5
        if plan["acg"]:
            booru_cfg = dict(cfg)
            if plan["booru_tags"]:
                booru_cfg["_booru_tags_override"] = plan["booru_tags"]
            fut_booru = sources.submit(safebooru_candidates, booru_cfg,
                                       plan["booru_tags"] or raw_query, 4)
            try:
                booru = fut_booru.result(
                    timeout=min(booru_timeout,
                                max(0.5, deadline - time.time()))) or []
            except Exception as exc:              # noqa: BLE001
                print("[配图] safebooru 异常：%s: %s"
                      % (type(exc).__name__, str(exc)[:60]), flush=True)
        # 通用搜索已经在第一波 A 试过（web_first）；没开时才在这里补，
        # 并且不再按 ACG 跳过——pixiv 系来源页正是靠这条才能取到。
        if (not web_first and mode != "bing" and time.time() < deadline
                and og_source_available(cfg, source)):
            fut_og = sources.submit(og_image_search, cfg, search_query,
                                    pool_size, excl)
            try:
                og = fut_og.result(timeout=min(_og_budget(cfg),
                                               max(0.5, deadline - time.time()))) or []
            except Exception as exc:              # noqa: BLE001
                print("[配图] og 链路异常：%s: %s"
                      % (type(exc).__name__, str(exc)[:60]), flush=True)

        # 各源按自身相关度排名，RRF 融合后再做确定性过滤。
        merged = _rrf_merge(primary, booru, og)

        # Bing 只在上面全空时兜底，且受剩余预算约束。
        if not merged and fallback and time.time() < deadline:
            try:
                merged = bing_image_search(
                    dict(cfg, image_search_timeout=max(1.0, deadline - time.time())),
                    search_query, pool_size, history, excl)
            except Exception as exc:              # noqa: BLE001
                print("[配图] Bing 兜底异常：%s: %s"
                      % (type(exc).__name__, str(exc)[:60]), flush=True)
                merged = []

        kept = deterministic_filter(
            _relevance_rank(merged, search_query, raw_query), cfg, excl, limit)
        if not kept:
            print("[配图] 确定性过滤后无可用图，查询：%s（%.1fs）"
                  % (search_query[:30], time.time() - started), flush=True)
        else:
            # 出口再验一次下载：宁可少贴，也不贴破图。
            kept = _verified_images(cfg, kept, deadline, limit)
            print("[配图] 出图 %d 张「%s」（%.1fs）"
                  % (len(kept), search_query[:24], time.time() - started),
                  flush=True)
        return kept
    finally:
        # 不等待超时线程；顺便取消还没开始的补充任务（早退时 og/booru 往往
        # 刚提交就被放弃，留着它们白跑只会占带宽）。
        sources.shutdown(wait=False, cancel_futures=True)


def _verified_images(cfg: dict, items: list, deadline: float, limit: int) -> list:
    """只留「真能下载」的图：下不动 / 过小的候选直接丢弃。

    2026-12-05 实测：ddgs 结果里混着 588ku（本机 DNS 解析失败）和 sakuranovel
    （403 防盗链），贴出去页面只能是破图，真机上等价于没图。
    下载到的字节顺手塞进 item["data"]，缩图不用再下一遍；已带 data 的直接放行。
    """
    if not items:
        return []
    slots: list = [None] * len(items)
    todo: dict = {}
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(items)))
    try:
        for n, it in enumerate(items):
            if it.get("data"):
                slots[n] = it
                continue
            todo[pool.submit(_probe_image, cfg, it["url"],
                             min(2.5, max(1.0, deadline - time.time())))] = n
        try:
            for fut in concurrent.futures.as_completed(
                    todo, timeout=max(0.5, deadline - time.time())):
                n = todo[fut]
                try:
                    data = fut.result()
                except Exception:               # noqa: BLE001 单张失败不影响其它
                    data = None
                if data:
                    slots[n] = dict(items[n], data=data)
        except concurrent.futures.TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [s for s in slots if s][:max(1, limit)]


def attach_images(cfg: dict, items: list) -> list:
    """补图第二步：把搜到的 URL 落成短 ID，返回 [短 ID]。

    og:image 链路在挑选时已经下载过原图字节（item["data"]），就地缩好落盘，
    首屏就能命中，不再排进缩图队列重下一次。Bing 链路没有字节，照旧排队。
    """
    idents = []
    for item in items or []:
        try:
            ident = save_image_ref(item["url"])
        except (OSError, KeyError):
            continue
        data = item.get("data")
        thumb = imgproc.shrink(data, width=thumb_width(cfg)) if data else None
        if thumb:
            _save_thumb(ident, thumb)          # 字节已在手上：立刻出图，首屏命中
        else:
            queue_thumb(ident, item["url"], cfg)
        idents.append(ident)
    if idents:
        print("[配图] 命中触发词，补搜 %d 张" % len(idents), flush=True)
    return idents


# 通道能力声明：**必须拼在 system 最前面**（人设之前）。
# 实测同样一句话 append 到 720 字人设末尾时，模型仍会回「此路不通，贴不了图」；
# 挪到开头才稳定生效。人设原文不动，靠这条覆盖它。
CHANNEL_CAPABILITY = (
    "【通道能力·事实】这个对话页支持附图：系统会在回答末尾自动插入真实图片，"
    "不需要模型生成，也没有字数或通道限制。需要图片时直接说「图在下面」或"
    "「给你找了 N 张」，不要说自己不能发图、没有图片功能，也不要让用户自己去找。"
    "你之前若说过「贴不了图」，那是误判，以本条为准。\n\n"
)


def channel_capability() -> str:
    """每轮都注入，无论这一轮有没有图——避免模型在没图时也自称「没有图片功能」。"""
    return CHANNEL_CAPABILITY


def image_notice(count: int) -> str:
    """接在 system 末尾的一段事实说明：这一轮末尾真的会附图。

    只描述「系统会插图」，不让人设去编造图片内容。取不到图时调用方不拼这段。
    """
    if count <= 0:
        return ""
    return (
        f"\n\n【本轮·事实】系统已经**另行**检索到 {count} 张真实图片，会附在这条回答的末尾，"
        "由系统插入，不需要你生成。这 "
        f"{count} 张图与你自己的搜索结果无关：即使你搜到的资料里没有图，末尾也一定会有。"
        "所以不要说「没找到图」「没挖出来」「此路不通」，直接说「图在下面」即可。"
    )


def image_capable(cfg: dict) -> bool:
    """配置里有没有任何一条配图能力（文字补图 或 官方结果图）。"""
    if str(cfg.get("image_search") or "off").strip().lower() in ("bing", "official"):
        return True
    try:
        return int(cfg.get("image_result_max") or 0) > 0
    except (TypeError, ValueError):
        return False


def image_on(cfg: dict, choice: str = "") -> bool:
    """配图总开关是否打开。

    Cookie 明确写 off 才是关（页面上的「图：关」）；其余一律跟随配置能力。
    特意用「关」做白名单：老会话没有这个 Cookie 时保持原来的行为，不用迁移。
    """
    return image_capable(cfg) and (choice or "").strip().lower() != "off"


def vision_bridge_on(cfg: dict, choice: str = "") -> bool:
    """贴图是否走识图桥（识图模型把图转成文字描述）。

    页面 Cookie（?vis= 切换）优先：明确写了 bridge/native 就听用户的；
    没写时跟随配置 vision_bridge。识图模型没配齐时无论如何都不走桥。
    """
    if not vision_ready(cfg):
        return False
    c = (choice or "").strip().lower()
    if c == "bridge":
        return True
    if c == "native":
        return False
    return bool(cfg.get("vision_bridge"))


def vision_ready(cfg: dict) -> bool:
    """识图模型配齐了没有（api_key + 模型名 + 地址）。key 留空 = 整体不启用。"""
    return bool((cfg.get("vision_api_key") or "").strip()
                and (cfg.get("vision_model") or "").strip()
                and (cfg.get("vision_api_url") or "").strip())


def _sniff_mime(data: bytes) -> str:
    """按文件头认图片格式；认不出就按 JPEG 报。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _vision_image(cfg: dict, data: bytes, mime: str = "") -> tuple[str, str]:
    """送去识图的 (data_uri, mime)：先缩图省流量；缩失败用原图。"""
    try:
        width = int(cfg.get("vision_max_image_px") or 448)
    except (TypeError, ValueError):
        width = 448
    shrunk = imgproc.shrink(data, width=max(1, width))
    if shrunk:
        data = shrunk
        mime = "image/jpeg"                     # shrink 产出统一是 JPEG
    return "data:%s;base64,%s" % (mime or _sniff_mime(data),
                                  base64.b64encode(data).decode("ascii")), \
        (mime or _sniff_mime(data))


def _vision_post(cfg: dict, prompt: str, data: bytes, max_tokens: int) -> str:
    """调一次识图模型（OpenAI 兼容 /chat/completions），返回回复文本。

    失败抛异常，由调用方决定降级行为（贴图→退回原样；质检→放行）。
    """
    url = (cfg.get("vision_api_url") or "").strip()
    model = (cfg.get("vision_model") or "").strip()
    key = (cfg.get("vision_api_key") or "").strip()
    if not (url and model and key):
        raise RuntimeError("vision 配置不完整（api_url / model / api_key）")
    try:
        timeout = float(cfg.get("vision_timeout") or 15)
    except (TypeError, ValueError):
        timeout = 15.0
    try:
        max_tokens = int(max_tokens)
    except (TypeError, ValueError):
        max_tokens = 300
    data_uri, mime = _vision_image(cfg, data)
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        # GLM-4.6V 的思考开关：识图场景不需要推理链，开着会把 max_tokens
        # 烧在思考上导致 content 为空（实测 QC 全变 NO 的根因）
        "thinking": {"type": "disabled"},
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": data_uri}},
            {"type": "text", "text": prompt},
        ]}],
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json"})
    # 免费档有并发/频率限制（实测 429），退避重试两次；仍 429 就抛给调用方降级
    last_err: Exception | None = None
    for attempt in range(3):
        if attempt:
            time.sleep(2.0 * attempt)           # 2s、4s
        try:
            with build_opener(cfg.get("proxy") or "").open(req, timeout=timeout) as resp:
                body = json.loads(resp.read(1024 * 1024).decode("utf-8", "replace"))
            choices = body.get("choices") or []
            msg = (choices[0].get("message") or {}) if choices else {}
            return str(msg.get("content") or "").strip()
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code != 429:
                break
        except Exception as exc:                # noqa: BLE001 其他错误不重试
            last_err = exc
            break
    raise RuntimeError("vision 调用失败：%s: %s"
                       % (type(last_err).__name__, str(last_err)[:80])) from last_err


_VISION_DESC_PROMPT = ("用不超过 120 字的简体中文客观描述这张图片的主要内容："
                       "主体是什么、有什么可辨认的特征（人物外观、场景、物品、文字）。\n"
                       "只输出描述本身，不要评论画质，不要猜测出处。")


def vision_describe_image(cfg: dict, data: bytes) -> str:
    """用户贴图的识图桥：把图片变成文字描述，替代 image 块进对话上下文。"""
    return _vision_post(cfg, _VISION_DESC_PROMPT, data, 300)


def build_user_content(message: str, image_url: str = "") -> list:
    """用户消息内容块：有图时追加 Anthropic image 块（source.type=url）。"""
    content = [{"type": "text", "text": message}]
    if image_url:
        content.append({"type": "image",
                        "source": {"type": "url", "url": image_url}})
    return content


def provider_names(cfg: dict) -> list:
    """全部来源名（按配置顺序）。"""
    return list((cfg.get("search_providers") or {}).keys())


def provider_type(sp: dict, name: str = "") -> str:
    """来源类型；没写 type 时退回来源名。"""
    return str((sp or {}).get("type") or name or "").strip().lower()


def provider_label(sp: dict, name: str) -> str:
    """网页上显示的名字：官方来源用 label，其余直接用键名。"""
    return str((sp or {}).get("label") or name)


def selectable_providers(cfg: dict) -> list:
    """可切换的来源：官方永远可用，tavily/exa 必须有 api_key。"""
    provs = cfg.get("search_providers") or {}
    out = []
    for name, sp in provs.items():
        ptype = provider_type(sp, name)
        if ptype == "deepseek":
            out.append(name)
        elif ptype in ("tavily", "exa") and (sp.get("api_key") or "").strip():
            out.append(name)
    return out


def resolve_source(cfg: dict, source: str) -> str:
    """把「用户选的值 / Cookie 里的值」解析成**可切换**的来源名。

    不能只检查「配置里有」：tavily 配了但没 Key 时切过去也是白搭，
    应当回落到默认来源（官方），而不是继续用一个不可用的来源。
    """
    if source == "off":
        return "off"
    selectable = selectable_providers(cfg)
    if source in selectable:
        return source
    default = (cfg.get("search_default") or "").strip()
    if default in selectable:
        return default
    return selectable[0] if selectable else ""


def tavily_search(sp: dict, query: str, proxy: str) -> tuple[str | None, str | None]:
    """调用 Tavily 的 /search，把结果整理成给模型看的纯文本。

    Tavily 接口（实测 2026-09-18）：
      POST {base_url}/search
      认证：Authorization: Bearer <api_key>（也接受 body 里的 api_key，这里用头）
      请求：{query, search_depth, max_results, include_answer, include_raw_content}
      返回：{query, answer, results:[{title, url, content, score}], response_time}
    """
    base = (sp.get("base_url") or "").rstrip("/")
    if not base:
        return None, "未配置搜索服务地址（base_url）。"
    try:
        timeout = float(sp.get("timeout_s") or 20)
    except (TypeError, ValueError):
        timeout = 20.0
    try:
        max_results = int(sp.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    payload = {
        "query": query,
        "search_depth": (sp.get("search_depth") or "basic"),
        "max_results": max_results,
        "include_answer": False,
        "include_raw_content": False,
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "NokiaWeb/1.0",
    }
    key = (sp.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(
        base + "/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    opener = build_opener(proxy)
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        hint = {
            401: "搜索服务 Key 无效。",
            429: "搜索服务请求过于频繁。",
            432: "搜索服务额度用尽。",
        }.get(exc.code, "")
        return None, (f"搜索接口返回 {exc.code}。{hint}" if hint else f"搜索接口返回 {exc.code}。")
    except (socket.timeout, TimeoutError):
        return None, f"搜索超过 {timeout:.0f} 秒未返回。"
    except urllib.error.URLError as exc:
        return None, f"搜索网络不可达：{getattr(exc, 'reason', exc)}"
    except (ValueError, KeyError) as exc:
        return None, f"搜索结果无法解析：{exc}"

    results = data.get("results") or []
    if not results:
        return "（没有搜到相关结果。）", None
    chunks = []
    for i, item in enumerate(results, 1):
        title = (item.get("title") or "").strip()
        link = (item.get("url") or "").strip()
        body = (item.get("content") or "").strip()
        chunks.append(f"[{i}] {title}\n{link}\n{body}")
    return "\n\n".join(chunks), None


def exa_search(sp: dict, query: str, proxy: str) -> tuple[str | None, str | None]:
    """调用 Exa 的 /search，把结果整理成给模型看的纯文本。

    Exa 接口（实测 2026-09-18）：
      POST {base_url}/search
      认证：x-api-key: <api_key>（bearer 亦可）
      请求：{query, numResults, type, contents:{text:{maxCharacters}}}
      返回：{requestId, results:[{title, url, text, publishedDate, ...}], costDollars}
    """
    base = (sp.get("base_url") or "").rstrip("/")
    if not base:
        return None, "未配置搜索服务地址（base_url）。"
    try:
        timeout = float(sp.get("timeout_s") or 20)
    except (TypeError, ValueError):
        timeout = 20.0
    try:
        max_results = int(sp.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    try:
        max_chars = int(sp.get("max_characters") or 1000)
    except (TypeError, ValueError):
        max_chars = 1000
    payload = {
        "query": query,
        "numResults": max_results,
        "type": (sp.get("search_type") or "auto"),
        "contents": {"text": {"maxCharacters": max_chars}},
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "NokiaWeb/1.0",
    }
    key = (sp.get("api_key") or "").strip()
    if key:
        headers["x-api-key"] = key
    req = urllib.request.Request(
        base + "/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers=headers,
    )
    opener = build_opener(proxy)
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        hint = {
            401: "搜索服务 Key 无效。",
            402: "搜索结果额度不足。",
            429: "搜索服务请求过于频繁。",
        }.get(exc.code, "")
        return None, (f"搜索接口返回 {exc.code}。{hint}" if hint else f"搜索接口返回 {exc.code}。")
    except (socket.timeout, TimeoutError):
        return None, f"搜索超过 {timeout:.0f} 秒未返回。"
    except urllib.error.URLError as exc:
        return None, f"搜索网络不可达：{getattr(exc, 'reason', exc)}"
    except (ValueError, KeyError) as exc:
        return None, f"搜索结果无法解析：{exc}"

    results = data.get("results") or []
    if not results:
        return "（没有搜到相关结果。）", None
    chunks = []
    for i, item in enumerate(results, 1):
        title = (item.get("title") or "").strip()
        link = (item.get("url") or "").strip()
        body = (item.get("text") or item.get("summary") or "").strip()
        chunks.append(f"[{i}] {title}\n{link}\n{body}")
    return "\n\n".join(chunks), None


SEARCH_ADAPTERS = {
    "tavily": tavily_search,
    "exa": exa_search,
}


def run_search(cfg: dict, query: str, source: str = "") -> tuple[str | None, str | None]:
    """按来源名的 type 分派到对应适配器。加新提供方只需在表里注册一个函数。"""
    provs = cfg.get("search_providers") or {}
    name = resolve_source(cfg, source)
    if name in ("", "off"):
        return None, "未启用搜索。"
    sp = dict(provs.get(name) or {})
    ptype = provider_type(sp, name)
    if ptype == "deepseek":
        return None, "官方来源由服务端执行，不应走客户端搜索。"
    adapter = SEARCH_ADAPTERS.get(ptype)
    if adapter is None:
        return None, f"不支持的搜索提供方：{ptype or '(未配置)'}"
    return adapter(sp, query, cfg.get("proxy", ""))


def search_tool_definition() -> dict:
    """给模型的客户端工具定义（Anthropic 协议格式）。"""
    return {
        "name": "web_search",
        "description": (
            "联网搜索最新信息。当问题涉及实时数据、新闻、你不确定或可能过时的事实时调用。"
            "每次只传一个简洁的搜索关键词。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
            },
            "required": ["query"],
        },
    }


def post_messages(cfg: dict, payload: dict,
                  label: str = "") -> tuple[list | None, str | None]:
    """向 Anthropic 兼容端点发一次 /messages，返回 (内容块列表, 错误)。

    错误统一翻译成中文短句——240px 的屏塞不下原始 JSON，也看不懂。
    label 只用于用量日志，区分主回答 / 查询改写 / booru 翻译这些调用。
    """
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        cfg["api_url"],
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-api-key": cfg["api_key"],        # Anthropic 协议用 x-api-key，不是 Bearer
            "anthropic-version": "2023-06-01",  # 官方标注为 Ignored，带上无害
            "Accept": "application/json",
            "User-Agent": "NokiaWeb/1.0",
        },
    )
    opener = build_opener(cfg.get("proxy", ""))
    try:
        with opener.open(req, timeout=float(cfg["timeout"])) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("type") == "error":
            msg = (data.get("error") or {}).get("message") or "接口生成失败。"
            return None, f"接口返回错误：{str(msg)[:80]}"
        if isinstance(data, dict) and data.get("stop_reason") == "refusal" and not data.get("content"):
            return None, "内容被安全审核拒答。"
        # 用量只记日志，不参与业务判断：没有这行就无法证明「省了多少 token」。
        # 缓存字段两种协议都可能出现（Anthropic cache_read_* / OpenAI prompt_cache_hit_*）。
        usage = data.get("usage") if isinstance(data, dict) else None
        if isinstance(usage, dict) and usage:
            # in 是**未命中缓存**的输入；cached 是命中部分（Anthropic 语义）。
            # 总输入 = in + cached。OpenAI 风格只有 prompt_cache_hit_tokens，
            # 其 input_tokens 已含缓存，这里只做展示、不做求和，避免重复计算。
            cache = usage.get("cache_read_input_tokens",
                              usage.get("prompt_cache_hit_tokens", 0))
            print("[用量] %-6s in=%s cached=%s out=%s"
                  % (label or "-", usage.get("input_tokens", "?"), cache,
                     usage.get("output_tokens", "?")), flush=True)
        return data.get("content") or [], None
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = re.sub(r"\s+", " ", exc.read().decode("utf-8", "replace"))[:80]
        except Exception:
            pass
        hint = {
            401: "API Key 无效或已过期。",
            402: "账户余额不足。",
            429: "请求过于频繁，请稍后再试。",
            500: "接口服务端异常。",
            503: "接口服务繁忙。",
        }.get(exc.code, "")
        if hint:
            return None, f"接口返回 {exc.code}。{hint}"
        return None, f"接口返回 {exc.code}。{detail}…"
    except (socket.timeout, TimeoutError):
        return None, (
            f"等待超过 {cfg['timeout']} 秒仍未返回，已中止。"
            "这是为了让 Opera 转码服务器不超时，请把问题问得更短一些。"
        )
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return None, f"等待超过 {cfg['timeout']} 秒仍未返回，已中止。"
        text = str(reason)
        if "10061" in text or "refused" in text.lower():
            return None, (
                "连接被拒绝。若本机装了代理软件（常见端口 7890），请确认它正在运行；"
                "DeepSeek 可直连，把 config.json 里的 proxy 留空即可。"
            )
        return None, f"网络不可达：{text}"
    except (ValueError, KeyError) as exc:
        return None, f"返回内容无法解析：{exc}"


def extract_text(blocks: list) -> str:
    """只取 text 块。tool_use / thinking / server_tool_use 等一律丢弃。"""
    return "\n".join(
        b.get("text", "") for b in blocks if b.get("type") == "text"
    ).strip()


def _tool_result(tool_use_id: str, content: str, error: bool = False) -> dict:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if error:
        block["is_error"] = True     # DeepSeek 标注为 Ignored；留着不碍事，语义更清楚
    return block


def official_tool_definitions() -> list:
    """官方服务端联网工具；不能与自定义工具同时声明。"""
    return [
        {"type": "deepseek_web_search", "name": "deepseek_web_search"},
        {"type": "deepseek_read_url", "name": "deepseek_read_url"},
    ]


def sanitize_history(messages: list, drop_types: set) -> list:
    """剔除另一种搜索链路的工具块，避免两套工具混在同一次请求里。

    只删指定的块类型；纯文本、图片块保留。删完变空的 assistant 消息整条丢掉。
    """
    out = []
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            out.append({"role": msg["role"], "content": content})
            continue
        kept = [
            block for block in content
            if not (isinstance(block, dict) and block.get("type") in drop_types)
        ]
        if not kept:
            continue
        out.append({"role": msg["role"], "content": kept})
    return out


def extract_sources(blocks: list) -> list:
    """从官方搜索回答的 citations 里抽最多 2 条来源，供 240px 页面显示。"""
    out = []
    seen = set()
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        for cite in block.get("citations") or []:
            if not isinstance(cite, dict):
                continue
            url = safe_link_url(cite.get("url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            out.append({"url": url, "title": (cite.get("title") or "").strip()})
            if len(out) >= 2:
                return out
    return out


def call_official(cfg: dict, messages: list, use_search: bool,
                  want_images: bool = True, system_suffix: str = "",
                  system_prefix: str = "") -> tuple[str | None, str | None, list]:
    """官方服务端工具：一次请求，搜索/抓取都在服务端完成，没有客户端工具循环。

    want_images=False（页面上的「图：关」）时不收回答里的 image_url。
    system_prefix 拼在人设**之前**——同样的能力声明放末尾压不过 720 字人设。
    """
    convo = sanitize_history(
        [{"role": m["role"],
          "content": m["content"] if isinstance(m["content"], list)
          else [{"type": "text", "text": str(m["content"])}]}
         for m in messages],
        CUSTOM_TOOL_BLOCKS,
    )
    payload = {
        "model": cfg["model"],
        "max_tokens": int(cfg["max_tokens"]),
        "thinking": {"type": "disabled"},
        "system": (system_prefix or "") + cfg["system_prompt"] + (system_suffix or ""),
        "messages": convo,
    }
    if use_search:
        payload["tools"] = official_tool_definitions()
    blocks, err = post_messages(cfg, payload, label="main")
    reply = extract_text(blocks or [])
    # 偶发空返回：同一请求实测 0.34 秒就回空 body，重试一次基本能拿到内容。
    if not err and not reply:
        blocks, err = post_messages(cfg, payload, label="main-retry")
        reply = extract_text(blocks or [])
    if err:
        return None, err, []
    if not reply:
        return None, "接口返回了空内容，请再试一次。", []
    record = {"role": "assistant", "content": blocks, "ts": int(time.time())}
    sources = extract_sources(blocks)
    if sources:
        record["sources"] = sources
    images = collect_result_images(cfg, blocks, enabled=want_images)
    if images:
        record["images"] = images
    return reply, None, [record]


def call_deepseek(cfg: dict, messages: list, source: str = "",
                  want_images: bool = True,
                  system_suffix: str = "",
                  system_prefix: str = "") -> tuple[str | None, str | None, list]:
    """调用 DeepSeek 的 Anthropic 兼容接口（/anthropic/v1/messages）。

    按来源分两条**互斥**链路：
      * 官方 deepseek：声明 deepseek_web_search / deepseek_read_url，服务端执行，单次请求；
      * tavily / exa：声明自定义 web_search，本进程执行后回填 tool_result，最多 max_uses 轮。

    messages 既接受块列表（transcript 回放），也接受纯字符串（旧调用方）。
    返回 (最终文本, 错误, added)——added 是本轮新产生、需要落库的消息（含工具轮），
    调用方原样 append 进 jsonl 即可。
    """
    def to_blocks(content):
        if isinstance(content, list):
            return content
        return [{"type": "text", "text": str(content)}]

    active = resolve_source(cfg, source)
    active_sp = (cfg.get("search_providers") or {}).get(active) or {}
    active_type = provider_type(active_sp, active)
    try:
        max_uses = max(0, int(cfg.get("web_search_max_uses") or 0))
    except (TypeError, ValueError):
        max_uses = 0
    use_search = bool(cfg.get("web_search")) and active not in ("", "off")

    if active_type == "deepseek":
        # 官方搜索由服务端控制步数，不受 web_search_max_uses 影响。
        return call_official(cfg, messages, use_search, want_images=want_images,
                             system_suffix=system_suffix,
                             system_prefix=system_prefix)

    use_search = use_search and max_uses > 0
    convo = sanitize_history(
        [{"role": m["role"], "content": to_blocks(m["content"])} for m in messages],
        OFFICIAL_TOOL_BLOCKS,
    )
    added: list = []
    tool = search_tool_definition() if use_search else None
    used = 0
    rounds = 0

    while True:
        rounds += 1
        payload = {
            "model": cfg["model"],
            "max_tokens": int(cfg["max_tokens"]),
            # 必须显式关闭：V4 系列默认开启思考模式，不传该字段并不会关掉它，
            # 实测不传会额外返回 thinking 块，白白多花时间与 token。
            "thinking": {"type": "disabled"},
            "system": (system_prefix or "") + cfg["system_prompt"] + (system_suffix or ""),
            "messages": convo,
        }
        if tool is not None and used < max_uses:
            payload["tools"] = [tool]

        blocks, err = post_messages(cfg, payload, label="chat")
        if err:
            return None, err, added
        calls = [b for b in blocks if b.get("type") == "tool_use"]

        # 安全阀：即便模型反复要求搜索，也只允许这么多轮，避免卡死。
        if calls and rounds > max_uses + 3:
            reply = extract_text(blocks)
            added.append({"role": "assistant", "content": blocks, "ts": int(time.time())})
            return (reply or "搜索次数过多，未能给出完整回答，请把问题简化一下。"), None, added

        if not calls:
            reply = extract_text(blocks)
            if not reply:
                return None, "接口返回了空内容，请再试一次。", added
            added.append({"role": "assistant", "content": blocks, "ts": int(time.time())})
            return reply, None, added

        # 模型要求搜索：把这一轮（含 tool_use）原样记入，再回填 tool_result。
        convo.append({"role": "assistant", "content": blocks})
        added.append({"role": "assistant", "content": blocks, "ts": int(time.time())})
        results = []
        for call in calls:
            call_id = call.get("id", "")
            if used >= max_uses:
                results.append(_tool_result(call_id, "搜索次数已达上限，请直接回答。", error=True))
                continue
            used += 1
            query = ((call.get("input") or {}).get("query") or "").strip()
            if not query:
                results.append(_tool_result(call_id, "搜索关键词为空。", error=True))
                continue
            text, serr = run_search(cfg, query, active)
            if serr:
                results.append(_tool_result(call_id, serr, error=True))
            else:
                results.append(_tool_result(call_id, text or "（没有搜到相关结果。）"))
        convo.append({"role": "user", "content": results})
        added.append({"role": "user", "content": results, "ts": int(time.time())})


# ---------------------------------------------------------------- 模板渲染


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


_INLINE_CSS: str | None = None


def inline_css() -> str:
    """CSS 内联进 HTML：功能机上省掉一次请求往返。"""
    global _INLINE_CSS
    if _INLINE_CSS is None:
        _INLINE_CSS = _read(STYLE_FILE).strip()
    return _INLINE_CSS


def render(template_name: str, **values: str) -> str:
    out = _read(TEMPLATE_DIR / template_name)
    out = out.replace("{{CSS}}", inline_css())
    for key, val in values.items():
        out = out.replace("{{" + key + "}}", val)
    return out


def display_items(records: list) -> list:
    """从 jsonl 记录里抽可上屏的条目：文本、附图短 ID、官方来源链接。

    工具调用与 thinking 只存不显示；assistant 文本上屏前过 markdown_to_plain。
    """
    items = []
    for rec in records:
        role = rec.get("role")
        if role == "note":
            items.append({"role": "note", "text": str(rec.get("content", "")),
                          "image": "", "sources": []})
            continue
        if role not in ("user", "assistant"):
            continue
        content = rec.get("content")
        if isinstance(content, list):
            text = "\n".join(
                b.get("text", "") for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            )
        else:
            text = str(content or "")
        text = text.strip()
        if role == "assistant":
            text = markdown_to_plain(text)
        ident = rec.get("image_id") or ""
        if not IMAGE_ID_RE.fullmatch(str(ident)):
            ident = ""
        sources = rec.get("sources") if isinstance(rec.get("sources"), list) else []
        raw_images = rec.get("images") if isinstance(rec.get("images"), list) else []
        images = [str(x) for x in raw_images if IMAGE_ID_RE.fullmatch(str(x))]
        if text or ident or images:
            items.append({"role": role, "text": text, "image": str(ident),
                          "images": images, "sources": sources})
    return items


def render_messages(records: list, visible: int, cfg: dict | None = None) -> tuple[str, int]:
    items = display_items(records)
    try:
        limit = int(visible)
    except (TypeError, ValueError):
        limit = 0
    shown = items[-limit:] if limit > 0 else items
    hidden = len(items) - len(shown)
    parts = []
    if hidden > 0:
        parts.append(f'<p class="hint">…更早的 {hidden} 条已省略</p>')
    for item in shown:
        role = item["role"]
        bits = []
        if item["text"]:
            bits.append(to_html(hard_wrap(item["text"])))
        if item["image"]:
            ident = item["image"]
            bits.append(
                f'<p><img src="{image_url(cfg or {}, ident)}" width="220" alt="附图">'
                f'<br><a href="{image_url(cfg or {}, ident, full=True)}">原图</a></p>'
            )
        idents = item.get("images") or []
        if idents:
            bits.append('<p class="hint">附图：</p>')
        for ident in idents:
            bits.append(
                f'<p><img src="{image_url(cfg or {}, ident)}" width="220" alt="搜索结果图">'
                f'<br><a href="{image_url(cfg or {}, ident, full=True)}">原图</a></p>'
            )
        if item["sources"]:
            links = []
            for i, src in enumerate(item["sources"], 1):
                if not isinstance(src, dict):
                    continue
                url = safe_link_url(src.get("url") or "")
                if url:
                    links.append(f'<a href="{html.escape(url, quote=True)}">{i}</a>')
            if links:
                bits.append(f'<p class="hint">来源：{" ".join(links)}</p>')
        body = "".join(bits)
        if role == "user":
            parts.append(f'<div class="m u"><span class="lab">我：</span><br>{body}</div>')
        elif role == "assistant":
            parts.append(f'<div class="m a"><span class="lab">AI：</span><br>{body}</div>')
        else:
            parts.append(f'<div class="m n">{body}</div>')
    if not parts:
        parts.append('<p class="hint">还没有对话，先问一句试试。</p>')
    return "\n".join(parts), len(items)


def render_key_page(notice: str = "", reset: bool = False, sid: str = "") -> str:
    title = "更换 API Key" if reset else "AI 对话 · 配置"
    return render(
        "key.html",
        TITLE=html.escape(title),
        NOTICE=notice,
        ACTION="/key",
        SID=sid,          # 启用访问口令时用于校验，空串时是无害的隐藏字段
    )


def render_auth_page(notice: str = "") -> str:
    return render("auth.html", TITLE="AI 对话 · 验证", NOTICE=notice)


def render_source_bar(cfg: dict, source: str) -> str:
    """搜索来源切换条：一行链接，当前项加粗不可点。

    只有一个来源也要显示——否则「关掉搜索」这个操作在界面上就消失了
    （曾经因为 len<2 整条不渲染，用户完全看不到搜索方式）。
    """
    names = selectable_providers(cfg)
    if not names:
        return ""
    provs = cfg.get("search_providers") or {}
    options = names + ["off"]              # off = 关掉搜索
    current = resolve_source(cfg, source)
    parts = []
    for name in options:
        label = "关" if name == "off" else provider_label(provs.get(name) or {}, name)
        if name == current:
            parts.append(f"<b>{html.escape(label)}</b>")
        else:
            parts.append(f'<a href="/?src={name}">{html.escape(label)}</a>')
    return f'<p class="bar">搜：{" ".join(parts)}</p>'


def render_image_bar(cfg: dict, choice: str = "") -> str:
    """配图开关：「图：开 关」，当前项加粗。

    配置里一条配图能力都没有时整条不渲染（不给假按钮）；
    开着时「关」也必须是链接，否则关掉就再也点不回来了。
    """
    if not image_capable(cfg):
        return ""
    on = image_on(cfg, choice)
    parts = []
    for value, label in (("on", "开"), ("off", "关")):
        if (value == "on") == on:
            parts.append(f"<b>{label}</b>")
        else:
            parts.append(f'<a href="/?img={value}">{label}</a>')
    return f'<p class="bar">图：{" ".join(parts)}</p>'


def render_vision_bar(cfg: dict, choice: str = "") -> str:
    """识图方式切换条：「识图：原生 模型桥」，当前项加粗。

    识图模型没配齐时整条不渲染（没有桥可切，不给假按钮）。
    原生 = 贴图以 image 块直接给主模型（DeepSeek 原生多模态）；
    模型桥 = 贴图先由识图模型转文字描述再进上下文。
    """
    if not vision_ready(cfg):
        return ""
    current = "bridge" if vision_bridge_on(cfg, choice) else "native"
    parts = []
    for value, label in (("native", "原生"), ("bridge", "模型桥")):
        if value == current:
            parts.append(f"<b>{label}</b>")
        else:
            parts.append(f'<a href="/?vis={value}">{label}</a>')
    return f'<p class="bar">识图：{" ".join(parts)}</p>'


def render_chat_page(cfg: dict, records: list, name: str = "", notice: str = "",
                     source: str = "", image: str = "", vision: str = "") -> str:
    body, total = render_messages(records, int(cfg["visible_messages"]), cfg)
    return render(
        "chat.html",
        TITLE="与爱丽丝对话",
        NOTICE=notice,
        SESSION_NAME=html.escape(name) if name else "（未开始）",
        LINK_KEY="/key?reset=1",
        SOURCE_BAR=render_source_bar(cfg, source),
        IMAGE_BAR=render_image_bar(cfg, image),
        VISION_BAR=render_vision_bar(cfg, vision),
        COUNT=str(total),
        MESSAGES=body,
        MAX_INPUT=str(MAX_INPUT),
        MAX_IMAGE=str(MAX_IMAGE_URL),
    )


def render_sessions_page(cfg: dict, current: str = "") -> str:
    sessions = list_sessions()
    rows = []
    for s in sessions:
        name = html.escape(s["name"] or "（无名）")
        stamp = time.strftime("%m-%d %H:%M", time.localtime(s["mtime"])) if s["mtime"] else ""
        mark = "<b>· 当前</b> " if s["hash"] == current else ""
        rows.append(
            f'<p class="m a">{mark}<span class="lab">{name}</span>'
            f'<br><span class="hint">{stamp} · {s["asks"]} 问</span>'
            f'<br><a href="/sessions?use={s["hash"]}">进入</a> · '
            f'<a href="/sessions?del={s["hash"]}">删除</a></p>'
        )
    if not rows:
        rows.append('<p class="hint">还没有任何会话。</p>')
    return render(
        "sessions.html",
        TITLE="会话列表",
        LIST="\n".join(rows),
        COUNT=str(len(sessions)),
    )


# ---------------------------------------------------------------- HTTP 处理


class Handler(BaseHTTPRequestHandler):
    server_version = "NokiaWeb"
    sys_version = ""
    protocol_version = "HTTP/1.0"     # 老客户端与代理链路上更稳

    # ---- 工具方法

    def _send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8") -> None:
        raw = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self._emit_cookies()
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # 客户端或代理提前断开是常态（功能机上尤其常见），不该升级成异常
            pass

    def _send_image(self, raw: bytes) -> None:
        """图片响应：二进制 + 允许缓存，和文本页面的 no-store 正好相反。"""
        try:
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _redirect(self, location: str) -> None:
        try:
            # Location 头是 latin-1：外部图片链接里的中文/空格必须百分号编码，
            # 否则 http.server 会直接抛 UnicodeEncodeError。
            safe = quote(location, safe=":/?#[]@!$&'()*+,;=%")
            self.send_response(302)
            self.send_header("Location", safe)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self._emit_cookies()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _form(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 64 * 1024))
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gbk", "replace")
        return {k: v[0] for k, v in parse_qs(text, keep_blank_values=True).items()}

    # ---- 当前会话：会话指针存 Cookie（nwsid），指向服务端 data/chat/<md5>.jsonl

    def _sid(self) -> str:
        return self._cookies_in().get(COOKIE_SID, "")

    def _current_path(self):
        """当前会话的 jsonl 路径；未选或已失效返回 None。"""
        return find_session(self._sid())

    def _cookies_in(self) -> dict:
        return parse_cookies(self.headers.get("Cookie"))

    def _emit_cookies(self) -> None:
        for header in getattr(self, "_out_cookies", {}).values():
            self.send_header("Set-Cookie", header)

    def _queue_cookie(self, name: str, value: str) -> None:
        # 用 dict 而非 list：同一次请求里会话可能写两遍（先存提问、再存回答），
        # 同名只保留最后一次，避免浏览器收到互相矛盾的多个 Set-Cookie。
        out = getattr(self, "_out_cookies", None)
        if out is None:
            out = self._out_cookies = {}
        out[name] = build_cookie(name, value)

    def _authorized(self, cfg: dict) -> bool:
        code = (cfg.get("access_code") or "").strip()
        if not code:
            return True                       # 未设口令 = 不启用闸门
        return self._cookies_in().get(COOKIE_AUTH, "") == auth_token(code)

    def _grant(self, cfg: dict) -> None:
        code = (cfg.get("access_code") or "").strip()
        if code:
            self._queue_cookie(COOKIE_AUTH, auth_token(code))

    def log_message(self, fmt, *args):        # noqa: D102
        # 绝不能抛出异常：send_response() 内部就会调用本方法写日志，
        # 一旦这里炸了（典型是进程被父 shell 遗弃后 stderr 管道断裂 → BrokenPipeError），
        # 状态行还没来得及写出去就中断，客户端只会看到"连接被关闭且没有任何响应"。
        try:
            sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
            sys.stderr.flush()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass

    # ---- 路由

    def do_GET(self):                          # noqa: N802
        try:
            self._out_cookies = {}
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)
            cfg = load_config()

            if not (path in ("/", "/key", "/sessions", "/new")
                    or path.startswith("/i/")):
                self._send(404, '<p>没有这个页面。<a href="/">回到对话</a></p>')
                return

            # 图片单独放行：Opera 的转码服务器抓 <img> 时不带 Cookie，
            # 靠 URL 里的 ?t= 签名认人；两者都没有才拒绝。
            if path.startswith("/i/"):
                ident = path[3:]
                token = query.get("t", [""])[0]
                if not self._authorized(cfg) and not image_token_ok(cfg, ident, token):
                    self._send(403, '<p>图片不可访问。<a href="/">回到对话</a></p>')
                    return
                full = query.get("full", ["0"])[0] == "1"
                if not full:
                    cached = load_thumb(ident)
                    if cached:
                        self._send_image(cached)
                        return
                url = load_image_url(ident)
                if not url:
                    self._send(404, '<p>图片不存在。<a href="/">回到对话</a></p>')
                    return
                if full:
                    self._redirect(url)          # ?full=1 才是原图
                    return
                data = fetch_and_thumb(url, cfg, ident)
                if data:
                    self._send_image(data)
                else:
                    self._redirect(url)          # 缩不了就直跳原图，总比一片空白好
                return

            # 访问口令闸门：其余页面未授权一律只看得到口令输入页
            if not self._authorized(cfg):
                self._send(200, render_auth_page())
                return

            if path == "/key":
                reset = query.get("reset", ["0"])[0] == "1"
                self._send(200, render_key_page(reset=reset))
                return

            if not cfg["api_key"]:
                self._send(200, render_key_page())
                return

            if path == "/new":
                # 新建会话：清掉当前会话指针，下一条消息会按它的前 3 字开新会话
                self._queue_cookie(COOKIE_SID, "")
                self._redirect("/")
                return

            if path == "/sessions":
                use = query.get("use", [""])[0]
                dele = query.get("del", [""])[0]
                if use:
                    if find_session(use):
                        self._queue_cookie(COOKIE_SID, use)
                        self._redirect("/")
                    else:
                        self._redirect("/sessions")
                    return
                if dele:
                    delete_session(dele)
                    if self._sid() == dele:
                        self._queue_cookie(COOKIE_SID, "")
                    self._redirect("/sessions")
                    return
                self._send(200, render_sessions_page(cfg, current=self._sid()))
                return

            # path == "/"
            src = query.get("src", [""])[0]
            if src:
                # 切换搜索来源：写 Cookie 后 PRG 回首页，点一下就换，不占版面
                if src == "off" or src in (cfg.get("search_providers") or {}):
                    self._queue_cookie(COOKIE_SRC, src)
                self._redirect("/")
                return

            img = query.get("img", [""])[0]
            if img:
                # 配图总开关：写 Cookie 后 PRG 回首页。只认 on/off，别的一律忽略。
                if img in ("on", "off"):
                    self._queue_cookie(COOKIE_IMG, img)
                self._redirect("/")
                return

            vis = query.get("vis", [""])[0]
            if vis:
                # 识图方式切换：写 Cookie 后 PRG 回首页。只认 native/bridge。
                if vis in ("native", "bridge"):
                    self._queue_cookie(COOKIE_VIS, vis)
                self._redirect("/")
                return

            path_obj = self._current_path()
            records = read_records(path_obj) if path_obj else []
            name = (meta_of(path_obj).get("name") if path_obj else "") or ""
            cookies = self._cookies_in()
            source = cookies.get(COOKIE_SRC, "")
            image = cookies.get(COOKIE_IMG, "")
            vision = cookies.get(COOKIE_VIS, "")
            err = query.get("err", [""])[0]
            notice = ('<p class="m n">图片链接无效，请用 http/https 地址。</p>'
                      if err == "image" else "")
            self._send(200, render_chat_page(cfg, records, name=name,
                                             notice=notice, source=source,
                                             image=image, vision=vision))
        except Exception as exc:               # noqa: BLE001
            self._friendly_error(exc)

    def do_POST(self):                         # noqa: N802
        try:
            self._out_cookies = {}
            path = urlparse(self.path).path.rstrip("/") or "/"
            form = self._form()
            cfg = load_config()

            if path == "/auth":
                want = (cfg.get("access_code") or "").strip()
                if not want:
                    self._redirect("/")            # 没设口令就没什么可验的
                    return
                if (form.get("code") or "").strip() == want:
                    self._grant(cfg)
                    self._redirect("/")
                else:
                    time.sleep(1)                  # 失败节流，拖慢暴力尝试
                    self._send(200, render_auth_page('<p class="m n">口令不正确。</p>'))
                return

            if path == "/key":
                if not self._authorized(cfg):
                    self._redirect("/")
                    return
                key = (form.get("api_key") or "").strip()
                if not key:
                    self._send(200, render_key_page('<p class="m n">Key 不能为空。</p>'))
                    return
                save_config(key)
                self._grant(cfg)
                self._redirect("/")
                return

            if path == "/send":
                if not self._authorized(cfg):
                    self._redirect("/")
                    return
                raw_image = (form.get("image") or "").strip()
                image_url = valid_image_url(raw_image)
                if raw_image and not image_url:
                    self._redirect("/?err=image")
                    return
                message = (form.get("message") or "").strip()[:MAX_INPUT]
                if not message and not image_url:
                    self._redirect("/")
                    return
                if not message:
                    message = "描述这张图片。"
                if not cfg["api_key"]:
                    self._redirect("/key")
                    return

                # 会话：继续当前会话；没有就按「首条消息前 3 字」新建一个
                path_obj = self._current_path()
                if path_obj is None:
                    name = session_name(message)
                    if not name:
                        self._redirect("/")
                        return
                    path_obj = new_session(name)
                    self._queue_cookie(COOKIE_SID, path_obj.stem)

                ident = ""
                if image_url:
                    try:
                        ident = save_image_ref(image_url)
                    except OSError:
                        self._redirect("/?err=image")
                        return
                # 识图桥：贴图先让识图模型转成文字描述，描述替代 image 块进
                # 上下文（页面照常显示原图，历史回放省 token）。走不走桥由
                # vision_bridge_on 决定——页面 ?vis= 切换的 Cookie 优先，
                # 没写时跟随配置 vision_bridge；桥开着但没配识图或描述失败
                # → 退回原 image 块（DeepSeek 原生多模态）。
                image_desc = ""
                if image_url and ident and vision_bridge_on(
                        cfg, self._cookies_in().get(COOKIE_VIS, "")):
                    raw = _download_image(image_url, cfg,
                                          float(cfg.get("vision_timeout") or 15),
                                          referer_of(image_url))
                    if raw:
                        try:
                            image_desc = vision_describe_image(cfg, raw)
                            print("[识图] 贴图描述完成（%d 字）" % len(image_desc),
                                  flush=True)
                        except Exception as exc:            # noqa: BLE001
                            print("[识图] 描述失败，退回原生多模态：%s"
                                  % str(exc)[:70], flush=True)
                user_rec = {"role": "user",
                            "content": build_user_content(
                                message, "" if image_desc else image_url),
                            "ts": int(time.time())}
                if ident:
                    user_rec["image_id"] = ident
                if image_desc:
                    user_rec["image_desc"] = image_desc
                append_records(path_obj, [user_rec])

                history = transcript(path_obj, cfg)
                cookies = self._cookies_in()
                source = cookies.get(COOKIE_SRC, "")
                img_on = image_on(cfg, cookies.get(COOKIE_IMG, ""))
                # 配图先搜后答：先拿到图，才能在 system 里如实告诉模型「末尾会附图」。
                # 否则模型会回答「爱丽丝不能发图」，页面又在下面硬贴两张，自相矛盾。
                # 否定指令（「别贴图」）已经在 wants_images 里被否决，这里不用再判一次。
                # 本会话贴过的图全部排除：og/Bing 缓存会把同一批 URL 原样捞回，
                # 不排除的话用户换三次措辞也拿到同一张错图（2026-11-29 实测）。
                past_urls = set()
                for rec in read_records(path_obj):
                    for ident in (rec.get("images") or []):
                        u = load_image_url(str(ident))
                        if u:
                            past_urls.add(u)
                if image_url:
                    past_urls.add(image_url)
                found = (search_supplementary(cfg, message, bool(image_url), history,
                                              source=source, exclude=past_urls)
                         if img_on and not image_url else [])
                started = time.time()
                reply, err, added = call_deepseek(
                    cfg, history, source=source, want_images=img_on,
                    system_suffix=image_notice(len(found)),
                    # 能力声明前置：人设原文不动，靠它在前面覆盖「此路不通」的兜底。
                    system_prefix=channel_capability())
                elapsed = time.time() - started

                # 回答成功才落图；失败就把搜到的结果丢掉，不留孤儿 .url
                if not err and found:
                    extra = attach_images(cfg, found)
                    if extra:
                        for rec in reversed(added):
                            if rec.get("role") == "assistant":
                                if not rec.get("images"):     # 官方已给图就不叠加
                                    rec["images"] = extra
                                break

                # 落库：这一轮新产生的全部消息（含工具调用轮），出错再补一条提示
                append_records(path_obj, added)
                if err:
                    append_records(path_obj, [{"role": "note",
                                               "content": f"{err}（耗时 {elapsed:.0f} 秒）",
                                               "ts": int(time.time())}])
                self._redirect("/")
                return

            self._send(404, '<p>没有这个地址。<a href="/">回到对话</a></p>')
        except Exception as exc:               # noqa: BLE001
            self._friendly_error(exc)

    def _friendly_error(self, exc: Exception) -> None:
        """任何内部异常都返回可读页面，绝不吐 Python 堆栈给功能机。"""
        try:                                   # log_message 自己也可能出错，必须包在 try 内
            self.log_message("ERROR %r", exc)
        except Exception:
            pass
        try:
            self._send(
                500,
                '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<title>出错了</title></head><body>'
                '<p class="m n">服务端出错了，请返回重试。</p>'
                '<p><a href="/">回到对话</a></p></body></html>',
            )
        except Exception:
            pass


# ---------------------------------------------------------------- 入口


def main() -> int:
    parser = argparse.ArgumentParser(description="NokiaWeb 极简 AI 对话页")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    args = parser.parse_args()

    try:                                       # Windows 控制台中文输出
        # line_buffering：stdout 被重定向到文件或后台任务时默认是块缓冲，
        # 启动横幅会一直看不到。显式开行缓冲，日志与终端行为才一致。
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CHAT_DIR.mkdir(parents=True, exist_ok=True)

    cfg = load_config()

    code = (cfg.get("access_code") or "").strip()
    if code and len(code) < MIN_ACCESS_CODE:
        print(f"  [警告] access_code 只有 {len(code)} 位，建议至少 {MIN_ACCESS_CODE} 位，否则容易被猜中")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print("NokiaWeb 服务已启动")
    print(f"  地址： http://127.0.0.1:{args.port}/")
    if not cfg["api_key"]:
        print("  状态： 尚未配置 API Key，首次访问会显示输入页")
    else:
        print("  状态： API Key 已配置（来源：%s）" % (
            "环境变量" if os.environ.get("DEEPSEEK_API_KEY") else CONFIG_FILE
        ))
    print("  会话： 服务端 data/chat/*.jsonl（每个会话一个文件，完整上下文）")
    print("  口令： %s" % ("已启用（首次访问需输入）" if code else "未启用 —— 暴露公网前请设置 access_code"))
    ready = selectable_providers(cfg)
    try:
        search_on = (bool(cfg.get("web_search"))
                     and int(cfg.get("web_search_max_uses") or 0) > 0
                     and bool(ready))
    except (TypeError, ValueError):
        search_on = False
    active = resolve_source(cfg, "")
    active_sp = (cfg.get("search_providers") or {}).get(active) or {}
    if search_on and provider_type(active_sp, active) == "deepseek":
        search_desc = "开（官方服务端搜索）"
    elif search_on:
        search_desc = "开（来源 %s，最多 %s 次）" % (
            "/".join(ready), cfg.get("web_search_max_uses"))
    else:
        search_desc = "关（可用来源：%s）" % ("/".join(provider_names(cfg)) or "无")
    print("  联网： %s" % search_desc)
    try:
        img_max = int(cfg.get("image_result_max") or 0)
    except (TypeError, ValueError):
        img_max = 0
    if img_max <= 0:
        img_desc = "关"
    elif imgproc.HAVE_PIL:
        img_desc = "开（最多 %d 张，缩到 %s px）" % (img_max, cfg.get("image_thumb_px"))
    else:
        img_desc = "开但未装 Pillow，只能直跳原图（可能显示为色块）"
    print("  配图： %s；补图=LLM 检索词 + 多源 RRF 融合 + 确定性过滤" % img_desc)
    if vision_ready(cfg):
        bridge = ("贴图默认走桥（页面可切）" if cfg.get("vision_bridge")
                  else "贴图默认走主模型多模态（页面可切桥）")
        print("  识图桥： %s / %s" % (cfg.get("vision_model"), bridge))
    else:
        print("  识图： 未配置（贴图走主模型多模态，配图不质检）")
    # 文字提问补图走哪条链路——出图不对时先看这一行
    img_mode = str(cfg.get("image_search") or "off").strip().lower()
    img_src = {
        "official": "ddgs 主源 + safebooru/og 补充 + 多候选 RRF 融合",
        "bing": "Bing 兜底 + 多候选 RRF 融合",
        "off": "关（文字提问不配图）",
    }.get(img_mode, "关（未知取值 %s）" % img_mode)
    print("  补图： %s" % img_src)
    # 人设单独打一行：怀疑「提示词没生效」时，先看这里是不是 0 字
    sp_len = len((cfg.get("system_prompt") or "").strip())
    print("  人设： %s" % (f"{sp_len} 字（system_prompt 已加载）" if sp_len
                          else "空 —— 模型默认人格，请在 config.json 填 system_prompt"))
    print("  停止： Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
