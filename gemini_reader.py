"""Gemini Vision API reader to extract photo filenames/codes from client images."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
import json
import os
from pathlib import Path
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image, ImageOps

APP_DATA_DIR = Path.home() / ".loc_anh_ai"
CONFIG_FILE = APP_DATA_DIR / "config.json"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_MAX_IMAGE_DIM = 1280


def _load_config() -> dict:
    if CONFIG_FILE.is_file():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def get_gemini_config() -> tuple[str, str]:
    """Return (api_key, model) from config.json or GEMINI_API_KEY env var."""
    cfg = _load_config()
    key = str(cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
    model = str(cfg.get("gemini_model") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    return key, model


def save_gemini_config(api_key: str, model: str | None = None) -> None:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = _load_config()
    cfg["gemini_api_key"] = api_key.strip()
    if model:
        cfg["gemini_model"] = model.strip()
    elif "gemini_model" not in cfg:
        cfg["gemini_model"] = DEFAULT_GEMINI_MODEL
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def mask_api_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:6]}...{key[-4:]}"


def _encode_image_to_jpeg_b64(c_path: Path | None, c_img: object | None) -> str | None:
    img_obj = c_img
    opened = False
    try:
        if img_obj is None and c_path is not None and c_path.is_file():
            img_obj = Image.open(c_path)
            opened = True
        if img_obj is None:
            return None
        img = ImageOps.exif_transpose(img_obj).convert("RGB")
        img.thumbnail((_MAX_IMAGE_DIM, _MAX_IMAGE_DIM), Image.Resampling.BILINEAR)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None
    finally:
        if opened and img_obj is not None:
            try:
                img_obj.close()
            except Exception:
                pass


def _build_prompt(sample_stems: list[str] | None = None) -> str:
    hint = ""
    if sample_stems:
        samples = ", ".join(sample_stems[:8])
        hint = f"\nVí dụ định dạng tên file trong thư mục RAW gốc: {samples}."
    return (
        "Hãy đọc TẤT CẢ tên file ảnh hoặc mã số ảnh hiển thị trong bức ảnh này "
        "(thường xuất hiện trên ảnh chụp màn hình điện thoại, iPhone Photos, Google Drive, Zalo, Finder...)."
        f"{hint}\n"
        "Chỉ trả về các tên file hoặc mã ảnh đọc được, mỗi mã trên 1 dòng, KHÔNG giải thích thêm.\n"
        "Bỏ qua các thông số máy ảnh (như ISO, f/2.8, 1/500s, 70mm, SONY ILCE-7M4, ngày giờ, dung lượng MB).\n"
        "Nếu trong ảnh hoàn toàn không có tên file hay mã ảnh nào, trả về đúng chữ: NONE"
    )


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def call_gemini_vision(
    jpeg_b64: str,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    sample_stems: list[str] | None = None,
    timeout: int = 25,
) -> list[str]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": _build_prompt(sample_stems)},
                    {"inline_data": {"mime_type": "image/jpeg", "data": jpeg_b64}},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 256,
        },
    }
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")
        if exc.code == 404 and model != DEFAULT_GEMINI_MODEL:
            return call_gemini_vision(jpeg_b64, api_key, DEFAULT_GEMINI_MODEL, sample_stems=sample_stems, timeout=timeout)
        raise RuntimeError(f"Gemini API HTTP {exc.code}: {err_body[:200]}") from exc
    except URLError as exc:
        raise RuntimeError(f"Lỗi kết nối Gemini API: {exc.reason}") from exc

    candidates = data.get("candidates") or []
    if not candidates:
        return []
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    text = "\n".join(str(p.get("text") or "") for p in parts).strip()
    if not text or text.upper() == "NONE":
        return []

    lines: list[str] = []
    for raw_line in text.splitlines():
        cleaned = re.sub(r"^[\s\-*•\d.)]+", "", raw_line).strip(" \t\r\n`\"',;")
        if cleaned and cleaned.upper() != "NONE":
            lines.append(cleaned)
    return lines


def test_gemini_api_key(api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> dict:
    """Verify Gemini API key with a minimal text request."""
    key = api_key.strip()
    if not key:
        raise ValueError("Vui lòng nhập Gemini API Key.")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    payload = {
        "contents": [{"parts": [{"text": "Reply OK"}]}],
        "generationConfig": {"maxOutputTokens": 8},
    }
    req = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=15, context=_ssl_context()) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {"ok": True, "model": model, "has_candidates": bool(data.get("candidates"))}
    except HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")
        if exc.code == 404 and model != DEFAULT_GEMINI_MODEL:
            return test_gemini_api_key(key, DEFAULT_GEMINI_MODEL)
        raise ValueError(f"Gemini API Key không hợp lệ hoặc lỗi ({exc.code}): {err_body[:180]}") from exc
    except URLError as exc:
        raise ValueError(f"Không kết nối được tới Gemini API: {exc.reason}") from exc


def extract_text_with_gemini(
    items: list[tuple[str, Path | None, object | None]],
    *,
    api_key: str | None = None,
    model: str | None = None,
    sample_stems: list[str] | None = None,
    max_workers: int = 5,
) -> tuple[dict[int, list[str]], list[str]]:
    """Run Gemini Vision on a list of (label, optional_path, optional_pil_image).

    Returns ({index: [lines]}, [errors]).
    """
    cfg_key, cfg_model = get_gemini_config()
    key = (api_key or cfg_key).strip()
    mdl = (model or cfg_model).strip() or DEFAULT_GEMINI_MODEL

    if not items:
        return {}, []
    if not key:
        return {}, ["Chưa cấu hình Gemini API Key (vào nút Gemini AI ở góc trên để nhập key)."]

    lines_by_idx: dict[int, list[str]] = {}
    errors: list[str] = []

    def _worker(idx: int, item: tuple[str, Path | None, object | None]) -> tuple[int, list[str], str | None]:
        _label, c_path, c_img = item
        b64 = _encode_image_to_jpeg_b64(c_path, c_img)
        if not b64:
            return idx, [], None
        try:
            lines = call_gemini_vision(b64, key, mdl, sample_stems=sample_stems)
            return idx, lines, None
        except Exception as exc:
            return idx, [], str(exc)

    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
        futures = [pool.submit(_worker, i, it) for i, it in enumerate(items)]
        for fut in as_completed(futures):
            idx, lines, err = fut.result()
            if lines:
                lines_by_idx[idx] = lines
            if err and err not in errors:
                errors.append(err)

    return lines_by_idx, errors
