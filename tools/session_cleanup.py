#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""session_cleanup.py · 会话文件查看与清理工具（可复用）

会话文件命名规范：
    data/sessions/<创建日期 YYYY-MM-DD>/<创建时刻 HHMM>-<完整 sid>.json

设计原则：**默认只预览，不删任何东西。**
真要清理必须显式加 --yes；且默认是"移入 _trash 回收目录"而不是真删，
只有再加 --purge 才执行不可恢复的删除。

用法：
    # 查看全部会话（按创建时间倒序）
    python tools/session_cleanup.py list

    # 预览：删除 7 天前的会话（不会真删）
    python tools/session_cleanup.py prune --days 7

    # 确认后执行（移入 _trash，可恢复）
    python tools/session_cleanup.py prune --days 7 --yes

    # 只保留最近 20 个
    python tools/session_cleanup.py prune --keep 20 --yes

    # 只清理没有任何消息的空会话
    python tools/session_cleanup.py prune --empty --yes

    # 彻底删除（不可恢复）
    python tools/session_cleanup.py prune --days 7 --yes --purge

    # 清空回收目录
    python tools/session_cleanup.py purge-trash --yes
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SESSION_DIR = BASE_DIR / "data" / "sessions"
TRASH_DIR = SESSION_DIR / "_trash"


