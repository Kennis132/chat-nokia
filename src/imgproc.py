"""图片缩略：把远程图片缩成功能机能显示的小 JPEG。

为什么必须缩：Opera Mini 经转码器取图，原图常见 800~2000px，
转码器转不完就只下发一个平均色块（OBML 的 I chunk），屏幕上是一片纯色。
所以宁可服务端先缩，也不要把原图直接丢给手机。

Pillow 是可选依赖：没装时 HAVE_PIL 为 False，调用方退回「直接跳原图」，
而不是报错——本项目原本零依赖，不能因为缩图把服务弄挂。
"""
from __future__ import annotations

import io

try:
    from PIL import Image, ImageOps
    HAVE_PIL = True
except Exception:          # ImportError 之外还有 DLL 加载失败的情况
    HAVE_PIL = False


DEFAULT_WIDTH = 220        # 页面 <img width="220">，留 20px 余量给边距
DEFAULT_QUALITY = 85
MAX_BYTES = 60000          # 超过这个体积在功能机上容易出问题
MAX_PIXELS = 40_000_000    # 防解压炸弹（约 8000×5000）
_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS") if HAVE_PIL else None


def _flatten(im):
    """透明通道先铺白底再转 RGB：透明像素直接转 RGB 会变成黑块。"""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def size_of(raw: bytes) -> tuple[int, int] | None:
    """只读文件头拿像素尺寸（不整图解码，几十毫秒）；失败返回 None。

    用途：在挑选配图时挡掉 32×32 的站点图标 —— 它们同样是合法 og:image，
    但放到 240px 的页面上就是一张糊点，比没有图更糟。
    """
    if not HAVE_PIL or not raw:
        return None
    try:
        im = Image.open(io.BytesIO(raw))
        return im.size
    except Exception:
        return None


def shrink(raw: bytes, width: int = DEFAULT_WIDTH, quality: int = DEFAULT_QUALITY,
           max_bytes: int = MAX_BYTES) -> bytes | None:
    """把图片字节缩成宽 width 的小 JPEG；失败返回 None（调用方退回原图）。

    只缩不放：原图比 width 窄时保持原尺寸。体积超标时逐级降质量。
    """
    if not HAVE_PIL or not raw:
        return None
    try:
        im = Image.open(io.BytesIO(raw))
        if im.width * im.height > MAX_PIXELS:
            return None
        im = ImageOps.exif_transpose(im)      # 手机拍的照片方向靠 EXIF，不转就是歪的
        im = _flatten(im)
        if im.width > width:
            height = max(1, round(im.height * width / im.width))
            im = im.resize((width, height), _LANCZOS)
        smallest = None
        for q in (quality, max(60, quality - 10), max(50, quality - 20)):
            buf = io.BytesIO()
            # 非渐进式：旧客户端对 progressive JPEG 支持差
            im.save(buf, "JPEG", quality=q, optimize=True, progressive=False)
            data = buf.getvalue()
            smallest = data
            if len(data) <= max_bytes:
                return data
        return smallest                        # 极端情况下给最小的一份，仍远小于原图
    except Exception:
        return None
