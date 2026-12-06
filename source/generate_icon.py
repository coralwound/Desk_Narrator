"""DeskNarrator（桌面旁白君）原创高质感应用图标生成器。

设计理念：
- 贴合 Linear 暗黑美学与《史丹利的寓言》式“暗中观察的戏精旁白”主题；
- 采用纯矢量内外蒙版差集工艺在 1024x1024（局部 2x=2048 超采样）画布绘制，零接缝、零折线毛刺：
  1. 深炭黑圆角底座 + 顶部冷光微雕描边 + 极克制冷蓝氛围光；
  2. 一体成型冷白极简对话气泡轮廓（右下角利落尖尾无缝过渡）+ 深邃视窗内底；
  3. 居中“全知观察者之眼”：刀锋收角几何杏仁眼睑 + 平滑冷蓝渐变虹膜 (#5E6AD2) + 琥珀金狡黠高光 (#F5C451)；
- LANCZOS 高质量缩放到 16/24/32/48/64/128/256 全 7 档尺寸封装为 assets/app.ico，
  并在根目录输出高清预览图 icon_preview.png。
"""
from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT_DIR = Path(__file__).resolve().parent
ASSETS_DIR = ROOT_DIR / "assets"
ICO_PATH = ASSETS_DIR / "app.ico"
PREVIEW_PATH = ROOT_DIR / "icon_preview.png"

ICO_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def _rounded_rect_mask(size: int, margin: int, radius: int) -> Image.Image:
    """用 2x 超采样生成边缘绝对平滑的圆角矩形 Alpha 蒙版。"""
    s2 = size * 2
    mask2 = Image.new("L", (s2, s2), 0)
    d = ImageDraw.Draw(mask2)
    m2 = margin * 2
    d.rounded_rectangle([(m2, m2), (s2 - m2, s2 - m2)], radius=radius * 2, fill=255)
    return mask2.resize((size, size), Image.Resampling.LANCZOS)


def _create_base_gradient(size: int) -> Image.Image:
    """生成深炭黑微渐变底板（中心偏上柔和微亮，四角沉稳炭黑）。"""
    small = 256
    img = Image.new("RGBA", (small, small))
    px = img.load()
    cx, cy = small * 0.5, small * 0.28
    max_d = small * 0.85

    for y in range(small):
        ny = y / float(small - 1)
        for x in range(small):
            dist = min(1.0, math.hypot(x - cx, y - cy) / max_d)
            t = 0.65 * dist + 0.35 * ny
            r = int(round(30 * (1.0 - t) + 11 * t))
            g = int(round(34 * (1.0 - t) + 13 * t))
            b = int(round(46 * (1.0 - t) + 18 * t))
            px[x, y] = (r, g, b, 255)

    return img.resize((size, size), Image.Resampling.BICUBIC)


def _create_vertical_gradient(size: int, top_rgb: tuple[int, int, int], mid_rgb: tuple[int, int, int], bot_rgb: tuple[int, int, int]) -> Image.Image:
    """生成三段式平滑纵向渐变图（用于精细边框与冷白金属光泽）。"""
    small = 256
    img = Image.new("RGBA", (1, small))
    px = img.load()
    for y in range(small):
        t = y / float(small - 1)
        if t < 0.5:
            k = t * 2.0
            c0, c1 = top_rgb, mid_rgb
        else:
            k = (t - 0.5) * 2.0
            c0, c1 = mid_rgb, bot_rgb
        r = int(round(c0[0] * (1.0 - k) + c1[0] * k))
        g = int(round(c0[1] * (1.0 - k) + c1[1] * k))
        b = int(round(c0[2] * (1.0 - k) + c1[2] * k))
        px[0, y] = (r, g, b, 255)
    return img.resize((size, size), Image.Resampling.BICUBIC)


