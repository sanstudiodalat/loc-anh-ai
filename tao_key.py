"""Admin tool to generate Trial & Pro keys for Lọc Ảnh AI by Sanstudiodalat."""

from __future__ import annotations

import sys

from license_mgr import generate_key


def main() -> int:
    print("=== TẠO KEY BẢN QUYỀN — LỌC ẢNH AI BY SANSTUDIODALAT ===")
    print("1. Key dùng thử 7 ngày")
    print("2. Key dùng thử 30 ngày")
    print("3. Key 1 năm (365 ngày)")
    print("4. Key vĩnh viễn (LIFETIME)")
    print("5. Nhập số ngày tuỳ chọn")

    choice = sys.argv[1] if len(sys.argv) > 1 else input("Chọn loại key (1-5): ").strip()
    if choice == "1":
        key = generate_key(days=7, tier="TRIAL")
    elif choice == "2":
        key = generate_key(days=30, tier="TRIAL")
    elif choice == "3":
        key = generate_key(days=365, tier="PRO")
    elif choice == "4":
        key = generate_key(days=None, tier="PRO")
    elif choice == "5":
        days = int(input("Nhập số ngày sử dụng: ").strip())
        key = generate_key(days=days)
    else:
        print("Lựa chọn không hợp lệ.")
        return 1

    print(f"\nKEY CỦA BẠN:\n{key}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
