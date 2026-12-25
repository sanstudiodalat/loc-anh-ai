"""CLI entry point for RAW Photo Picker."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from matcher import (
    collect_image_paths_from_folder,
    collect_queries_from_selected_folder,
    match_and_process,
    match_visual_and_process,
    parse_client_text,
    resolve_source_extensions,
    scan_raw_folder,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Tự động lọc ảnh RAW khi khách gửi danh sách tên file hoặc thư mục ảnh chọn."
    )
    parser.add_argument("--raw-dir", required=True, help="Thư mục chứa ảnh RAW gốc")
    parser.add_argument("--dest-dir", help="Thư mục lưu ảnh RAW đã lọc (mặc định: <raw-dir>/RAW_Da_Chon)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--selected-dir", help="Thư mục ảnh khách đã gửi (JPG/PNG/...)")
    group.add_argument("--list-file", help="File .txt/.csv chứa danh sách tên ảnh khách chọn")
    group.add_argument("--names", nargs="+", help="Danh sách tên file hoặc mã số ảnh")

    parser.add_argument("--action", choices=["preview", "copy", "move"], default="copy", help="Hành động (mặc định: copy)")
    parser.add_argument("--no-recursive", action="store_true", help="Không quét thư mục con")
    parser.add_argument("--no-suffix", action="store_true", help="Không khớp theo số đuôi")
    parser.add_argument("--no-xmp", action="store_true", help="Không kèm file .xmp")
    parser.add_argument("--with-jpg", action="store_true", help="Kèm file .jpg cùng tên trong thư mục RAW")
    parser.add_argument("--source-type", choices=["raw", "jpg", "both"], default="raw", help="Loại file cần lọc: raw, jpg, hoặc both")
    parser.add_argument("--visual", action="store_true", help="Tìm ảnh giống bằng hình ảnh (khi Messenger/Zalo làm mất tên file)")
    parser.add_argument("--min-similarity", type=float, default=75.0, help="Ngưỡng độ giống tối thiểu %% (mặc định: 75)")
    parser.add_argument("--conflict", choices=["skip", "overwrite", "rename"], default="skip")

    args = parser.parse_args(argv)
    raw_dir = Path(args.raw_dir).expanduser()
    if not raw_dir.is_dir():
        print(f"Lỗi: Thư mục RAW không tồn tại: {raw_dir}", file=sys.stderr)
        return 1

    dest_dir = Path(args.dest_dir).expanduser() if args.dest_dir else (raw_dir / "RAW_Da_Chon")
    recursive = not args.no_recursive
    target_exts = resolve_source_extensions(args.source_type)

    if args.selected_dir:
        sel_dir = Path(args.selected_dir).expanduser()
        if not sel_dir.is_dir():
            print(f"Lỗi: Thư mục ảnh chọn không tồn tại: {sel_dir}", file=sys.stderr)
            return 1
        if args.visual:
            client_items = [(p.name, p, None) for p in collect_image_paths_from_folder(sel_dir, recursive=recursive)]
            res = match_visual_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir if args.action in {"copy", "move"} else None,
                client_items=client_items,
                recursive=recursive,
                min_similarity=args.min_similarity,
                action=args.action,
                include_xmp=not args.no_xmp,
                include_jpg_pair=args.with_jpg,
                conflict=args.conflict,
                raw_extensions=target_exts,
            )
            queries = []
        else:
            queries = collect_queries_from_selected_folder(sel_dir, recursive=recursive)
    elif args.list_file:
        text = Path(args.list_file).expanduser().read_text(encoding="utf-8")
        entries, _ = scan_raw_folder(raw_dir, recursive=recursive, extensions=target_exts)
        known = {e.stem_lower for e in entries} | {e.clean_stem_lower for e in entries}
        queries = parse_client_text(text, known_stems=known)
    else:
        entries, _ = scan_raw_folder(raw_dir, recursive=recursive, extensions=target_exts)
        known = {e.stem_lower for e in entries} | {e.clean_stem_lower for e in entries}
        queries = parse_client_text(" ".join(args.names), known_stems=known)

    if not (args.selected_dir and args.visual):
        res = match_and_process(
            raw_dir=raw_dir,
            dest_dir=dest_dir if args.action in {"copy", "move"} else None,
            queries=queries,
            recursive=recursive,
            allow_suffix_match=not args.no_suffix,
            action=args.action,
            include_xmp=not args.no_xmp,
            include_jpg_pair=args.with_jpg,
            conflict=args.conflict,
            raw_extensions=target_exts,
        )

    print(f"Tổng RAW quét: {res.total_raw_scanned}")
    print(f"Khách chọn:    {res.total_queries}")
    print(f"Khớp:          {res.matched_count}")
    print(f"Không thấy:    {res.unmatched_count}")
    print(f"Trùng mã số:   {res.ambiguous_count}")
    if args.action in {"copy", "move"}:
        print(f"Đã xử lý:      {res.copied_files_count} file -> {dest_dir}")

    if res.unmatched_queries:
        print("\nDanh sách không tìm thấy:")
        for q in res.unmatched_queries:
            print(f"  - {q}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
