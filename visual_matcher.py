"""Visual similarity matching for RAW photos (e.g., when Messenger strips filenames)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Callable

import numpy as np
from PIL import Image, ImageOps

from matcher import RAW_EXTENSIONS

CACHE_DIR = Path.home() / ".cache" / "raw-photo-picker"
THUMB_CACHE_DIR = CACHE_DIR / "thumbs"
SIG_CACHE_FILE = CACHE_DIR / "signatures_v2.json"

_THUMB_SIZE = 256
_DHASH_W = 8
_DHASH_H = 8
_VEC_SIZE = 8
_FINE_SIZE = 28
_CACHE_LOCK = threading.Lock()
_EMBEDDED_SCAN_BYTES = 4 * 1024 * 1024  # Read only first 4MB to find embedded preview JPEG


def _read_raw_orientation(raw_path: Path) -> int:
    """Read EXIF Orientation tag (1..8) from RAW header if readable by Pillow."""
    try:
        with Image.open(raw_path) as raw_img:
            exif = raw_img.getexif()
            val = exif.get(274)
            if isinstance(val, int) and 1 <= val <= 8:
                return val
    except Exception:
        pass
    return 1


def _apply_exif_orientation(img: Image.Image, orientation: int) -> Image.Image:
    if orientation == 2:
        return img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if orientation == 3:
        return img.transpose(Image.Transpose.ROTATE_180)
    if orientation == 4:
        return img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if orientation == 5:
        return img.transpose(Image.Transpose.TRANSPOSE)
    if orientation == 6:
        return img.transpose(Image.Transpose.ROTATE_270)
    if orientation == 7:
        return img.transpose(Image.Transpose.TRANSVERSE)
    if orientation == 8:
        return img.transpose(Image.Transpose.ROTATE_90)
    return img


def _autocrop_screenshot_borders(img: Image.Image) -> Image.Image:
    """Trim solid black/white letterbox borders from screenshots before visual comparison."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 80 or h < 80:
        return img
    arr = np.asarray(rgb, dtype=np.int16)
    # Row/col is considered border if nearly uniform (low std) and very dark or very bright
    row_std = arr.std(axis=(1, 2))
    row_mean = arr.mean(axis=(1, 2))
    col_std = arr.std(axis=(0, 2))
    col_mean = arr.mean(axis=(0, 2))

    is_content_row = ~((row_std < 14) & ((row_mean < 28) | (row_mean > 235)))
    is_content_col = ~((col_std < 14) & ((col_mean < 28) | (col_mean > 235)))

    ys = np.where(is_content_row)[0]
    xs = np.where(is_content_col)[0]
    if len(ys) < h * 0.25 or len(xs) < w * 0.25:
        return img
    y0, y1 = int(ys[0]), int(ys[-1]) + 1
    x0, x1 = int(xs[0]), int(xs[-1]) + 1
    if (y1 - y0) >= h * 0.96 and (x1 - x0) >= w * 0.96:
        return img
    return img.crop((x0, y0, x1, y1))


def _extract_embedded_jpeg(raw_path: Path, min_dim: int = 120) -> Image.Image | None:
    """Fast-path: extract an embedded JPEG preview from a RAW file without full demosaicing."""
    try:
        with raw_path.open("rb") as f:
            buf = f.read(_EMBEDDED_SCAN_BYTES)
    except OSError:
        return None

    best_img: Image.Image | None = None
    best_area = 0
    pos = 0
    # Scan for JPEG SOI markers (FF D8 FF)
    while True:
        start = buf.find(b"\xff\xd8\xff", pos)
        if start == -1:
            break
        # Try up to 4 candidate EOI markers (FF D9) in case of nested EXIF thumbnails
        eoi_pos = start + 3
        for _ in range(4):
            end = buf.find(b"\xff\xd9", eoi_pos)
            if end == -1:
                break
            chunk = buf[start : end + 2]
            try:
                img = Image.open(BytesIO(chunk))
                img.load()
                w, h = img.size
                if w >= min_dim and h >= min_dim and (w * h) > best_area:
                    best_img = img
                    best_area = w * h
                break
            except Exception:
                eoi_pos = end + 2
        pos = start + 3
        # Stop early once we find a solid preview (>= 480px)
        if best_img is not None and best_img.size[0] >= 480:
            break

    if best_img is not None:
        orient = _read_raw_orientation(raw_path)
        if orient != 1:
            best_img = _apply_exif_orientation(best_img, orient)

    return best_img


