"""1-click helper to generate manifest.json, commit, tag, and push updates to GitHub."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

from publish_update import main as generate_manifest


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=str(cwd), text=True, check=False)


def _get_raw_base_url(cwd: Path) -> str:
    res = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return ""
    remote = res.stdout.strip()
    # Convert https://github.com/user/repo(.git) or git@github.com:user/repo.git
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", remote)
    if not m:
        return ""
    user, repo = m.group(1), m.group(2)
    return f"https://raw.githubusercontent.com/{user}/{repo}/main/"


def main() -> int:
    root = Path(__file__).resolve().parent
    base_url = _get_raw_base_url(root)
    if not base_url:
        print("Chưa liên kết GitHub remote 'origin'.")
        print("Hãy chạy 1 lần: git remote add origin https://github.com/<ten-cua-ban>/<ten-repo>.git")
        return 1

    version = input("Nhập số phiên bản mới (VD: 1.0.1): ").strip().lstrip("vV")
    if not version:
        print("Đã huỷ.")
        return 1
    notes = input("Nhập ghi chú cập nhật (VD: Tối ưu lọc ảnh RAW): ").strip() or f"Cập nhật v{version}"

    # 1. Generate manifest.json with SHA-256 checksums
    sys.argv = ["publish_update.py", version, notes, base_url]
    if generate_manifest() != 0:
        return 1

    # 2. Commit, tag, and push
    _run(["git", "add", "-A"], root)
    commit_res = _run(["git", "commit", "-m", f"Release v{version}: {notes}"], root)
    if commit_res.returncode != 0:
        print("Không có thay đổi mới hoặc lỗi commit.")
    _run(["git", "tag", "-f", f"v{version}"], root)

    print("Đang đẩy lên GitHub...")
    push_res = _run(["git", "push", "origin", "HEAD:main", "--tags"], root)
    if push_res.returncode != 0:
        print("Lỗi khi push lên GitHub. Hãy kiểm tra đăng nhập GitHub.")
        return 1

    print(f"\nHoàn tất! Đã đẩy v{version} lên GitHub.")
    print(f"Link cập nhật nóng (manifest.json): {base_url}manifest.json")
    print("GitHub Actions đang tự động build file .exe (Windows) và .app.zip (macOS) trong mục Actions/Releases.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
