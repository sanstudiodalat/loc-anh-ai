"""Lightweight hot-update engine for Lọc Ảnh AI by Sanstudiodalat."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import ssl
import tempfile
from urllib.parse import urljoin
from urllib.request import Request, urlopen

BUNDLED_VERSION = "1.0.10"
# You can set a default manifest URL here before building .app / .exe
DEFAULT_UPDATE_URL = "https://raw.githubusercontent.com/sanstudiodalat-dot/loc-anh-ai/main/manifest.json"

APP_DATA_DIR = Path.home() / ".loc_anh_ai"
UPDATES_DIR = APP_DATA_DIR / "updates"
CONFIG_FILE = APP_DATA_DIR / "config.json"
LOCAL_MANIFEST_FILE = UPDATES_DIR / "manifest.json"

ALLOWED_UPDATE_FILES = {
    "matcher.py",
    "visual_matcher.py",
    "ocr_reader.py",
    "gemini_reader.py",
    "static/index.html",
    "static/logo.png",
}


def parse_version(v: str) -> tuple[int, ...]:
    cleaned = v.strip().lstrip("vV")
    parts: list[int] = []
    for p in cleaned.split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def get_current_version() -> tuple[str, bool]:
    """Return (active_version, is_hot_updated). Auto-cleans stale hot-updates <= BUNDLED_VERSION."""
    if LOCAL_MANIFEST_FILE.is_file():
        try:
            data = json.loads(LOCAL_MANIFEST_FILE.read_text(encoding="utf-8"))
            ver = str(data.get("version") or BUNDLED_VERSION)
            if parse_version(ver) > parse_version(BUNDLED_VERSION):
                return ver, True
            # Stale or already-bundled hot-update: clean up automatically
            shutil.rmtree(UPDATES_DIR, ignore_errors=True)
        except Exception:
            pass
    return BUNDLED_VERSION, False


def get_update_url() -> str:
    if CONFIG_FILE.is_file():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            url = str(cfg.get("update_url") or "").strip()
            if url:
                return url
        except Exception:
            pass
    return DEFAULT_UPDATE_URL


def save_update_url(url: str) -> None:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = {}
    if CONFIG_FILE.is_file():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    cfg["update_url"] = url.strip()
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _fetch_bytes(url: str, timeout: int = 15) -> bytes:
    req = Request(url, headers={"User-Agent": "LocAnhAI-Updater/1.0", "Cache-Control": "no-cache"})
    with urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return resp.read()


def check_for_update(manifest_url: str | None = None) -> dict:
    url = (manifest_url or get_update_url()).strip()
    if not url:
        raise ValueError("Chưa cấu hình link file manifest.json cập nhật từ xa.")
    if manifest_url:
        save_update_url(url)

    raw = _fetch_bytes(url)
    remote = json.loads(raw.decode("utf-8"))
    latest_ver = str(remote.get("version") or "").strip()
    if not latest_ver:
        raise ValueError("File manifest.json từ xa thiếu trường 'version'.")

    current_ver, is_hot = get_current_version()
    has_update = parse_version(latest_ver) > parse_version(current_ver)
    return {
        "has_update": has_update,
        "current_version": current_ver,
        "bundled_version": BUNDLED_VERSION,
        "is_hot_updated": is_hot,
        "latest_version": latest_ver,
        "notes": str(remote.get("notes") or ""),
        "update_url": url,
        "manifest": remote,
    }


def apply_hot_update(manifest_url: str | None = None) -> dict:
    info = check_for_update(manifest_url)
    remote = info["manifest"]
    files_spec = remote.get("files") or {}
    if not isinstance(files_spec, dict) or not files_spec:
        raise ValueError("File manifest.json không có danh sách file cập nhật.")

    base_url = str(remote.get("base_url") or info["update_url"]).strip()
    if not base_url.endswith("/") and "manifest.json" in base_url:
        base_url = base_url.rsplit("/", 1)[0] + "/"

    with tempfile.TemporaryDirectory() as tmp:
        stage_dir = Path(tmp) / "stage"
        stage_dir.mkdir(parents=True, exist_ok=True)

        updated_files: list[str] = []
        for rel_path, meta in files_spec.items():
            if rel_path not in ALLOWED_UPDATE_FILES:
                continue
            file_url = str((meta or {}).get("url") or urljoin(base_url, rel_path))
            data = _fetch_bytes(file_url, timeout=30)

            expected_sha = str((meta or {}).get("sha256") or "").strip().lower()
            if expected_sha:
                actual_sha = hashlib.sha256(data).hexdigest().lower()
                if actual_sha != expected_sha:
                    raise ValueError(f"Lỗi kiểm tra SHA-256 cho {rel_path}.")

            if rel_path.endswith(".py"):
                compile(data.decode("utf-8"), rel_path, "exec")

            target = stage_dir / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            updated_files.append(rel_path)

        if not updated_files:
            raise ValueError("Không có file hợp lệ nào được tải về.")

        UPDATES_DIR.mkdir(parents=True, exist_ok=True)
        for rel_path in updated_files:
            src = stage_dir / rel_path
            dst = UPDATES_DIR / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        LOCAL_MANIFEST_FILE.write_text(
            json.dumps(
                {
                    "version": info["latest_version"],
                    "notes": info["notes"],
                    "files": updated_files,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return {
        "ok": True,
        "version": info["latest_version"],
        "notes": info["notes"],
        "updated_files": updated_files,
        "restart_required": True,
    }


def reset_hot_updates() -> None:
    if UPDATES_DIR.exists():
        shutil.rmtree(UPDATES_DIR, ignore_errors=True)
