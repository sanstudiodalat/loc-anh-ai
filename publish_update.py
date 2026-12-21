"""Generate manifest.json for remote hot-updates."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

FILES_TO_PUBLISH = [
    "matcher.py",
    "visual_matcher.py",
    "ocr_reader.py",
    "gemini_reader.py",
    "static/index.html",
    "static/logo.png",
]


def main() -> int:
    if len(sys.argv) < 2:
        print("Cách dùng: python3 publish_update.py <version> [notes] [base_url]")
        print("Ví dụ:    python3 publish_update.py 1.0.1 'Cải thiện tốc độ lọc' https://raw.githubusercontent.com/user/repo/main/")
        return 1

    version = sys.argv[1]
    notes = sys.argv[2] if len(sys.argv) > 2 else ""
    base_url = sys.argv[3] if len(sys.argv) > 3 else ""

    root = Path(__file__).resolve().parent
    files_meta: dict[str, dict[str, str]] = {}
    for rel in FILES_TO_PUBLISH:
        p = root / rel
        if p.is_file():
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            files_meta[rel] = {"sha256": sha}

    manifest = {
        "version": version,
        "notes": notes,
        "base_url": base_url,
        "files": files_meta,
    }
    out = root / "manifest.json"
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Đã tạo {out} (version {version}, {len(files_meta)} file).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