def _draw_radial_glow(size: int, cx: float, cy: float, radius: float, color: tuple[int, int, int], max_alpha: int, power: float = 2.0) -> Image.Image:
    """绘制柔和径向光晕层。"""
    small = 256
    scale = small / float(size)
    scx, scy, sr = cx * scale, cy * scale, radius * scale
    img = Image.new("RGBA", (small, small), (0, 0, 0, 0))
    px = img.load()
    r0, g0, b0 = color
    for y in range(small):
        for x in range(small):
            d = math.hypot(x - scx, y - scy) / sr
            if d < 1.0:
                a = int(round(max_alpha * ((1.0 - d) ** power)))
                if a > 0:
                    px[x, y] = (r0, g0, b0, a)
    return img.resize((size, size), Image.Resampling.BICUBIC)


def _sample_eye_polygon(cx: float, cy: float, half_w: float, half_h: float, steps: int = 160) -> list[tuple[float, float]]:
    """采样刀锋收角的几何杏仁眼轮廓点集。"""
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        u = -1.0 + 2.0 * (i / float(steps))
        x = cx + u * half_w
        y = cy - half_h * (max(0.0, math.cos(u * math.pi * 0.5)) ** 1.42)
        pts.append((x, y))
    for i in range(steps + 1):
        u = 1.0 - 2.0 * (i / float(steps))
        x = cx + u * half_w
        y = cy + half_h * (max(0.0, math.cos(u * math.pi * 0.5)) ** 1.42)
        pts.append((x, y))
    return pts


def _make_bubble_mask(s2: int, bx0: int, by0: int, bx1: int, by1: int, br: int, tail_pts: list[tuple[int, int]]) -> Image.Image:
    """绘制一体成型的对话气泡实心蒙版（圆角矩形 + 右下角尾角无接缝合并）。"""
    mask = Image.new("L", (s2, s2), 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle([(bx0, by0), (bx1, by1)], radius=br, fill=255)
    d.polygon(tail_pts, fill=255)
    return mask


def _create_iris_gradient(size: int, cx: float, cy: float, radius: float) -> Image.Image:
    """生成带通透深邃质感的冷蓝虹膜渐变层。"""
    small = 256
    scale = small / float(size)
    scx, scy, sr = cx * scale, cy * scale, radius * scale
    img = Image.new("RGBA", (small, small), (0, 0, 0, 0))
    px = img.load()
    for y in range(small):
        for x in range(small):
            dx = x - scx
            dy = y - scy
            d = math.hypot(dx, dy) / sr
            if d <= 1.05:
                # 顶部偏亮天青冷蓝 #8FA0FF，中环标准 Linear 蓝 #5E6AD2，边缘深靛 #3B449C
                bias = max(0.0, min(1.0, (dy / sr + 1.0) * 0.5))
                ring = min(1.0, d)
                r = int(round(145 * (1.0 - ring * 0.55) * (1.0 - bias * 0.25) + 46 * (ring * 0.55)))
                g = int(round(162 * (1.0 - ring * 0.55) * (1.0 - bias * 0.25) + 56 * (ring * 0.55)))
                b = int(round(252 * (1.0 - ring * 0.35) + 150 * (ring * 0.35)))
                px[x, y] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), 255)
    return img.resize((size, size), Image.Resampling.BICUBIC)


