"""Core RAW photo matching and file organization engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
from typing import Iterable

RAW_EXTENSIONS = {
    ".cr2",
    ".cr3",
    ".nef",
    ".nrw",
    ".arw",
    ".sr2",
    ".srf",
    ".raf",
    ".dng",
    ".orf",
    ".rw2",
    ".pef",
    ".srw",
    ".3fr",
    ".fff",
    ".iiq",
    ".x3f",
    ".rwl",
    ".raw",
    ".gpr",
}

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".heic",
    ".heif",
    ".webp",
    ".tif",
    ".tiff",
    ".bmp",
}

SIDECAR_EXTENSIONS = {".xmp"}

_EDIT_SUFFIX_RE = re.compile(
    r"(?:\s*\(\d+\)|\s+copy|[-_](?:edited|edit|copy|web|compressed|export|final|resize|resized))+$",
    re.IGNORECASE,
)
_COPY_PREFIX_RE = re.compile(r"^(?:copy\s+of\s+|bản\s+sao\s+của\s+)", re.IGNORECASE)
_EXPLICIT_FILE_RE = re.compile(
    r"([A-Za-z0-9_\-\. ()]+?\.(?:"
    r"jpe?g|png|heic|heif|webp|tiff?|bmp|"
    r"cr2|cr3|nef|nrw|arw|sr2|srf|raf|dng|orf|rw2|pef|srw|3fr|fff|iiq|x3f|rwl|raw|gpr"
    r"))(?=$|[\s,;\"'\)\]>])",
    re.IGNORECASE,
)
_TRAILING_DIGITS_RE = re.compile(r"(\d+)$")


@dataclass
class RawFileEntry:
    path: Path
    stem_lower: str
    clean_stem_lower: str
    trailing_digits: str | None
    trailing_int: int | None


@dataclass
class MatchItem:
    query: str
    status: str  # "matched" | "unmatched" | "ambiguous"
    matched_files: list[str] = field(default_factory=list)
    sidecar_files: list[str] = field(default_factory=list)
    copied_to: list[str] = field(default_factory=list)
    match_type: str = ""
    note: str = ""
    similarity: float | None = None
    query_path: str = ""
    candidates: list[dict] = field(default_factory=list)


@dataclass
class PickResult:
    total_raw_scanned: int
    total_queries: int
    matched_count: int
    unmatched_count: int
    ambiguous_count: int
    copied_files_count: int
    skipped_existing_count: int
    items: list[MatchItem]
    unmatched_queries: list[str]
    ambiguous_queries: list[str]
    errors: list[str] = field(default_factory=list)


def clean_stem(name: str) -> str:
    """Normalize a filename or stem by removing path, extension, and common copy/edit suffixes."""
    base = Path(name.strip()).name
    if "." in base:
        stem = Path(base).stem
    else:
        stem = base
    stem = _COPY_PREFIX_RE.sub("", stem).strip()
    # Strip trailing edit/duplicate suffixes repeatedly (e.g., "IMG_1234-edited (1)")
    prev = None
    while prev != stem:
        prev = stem
        stem = _EDIT_SUFFIX_RE.sub("", stem).strip()
    return stem.lower()


def extract_trailing_digits(stem: str) -> tuple[str | None, int | None]:
    m = _TRAILING_DIGITS_RE.search(stem)
    if not m:
        return None, None
    digits = m.group(1)
    return digits, int(digits)


def scan_raw_folder(
    raw_dir: Path,
    recursive: bool = True,
    extensions: set[str] | None = None,
    exclude_dir: Path | None = None,
) -> tuple[list[RawFileEntry], dict[Path, list[Path]]]:
    """Scan raw_dir for RAW files and optional sidecars (.xmp, etc.)."""
    exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in (extensions or RAW_EXTENSIONS)}
    entries: list[RawFileEntry] = []
    sidecars_by_dir_stem: dict[tuple[Path, str], list[Path]] = {}

    raw_resolved = raw_dir.resolve()
    excl_resolved = exclude_dir.resolve() if exclude_dir is not None else None

    def _is_skipped(p: Path) -> bool:
        try:
            rel_parts = p.resolve().relative_to(raw_resolved).parts
        except ValueError:
            rel_parts = p.parts
        if any(part.startswith(".") for part in rel_parts):
            return True
        if excl_resolved is not None and excl_resolved != raw_resolved:
            try:
                p.resolve().relative_to(excl_resolved)
                return True
            except ValueError:
                pass
        return False

    iterator: Iterable[Path] = raw_dir.rglob("*") if recursive else raw_dir.iterdir()
    all_files = sorted(p for p in iterator if p.is_file() and not _is_skipped(p))

    for p in all_files:
        ext = p.suffix.lower()
        if ext in SIDECAR_EXTENSIONS or ext in {".jpg", ".jpeg"}:
            key = (p.parent, p.stem.lower())
            sidecars_by_dir_stem.setdefault(key, []).append(p)

    for p in all_files:
        if p.suffix.lower() not in exts:
            continue
        stem_l = p.stem.lower()
        c_stem = clean_stem(p.name)
        t_digits, t_int = extract_trailing_digits(c_stem)
        entries.append(
            RawFileEntry(
                path=p,
                stem_lower=stem_l,
                clean_stem_lower=c_stem,
                trailing_digits=t_digits,
                trailing_int=t_int,
            )
        )

    sidecar_map: dict[Path, list[Path]] = {}
    for entry in entries:
        key = (entry.path.parent, entry.stem_lower)
        candidates = sidecars_by_dir_stem.get(key, [])
        # Filter out self if JPG wasn't in exts (it's not)
        sidecar_map[entry.path] = [c for c in candidates if c != entry.path]

    return entries, sidecar_map


def parse_client_text(text: str, known_stems: set[str] | None = None) -> list[str]:
    """Extract photo filenames or numeric codes from free-form client text."""
    if not text or not text.strip():
        return []

    queries: list[str] = []
    seen: set[str] = set()

    def add_query(q: str) -> None:
        q_clean = q.strip(" \t\r\n,;:\"'`[]()<>")
        if not q_clean:
            return
        key = q_clean.lower()
        if key not in seen:
            seen.add(key)
            queries.append(q_clean)

    # 1. Extract explicit filenames with extensions (supports spaces like "IMG 001 (1).jpg")
    remaining = text
    for m in _EXPLICIT_FILE_RE.finditer(text):
        fname = Path(m.group(1).strip()).name
        add_query(fname)
    remaining = _EXPLICIT_FILE_RE.sub(" ", remaining)

    # 2. Tokenize remaining text by common delimiters
    raw_tokens = re.split(r"[\s,;|/\n\r\t]+", remaining)
    for tok in raw_tokens:
        tok = tok.strip(" \t\r\n,;:\"'`[]()<>.-")
        if not tok:
            continue
        # Handle path-like tokens if any remained
        if "\\" in tok:
            tok = tok.split("\\")[-1]

        has_digit = any(ch.isdigit() for ch in tok)
        has_sep = "_" in tok or "-" in tok or "." in tok
        is_known = known_stems is not None and tok.lower() in known_stems

        if has_digit or has_sep or is_known:
            # Skip pure punctuation or tiny 1-char noise unless it's a known stem
            if len(tok) == 1 and not is_known:
                continue
            add_query(tok)

    return queries


def collect_queries_from_selected_folder(selected_dir: Path, recursive: bool = True) -> list[str]:
    """Collect image filenames from a folder of client-selected preview photos."""
    allowed = IMAGE_EXTENSIONS | RAW_EXTENSIONS
    iterator = selected_dir.rglob("*") if recursive else selected_dir.iterdir()
    files = sorted(
        p for p in iterator
        if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in allowed
    )
    return [f.name for f in files]


def _resolve_dest_path(dest_dir: Path, src_path: Path, conflict: str) -> Path | None:
    target = dest_dir / src_path.name
    if not target.exists():
        return target
    if conflict == "skip":
        return None
    if conflict == "overwrite":
        return target
    if conflict == "rename":
        idx = 1
        while True:
            candidate = dest_dir / f"{src_path.stem}_{idx}{src_path.suffix}"
            if not candidate.exists():
                return candidate
            idx += 1
    return None


def _transfer_matched_files(
    matched_raw_paths: list[Path],
    sidecar_map: dict[Path, list[Path]],
    item: MatchItem,
    *,
    action: str,
    dest_dir: Path | None,
    include_xmp: bool,
    include_jpg_pair: bool,
    conflict: str,
    processed_paths: set[Path],
    errors: list[str],
) -> tuple[int, int]:
    """Collect sidecars and optionally copy/move matched RAW files. Returns (copied_delta, skipped_delta)."""
    files_to_transfer: list[Path] = []
    for raw_p in matched_raw_paths:
        files_to_transfer.append(raw_p)
        for sc in sidecar_map.get(raw_p, []):
            ext = sc.suffix.lower()
            if (ext == ".xmp" and include_xmp) or (ext in {".jpg", ".jpeg"} and include_jpg_pair):
                files_to_transfer.append(sc)
                item.sidecar_files.append(str(sc))

    if action not in {"copy", "move"} or dest_dir is None:
        return 0, 0

    copied_delta = 0
    skipped_delta = 0
    for src in files_to_transfer:
        if src in processed_paths:
            continue
        if src.parent.resolve() == dest_dir.resolve():
            item.note = "File đã nằm sẵn trong thư mục đích"
            continue
        target = _resolve_dest_path(dest_dir, src, conflict)
        if target is None:
            skipped_delta += 1
            continue
        try:
            if action == "copy":
                shutil.copy2(src, target)
            else:
                shutil.move(str(src), str(target))
            processed_paths.add(src)
            copied_delta += 1
            item.copied_to.append(str(target))
        except OSError as exc:
            errors.append(f"Lỗi khi xử lý {src.name}: {exc}")
    return copied_delta, skipped_delta


def _validate_dest_dir(raw_dir: Path, dest_dir: Path | None, action: str, conflict: str) -> None:
    if action in {"copy", "move"}:
        if dest_dir is None:
            raise ValueError("dest_dir is required for copy or move action.")
        dest_dir.mkdir(parents=True, exist_ok=True)
        if dest_dir.resolve() == raw_dir.resolve() and conflict == "overwrite":
            raise ValueError("Thư mục đích không được trùng với thư mục ảnh RAW.")


def match_and_process(
    raw_dir: Path,
    dest_dir: Path | None,
    queries: list[str],
    *,
    recursive: bool = True,
    allow_suffix_match: bool = True,
    action: str = "preview",  # "preview" | "copy" | "move"
    include_xmp: bool = True,
    include_jpg_pair: bool = False,
    conflict: str = "skip",  # "skip" | "overwrite" | "rename"
    raw_extensions: set[str] | None = None,
) -> PickResult:
    """Match client queries against RAW files in raw_dir and optionally copy/move them."""
    entries, sidecar_map = scan_raw_folder(raw_dir, recursive=recursive, extensions=raw_extensions, exclude_dir=dest_dir)

    # Build lookup indexes
    by_exact_stem: dict[str, list[RawFileEntry]] = {}
    by_clean_stem: dict[str, list[RawFileEntry]] = {}
    by_trailing_digits: dict[str, list[RawFileEntry]] = {}
    by_trailing_int: dict[int, list[RawFileEntry]] = {}

    for e in entries:
        by_exact_stem.setdefault(e.stem_lower, []).append(e)
        by_clean_stem.setdefault(e.clean_stem_lower, []).append(e)
        if e.trailing_digits is not None:
            by_trailing_digits.setdefault(e.trailing_digits, []).append(e)
        if e.trailing_int is not None:
            by_trailing_int.setdefault(e.trailing_int, []).append(e)

    _validate_dest_dir(raw_dir, dest_dir, action, conflict)

    items: list[MatchItem] = []
    unmatched_queries: list[str] = []
    ambiguous_queries: list[str] = []
    errors: list[str] = []

    matched_count = 0
    copied_files_count = 0
    skipped_existing_count = 0
    processed_paths: set[Path] = set()

    for q in queries:
        q_name = Path(q).name
        q_stem_raw = Path(q_name).stem.lower() if "." in q_name else q_name.lower()
        q_clean = clean_stem(q_name)

        hits: list[RawFileEntry] = []
        match_type = ""

        # 1. Exact stem
        if q_stem_raw in by_exact_stem:
            hits = by_exact_stem[q_stem_raw]
            match_type = "exact_stem"
        # 2. Clean stem (strips " (1)", "-edited", etc.)
        elif q_clean in by_clean_stem:
            hits = by_clean_stem[q_clean]
            match_type = "clean_stem"
        # 3. Trailing numeric code (e.g., "1234" or "0045" -> "DSC01234" / "IMG_0045")
        elif allow_suffix_match and q_clean.isdigit():
            if q_clean in by_trailing_digits:
                hits = by_trailing_digits[q_clean]
                match_type = "trailing_digits"
            else:
                q_int = int(q_clean)
                if q_int in by_trailing_int:
                    hits = by_trailing_int[q_int]
                    match_type = "trailing_number"

        if not hits:
            items.append(MatchItem(query=q, status="unmatched", note="Không tìm thấy file RAW tương ứng"))
            unmatched_queries.append(q)
            continue

        # Check ambiguity for numeric suffix matches
        if match_type in {"trailing_digits", "trailing_number"} and len(hits) > 1:
            items.append(
                MatchItem(
                    query=q,
                    status="ambiguous",
                    matched_files=[str(h.path) for h in hits],
                    match_type=match_type,
                    note=f"Trùng mã số với {len(hits)} file RAW khác nhau",
                )
            )
            ambiguous_queries.append(q)
            continue

        matched_count += 1
        item = MatchItem(
            query=q,
            status="matched",
            matched_files=[str(h.path) for h in hits],
            match_type=match_type,
        )

        # Collect sidecars and transfer if requested
        c_delta, s_delta = _transfer_matched_files(
            [h.path for h in hits],
            sidecar_map,
            item,
            action=action,
            dest_dir=dest_dir,
            include_xmp=include_xmp,
            include_jpg_pair=include_jpg_pair,
            conflict=conflict,
            processed_paths=processed_paths,
            errors=errors,
        )
        copied_files_count += c_delta
        skipped_existing_count += s_delta

        items.append(item)

    return PickResult(
        total_raw_scanned=len(entries),
        total_queries=len(queries),
        matched_count=matched_count,
        unmatched_count=len(unmatched_queries),
        ambiguous_count=len(ambiguous_queries),
        copied_files_count=copied_files_count,
        skipped_existing_count=skipped_existing_count,
        items=items,
        unmatched_queries=unmatched_queries,
        ambiguous_queries=ambiguous_queries,
        errors=errors,
    )


def collect_image_paths_from_folder(selected_dir: Path, recursive: bool = True) -> list[Path]:
    """Collect image file paths from a folder of client-selected photos."""
    allowed = IMAGE_EXTENSIONS | RAW_EXTENSIONS
    iterator = selected_dir.rglob("*") if recursive else selected_dir.iterdir()
    return sorted(
        p for p in iterator
        if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in allowed
    )


def ocr_normalize_stem(stem: str) -> str:
    """Normalize common OCR character confusions (e.g. 'O' -> '0') for stem lookup."""
    return stem.lower().replace("o", "0")


def find_raw_matches_from_ocr_lines(
    lines: list[str],
    by_exact_stem: dict[str, list[RawFileEntry]],
    by_clean_stem: dict[str, list[RawFileEntry]],
    by_ocr_stem: dict[str, list[RawFileEntry]],
) -> tuple[list[RawFileEntry], str]:
    """Extract candidate filename tokens from OCR text lines and match against RAW indexes."""
    if not lines:
        return [], ""
    joined = " ".join(lines)
    tokens = re.findall(r"[A-Za-z0-9_.\-]+", joined)
    seen: set[str] = set()
    for tok in tokens:
        t = tok.strip("._-")
        if len(t) < 4 or t.lower() in seen:
            continue
        seen.add(t.lower())
        # Skip pure numbers (e.g. "2026", "3072", "4608" from EXIF) to prevent false positives
        if t.isdigit():
            continue
        stem = Path(t).stem.lower() if "." in t else t.lower()
        c_stem = clean_stem(t)
        if stem in by_exact_stem:
            return by_exact_stem[stem], t
        if c_stem in by_clean_stem:
            return by_clean_stem[c_stem], t
        o_stem = ocr_normalize_stem(c_stem)
        if len(o_stem) >= 4 and o_stem in by_ocr_stem:
            return by_ocr_stem[o_stem], t
    return [], ""


def match_visual_and_process(
    raw_dir: Path,
    dest_dir: Path | None,
    client_items: list[tuple[str, Path | None, object | None]],
    *,
    recursive: bool = True,
    min_similarity: float = 75.0,
    use_ocr: bool = True,
    action: str = "preview",
    include_xmp: bool = True,
    include_jpg_pair: bool = False,
    conflict: str = "skip",
    raw_extensions: set[str] | None = None,
) -> PickResult:
    """Match client photos against RAW files by OCR filename (if screenshot) or visual similarity.

    client_items: list of (label, optional_file_path, optional_pil_image).
    """
    import numpy as np
    from visual_matcher import (
        build_raw_visual_index,
        compute_signature_from_image,
        compute_signature_from_path,
        find_best_visual_matches,
    )

    entries, sidecar_map = scan_raw_folder(raw_dir, recursive=recursive, extensions=raw_extensions, exclude_dir=dest_dir)
    _validate_dest_dir(raw_dir, dest_dir, action, conflict)

    by_exact_stem: dict[str, list[RawFileEntry]] = {}
    by_clean_stem: dict[str, list[RawFileEntry]] = {}
    by_ocr_stem: dict[str, list[RawFileEntry]] = {}
    for e in entries:
        by_exact_stem.setdefault(e.stem_lower, []).append(e)
        by_clean_stem.setdefault(e.clean_stem_lower, []).append(e)
        by_ocr_stem.setdefault(ocr_normalize_stem(e.clean_stem_lower), []).append(e)

    # Phase 1: Fast OCR pass on screenshots before decoding any RAW thumbnails
    ocr_lines_by_idx: dict[int, list[str]] = {}
    if use_ocr and client_items:
        from ocr_reader import extract_text_from_images
        ocr_lines_by_idx = extract_text_from_images(client_items)

    ocr_matched_by_idx: dict[int, tuple[list[RawFileEntry], str]] = {}
    need_visual_indices: list[int] = []
    for idx in range(len(client_items)):
        hits, tok = find_raw_matches_from_ocr_lines(
            ocr_lines_by_idx.get(idx, []),
            by_exact_stem,
            by_clean_stem,
            by_ocr_stem,
        )
        if hits:
            ocr_matched_by_idx[idx] = (hits, tok)
        else:
            need_visual_indices.append(idx)

    # Phase 2: Build visual index ONLY if there are items not matched by OCR
    raw_paths = [e.path for e in entries]
    indexed_paths: list[Path] = []
    raw_dhash_matrix = np.empty((0, 0), dtype=np.uint8)
    raw_gray_matrix = np.empty((0, 0), dtype=np.float32)
    raw_rgb_matrix = np.empty((0, 0), dtype=np.float32)
    raw_fine_matrix = np.empty((0, 0), dtype=np.float32)
    errors: list[str] = []

    if need_visual_indices and raw_paths:
        sig_index = build_raw_visual_index(raw_paths)
        indexed_paths = [p for p in raw_paths if p in sig_index]
        if entries and not indexed_paths:
            errors.append("Không thể giải mã ảnh preview từ các file RAW trong thư mục này.")
        if indexed_paths:
            raw_dhash_matrix = np.asarray([sig_index[p].dhash_bits for p in indexed_paths], dtype=np.uint8)
            raw_gray_matrix = np.asarray([sig_index[p].gray_vec for p in indexed_paths], dtype=np.float32)
            raw_rgb_matrix = np.asarray([sig_index[p].rgb_vec for p in indexed_paths], dtype=np.float32)
            raw_fine_matrix = np.asarray([sig_index[p].fine_gray for p in indexed_paths], dtype=np.float32)

    items: list[MatchItem] = []
    unmatched_queries: list[str] = []
    matched_count = 0
    copied_files_count = 0
    skipped_existing_count = 0
    processed_paths: set[Path] = set()

    for idx, (label, c_path, c_img) in enumerate(client_items):
        if idx in ocr_matched_by_idx:
            hits, tok = ocr_matched_by_idx[idx]
            matched_count += 1
            item = MatchItem(
                query=label,
                query_path=str(c_path) if c_path else "",
                status="matched",
                matched_files=[str(h.path) for h in hits],
                match_type="ocr",
                note=f"Đọc tên từ ảnh (OCR): {tok}",
            )
            c_delta, s_delta = _transfer_matched_files(
                [h.path for h in hits],
                sidecar_map,
                item,
                action=action,
                dest_dir=dest_dir,
                include_xmp=include_xmp,
                include_jpg_pair=include_jpg_pair,
                conflict=conflict,
                processed_paths=processed_paths,
                errors=errors,
            )
            copied_files_count += c_delta
            skipped_existing_count += s_delta
            items.append(item)
            continue

        q_sig = None
        if c_img is not None:
            q_sig = compute_signature_from_image(c_img)
        elif c_path is not None:
            q_sig = compute_signature_from_path(c_path)

        if q_sig is None:
            items.append(MatchItem(
                query=label,
                query_path=str(c_path) if c_path else "",
                status="unmatched",
                note="Không thể đọc dữ liệu ảnh khách gửi",
            ))
            unmatched_queries.append(label)
            continue

        candidates = find_best_visual_matches(
            q_sig,
            indexed_paths,
            raw_dhash_matrix,
            raw_gray_matrix,
            raw_rgb_matrix,
            raw_fine_matrix,
            top_k=3,
        )
        cand_dicts = [
            {"path": str(c.raw_path), "name": c.raw_path.name, "similarity": c.similarity}
            for c in candidates
        ]

        if not candidates or candidates[0].similarity < min_similarity:
            best_sim = candidates[0].similarity if candidates else 0.0
            items.append(MatchItem(
                query=label,
                query_path=str(c_path) if c_path else "",
                status="unmatched",
                similarity=best_sim,
                candidates=cand_dicts,
                note=f"Độ giống cao nhất chỉ đạt {best_sim}% (< {min_similarity}%)",
            ))
            unmatched_queries.append(label)
            continue

        best = candidates[0]
        matched_count += 1
        item = MatchItem(
            query=label,
            query_path=str(c_path) if c_path else "",
            status="matched",
            matched_files=[str(best.raw_path)],
            match_type="visual",
            similarity=best.similarity,
            candidates=cand_dicts,
            note=f"Giống {best.similarity}%",
        )

        c_delta, s_delta = _transfer_matched_files(
            [best.raw_path],
            sidecar_map,
            item,
            action=action,
            dest_dir=dest_dir,
            include_xmp=include_xmp,
            include_jpg_pair=include_jpg_pair,
            conflict=conflict,
            processed_paths=processed_paths,
            errors=errors,
        )
        copied_files_count += c_delta
        skipped_existing_count += s_delta
        items.append(item)

    return PickResult(
        total_raw_scanned=len(entries),
        total_queries=len(client_items),
        matched_count=matched_count,
        unmatched_count=len(unmatched_queries),
        ambiguous_count=0,
        copied_files_count=copied_files_count,
        skipped_existing_count=skipped_existing_count,
        items=items,
        unmatched_queries=unmatched_queries,
        ambiguous_queries=[],
        errors=errors,
    )

