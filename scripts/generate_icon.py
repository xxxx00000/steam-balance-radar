"""Generate crisp supersampled desktop app icon (.png + multi-size .ico)."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "app" / "static" / "assets"


def build_icon() -> tuple[Path, Path]:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer squircle background (rich neutral charcoal -> cobalt vertical sheen)
    pad = 24
    radius = 112
    draw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=radius, fill=(20, 22, 28, 255))

    # Inner subtle top highlight border
    draw.rounded_rectangle(
        [pad + 3, pad + 3, size - pad - 3, size - pad - 3],
        radius=radius - 3,
        outline=(255, 255, 255, 34),
        width=4,
    )

    # Subtle cobalt accent glow band inside top-left
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.ellipse([48, 36, 360, 320], fill=(37, 99, 235, 72))
    odraw.ellipse([190, 210, 464, 464], fill=(22, 163, 74, 56))
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    # Minimal geometric balance radar ring
    cx, cy = 256, 256
    draw.ellipse([cx - 148, cy - 148, cx + 148, cy + 148], outline=(255, 255, 255, 42), width=6)
    draw.ellipse([cx - 92, cy - 92, cx + 92, cy + 92], outline=(255, 255, 255, 28), width=4)

    # Crisp ascending arbitrage trend line + terminal dot
    pts = [(132, 316), (206, 268), (274, 294), (376, 174)]
    draw.line(pts, fill=(59, 130, 246, 255), width=26, joint="curve")
    draw.line(pts, fill=(244, 244, 245, 255), width=12, joint="curve")

    # Nodes on trend vertices
    for x, y in pts[:-1]:
        draw.ellipse([x - 14, y - 14, x + 14, y + 14], fill=(244, 244, 245, 255))

    # Highlighted emerald target node at peak
    px, py = pts[-1]
    draw.ellipse([px - 28, py - 28, px + 28, py + 28], fill=(34, 197, 94, 90))
    draw.ellipse([px - 18, py - 18, px + 18, py + 18], fill=(34, 197, 94, 255), outline=(255, 255, 255, 255), width=4)

    # Downsample with Lanczos for crisp anti-aliased edges
    icon_256 = img.resize((256, 256), Image.Resampling.LANCZOS)
    png_path = ASSETS_DIR / "app_icon.png"
    ico_path = ASSETS_DIR / "app_icon.ico"

    icon_256.save(png_path, format="PNG")
    icon_256.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return png_path, ico_path


if __name__ == "__main__":
    p, i = build_icon()
    print("Generated:", p, i)