def render_master_icon(size: int = 1024) -> Image.Image:
    """在 1024x1024 画布渲染高锐度无接缝 DeskNarrator 主图标。"""
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 1. 圆角炭黑底板 + 细腻微光外描边
    margin = int(size * 0.052)
    radius = int(size * 0.22)
    border_w = int(size * 0.015)

    outer_mask = _rounded_rect_mask(size, margin, radius)
    inner_mask = _rounded_rect_mask(size, margin + border_w, max(10, radius - border_w))

    base_layer = _create_base_gradient(size)
    base_layer.putalpha(outer_mask)
    canvas = Image.alpha_composite(canvas, base_layer)

    # 2. 克制的底部氛围微光（Linear 冷蓝）
    glow = _draw_radial_glow(size, size * 0.50, size * 0.45, size * 0.42, (94, 106, 210), max_alpha=62, power=2.2)
    glow.putalpha(ImageChops.multiply(glow.getchannel("A"), inner_mask))
    canvas = Image.alpha_composite(canvas, glow)

    # 3. 顶部微光外框
    border_layer = _create_vertical_gradient(size, (84, 95, 128), (44, 50, 68), (26, 29, 40))
    border_layer.putalpha(ImageChops.subtract(outer_mask, inner_mask))
    canvas = Image.alpha_composite(canvas, border_layer)

    # 4. 2x 超采样前景（2048x2048）：一体成型矢量差集气泡 + 刀锋对称眼睑
    s2 = size * 2
    fg2 = Image.new("RGBA", (s2, s2), (0, 0, 0, 0))

    bx0, by0 = int(s2 * 0.175), int(s2 * 0.205)
    bx1, by1 = int(s2 * 0.825), int(s2 * 0.725)
    br = int(s2 * 0.135)
    stroke = int(s2 * 0.032)

    # 外气泡蒙版与内缩气泡蒙版，通过纯矢量差集获得绝对无缝丝滑的连续白边！
    tail_outer = [
        (int(s2 * 0.585), by1 - int(stroke * 1.4)),
        (int(s2 * 0.755), int(s2 * 0.845)),
        (int(s2 * 0.745), by1 - int(stroke * 1.6)),
    ]
    tail_inner = [
        (int(s2 * 0.618), by1 - stroke - 8),
        (int(s2 * 0.720), int(s2 * 0.780)),
        (int(s2 * 0.712), by1 - stroke - 8),
    ]
    bubble_outer_mask = _make_bubble_mask(s2, bx0, by0, bx1, by1, br, tail_outer)
    bubble_inner_mask = _make_bubble_mask(
        s2, bx0 + stroke, by0 + stroke, bx1 - stroke, by1 - stroke, max(16, br - stroke), tail_inner
    )
    bubble_stroke_mask = ImageChops.subtract(bubble_outer_mask, bubble_inner_mask)

    # 4a) 气泡投影
    shadow = Image.new("RGBA", (s2, s2), (0, 0, 0, 125))
    shadow_mask = bubble_outer_mask.transform(
        (s2, s2), Image.Transform.AFFINE, (1, 0, 0, 0, 1, -28)
    ).filter(ImageFilter.GaussianBlur(radius=38))
    shadow.putalpha(shadow_mask)
    fg2 = Image.alpha_composite(fg2, shadow)

    # 4b) 气泡内深邃视窗底板
    bubble_fill = Image.new("RGBA", (s2, s2), (10, 12, 18, 248))
    bubble_fill.putalpha(bubble_inner_mask)
    fg2 = Image.alpha_composite(fg2, bubble_fill)

    # 4c) 气泡无缝冷白微渐变描边（纯白 -> 柔和银白，质感更高级）
    bubble_stroke_img = _create_vertical_gradient(s2, (250, 252, 255), (235, 240, 248), (206, 214, 228))
    bubble_stroke_img.putalpha(bubble_stroke_mask)
    fg2 = Image.alpha_composite(fg2, bubble_stroke_img)

    # 5. 气泡中央：“全知观察者之眼”（矢量内外杏仁差集，彻底零毛刺！）
    ecx, ecy = s2 * 0.50, s2 * 0.465
    eye_hw_out, eye_hh_out = s2 * 0.230, s2 * 0.145
    eye_hw_in, eye_hh_in = s2 * 0.194, s2 * 0.112

    eye_outer_mask = Image.new("L", (s2, s2), 0)
    ImageDraw.Draw(eye_outer_mask).polygon(
        _sample_eye_polygon(ecx, ecy, eye_hw_out, eye_hh_out), fill=255
    )
    eye_inner_mask = Image.new("L", (s2, s2), 0)
    ImageDraw.Draw(eye_inner_mask).polygon(
        _sample_eye_polygon(ecx, ecy, eye_hw_in, eye_hh_in), fill=255
    )
    eyelid_mask = ImageChops.subtract(eye_outer_mask, eye_inner_mask)

    # 5a) 眼腔深微蓝底色（被眼腔内蒙版严格裁剪）
    eye_bg = Image.new("RGBA", (s2, s2), (18, 22, 36, 255))
    eye_bg.putalpha(eye_inner_mask)
    fg2 = Image.alpha_composite(fg2, eye_bg)

    # 5b) 虹膜冷蓝渐变 + 居中深邃瞳孔 + 琥珀金高光（全部严格裁在眼腔内，极具电影感）
    iris_r = s2 * 0.104
    iris_circle_mask = Image.new("L", (s2, s2), 0)
    ImageDraw.Draw(iris_circle_mask).ellipse(
        [(ecx - iris_r, ecy - iris_r), (ecx + iris_r, ecy + iris_r)], fill=255
    )
    iris_clipped = ImageChops.multiply(iris_circle_mask, eye_inner_mask)
    iris_layer = _create_iris_gradient(s2, ecx, ecy, iris_r)
    iris_layer.putalpha(iris_clipped)
    fg2 = Image.alpha_composite(fg2, iris_layer)

    # 瞳孔与高光点（同样裁在眼腔内）
    eye_details = Image.new("RGBA", (s2, s2), (0, 0, 0, 0))
    ed = ImageDraw.Draw(eye_details)
    pupil_r = s2 * 0.050
    ed.ellipse([(ecx - pupil_r, ecy - pupil_r), (ecx + pupil_r, ecy + pupil_r)], fill=(10, 12, 19, 255))

    # 主高光：琥珀金微芒（戏精旁白灵魂点睛）
    sp_cx, sp_cy, sp_r = ecx + s2 * 0.036, ecy - s2 * 0.034, s2 * 0.025
    ed.ellipse([(sp_cx - sp_r, sp_cy - sp_r), (sp_cx + sp_r, sp_cy + sp_r)], fill=(247, 200, 82, 255))
    # 副高光：冷白微反光
    m_cx, m_cy, m_r = ecx - s2 * 0.030, ecy + s2 * 0.028, s2 * 0.011
    ed.ellipse([(m_cx - m_r, m_cy - m_r), (m_cx + m_r, m_cy + m_r)], fill=(238, 244, 255, 225))
    eye_details.putalpha(ImageChops.multiply(eye_details.getchannel("A"), eye_inner_mask))
    fg2 = Image.alpha_composite(fg2, eye_details)

    # 5c) 叠加刀锋对称冷白眼睑（平滑从冷白过渡到淡银，零接缝毛刺）
    eyelid_img = _create_vertical_gradient(s2, (252, 253, 255), (236, 241, 249), (195, 204, 222))
    eyelid_img.putalpha(eyelid_mask)
    fg2 = Image.alpha_composite(fg2, eyelid_img)

    # 降采样合成到 1024x1024 主画布
    fg_1024 = fg2.resize((size, size), Image.Resampling.LANCZOS)
    canvas = Image.alpha_composite(canvas, fg_1024)
    return canvas


def build_icons() -> tuple[Path, Path]:
    """生成多尺寸 assets/app.ico 与高清预览图 icon_preview.png。"""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    master = render_master_icon(1024)

    preview = master.resize((512, 512), Image.Resampling.LANCZOS)
    preview.save(PREVIEW_PATH, format="PNG", optimize=True)

    sized_imgs: list[Image.Image] = []
    for w, h in ICO_SIZES:
        resized = master.resize((w, h), Image.Resampling.LANCZOS)
        if w <= 24:
            resized = resized.filter(ImageFilter.UnsharpMask(radius=0.6, percent=75, threshold=2))
        sized_imgs.append(resized)

    largest = sized_imgs[-1]
    others = sized_imgs[:-1]
    largest.save(
        ICO_PATH,
        format="ICO",
        sizes=ICO_SIZES,
        append_images=others,
    )
    return ICO_PATH, PREVIEW_PATH


if __name__ == "__main__":
    ico, prev = build_icons()
    print(f"已生成多尺寸应用图标: {ico} ({ico.stat().st_size} 字节)")
    print(f"已生成高清图标预览图: {prev} ({prev.stat().st_size} 字节)")
