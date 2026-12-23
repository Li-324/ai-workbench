"""把 docs/images 下的页面截图合成为 README 首屏演示动图（docs/images/demo.gif）。

依赖 Pillow（仅开发期工具，不在生产 requirements 内）：
    pip install pillow
用法：
    python backend/scripts/make_demo_gif.py
"""
from __future__ import annotations

import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    print("请先安装 Pillow：pip install pillow")
    sys.exit(1)

ROOT = Path(__file__).resolve().parents[2]
IMG_DIR = ROOT / "docs" / "images"
OUT = IMG_DIR / "demo.gif"

WIDTH = 1200
CAPTION_H = 52
FRAME_MS = 2400

FRAMES = [
    ("login.png", "登录：JWT + 角色权限（admin / analyst / viewer）"),
    ("chat.png", "智能助手：多模型流式对话 · RAG 知识库检索与引用溯源"),
    ("knowledge.png", "知识库：按章节切块 · 向量检索 · 按角色密级过滤"),
    ("reports.png", "报表中心：预计算指标 + AI 解读 + 数字回填校验"),
    ("admin.png", "系统管理：注入「数据缺失」故障，演练监控告警"),
    ("monitor-fault.png", "监控面板：巡检发现「今日数据未到达」，告警推送飞书"),
]

FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]


def load_font(size: int):
    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def build_frame(src: Path, caption: str, font, small_font) -> Image.Image:
    img = Image.open(src).convert("RGB")
    ratio = WIDTH / img.width
    img = img.resize((WIDTH, int(img.height * ratio)), Image.LANCZOS)

    canvas = Image.new("RGB", (WIDTH, img.height + CAPTION_H), (15, 28, 46))
    canvas.paste(img, (0, 0))
    draw = ImageDraw.Draw(canvas)
    # 左侧强调条 + 说明文字
    draw.rectangle([0, img.height, 6, img.height + CAPTION_H], fill=(75, 155, 245))
    draw.text((24, img.height + 13), caption, font=font, fill=(255, 255, 255))
    brand = "Insight Workbench · 演示"
    bbox = draw.textbbox((0, 0), brand, font=small_font)
    draw.text((WIDTH - (bbox[2] - bbox[0]) - 22, img.height + 17), brand, font=small_font, fill=(131, 148, 172))
    return canvas


def main() -> int:
    font = load_font(21)
    small_font = load_font(15)
    frames = []
    for name, caption in FRAMES:
        src = IMG_DIR / name
        if not src.is_file():
            print(f"缺少截图 {src}，请先运行 frontend/scripts/screenshots.mjs")
            return 1
        frame = build_frame(src, caption, font, small_font)
        # 每帧独立调色板（256 色、无抖动）以控制 GIF 体积
        frames.append(frame.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE))

    frames[0].save(
        OUT,
        save_all=True,
        append_images=frames[1:],
        duration=FRAME_MS,
        loop=0,
        optimize=True,
        disposal=2,
    )
    size_kb = OUT.stat().st_size / 1024
    print(f"已生成 {OUT}（{len(frames)} 帧, {size_kb:.0f} KB, 尺寸 {frames[0].size}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
