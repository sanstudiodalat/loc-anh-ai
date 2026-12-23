"""Build standalone desktop app (.app on macOS, .exe on Windows) using PyInstaller."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

from make_icon import generate_logo_png, generate_macos_icns, generate_windows_ico


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = Path(__file__).resolve().parent
    sep = ";" if sys.platform.startswith("win") else ":"
    static_arg = f"{root / 'static'}{sep}static"

    logo_png = generate_logo_png(root / "static" / "logo.png")
    app_name = "Lọc Ảnh AI by Sanstudiodalat"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--name",
        app_name,
        "--add-data",
        static_arg,
        str(root / "server.py"),
    ]
    if sys.platform == "darwin":
        icns = generate_macos_icns(logo_png, root / "build" / "app.icns")
        if icns:
            cmd.extend(["--icon", str(icns)])
        ocr_bin = root / "bin" / "ocr_helper"
        ocr_src = root / "ocr_helper.swift"
        if not ocr_bin.is_file() and ocr_src.is_file():
            ocr_bin.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["swiftc", "-O", str(ocr_src), "-o", str(ocr_bin)], check=False)
        if ocr_bin.is_file():
            cmd.extend(["--add-binary", f"{ocr_bin}:bin"])
        cmd.extend(["--osx-bundle-identifier", "com.sanstudiodalat.locanhai", "--windowed"])
    elif sys.platform.startswith("win"):
        ico = generate_windows_ico(logo_png, root / "build" / "app.ico")
        cmd.extend(["--onefile", "--windowed", "--icon", str(ico)])

    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(root), check=False)
    if res.returncode == 0:
        # Auto-clean temporary PyInstaller build artifacts & redundant unpacked folder
        shutil.rmtree(root / "build" / app_name, ignore_errors=True)
        spec_file = root / f"{app_name}.spec"
        if spec_file.is_file():
            spec_file.unlink(missing_ok=True)
        if sys.platform == "darwin":
            shutil.rmtree(root / "dist" / app_name, ignore_errors=True)
        print(f"\nBuild thành công! Kiểm tra thư mục dist/{app_name}")
    else:
        print("\nBuild thất bại. Hãy chắc chắn đã cài PyInstaller: pip install pyinstaller", file=sys.stderr)
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
