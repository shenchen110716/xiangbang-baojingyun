#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 www.xbbzp.com 的社交分享卡片图 web/public/www/og-cover.png。

为什么要有这张图：微信 / QQ / 钉钉 抓 og:image 时基本不渲染 SVG，
站上原来的 og:image 指向 favicon.svg，发到群里缩略图是空白的。

为什么是居中排版：og:image 的标准比例是 1.91:1，但**微信聊天里的链接卡片
缩略图是居中方形裁切**——1200×630 只有中间 630×630 会被看到。所以所有
文字都排在中央这块方形安全区内，左右两侧只留背景肌理。改版面时别绕过
build() 末尾那道安全区断言，它就是用来挡这件事的。

用法（在 Demo 仓库根目录）：
    python3 web/scripts/make-www-og-cover.py

改字改色只改下面 TEXT / 颜色常量，别手工 PS 这张图。
配色和字样取自 web/public/www/index.html 里的 :root 变量和 .hero 样式，
改站上主色时这里要跟着改，否则卡片和网站会脱节。
"""

import io
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

# ---------- 输出 ----------
W, H = 1200, 630  # og:image 的标准比例 1.91:1
OUT = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "public", "www", "og-cover.png"
)
MAX_BYTES = 300_000  # 微信抓取有大小限制，过大就不渲染
SAFE_X0, SAFE_X1 = (W - H) // 2, (W + H) // 2  # 微信方形裁切后还看得见的横向范围

# ---------- 配色：抄自 index.html 的 :root ----------
NAVY = (0x1C, 0x2E, 0x52)  # --navy
AMBER = (0xE2, 0x96, 0x0A)  # --amber
AMBER_INK = (0x7A, 0x4C, 0x02)  # --amber-ink
WHITE = (0xFF, 0xFF, 0xFF)

# ---------- 文案：全部取自页面现成的话，不要在这里新编 ----------
TEXT_EYEBROW_LAT = "XIANGBANGBANG"  # 导航 .brand-sub（拉丁段走等宽字体）
TEXT_EYEBROW_CJK = "· 灵活用工服务"  # 同上的中文段，必须走中文字体，否则是豆腐块
TEXT_MARK = "响"  # 导航 .brand-mark
TEXT_MAIN = "响帮帮"  # 首页 <h1> 第一行
TEXT_SUB = "零工界的嘀嘀"  # 首页 <h1> 第二行
TEXT_TAG = "灵活用工与参保管理"  # <title> 里的定位语
TEXT_URL = "www.xbbzp.com"

# ---------- 字体 ----------
# 站上 --cjk 首选 PingFang SC；这台机器上没有 PingFang 时退到同为苹果黑体的
# Hiragino Sans GB（W6 当粗体、W3 当常规），两者观感接近。
# 每个候选是 (路径, 粗体 face index, 常规 face index)。只检查文件存在是不够的：
# 同名 ttc 在不同系统上 face 的数量和顺序都可能不同，所以下面真去打开试一次。
CJK_CANDIDATES = [
    ("/System/Library/Fonts/PingFang.ttc", 4, 1),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 2, 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0, 0),
    # Debian/Ubuntu 的 fonts-noto-cjk 实际落点（face 2 = SC，别用 face 0，那是 JP）
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2, 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2, 2),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0, 0),
]
MONO_CANDIDATES = [
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]

# 一个几乎不可能被实现的私用区码位：字体画它时一定是 .notdef（豆腐块方框），
# 拿它的点阵当"豆腐块长什么样"的样本，就能判断别的字是不是也掉进了 .notdef。
TOFU_PROBE = ""
TOFU_PROBE_2 = "\U000ffffd"  # 第二个一定没映射的码位，用来确认 probe 本身可信


def _openable(path, index):
    try:
        ImageFont.truetype(path, 40, index=index)
        return True
    except Exception:
        return False


def fc_match_cjk():
    """让 fontconfig 自己报一个中文字体，覆盖没列进候选的 Linux 发行版。"""
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", "sans-serif:lang=zh-cn"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    path = out.stdout.strip()
    return path if path and os.path.exists(path) else None


def pick_cjk():
    candidates = list(CJK_CANDIDATES)
    fallback = fc_match_cjk()
    if fallback:
        candidates.append((fallback, 0, 0))
    for path, bold_idx, regular_idx in candidates:
        if os.path.exists(path) and _openable(path, bold_idx) and _openable(path, regular_idx):
            return path, bold_idx, regular_idx
    sys.exit(
        "找不到可用的中文字体，渲染出来会是豆腐块。请先装一个 CJK 字体"
        "（Debian/Ubuntu: apt install fonts-noto-cjk），或把它加进 CJK_CANDIDATES。"
    )


def pick_mono():
    for path in MONO_CANDIDATES:
        if os.path.exists(path) and _openable(path, 0):
            return path
    return None


CJK_PATH, CJK_BOLD, CJK_REGULAR = pick_cjk()
MONO_PATH = pick_mono()


def cjk(size, bold=True):
    return ImageFont.truetype(CJK_PATH, size, index=CJK_BOLD if bold else CJK_REGULAR)


def mono(size):
    if MONO_PATH:
        return ImageFont.truetype(MONO_PATH, size)
    return cjk(size, bold=False)


def assert_renderable(text, font, label):
    """确认字体真有这些字形，而不是画成豆腐块方框。"""
    tofu = bytes(font.getmask(TOFU_PROBE))
    if tofu != bytes(font.getmask(TOFU_PROBE_2)):
        # 这个字体给私用区配了真字形，拿它当基准就测不出豆腐块了，宁可响亮地失败
        sys.exit(
            f"{label}：字体 {font.getname()} 给 {TOFU_PROBE!r} 配了真字形，"
            "豆腐块自检失效，请换一个未映射的码位做 TOFU_PROBE"
        )
    missing = [ch for ch in text if ch.strip() and bytes(font.getmask(ch)) == tofu]
    if missing:
        sys.exit(f"{label}：字体 {font.getname()} 缺字形 {missing}，会渲染成豆腐块方框")


def draw_tracked(draw, xy, text, font, fill, tracking=0, anchor="ls"):
    """带字距的逐字绘制；返回绘制总宽度。"""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill, anchor=anchor)
        x += draw.textlength(ch, font=font) + tracking
    return x - tracking - xy[0]


def tracked_width(draw, text, font, tracking=0):
    if not text:
        return 0
    return sum(draw.textlength(ch, font=font) for ch in text) + tracking * (len(text) - 1)


def build():
    img = Image.new("RGB", (W, H), NAVY)

    # --- 背景斜纹：抄 .hero::before 的 repeating-linear-gradient(-35deg, amber 14%) ---
    # 画在单独图层上，再用自上而下的渐变 mask 让它向下淡出（对应 CSS 的 mask-image）。
    stripes = Image.new("L", (W, H), 0)
    sd = ImageDraw.Draw(stripes)
    period, bar = 34, 14  # 和 CSS 里的 0 14px / 14px 34px 一致
    # -35deg ≈ 从左下往右上，用斜线近似：沿 x 方向以 period 为步长画斜条
    for i in range(-H * 2, W + H * 2, period):
        sd.polygon(
            [(i, H), (i + bar, H), (i + bar + int(H / 0.7), 0), (i + int(H / 0.7), 0)],
            fill=255,
        )
    fade = Image.linear_gradient("L").rotate(180).resize((W, H))  # 上亮下暗
    # CSS 那边是 amber 14% 再乘 0.35 不透明度，折算过来就是这么淡——只作肌理，别抢字
    fade = fade.point(lambda v: int(v * 0.085))
    stripes = Image.composite(fade, Image.new("L", (W, H), 0), stripes)
    img.paste(Image.new("RGB", (W, H), AMBER), (0, 0), stripes)

    draw = ImageDraw.Draw(img, "RGBA")

    f_mark = cjk(40, bold=True)
    f_eyebrow_lat = mono(19)
    f_eyebrow_cjk = cjk(19, bold=False)
    f_main = cjk(168, bold=True)
    f_sub = cjk(58, bold=True)
    f_tag = cjk(31, bold=False)
    f_url = mono(23)

    # 豆腐块自检放在落笔之前：缺字形就别画了
    for text, font, label in [
        (TEXT_MARK, f_mark, "品牌方块"),
        (TEXT_MAIN, f_main, "主字样"),
        (TEXT_SUB, f_sub, "副标题"),
        (TEXT_TAG, f_tag, "定位语"),
        (TEXT_EYEBROW_CJK, f_eyebrow_cjk, "顶部小字·中文段"),
        (TEXT_EYEBROW_LAT, f_eyebrow_lat, "顶部小字·拉丁段"),
        (TEXT_URL, f_url, "域名"),
    ]:
        assert_renderable(text, font, label)

    cx = W / 2
    ink = []  # 记下每一行的横向范围，最后断言都落在方形安全区里

    def centered(y, text, font, fill, tracking=0):
        w = tracked_width(draw, text, font, tracking)
        draw_tracked(draw, (cx - w / 2, y), text, font, fill, tracking)
        ink.append((cx - w / 2, cx + w / 2))

    # --- 顶部：品牌方块 + 小字，整组居中 ---
    mark_size, mark_top, gap = 74, 62, 24
    eyebrow_lat_w = tracked_width(draw, TEXT_EYEBROW_LAT, f_eyebrow_lat, 2.2)
    eyebrow_cjk_w = tracked_width(draw, TEXT_EYEBROW_CJK, f_eyebrow_cjk, 2.2)
    row_w = mark_size + gap + eyebrow_lat_w + 14 + eyebrow_cjk_w
    x = cx - row_w / 2
    draw.rounded_rectangle(
        [x, mark_top, x + mark_size, mark_top + mark_size], radius=17, fill=AMBER
    )
    draw.text(
        (x + mark_size / 2, mark_top + mark_size / 2 + 1),
        TEXT_MARK,
        font=f_mark,
        fill=AMBER_INK,
        anchor="mm",
    )
    ey = mark_top + mark_size / 2 + 8
    x += mark_size + gap
    x += draw_tracked(draw, (x, ey), TEXT_EYEBROW_LAT, f_eyebrow_lat, AMBER, 2.2) + 14
    draw_tracked(draw, (x, ey), TEXT_EYEBROW_CJK, f_eyebrow_cjk, AMBER, 2.2)
    ink.append((cx - row_w / 2, cx + row_w / 2))

    # --- 主字样「响帮帮」：缩到 300px 宽、被裁成方形也要一眼认得出 ---
    centered(362, TEXT_MAIN, f_main, WHITE, tracking=10)

    # --- 副标题：两侧各一道琥珀短横，整组居中 ---
    sub_w = tracked_width(draw, TEXT_SUB, f_sub, 3)
    rule_y, rule_len, rule_gap = 428, 52, 26
    draw_tracked(draw, (cx - sub_w / 2, rule_y), TEXT_SUB, f_sub, AMBER, 3, anchor="lm")
    for x0 in (cx - sub_w / 2 - rule_gap - rule_len, cx + sub_w / 2 + rule_gap):
        draw.rectangle([x0, rule_y - 2, x0 + rule_len, rule_y + 3], fill=AMBER)
    ink.append((cx - sub_w / 2 - rule_gap - rule_len, cx + sub_w / 2 + rule_gap + rule_len))

    # --- 定位语 ---
    centered(512, TEXT_TAG, f_tag, WHITE + (190,), tracking=2.5)

    # --- 域名 ---
    centered(566, TEXT_URL, f_url, WHITE + (115,), tracking=1.6)

    # 版面断言：所有内容都必须活过微信那一刀居中方形裁切
    for left, right in ink:
        if left < SAFE_X0 or right > SAFE_X1:
            sys.exit(
                f"有内容横跨 [{left:.0f},{right:.0f}]，超出方形安全区 "
                f"[{SAFE_X0},{SAFE_X1}]，微信裁完会缺字"
            )

    return img


def save(img):
    out = os.path.normpath(OUT)
    assert img.size == (W, H), f"尺寸是 {img.size}，应为 {(W, H)}"

    # 先在内存里出片、量好大小，确认合格再落盘——失败时别把仓库里那张好图毁了
    def encode(im):
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        return buf.getvalue()

    data = encode(img)
    if len(data) > MAX_BYTES:
        # 这张图只有几块纯色 + 文字，减到 256 色肉眼看不出差别，体积能掉一个量级
        data = encode(img.convert("P", palette=Image.ADAPTIVE, colors=256))
    if len(data) > MAX_BYTES:
        sys.exit(
            f"出片 {len(data)} 字节，超过 {MAX_BYTES}，微信可能不渲染；"
            f"{out} 保持原样未改动"
        )
    with open(out, "wb") as fh:
        fh.write(data)
    print(f"{out}  {W}x{H}  {len(data)} 字节  字体={CJK_PATH}")


if __name__ == "__main__":
    save(build())
