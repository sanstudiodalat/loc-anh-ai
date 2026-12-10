"""Generate app icon (.png, .icns on macOS, .ico on Windows) for Lọc Ảnh AI by Sanstudiodalat."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont


def generate_logo_png(out_path: Path, size: int = 512) -> Path:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded deep navy-obsidian background with indigo-blue border
    pad = int(size * 0.04)
    radius = int(size * 0.22)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(14, 18, 30, 255),
        outline=(79, 134, 247, 255),
        width=max(5, size // 56),
    )

    # Outer cyan-blue lens ring
    cx, cy = size // 2, int(size * 0.43)
    r1 = int(size * 0.24)
    draw.ellipse([cx - r1, cy - r1, cx + r1, cy + r1], outline=(56, 189, 248, 255), width=max(7, size // 34))

    # Inner indigo-violet lens core
    r2 = int(size * 0.14)
    draw.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], fill=(79, 70, 229, 235), outline=(165, 180, 252, 255), width=max(3, size // 75))

    # Vibrant emerald-mint AI sparkle
    sr = int(size * 0.046)
    sx, sy = cx + int(r1 * 0.72), cy - int(r1 * 0.72)
    draw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(16, 185, 129, 255), outline=(167, 243, 208, 255), width=max(2, size // 128))

    # "SAN" text at bottom
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", int(size * 0.13))
    except Exception:
        font = ImageFont.load_default()
    text = "SAN"
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    draw.text(((size - tw) // 2, int(size * 0.72)), text, fill=(241, 245, 249, 255), font=font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def generate_macos_icns(png_path: Path, icns_path: Path) -> Path | None:
    if sys.platform != "darwin":
        return None
    iconset_dir = icns_path.parent / "AppIcon.iconset"
    iconset_dir.mkdir(parents=True, exist_ok=True)
    base = Image.open(png_path)
    for sz in (16, 32, 64, 128, 256, 512):
        base.resize((sz, sz), Image.Resampling.LANCZOS).save(iconset_dir / f"icon_{sz}x{sz}.png")
        if sz <= 256:
            sz2 = sz * 2
            base.resize((sz2, sz2), Image.Resampling.LANCZOS).save(iconset_dir / f"icon_{sz}x{sz}@2x.png")
    res = subprocess.run(
        ["iconutil", "-c", "icns", str(iconset_dir), "-o", str(icns_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    return icns_path if res.returncode == 0 and icns_path.is_file() else None


def generate_windows_ico(png_path: Path, ico_path: Path) -> Path:
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    base = Image.open(png_path)
    base.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    png = generate_logo_png(root / "static" / "logo.png")
    icns = generate_macos_icns(png, root / "build" / "app.icns")
    ico = generate_windows_ico(png, root / "build" / "app.ico")
    print("PNG:", png)
    print("ICNS:", icns)
    print("ICO:", ico)
