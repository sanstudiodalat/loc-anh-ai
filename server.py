"""Local web server for RAW Photo Picker."""

from __future__ import annotations

import base64
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlparse
import webbrowser

from PIL import Image

from gemini_reader import get_gemini_config, mask_api_key, save_gemini_config, test_gemini_api_key
from license_mgr import activate_key, get_license_status
from updater import (
    BUNDLED_VERSION,
    UPDATES_DIR,
    apply_hot_update,
    check_for_update,
    get_current_version,
    get_update_url,
    reset_hot_updates,
)

if UPDATES_DIR.is_dir() and get_current_version()[1]:
    sys.path.insert(0, str(UPDATES_DIR))

from matcher import (
    collect_image_paths_from_folder,
    collect_queries_from_selected_folder,
    export_unpicked_client_items,
    match_and_process,
    match_visual_and_process,
    parse_client_text,
    resolve_source_extensions,
    scan_raw_folder,
    search_raw_files,
    suggest_visual_matches_for_query,
    transfer_explicit_files,
)
from visual_matcher import decode_image_bytes, get_or_create_thumbnail

BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
STATIC_DIR = BASE_DIR / "static"


def _static_file(filename: str) -> Path:
    if get_current_version()[1]:
        updated = UPDATES_DIR / "static" / filename
        if updated.is_file():
            return updated
    return STATIC_DIR / filename


def _choose_folder_macos(prompt: str) -> str | None:
    safe_prompt = prompt.replace('"', "")
    script = (
        'tell application "System Events" to activate\n'
        f'POSIX path of (choose folder with prompt "{safe_prompt}")'
    )
    res = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    return res.stdout.strip().rstrip("/") or "/"


def _choose_folder_windows(prompt: str) -> str | None:
    # Use Windows PowerShell FolderBrowserDialog with UTF-8, TopMost owner, and no console flash
    safe_prompt = prompt.replace("'", "''")
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$owner = New-Object System.Windows.Forms.Form; "
        "$owner.TopMost = $true; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$d.Description = '{safe_prompt}'; "
        "if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }; "
        "$owner.Dispose()"
    )
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "check": False,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], **kwargs)
    if res.returncode != 0:
        return None
    out = res.stdout.strip()
    return out or None


def _choose_folder(prompt: str) -> str | None:
    if sys.platform == "darwin":
        return _choose_folder_macos(prompt)
    if sys.platform.startswith("win"):
        return _choose_folder_windows(prompt)
    return None