@dataclass
class VisualSignature:
    dhash_bits: list[int]  # length 128 (64 horiz + 64 vert)
    gray_vec: list[float]  # normalized 8*8 = 64 floats
    rgb_vec: list[float]   # normalized 8*8*3 = 192 floats
    fine_gray: list[float] # normalized 28*28 = 784 floats for Stage 2 shift-tolerant re-ranking


@dataclass
class VisualMatchCandidate:
    raw_path: Path
    similarity: float  # 0.0 .. 100.0
    dhash_sim: float
    color_sim: float


def _ensure_cache_dirs() -> None:
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _thumb_cache_path(src_path: Path, max_size: int = _THUMB_SIZE) -> Path | None:
    try:
        stat = src_path.stat()
    except OSError:
        return None
    key = f"{src_path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{max_size}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return THUMB_CACHE_DIR / f"{digest}.jpg"


def get_or_create_thumbnail(src_path: Path, prefer_jpg_pair: bool = True, max_size: int = _THUMB_SIZE) -> Path | None:
    """Return a readable JPEG thumbnail path for a RAW or regular image file."""
    _ensure_cache_dirs()
    ext = src_path.suffix.lower()

    # Fast path: if RAW has a same-stem JPG/JPEG next to it, use that for decoding
    decode_src = src_path
    if ext in RAW_EXTENSIONS and prefer_jpg_pair:
        for jpg_ext in (".jpg", ".jpeg", ".JPG", ".JPEG"):
            pair = src_path.with_suffix(jpg_ext)
            if pair.is_file():
                decode_src = pair
                break

    cached = _thumb_cache_path(decode_src, max_size=max_size)
    if cached is None:
        return None
    if cached.is_file() and cached.stat().st_size > 0:
        return cached

    # Try Pillow first for non-RAW images
    if decode_src.suffix.lower() not in RAW_EXTENSIONS:
        try:
            with Image.open(decode_src) as img:
                img = ImageOps.exif_transpose(img).convert("RGB")
                img.thumbnail((max_size, max_size), Image.Resampling.BILINEAR)
                img.save(cached, format="JPEG", quality=85)
            return cached
        except Exception:
            pass

    # Fast path 2: extract embedded JPEG preview directly from RAW header/body (15-30x faster than sips)
    if decode_src.suffix.lower() in RAW_EXTENSIONS:
        embedded = _extract_embedded_jpeg(decode_src)
        if embedded is not None:
            try:
                img = ImageOps.exif_transpose(embedded).convert("RGB")
                img.thumbnail((max_size, max_size), Image.Resampling.BILINEAR)
                img.save(cached, format="JPEG", quality=85)
                return cached
            except Exception:
                pass

    # Fallback / RAW path: use macOS built-in sips (Apple ImageIO RAW decoder)
    if sys.platform == "darwin":
        res = subprocess.run(
            ["sips", "-Z", str(max_size), "-s", "format", "jpeg", str(decode_src), "--out", str(cached)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and cached.is_file() and cached.stat().st_size > 0:
            return cached

    return None


def compute_signature_from_image(img: Image.Image, trim_borders: bool = False) -> VisualSignature:
    """Compute multi-scale dHash, luminance-normalized structure, and RGB vector."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    if trim_borders:
        img = _autocrop_screenshot_borders(img)
    gray_full = img.convert("L")

    # 1. Coarse 8x8 dHash (horizontal + vertical gradients on 9x9 grayscale)
    g9 = gray_full.resize((_DHASH_W + 1, _DHASH_H + 1), Image.Resampling.BILINEAR)
    g_arr = np.asarray(g9, dtype=np.int16)
    h_diff = (g_arr[:_DHASH_H, 1:] > g_arr[:_DHASH_H, :-1]).flatten()
    v_diff = (g_arr[1:, :_DHASH_W] > g_arr[:-1, :_DHASH_W]).flatten()
    dhash_bits = np.concatenate([h_diff, v_diff]).astype(np.uint8).tolist()

    # 2. Coarse 8x8 zero-mean unit-norm grayscale (invariant to brightness/color grading)
    g8 = np.asarray(gray_full.resize((_VEC_SIZE, _VEC_SIZE), Image.Resampling.BILINEAR), dtype=np.float32).flatten()
    g8 = g8 - g8.mean()
    g8_norm = float(np.linalg.norm(g8))
    if g8_norm > 1e-6:
        g8 = g8 / g8_norm

    # 3. Coarse 8x8 zero-mean unit-norm RGB
    small = img.resize((_VEC_SIZE, _VEC_SIZE), Image.Resampling.BILINEAR)
    rgb = np.asarray(small, dtype=np.float32).flatten()
    rgb = rgb - rgb.mean()
    norm = float(np.linalg.norm(rgb))
    if norm > 1e-6:
        rgb = rgb / norm

    # 4. Fine 28x28 zero-mean unit-norm grayscale for Stage 2 shift/crop-tolerant matching
    g28 = np.asarray(gray_full.resize((_FINE_SIZE, _FINE_SIZE), Image.Resampling.BILINEAR), dtype=np.float32)
    g28 = g28 - g28.mean()
    g28_norm = float(np.linalg.norm(g28))
    if g28_norm > 1e-6:
        g28 = g28 / g28_norm

    return VisualSignature(
        dhash_bits=dhash_bits,
        gray_vec=[round(float(x), 4) for x in g8],
        rgb_vec=[round(float(x), 4) for x in rgb],
        fine_gray=[round(float(x), 4) for x in g28.flatten()],
    )


def compute_signature_from_path(src_path: Path) -> VisualSignature | None:
    # Ultra-fast path for RAW: compute signature directly from embedded JPEG in memory without disk roundtrip
    if src_path.suffix.lower() in RAW_EXTENSIONS:
        has_pair = any(src_path.with_suffix(ext).is_file() for ext in (".jpg", ".jpeg", ".JPG", ".JPEG"))
        if not has_pair:
            embedded = _extract_embedded_jpeg(src_path)
            if embedded is not None:
                try:
                    return compute_signature_from_image(embedded)
                except Exception:
                    pass

    thumb = get_or_create_thumbnail(src_path)
    if thumb is None:
        return None
    try:
        with Image.open(thumb) as img:
            return compute_signature_from_image(img)
    except Exception:
        return None


def decode_image_bytes(data: bytes, filename_hint: str = "image.jpg") -> Image.Image | None:
    """Decode uploaded image bytes via Pillow, falling back to macOS sips (e.g. for HEIC)."""
    try:
        img = Image.open(BytesIO(data))
        img.load()
        return img
    except Exception:
        pass

    if sys.platform == "darwin":
        suffix = Path(filename_hint).suffix or ".img"
        with tempfile.TemporaryDirectory() as tmp:
            src_tmp = Path(tmp) / f"in{suffix}"
            out_tmp = Path(tmp) / "out.jpg"
            src_tmp.write_bytes(data)
            res = subprocess.run(
                ["sips", "-Z", str(_THUMB_SIZE), "-s", "format", "jpeg", str(src_tmp), "--out", str(out_tmp)],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0 and out_tmp.is_file():
                try:
                    img = Image.open(out_tmp)
                    img.load()
                    return img
                except Exception:
                    return None
    return None


def _load_sig_cache() -> dict[str, dict]:
    with _CACHE_LOCK:
        if not SIG_CACHE_FILE.is_file():
            return {}
        try:
            return json.loads(SIG_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}


def _save_sig_cache(cache: dict[str, dict]) -> None:
    _ensure_cache_dirs()
    with _CACHE_LOCK:
        try:
            tmp_file = SIG_CACHE_FILE.with_suffix(".tmp")
            tmp_file.write_text(json.dumps(cache), encoding="utf-8")
            tmp_file.replace(SIG_CACHE_FILE)
        except Exception:
            pass


def build_raw_visual_index(
    raw_paths: list[Path],
    max_workers: int = 8,
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[Path, VisualSignature]:
    """Compute or load cached visual signatures for all RAW files."""
    cache = _load_sig_cache()
    index: dict[Path, VisualSignature] = {}
    to_compute: list[tuple[Path, str]] = []

    for p in raw_paths:
        try:
            st = p.stat()
            cache_key = f"{p.resolve()}|{st.st_mtime_ns}|{st.st_size}"
        except OSError:
            continue
        cached = cache.get(cache_key)
        if cached and "dhash" in cached and "gray" in cached and "rgb" in cached and "fine" in cached:
            index[p] = VisualSignature(
                dhash_bits=cached["dhash"],
                gray_vec=cached["gray"],
                rgb_vec=cached["rgb"],
                fine_gray=cached["fine"],
            )
        else:
            to_compute.append((p, cache_key))

    total = len(raw_paths)
    done = len(index)
    if progress_cb:
        progress_cb(done, total)

    if to_compute:
        def _worker(item: tuple[Path, str]) -> tuple[Path, str, VisualSignature | None]:
            p, k = item
            return p, k, compute_signature_from_path(p)

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_worker, item) for item in to_compute]
            for fut in as_completed(futures):
                p, k, sig = fut.result()
                done += 1
                if sig is not None:
                    index[p] = sig
                    cache[k] = {
                        "dhash": sig.dhash_bits,
                        "gray": sig.gray_vec,
                        "rgb": sig.rgb_vec,
                        "fine": sig.fine_gray,
                    }
                if progress_cb:
                    progress_cb(done, total)

        _save_sig_cache(cache)

    return index


def _best_shift_ncc(q_2d: np.ndarray, c_2d: np.ndarray, max_shift: int = 3) -> float:
    """Compute max normalized cross-correlation between two 28x28 arrays allowing small crops/shifts."""
    h, w = q_2d.shape
    best = -1.0
    for dy in range(-max_shift, max_shift + 1):
        y1_q = max(0, dy)
        y2_q = min(h, h + dy)
        y1_c = max(0, -dy)
        y2_c = min(h, h - dy)
        for dx in range(-max_shift, max_shift + 1):
            x1_q = max(0, dx)
            x2_q = min(w, w + dx)
            x1_c = max(0, -dx)
            x2_c = min(w, w - dx)
            q_patch = q_2d[y1_q:y2_q, x1_q:x2_q]
            c_patch = c_2d[y1_c:y2_c, x1_c:x2_c]
            denom = float(np.linalg.norm(q_patch) * np.linalg.norm(c_patch))
            if denom > 1e-6:
                ncc = float(np.sum(q_patch * c_patch)) / denom
                if ncc > best:
                    best = ncc
    return max(0.0, min(1.0, best))


def _best_shift_ncc_rotations(q_2d: np.ndarray, c_2d: np.ndarray, max_shift: int = 3) -> float:
    """Max NCC across 0/90/180/270 degree rotations to handle un-rotated RAW previews."""
    best = _best_shift_ncc(q_2d, c_2d, max_shift=max_shift)
    if best >= 0.85:
        return best
    for k in (1, 2, 3):
        rot_sim = _best_shift_ncc(np.rot90(q_2d, k), c_2d, max_shift=max_shift)
        if rot_sim > best:
            best = rot_sim
    return best


def compute_pair_visual_similarity(query_img: Image.Image, raw_path: Path) -> float | None:
    """Quickly compute rotation-tolerant visual similarity (0..100) between a client image and one RAW file."""
    r_sig = compute_signature_from_path(raw_path)
    if r_sig is None:
        return None
    base_img = _autocrop_screenshot_borders(ImageOps.exif_transpose(query_img).convert("RGB"))
    r_dhash = np.asarray(r_sig.dhash_bits, dtype=np.uint8)
    r_rgb = np.asarray(r_sig.rgb_vec, dtype=np.float32)
    r_2d = np.asarray(r_sig.fine_gray, dtype=np.float32).reshape((_FINE_SIZE, _FINE_SIZE))

    best = 0.0
    for angle in (0, 90, 180, 270):
        q_rot = base_img if angle == 0 else base_img.rotate(angle, expand=True)
        q_sig = compute_signature_from_image(q_rot)
        q_dhash = np.asarray(q_sig.dhash_bits, dtype=np.uint8)
        q_rgb = np.asarray(q_sig.rgb_vec, dtype=np.float32)
        q_2d = np.asarray(q_sig.fine_gray, dtype=np.float32).reshape((_FINE_SIZE, _FINE_SIZE))

        d_sim = 1.0 - (float(np.count_nonzero(r_dhash != q_dhash)) / float(len(q_dhash)))
        c_sim = max(0.0, min(1.0, float(np.dot(r_rgb, q_rgb))))
        ncc = _best_shift_ncc(q_2d, r_2d, max_shift=4)
        score = (0.65 * ncc + 0.20 * d_sim + 0.15 * c_sim) * 100.0
        if score > best:
            best = score
    return round(best, 1)


def find_best_visual_matches(
    query_sig: VisualSignature,
    raw_paths: list[Path],
    raw_dhash_matrix: np.ndarray,
    raw_gray_matrix: np.ndarray,
    raw_rgb_matrix: np.ndarray,
    raw_fine_matrix: np.ndarray,
    top_k: int = 3,
    query_img: Image.Image | None = None,
) -> list[VisualMatchCandidate]:
    """2-stage visual matching: fast coarse screening -> shift/crop/rotation-tolerant fine re-ranking."""
    if len(raw_paths) == 0:
        return []

    # Build rotated query signatures if raw PIL image is provided (handles sideways RAWs)
    query_variants: list[VisualSignature] = [query_sig]
    if query_img is not None:
        base_img = _autocrop_screenshot_borders(ImageOps.exif_transpose(query_img).convert("RGB"))
        query_variants = [compute_signature_from_image(base_img)]
        for angle in (90, 270):
            query_variants.append(compute_signature_from_image(base_img.rotate(angle, expand=True)))

    # Stage 1: Coarse screening across all RAWs (best across orientations)
    best_coarse = np.zeros(len(raw_paths), dtype=np.float32)
    best_dhash = np.zeros(len(raw_paths), dtype=np.float32)
    best_rgb = np.zeros(len(raw_paths), dtype=np.float32)

    for qv in query_variants:
        q_dhash = np.asarray(qv.dhash_bits, dtype=np.uint8)
        q_gray = np.asarray(qv.gray_vec, dtype=np.float32)
        q_rgb = np.asarray(qv.rgb_vec, dtype=np.float32)

        hamming = np.count_nonzero(raw_dhash_matrix != q_dhash, axis=1)
        dhash_sims = 1.0 - (hamming / float(len(q_dhash)))
        gray_sims = np.clip(raw_gray_matrix @ q_gray, 0.0, 1.0)
        rgb_sims = np.clip(raw_rgb_matrix @ q_rgb, 0.0, 1.0)
        coarse_score = 0.45 * dhash_sims + 0.35 * gray_sims + 0.20 * rgb_sims

        mask = coarse_score > best_coarse
        best_coarse = np.where(mask, coarse_score, best_coarse)
        best_dhash = np.where(mask, dhash_sims, best_dhash)
        best_rgb = np.where(mask, rgb_sims, best_rgb)

    pool_k = min(24, len(raw_paths))
    pool_idx = np.argpartition(-best_coarse, pool_k - 1)[:pool_k]

    # Stage 2: Fine shift & rotation-tolerant NCC on top 24 candidates
    q_2d = np.asarray(query_variants[0].fine_gray, dtype=np.float32).reshape((_FINE_SIZE, _FINE_SIZE))
    reranked: list[VisualMatchCandidate] = []
    for idx in pool_idx:
        i = int(idx)
        c_2d = raw_fine_matrix[i].reshape((_FINE_SIZE, _FINE_SIZE))
        fine_ncc = _best_shift_ncc_rotations(q_2d, c_2d, max_shift=3)
        d_sim = float(best_dhash[i])
        c_sim = float(best_rgb[i])
        final_sim = (0.65 * fine_ncc + 0.20 * d_sim + 0.15 * c_sim) * 100.0
        reranked.append(
            VisualMatchCandidate(
                raw_path=raw_paths[i],
                similarity=round(final_sim, 1),
                dhash_sim=round(d_sim * 100.0, 1),
                color_sim=round(c_sim * 100.0, 1),
            )
        )

    reranked.sort(key=lambda c: c.similarity, reverse=True)
    return reranked[:top_k]