def human_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def load_meta(path: Path) -> dict:
    """读取会话元数据；文件损坏时用文件时间兜底，保证工具不会因坏文件崩掉。"""
    meta = {"created": path.stat().st_mtime, "title": "", "message_count": None,
            "updated": None, "broken": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            meta.update({
                "created": float(data.get("created") or meta["created"]),
                "updated": data.get("updated"),
                "title": str(data.get("title") or ""),
                "message_count": data.get("message_count"),
            })
            if meta["message_count"] is None and isinstance(data.get("messages"), list):
                meta["message_count"] = len(data["messages"])
    except Exception:
        meta["broken"] = True
    return meta


def scan() -> list[dict]:
    """扫描全部会话文件（不含 _trash），按创建时间倒序。"""
    if not SESSION_DIR.exists():
        return []
    items = []
    for path in SESSION_DIR.rglob("*.json"):
        if TRASH_DIR in path.parents or path.suffix == ".tmp":
            continue
        if path.name.endswith(".tmp"):
            continue
        meta = load_meta(path)
        meta["path"] = path
        meta["size"] = path.stat().st_size
        items.append(meta)
    items.sort(key=lambda m: m["created"], reverse=True)
    return items


def print_table(items: list[dict]) -> None:
    if not items:
        print("  （没有会话）")
        return
    print(f"  {'创建时间':<17} {'条数':>4} {'字节':>7}  标题 / 文件名")
    print("  " + "-" * 66)
    for m in items:
        n = "?" if m["message_count"] is None else str(m["message_count"])
        title = m["title"] or ("(空会话)" if n in ("0", "?") else "")
        if m["broken"]:
            title = "[文件损坏] " + title
        rel = m["path"].relative_to(SESSION_DIR)
        print(f"  {human_time(m['created']):<17} {n:>4} {m['size']:>7}  {title}")
        print(f"  {'':<17} {'':>4} {'':>7}  {rel}")
    total = sum(m["size"] for m in items)
    print("  " + "-" * 66)
    print(f"  共 {len(items)} 个会话，合计 {total} 字节（{total/1024:.1f} KB）")


def select(items: list[dict], days, keep, empty) -> list[dict]:
    now = time.time()
    if days is not None:
        cutoff = now - days * 86400
        return [m for m in items if m["created"] < cutoff]
    if keep is not None:
        return items[keep:]
    if empty:
        return [m for m in items if (m["message_count"] or 0) == 0]
    return []


def do_delete(targets: list[dict], purge: bool) -> None:
    if not purge:
        TRASH_DIR.mkdir(parents=True, exist_ok=True)
    moved = 0
    for m in targets:
        src = m["path"]
        try:
            if purge:
                src.unlink()
            else:
                dst = TRASH_DIR / src.name
                if dst.exists():                       # 撞名加时间戳后缀
                    dst = TRASH_DIR / f"{src.stem}-{int(time.time())}{src.suffix}"
                shutil.move(str(src), str(dst))
            moved += 1
        except Exception as exc:                       # noqa: BLE001
            print(f"  [失败] {src.name}: {type(exc).__name__} {exc}")
    verb = "彻底删除" if purge else "移入 _trash"
    print(f"\n  已{verb} {moved} 个会话。")
    if not purge:
        print(f"  回收目录：{TRASH_DIR}")
        print("  确认无误后可用 `purge-trash --yes` 彻底清掉。")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="会话文件查看与清理")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("list", help="列出全部会话")

    p_prune = sub.add_parser("prune", help="清理会话（默认只预览）")
    p_prune.add_argument("--days", type=float, help="删除创建时间早于 N 天的会话")
    p_prune.add_argument("--keep", type=int, help="只保留最近 N 个会话")
    p_prune.add_argument("--empty", action="store_true", help="只删没有任何消息的空会话")
    p_prune.add_argument("--yes", action="store_true", help="确认执行（缺省只预览）")
    p_prune.add_argument("--purge", action="store_true", help="彻底删除而非移入 _trash")

    p_trash = sub.add_parser("purge-trash", help="清空 _trash 回收目录")
    p_trash.add_argument("--yes", action="store_true", help="确认执行")

    args = parser.parse_args()

    print("=" * 70)
    print(f"会话目录：{SESSION_DIR}")
    print("=" * 70)

    if args.action == "list":
        items = scan()
        print(f"\n现有会话（按创建时间倒序）\n")
        print_table(items)
        return 0

    if args.action == "purge-trash":
        if not TRASH_DIR.exists():
            print("\n  _trash 目录不存在，无需清理。")
            return 0
        files = [p for p in TRASH_DIR.rglob("*") if p.is_file()]
        size = sum(p.stat().st_size for p in files)
        print(f"\n  _trash 中有 {len(files)} 个文件，合计 {size} 字节。")
        if not files:
            return 0
        if not args.yes:
            print("\n  仅预览。加 --yes 才会真的删除。")
            return 0
        # 逐个删除并核实结果。
        # 不要用 shutil.rmtree(..., ignore_errors=True)：它会把删除失败彻底吞掉，
        # 导致"报告已删除、文件其实还在"——实测在受限环境下就踩过这个坑。
        failures: list[tuple[str, Exception]] = []
        for p in files:
            try:
                p.unlink()
            except Exception as exc:                   # noqa: BLE001
                failures.append((p.name, exc))
        try:
            if TRASH_DIR.exists() and not any(TRASH_DIR.iterdir()):
                TRASH_DIR.rmdir()
        except OSError:
            pass

        if TRASH_DIR.exists():
            remain = [p for p in TRASH_DIR.rglob("*") if p.is_file()]
            print(f"\n  [警告] 未能删除 _trash，仍有 {len(remain)} 个文件。")
            for name, exc in failures[:5]:
                print(f"    {name}: {type(exc).__name__} {exc}")
            print("  删除可能被环境安全策略拦截，请在普通终端里重试。")
            return 1

        print(f"\n  已彻底删除 _trash（{len(files)} 个文件）。")
        return 0

    # prune
    if args.days is None and args.keep is None and not args.empty:
        print("\n  请至少指定 --days / --keep / --empty 之一。")
        return 2

    items = scan()
    targets = select(items, args.days, args.keep, args.empty)

    print(f"\n现有会话 {len(items)} 个，命中条件的 {len(targets)} 个：\n")
    print_table(targets)

    if not targets:
        print("\n  没有需要清理的会话。")
        return 0

    if not args.yes:
        print("\n  ── 以上仅为预览，未删除任何文件 ──")
        print("  确认无误后，在命令末尾加 --yes 执行（默认移入 _trash，可恢复）。")
        return 0

    do_delete(targets, purge=args.purge)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