class PickerHandler(BaseHTTPRequestHandler):
    server_version = "RawPhotoPicker/1.0"

    def log_message(self, format: str, *args: object) -> None:
        # Keep terminal output clean
        pass

    def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in {"/", "/index.html"}:
            index_file = _static_file("index.html")
            if not index_file.exists():
                self.send_error(HTTPStatus.NOT_FOUND, "index.html not found")
                return
            data = index_file.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if parsed.path == "/api/thumb":
            qs = parse_qs(parsed.query)
            file_str = (qs.get("path") or [""])[0]
            try:
                req_size = int((qs.get("size") or ["256"])[0])
            except ValueError:
                req_size = 256
            req_size = max(128, min(1400, req_size))
            if not file_str:
                self.send_error(HTTPStatus.BAD_REQUEST, "Missing path")
                return
            p = Path(file_str).expanduser()
            if not p.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                return
            thumb = get_or_create_thumbnail(p, max_size=req_size)
            if thumb is None or not thumb.is_file():
                self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "Could not render thumbnail")
                return
            data = thumb.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "max-age=3600")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if parsed.path == "/logo.png":
            logo_file = _static_file("logo.png")
            if not logo_file.is_file():
                self.send_error(HTTPStatus.NOT_FOUND, "logo.png not found")
                return
            data = logo_file.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if parsed.path == "/api/gemini-config":
            key, model = get_gemini_config()
            self._send_json({
                "configured": bool(key),
                "masked_key": mask_api_key(key),
                "model": model,
            })
            return

        if parsed.path == "/api/license":
            self._send_json(get_license_status())
            return

        if parsed.path == "/api/version":
            ver, is_hot = get_current_version()
            self._send_json({
                "version": ver,
                "bundled_version": BUNDLED_VERSION,
                "is_hot_updated": is_hot,
                "update_url": get_update_url(),
            })
            return

        if parsed.path == "/api/health":
            self._send_json({"ok": True})
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        try:
            body = self._read_json()
        except Exception as exc:
            self._send_json({"error": f"Dữ liệu JSON không hợp lệ: {exc}"}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/pick-folder":
            prompt = str(body.get("prompt") or "Chọn thư mục")
            if sys.platform != "darwin" and not sys.platform.startswith("win"):
                self._send_json({"error": "Chọn thư mục trực tiếp hỗ trợ macOS và Windows, vui lòng dán đường dẫn."}, HTTPStatus.BAD_REQUEST)
                return
            folder = _choose_folder(prompt)
            if folder is None:
                self._send_json({"cancelled": True})
            else:
                self._send_json({"cancelled": False, "path": folder})
            return

        if self.path == "/api/open-folder":
            folder_str = str(body.get("path") or "").strip()
            if not folder_str:
                self._send_json({"error": "Thiếu đường dẫn thư mục."}, HTTPStatus.BAD_REQUEST)
                return
            p = Path(folder_str).expanduser()
            if not p.exists():
                self._send_json({"error": f"Thư mục không tồn tại: {p}"}, HTTPStatus.BAD_REQUEST)
                return
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(p)])
            elif sys.platform.startswith("win"):
                os.startfile(str(p))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(p)])
            self._send_json({"ok": True})
            return

        if self.path == "/api/scan-raw":
            raw_dir_str = str(body.get("raw_dir") or "").strip()
            recursive = bool(body.get("recursive", True))
            source_filter = str(body.get("source_filter") or "raw")
            target_exts = resolve_source_extensions(source_filter)
            if not raw_dir_str:
                self._send_json({"error": "Vui lòng nhập đường dẫn thư mục ảnh gốc."}, HTTPStatus.BAD_REQUEST)
                return
            raw_dir = Path(raw_dir_str).expanduser()
            if not raw_dir.is_dir():
                self._send_json({"error": f"Thư mục ảnh gốc không tồn tại: {raw_dir}"}, HTTPStatus.BAD_REQUEST)
                return
            entries, _ = scan_raw_folder(raw_dir, recursive=recursive, extensions=target_exts)
            ext_counts: dict[str, int] = {}
            for e in entries:
                ext = e.path.suffix.upper()
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
            self._send_json({
                "total": len(entries),
                "extensions": ext_counts,
                "suggested_dest": str(raw_dir / ("JPG_Da_Chon" if source_filter == "jpg" else "RAW_Da_Chon")),
            })
            return

        if self.path == "/api/gemini-config":
            api_key = str(body.get("api_key") or "").strip()
            model = str(body.get("model") or "").strip()
            do_test = bool(body.get("test", False))
            if do_test:
                key_to_test = api_key or get_gemini_config()[0]
                mdl_to_test = model or get_gemini_config()[1]
                try:
                    test_gemini_api_key(key_to_test, mdl_to_test)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
            save_gemini_config(api_key, model or None)
            saved_key, saved_model = get_gemini_config()
            self._send_json({
                "ok": True,
                "configured": bool(saved_key),
                "masked_key": mask_api_key(saved_key),
                "model": saved_model,
            })
            return

        if self.path == "/api/activate-key":
            try:
                status = activate_key(str(body.get("key") or ""))
                self._send_json(status)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/visual-suggest":
            raw_dir_str = str(body.get("raw_dir") or "").strip()
            query_path_str = str(body.get("query_path") or "").strip()
            data_url = str(body.get("data_url") or "")
            recursive = bool(body.get("recursive", True))
            target_exts = resolve_source_extensions(str(body.get("source_filter") or "raw"))
            if not raw_dir_str:
                self._send_json({"error": "Thiếu thư mục ảnh gốc."}, HTTPStatus.BAD_REQUEST)
                return
            raw_dir = Path(raw_dir_str).expanduser()
            if not raw_dir.is_dir():
                self._send_json({"error": f"Thư mục ảnh gốc không tồn tại: {raw_dir}"}, HTTPStatus.BAD_REQUEST)
                return
            c_path = Path(query_path_str).expanduser() if query_path_str else None
            c_img = None
            if (c_path is None or not c_path.is_file()) and "," in data_url:
                b64 = data_url.split(",", 1)[1]
                c_img = decode_image_bytes(base64.b64decode(b64), "query.jpg")
            try:
                cands = suggest_visual_matches_for_query(
                    raw_dir, c_path, c_img, recursive=recursive, top_k=6, raw_extensions=target_exts
                )
                self._send_json({"candidates": cands})
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/search-raw":
            raw_dir_str = str(body.get("raw_dir") or "").strip()
            query = str(body.get("query") or "")
            recursive = bool(body.get("recursive", True))
            target_exts = resolve_source_extensions(str(body.get("source_filter") or "raw"))
            if not raw_dir_str:
                self._send_json({"error": "Thiếu thư mục ảnh gốc."}, HTTPStatus.BAD_REQUEST)
                return
            raw_dir = Path(raw_dir_str).expanduser()
            if not raw_dir.is_dir():
                self._send_json({"error": f"Thư mục ảnh gốc không tồn tại: {raw_dir}"}, HTTPStatus.BAD_REQUEST)
                return
            results = search_raw_files(raw_dir, query, recursive=recursive, limit=30, raw_extensions=target_exts)
            self._send_json({"files": results})
            return

        if self.path == "/api/export-unpicked":
            raw_dir_str = str(body.get("raw_dir") or "").strip()
            dest_dir_str = str(body.get("dest_dir") or "").strip()
            items = body.get("items") or []
            if not items:
                self._send_json({"error": "Không có ảnh nào chưa chọn được để xuất."}, HTTPStatus.BAD_REQUEST)
                return
            if dest_dir_str:
                out_dir = Path(dest_dir_str).expanduser()
            elif raw_dir_str:
                out_dir = Path(raw_dir_str).expanduser() / "Anh_Chua_Chon_Duoc"
            else:
                self._send_json({"error": "Thiếu đường dẫn thư mục lưu."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                res = export_unpicked_client_items(out_dir, items)
                self._send_json(res)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/transfer-selected":
            lic = get_license_status()
            if not lic.get("activated"):
                self._send_json(
                    {"error": lic.get("message") or "Vui lòng nhập Key dùng thử hoặc bản quyền để sử dụng."},
                    HTTPStatus.FORBIDDEN,
                )
                return
            raw_dir_str = str(body.get("raw_dir") or "").strip()
            dest_dir_str = str(body.get("dest_dir") or "").strip()
            raw_paths_str = body.get("raw_paths") or []
            action = str(body.get("action") or "copy")
            if not raw_dir_str:
                self._send_json({"error": "Vui lòng chọn thư mục ảnh RAW gốc."}, HTTPStatus.BAD_REQUEST)
                return
            raw_dir = Path(raw_dir_str).expanduser()
            dest_dir = Path(dest_dir_str).expanduser() if dest_dir_str else (raw_dir / "RAW_Da_Chon")
            if not raw_paths_str:
                self._send_json({"error": "Chưa có file RAW nào được chọn."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                res = transfer_explicit_files(
                    raw_dir=raw_dir,
                    dest_dir=dest_dir,
                    raw_paths=[Path(str(p)) for p in raw_paths_str],
                    recursive=bool(body.get("recursive", True)),
                    action=action,
                    include_xmp=bool(body.get("include_xmp", True)),
                    include_jpg_pair=bool(body.get("include_jpg_pair", False)),
                    conflict=str(body.get("conflict") or "skip"),
                    raw_extensions=resolve_source_extensions(str(body.get("source_filter") or "raw")),
                )
                self._send_json(res)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/run":
            lic = get_license_status()
            if not lic.get("activated"):
                self._send_json(
                    {"error": lic.get("message") or "Vui lòng nhập Key dùng thử hoặc bản quyền để sử dụng."},
                    HTTPStatus.FORBIDDEN,
                )
                return
            self._handle_run(body)
            return

        if self.path == "/api/check-update":
            try:
                info = check_for_update(body.get("update_url"))
                info.pop("manifest", None)
                self._send_json(info)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/apply-update":
            try:
                res = apply_hot_update(body.get("update_url"))
                self._send_json(res)
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if self.path == "/api/reset-update":
            reset_hot_updates()
            self._send_json({"ok": True, "restart_required": True})
            return

        if self.path == "/api/restart":
            self._send_json({"ok": True})
            def _relaunch() -> None:
                if getattr(sys, "frozen", False) and sys.platform == "darwin":
                    exe = Path(sys.executable).resolve()
                    app_bundle = exe.parent.parent.parent
                    if app_bundle.suffix == ".app":
                        subprocess.Popen(["open", "-n", str(app_bundle)])
                        os._exit(0)
                subprocess.Popen([sys.executable, *sys.argv])
                os._exit(0)
            threading.Timer(0.25, _relaunch).start()
            return

        if self.path == "/api/quit":
            self._send_json({"ok": True})
            threading.Timer(0.2, lambda: os._exit(0)).start()
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown endpoint")

    def _handle_run(self, body: dict) -> None:
        raw_dir_str = str(body.get("raw_dir") or "").strip()
        dest_dir_str = str(body.get("dest_dir") or "").strip()
        mode = str(body.get("mode") or "text")
        action = str(body.get("action") or "preview")
        recursive = bool(body.get("recursive", True))
        allow_suffix_match = bool(body.get("allow_suffix_match", True))
        include_xmp = bool(body.get("include_xmp", True))
        include_jpg_pair = bool(body.get("include_jpg_pair", False))
        conflict = str(body.get("conflict") or "skip")
        match_by_visual = bool(body.get("match_by_visual", False))
        use_ocr = bool(body.get("use_ocr", True))
        use_gemini = bool(body.get("use_gemini", False))
        allow_visual = bool(body.get("allow_visual", True))
        min_similarity = float(body.get("min_similarity", 75.0))
        source_filter = str(body.get("source_filter") or "raw")
        target_exts = resolve_source_extensions(source_filter)

        if not raw_dir_str:
            self._send_json({"error": "Vui lòng chọn thư mục chứa ảnh RAW gốc."}, HTTPStatus.BAD_REQUEST)
            return
        raw_dir = Path(raw_dir_str).expanduser()
        if not raw_dir.is_dir():
            self._send_json({"error": f"Thư mục RAW không tồn tại: {raw_dir}"}, HTTPStatus.BAD_REQUEST)
            return

        dest_dir: Path | None = None
        if action in {"copy", "move"}:
            if not dest_dir_str:
                dest_dir = raw_dir / "RAW_Da_Chon"
            else:
                dest_dir = Path(dest_dir_str).expanduser()

        # Visual similarity matching mode (for Messenger/Zalo images without original filenames)
        if match_by_visual and mode in {"folder", "upload"}:
            client_items: list[tuple[str, Path | None, Image.Image | None]] = []
            if mode == "folder":
                selected_dir_str = str(body.get("selected_dir") or "").strip()
                if not selected_dir_str:
                    self._send_json({"error": "Vui lòng chọn thư mục ảnh khách đã gửi."}, HTTPStatus.BAD_REQUEST)
                    return
                selected_dir = Path(selected_dir_str).expanduser()
                if not selected_dir.is_dir():
                    self._send_json({"error": f"Thư mục ảnh chọn không tồn tại: {selected_dir}"}, HTTPStatus.BAD_REQUEST)
                    return
                for p in collect_image_paths_from_folder(selected_dir, recursive=recursive):
                    client_items.append((p.name, p, None))
            else:
                uploaded_images = body.get("uploaded_images") or []
                for entry in uploaded_images:
                    name = Path(str(entry.get("name") or "image.jpg")).name
                    data_url = str(entry.get("dataUrl") or "")
                    if "," in data_url:
                        b64 = data_url.split(",", 1)[1]
                        try:
                            img = decode_image_bytes(base64.b64decode(b64), name)
                            client_items.append((name, None, img))
                        except Exception:
                            client_items.append((name, None, None))
                    else:
                        client_items.append((name, None, None))
            if not client_items:
                self._send_json({"error": "Không tìm thấy ảnh nào để đối chiếu hình ảnh."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                result = match_visual_and_process(
                    raw_dir=raw_dir,
                    dest_dir=dest_dir,
                    client_items=client_items,
                    recursive=recursive,
                    min_similarity=min_similarity,
                    use_ocr=use_ocr,
                    use_gemini=use_gemini,
                    allow_visual=allow_visual,
                    action=action,
                    include_xmp=include_xmp,
                    include_jpg_pair=include_jpg_pair,
                    conflict=conflict,
                    raw_extensions=target_exts,
                )
            except Exception as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            payload = asdict(result)
            payload["dest_dir"] = str(dest_dir) if dest_dir else ""
            payload["action"] = action
            payload["visual_mode"] = True
            self._send_json(payload)
            return

        # Gather queries based on mode
        queries: list[str] = []
        if mode == "text":
            client_text = str(body.get("client_text") or "")
            entries, _ = scan_raw_folder(raw_dir, recursive=recursive, extensions=target_exts)
            known_stems = {e.stem_lower for e in entries} | {e.clean_stem_lower for e in entries}
            queries = parse_client_text(client_text, known_stems=known_stems)
        elif mode == "folder":
            selected_dir_str = str(body.get("selected_dir") or "").strip()
            if not selected_dir_str:
                self._send_json({"error": "Vui lòng chọn thư mục ảnh khách đã gửi."}, HTTPStatus.BAD_REQUEST)
                return
            selected_dir = Path(selected_dir_str).expanduser()
            if not selected_dir.is_dir():
                self._send_json({"error": f"Thư mục ảnh chọn không tồn tại: {selected_dir}"}, HTTPStatus.BAD_REQUEST)
                return
            queries = collect_queries_from_selected_folder(selected_dir, recursive=recursive)
        elif mode == "upload":
            raw_names = body.get("uploaded_names") or []
            queries = [Path(str(n)).name for n in raw_names if str(n).strip()]
        else:
            self._send_json({"error": f"Chế độ không hợp lệ: {mode}"}, HTTPStatus.BAD_REQUEST)
            return

        if not queries:
            self._send_json(
                {"error": "Không tìm thấy tên file hoặc ảnh nào từ đầu vào của khách."},
                HTTPStatus.BAD_REQUEST,
            )
            return

        try:
            result = match_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir,
                queries=queries,
                recursive=recursive,
                allow_suffix_match=allow_suffix_match,
                action=action,
                include_xmp=include_xmp,
                include_jpg_pair=include_jpg_pair,
                conflict=conflict,
                raw_extensions=target_exts,
            )
        except Exception as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        payload = asdict(result)
        payload["dest_dir"] = str(dest_dir) if dest_dir else ""
        payload["action"] = action
        self._send_json(payload)


def _bind_server(host: str, port: int) -> ThreadingHTTPServer:
    for candidate_port in [port, *range(port + 1, port + 11), 0]:
        try:
            return ThreadingHTTPServer((host, candidate_port), PickerHandler)
        except OSError:
            continue
    raise RuntimeError("Không thể mở cổng mạng cục bộ cho server.")


def start_server(host: str = "127.0.0.1", port: int = 8768, open_browser: bool = True) -> None:
    server = _bind_server(host, port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"RAW Photo Picker đang chạy tại: {url}")
    print("Nhấn Ctrl+C để dừng.")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng server.")
    finally:
        server.server_close()


def start_desktop_app(host: str = "127.0.0.1", port: int = 8768) -> None:
    """Run server in background thread and render UI inside a native desktop window (no browser)."""
    server = _bind_server(host, port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    try:
        import webview

        window = webview.create_window(
            "Lọc Ảnh AI by Sanstudiodalat",
            url,
            width=1080,
            height=800,
            min_size=(820, 600),
        )
        webview.start()
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        os._exit(0)
    except Exception:
        pass

    import tkinter as tk

    threading.Timer(0.3, lambda: webbrowser.open(url)).start()

    root = tk.Tk()
    root.title("Lọc Ảnh AI by Sanstudiodalat")
    root.geometry("360x165")
    root.resizable(False, False)

    def _open_web() -> None:
        webbrowser.open(url)

    def _quit_app() -> None:
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        root.destroy()
        os._exit(0)

    if sys.platform == "darwin":
        try:
            root.createcommand("::tk::mac::ReopenApplication", _open_web)
            root.createcommand("::tk::mac::Quit", _quit_app)
        except Exception:
            pass

    root.protocol("WM_DELETE_WINDOW", _quit_app)

    frame = tk.Frame(root, padx=18, pady=16)
    frame.pack(fill="both", expand=True)

    tk.Label(frame, text="Lọc Ảnh AI by Sanstudiodalat", font=("Arial", 13, "bold")).pack(pady=(0, 4))
    tk.Label(frame, text=url, fg="#3b82f6", font=("Arial", 11)).pack(pady=(0, 14))

    btn_row = tk.Frame(frame)
    btn_row.pack()
    tk.Button(btn_row, text="Mở giao diện Web", width=16, command=_open_web).pack(side="left", padx=6)
    tk.Button(btn_row, text="Thoát App", width=12, command=_quit_app).pack(side="left", padx=6)

    root.mainloop()


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    port_arg = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 8768
    if getattr(sys, "frozen", False) or "--gui" in sys.argv:
        try:
            start_desktop_app(port=port_arg)
        except Exception:
            start_server(port=port_arg, open_browser=True)
    else:
        start_server(port=port_arg, open_browser=True)
