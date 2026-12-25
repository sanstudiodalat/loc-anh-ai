"""Unit & integration tests for RAW Photo Picker."""

from __future__ import annotations

import base64
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from matcher import (
    clean_stem,
    collect_queries_from_selected_folder,
    match_and_process,
    match_visual_and_process,
    parse_client_text,
)
from server import PickerHandler


class TestMatcher(unittest.TestCase):
    def test_clean_stem(self) -> None:
        self.assertEqual(clean_stem("IMG_1234 (1).JPG"), "img_1234")
        self.assertEqual(clean_stem("DSC0045-edited.jpg"), "dsc0045")
        self.assertEqual(clean_stem("Copy of A7C_0099_web (2).png"), "a7c_0099")

    def test_parse_client_text_messy_chat(self) -> None:
        msg = "Em chọn các tấm: IMG_0123.JPG, IMG_0125 (1).jpg; DSC0456 và 0789 nhé!"
        queries = parse_client_text(msg, known_stems={"img_0123", "img_0125", "dsc0456", "img_0789"})
        self.assertEqual(queries, ["IMG_0123.JPG", "IMG_0125 (1).jpg", "DSC0456", "0789"])

    def test_match_and_copy_with_xmp_and_ambiguous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            sub = raw_dir / "Card1"
            sub.mkdir(parents=True)
            dest_dir = root / "OUT"

            # Create sample RAW + XMP files
            (sub / "IMG_0012.CR3").write_bytes(b"raw12")
            (sub / "IMG_0012.xmp").write_bytes(b"xmp12")
            (sub / "DSC00045.ARW").write_bytes(b"raw45")
            (sub / "IMG_0099.CR3").write_bytes(b"raw99a")
            (sub / "DSC00099.ARW").write_bytes(b"raw99b")

            queries = ["IMG_0012 (1).jpg", "45", "99", "IMG_9999.JPG"]
            res = match_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir,
                queries=queries,
                action="copy",
                include_xmp=True,
                allow_suffix_match=True,
            )

            self.assertEqual(res.total_raw_scanned, 4)
            self.assertEqual(res.matched_count, 2)
            self.assertEqual(res.unmatched_count, 1)
            self.assertEqual(res.ambiguous_count, 1)
            self.assertEqual(res.copied_files_count, 3)  # CR3 + XMP + ARW
            self.assertTrue((dest_dir / "IMG_0012.CR3").exists())
            self.assertTrue((dest_dir / "IMG_0012.xmp").exists())
            self.assertTrue((dest_dir / "DSC00045.ARW").exists())

    def test_selected_folder_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            sel_dir = root / "SELECTED"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            sel_dir.mkdir()

            (raw_dir / "RAF_0001.RAF").write_bytes(b"raf1")
            (raw_dir / "RAF_0002.RAF").write_bytes(b"raf2")
            (sel_dir / "RAF_0002.jpg").write_bytes(b"jpg2")

            queries = collect_queries_from_selected_folder(sel_dir)
            res = match_and_process(raw_dir=raw_dir, dest_dir=dest_dir, queries=queries, action="copy")
            self.assertEqual(res.matched_count, 1)
            self.assertTrue((dest_dir / "RAF_0002.RAF").exists())
            self.assertFalse((dest_dir / "RAF_0001.RAF").exists())

    def test_http_api_roundtrip(self) -> None:
        import license_mgr
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            (raw_dir / "NEF_1001.NEF").write_bytes(b"nef1001")

            orig_data, orig_lic = license_mgr.APP_DATA_DIR, license_mgr.LICENSE_FILE
            license_mgr.APP_DATA_DIR = root / "lic"
            license_mgr.LICENSE_FILE = license_mgr.APP_DATA_DIR / "license.json"
            license_mgr.activate_key(license_mgr.generate_key(days=7))

            srv = ThreadingHTTPServer(("127.0.0.1", 0), PickerHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                req = Request(
                    f"http://127.0.0.1:{port}/api/run",
                    data=json.dumps({
                        "mode": "text",
                        "action": "copy",
                        "raw_dir": str(raw_dir),
                        "dest_dir": str(dest_dir),
                        "client_text": "1001",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["matched_count"], 1)
                self.assertTrue((dest_dir / "NEF_1001.NEF").exists())
            finally:
                license_mgr.APP_DATA_DIR, license_mgr.LICENSE_FILE = orig_data, orig_lic
                srv.shutdown()
                srv.server_close()

    def _make_sample_image(self, kind: str, size: tuple[int, int] = (240, 160)) -> Image.Image:
        img = Image.new("RGB", size, (20, 30, 40) if kind == "sunset" else (230, 240, 250))
        draw = ImageDraw.Draw(img)
        if kind == "sunset":
            draw.rectangle([0, 90, size[0], size[1]], fill=(180, 70, 30))
            draw.ellipse([80, 30, 150, 100], fill=(255, 200, 60))
        elif kind == "forest":
            draw.rectangle([0, 0, size[0], size[1]], fill=(30, 90, 40))
            draw.polygon([(40, 140), (90, 30), (140, 140)], fill=(15, 50, 20))
            draw.rectangle([170, 50, 210, 140], fill=(120, 80, 40))
        else:
            draw.rectangle([0, 0, size[0] // 2, size[1]], fill=(255, 255, 255))
            draw.rectangle([size[0] // 2, 0, size[0], size[1]], fill=(10, 10, 10))
        return img

    def test_visual_matching_messenger_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            sel_dir = root / "MESSENGER"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            sel_dir.mkdir()

            # Simulate 2 RAW files with their JPG previews (or decoded previews)
            (raw_dir / "IMG_0001.CR3").write_bytes(b"raw1")
            self._make_sample_image("sunset").save(raw_dir / "IMG_0001.jpg", quality=95)
            (raw_dir / "IMG_0002.CR3").write_bytes(b"raw2")
            self._make_sample_image("forest").save(raw_dir / "IMG_0002.jpg", quality=95)

            # Client sends compressed, resized, completely renamed Messenger photo of "forest"
            # plus an unrelated photo
            messenger_forest = self._make_sample_image("forest").resize((120, 80))
            messenger_forest.save(sel_dir / "46829102_99887766_n.jpg", quality=60)
            self._make_sample_image("bw").save(sel_dir / "46829103_11223344_n.jpg", quality=75)

            client_items = [
                ("46829102_99887766_n.jpg", sel_dir / "46829102_99887766_n.jpg", None),
                ("46829103_11223344_n.jpg", sel_dir / "46829103_11223344_n.jpg", None),
            ]
            res = match_visual_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir,
                client_items=client_items,
                min_similarity=75.0,
                action="copy",
            )
            self.assertEqual(res.matched_count, 1)
            self.assertEqual(res.unmatched_count, 1)
            self.assertTrue((dest_dir / "IMG_0002.CR3").exists())
            self.assertFalse((dest_dir / "IMG_0001.CR3").exists())

    def test_http_api_visual_upload_roundtrip(self) -> None:
        import license_mgr
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            (raw_dir / "DSC_0500.ARW").write_bytes(b"arw500")
            self._make_sample_image("sunset").save(raw_dir / "DSC_0500.jpg", quality=95)

            orig_data, orig_lic = license_mgr.APP_DATA_DIR, license_mgr.LICENSE_FILE
            license_mgr.APP_DATA_DIR = root / "lic"
            license_mgr.LICENSE_FILE = license_mgr.APP_DATA_DIR / "license.json"
            license_mgr.activate_key(license_mgr.generate_key(days=7))

            buf = BytesIO()
            self._make_sample_image("sunset").resize((120, 80)).save(buf, format="JPEG", quality=65)
            data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

            srv = ThreadingHTTPServer(("127.0.0.1", 0), PickerHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                req = Request(
                    f"http://127.0.0.1:{port}/api/run",
                    data=json.dumps({
                        "mode": "upload",
                        "match_by_visual": True,
                        "min_similarity": 75,
                        "action": "copy",
                        "raw_dir": str(raw_dir),
                        "dest_dir": str(dest_dir),
                        "uploaded_images": [{"name": "messenger_photo.jpg", "dataUrl": data_url}],
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(body.get("visual_mode"))
                self.assertEqual(body["matched_count"], 1)
                self.assertTrue((dest_dir / "DSC_0500.ARW").exists())
            finally:
                license_mgr.APP_DATA_DIR, license_mgr.LICENSE_FILE = orig_data, orig_lic
                srv.shutdown()
                srv.server_close()

    def test_embedded_jpeg_in_raw_without_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()

            # Build synthetic CR3: fake header + embedded JPEG preview + fake sensor payload (no .jpg sidecar)
            buf = BytesIO()
            self._make_sample_image("forest", size=(480, 320)).save(buf, format="JPEG", quality=90)
            raw_bytes = b"\x00\x00\x00\x18ftypcrx " + (b"\xaa" * 2048) + buf.getvalue() + (b"\xbb" * 65536)
            (raw_dir / "IMG_8888.CR3").write_bytes(raw_bytes)

            query_img = self._make_sample_image("forest", size=(480, 320)).resize((160, 106))
            res = match_visual_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir,
                client_items=[("messenger_8888.jpg", None, query_img)],
                min_similarity=75.0,
                action="copy",
            )
            self.assertEqual(res.matched_count, 1)
            self.assertTrue((dest_dir / "IMG_8888.CR3").exists())

    def test_visual_matching_cropped_and_color_graded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()

            # Original RAW preview (forest) vs another scene (sunset)
            orig_forest = self._make_sample_image("forest", size=(300, 200))
            (raw_dir / "SAN05794.ARW").write_bytes(b"arw5794")
            orig_forest.save(raw_dir / "SAN05794.jpg", quality=95)

            (raw_dir / "SAN05795.ARW").write_bytes(b"arw5795")
            self._make_sample_image("sunset", size=(300, 200)).save(raw_dir / "SAN05795.jpg", quality=95)

            # Client sends a slightly cropped (~8% crop) & brightened/color-shifted Messenger photo
            from PIL import ImageEnhance
            cropped = orig_forest.crop((18, 12, 282, 188))
            edited = ImageEnhance.Brightness(cropped).enhance(1.25)
            edited = ImageEnhance.Color(edited).enhance(0.75)

            res = match_visual_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir,
                client_items=[("att.-edited.jpg", None, edited)],
                min_similarity=75.0,
                action="copy",
            )
            self.assertEqual(res.matched_count, 1, f"Expected match, got: {res.items[0]}")
            self.assertTrue((dest_dir / "SAN05794.ARW").exists())
            self.assertGreaterEqual(res.items[0].similarity or 0.0, 75.0)

    def test_hot_updater_check_and_apply(self) -> None:
        import hashlib
        from http.server import SimpleHTTPRequestHandler
        import updater

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote_dir = root / "remote"
            (remote_dir / "static").mkdir(parents=True)
            local_app_data = root / "local_app_data"

            new_html = b"<html><body>Updated v1.2.0</body></html>"
            new_py = b'"""Updated matcher."""\nVERSION_TAG = "1.2.0"\n'
            (remote_dir / "static" / "index.html").write_bytes(new_html)
            (remote_dir / "matcher.py").write_bytes(new_py)

            class QuietHandler(SimpleHTTPRequestHandler):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, directory=str(remote_dir), **kwargs)

                def log_message(self, format, *args):
                    pass

            srv = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()

            manifest = {
                "version": "1.2.0",
                "notes": "Fix bug & update UI",
                "base_url": f"http://127.0.0.1:{port}/",
                "files": {
                    "matcher.py": {"sha256": hashlib.sha256(new_py).hexdigest()},
                    "static/index.html": {"sha256": hashlib.sha256(new_html).hexdigest()},
                },
            }
            (remote_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            orig_data, orig_upd, orig_cfg, orig_man = (
                updater.APP_DATA_DIR,
                updater.UPDATES_DIR,
                updater.CONFIG_FILE,
                updater.LOCAL_MANIFEST_FILE,
            )
            try:
                updater.APP_DATA_DIR = local_app_data
                updater.UPDATES_DIR = local_app_data / "updates"
                updater.CONFIG_FILE = local_app_data / "config.json"
                updater.LOCAL_MANIFEST_FILE = updater.UPDATES_DIR / "manifest.json"

                info = updater.check_for_update(f"http://127.0.0.1:{port}/manifest.json")
                self.assertTrue(info["has_update"])
                self.assertEqual(info["latest_version"], "1.2.0")

                res = updater.apply_hot_update()
                self.assertTrue(res["ok"])
                self.assertEqual(updater.get_current_version(), ("1.2.0", True))
                self.assertTrue((updater.UPDATES_DIR / "static" / "index.html").is_file())
            finally:
                updater.APP_DATA_DIR = orig_data
                updater.UPDATES_DIR = orig_upd
                updater.CONFIG_FILE = orig_cfg
                updater.LOCAL_MANIFEST_FILE = orig_man
                srv.shutdown()
                srv.server_close()

    def test_license_trial_and_expiry(self) -> None:
        from datetime import date, timedelta
        import license_mgr

        trial_key = license_mgr.generate_key(days=7, tier="TRIAL")
        info = license_mgr.verify_key(trial_key)
        self.assertTrue(info["valid"])
        self.assertEqual(info["tier"], "TRIAL")
        self.assertEqual(info["days_left"], 7)

        # Expired when checked 8 days in the future
        with self.assertRaises(ValueError):
            license_mgr.verify_key(trial_key, today=date.today() + timedelta(days=8))

        # Tampered signature rejected
        bad_key = trial_key[:-1] + ("0" if trial_key[-1] != "0" else "1")
        with self.assertRaises(ValueError):
            license_mgr.verify_key(bad_key)

        # Lifetime key
        life_key = license_mgr.generate_key(days=None, tier="PRO")
        life_info = license_mgr.verify_key(life_key, today=date.today() + timedelta(days=3650))
        self.assertEqual(life_info["expires_at"], "LIFETIME")

    def test_ocr_matching_including_o_zero_confusion(self) -> None:
        from matcher import RawFileEntry, find_raw_matches_from_ocr_lines, ocr_normalize_aggressive, ocr_normalize_stem

        entries = [
            RawFileEntry(Path("SAN04720.ARW"), "san04720", "san04720", "04720", 4720),
            RawFileEntry(Path("SAN04783.ARW"), "san04783", "san04783", "04783", 4783),
            RawFileEntry(Path("SAN04798.ARW"), "san04798", "san04798", "04798", 4798),
        ]
        by_exact = {e.stem_lower: [e] for e in entries}
        by_clean = {e.clean_stem_lower: [e] for e in entries}
        by_ocr = {ocr_normalize_stem(e.clean_stem_lower): [e] for e in entries}
        by_agg = {ocr_normalize_aggressive(e.clean_stem_lower): [e] for e in entries}

        # Simulate multi-file screenshot OCR with 'O'->'0', spaced name ("SAN 04783"), and 'B'->'8' ("SAN0479B")
        lines = [
            "lúc 10:40 ngày 3 tháng 12, 2026",
            "SANO4720",
            "SAN 04783",
            "SAN0479B",
            "SONY ILCE-7M4",
            "3072 x 4608",
            "ISO125",
        ]
        hits, toks = find_raw_matches_from_ocr_lines(lines, by_exact, by_clean, by_ocr, by_agg)
        self.assertEqual([h.path.name for h in hits], ["SAN04720.ARW", "SAN04783.ARW", "SAN04798.ARW"])
        self.assertEqual(len(toks), 3)

    def test_exif_filename_and_allow_visual_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            (raw_dir / "SAN05001.ARW").write_bytes(b"arw5001")

            img = self._make_sample_image("sunset", size=(240, 160))
            exif = img.getexif()
            exif[269] = "SAN05001.JPG"  # DocumentName
            img_path = root / "att.renamed_by_messenger.jpg"
            img.save(img_path, exif=exif)

            res = match_visual_and_process(
                raw_dir=raw_dir,
                dest_dir=dest_dir,
                client_items=[(img_path.name, img_path, None)],
                use_ocr=False,
                allow_visual=False,
                action="copy",
            )
            self.assertEqual(res.matched_count, 1)
            self.assertEqual(res.items[0].match_type, "exif")
            self.assertTrue((dest_dir / "SAN05001.ARW").exists())

    def test_gemini_vision_reads_filename_before_visual_search(self) -> None:
        from unittest.mock import patch
        import gemini_reader

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            (raw_dir / "SAN06012.ARW").write_bytes(b"arw6012")
            (raw_dir / "SAN06015.ARW").write_bytes(b"arw6015")

            # Messenger-renamed screenshot with no EXIF/OCR text (mocking Gemini response)
            img = self._make_sample_image("sunset", size=(240, 160))
            img_path = root / "1797689773276_abc.jpg"
            img.save(img_path)

            with patch.object(gemini_reader, "call_gemini_vision", return_value=["SAN06012", "SAN06015"]):
                res = match_visual_and_process(
                    raw_dir=raw_dir,
                    dest_dir=dest_dir,
                    client_items=[(img_path.name, img_path, None)],
                    use_ocr=False,
                    use_gemini=True,
                    gemini_api_key="test-fake-key",
                    allow_visual=False,
                    action="copy",
                )
            self.assertEqual(res.matched_count, 1)
            self.assertEqual(res.items[0].match_type, "gemini")
            self.assertIn("Gemini AI đọc từ ảnh", res.items[0].note)
            self.assertTrue((dest_dir / "SAN06012.ARW").exists())
            self.assertTrue((dest_dir / "SAN06015.ARW").exists())

    def test_manual_search_and_transfer_selected(self) -> None:
        from matcher import search_raw_files, transfer_explicit_files

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()
            f1 = raw_dir / "SAN08811.ARW"
            f2 = raw_dir / "SAN08812.ARW"
            f1.write_bytes(b"raw1")
            (raw_dir / "SAN08811.xmp").write_bytes(b"xmp1")
            f2.write_bytes(b"raw2")

            found = search_raw_files(raw_dir, "8812")
            self.assertEqual([x["name"] for x in found], ["SAN08812.ARW"])

            # Transfer only f1 (manual pick), leaving f2 behind
            res = transfer_explicit_files(raw_dir, dest_dir, [f1], action="copy", include_xmp=True)
            self.assertEqual(res["copied_files_count"], 2)  # ARW + XMP
            self.assertTrue((dest_dir / "SAN08811.ARW").exists())
            self.assertTrue((dest_dir / "SAN08811.xmp").exists())
            self.assertFalse((dest_dir / "SAN08812.ARW").exists())

    def test_visual_letterbox_and_rotated_90_and_misread_warning(self) -> None:
        from matcher import suggest_visual_matches_for_query

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw_dir = root / "RAW"
            dest_dir = root / "OUT"
            raw_dir.mkdir()

            # Create 2 RAW previews: forest (rotated 90 deg!) and bw (different)
            forest = self._make_sample_image("forest", size=(240, 160))
            (raw_dir / "SAN08885.ARW").write_bytes(b"raw8885")
            forest.rotate(90, expand=True).save(raw_dir / "SAN08885.jpg", quality=95)

            (raw_dir / "SAN08886.ARW").write_bytes(b"raw8886")
            self._make_sample_image("bw", size=(240, 160)).save(raw_dir / "SAN08886.jpg", quality=95)

            # Client sends screenshot with thick black letterbox borders around upright "forest"
            framed = Image.new("RGB", (360, 320), (0, 0, 0))
            framed.paste(forest, (60, 80))

            # 1. Suggest visual matches should rank SAN08885.ARW #1 despite 90-deg rotation & black borders
            cands = suggest_visual_matches_for_query(raw_dir, None, framed, top_k=2)
            self.assertEqual(cands[0]["name"], "SAN08885.ARW")
            self.assertGreaterEqual(cands[0]["similarity"], 70.0)

            # 2. If OCR misreads name as "SAN08886", visual cross-check should attach a warning
            from unittest.mock import patch
            import ocr_reader
            with patch.object(ocr_reader, "extract_text_from_images", return_value={0: ["SAN08886"]}):
                res = match_visual_and_process(
                    raw_dir=raw_dir,
                    dest_dir=dest_dir,
                    client_items=[("misread_screenshot.jpg", None, framed)],
                    use_ocr=True,
                    allow_visual=False,
                    action="preview",
                )
            self.assertEqual(res.matched_count, 1)
            self.assertIn("Nghi ngờ đọc nhầm tên", res.items[0].warning)

    def test_export_unpicked_client_items(self) -> None:
        from matcher import export_unpicked_client_items

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "CLIENT"
            out_dir = root / "UNPICKED"
            src_dir.mkdir()

            p1 = src_dir / "khach_1.jpg"
            self._make_sample_image("sunset", size=(240, 160)).save(p1)

            buf = BytesIO()
            self._make_sample_image("forest", size=(240, 160)).save(buf, format="JPEG")
            data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

            res = export_unpicked_client_items(
                out_dir,
                [
                    {"query": "khach_1.jpg", "query_path": str(p1), "reason": "Không thấy"},
                    {"query": "khach_2.jpg", "query_path": "", "data_url": data_url, "reason": "Nghi sai"},
                ],
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["exported_count"], 2)
            self.assertTrue((out_dir / "khach_1.jpg").is_file())
            self.assertTrue((out_dir / "khach_2.jpg").is_file())
            self.assertTrue((out_dir / "danh_sach_anh_chua_chon.txt").is_file())

    def test_jpg_and_both_source_filter(self) -> None:
        from matcher import resolve_source_extensions

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "SRC"
            out_jpg = root / "OUT_JPG"
            out_both = root / "OUT_BOTH"
            src_dir.mkdir()

            (src_dir / "SAN01001.ARW").write_bytes(b"arw1")
            self._make_sample_image("sunset", size=(240, 160)).save(src_dir / "SAN01001.JPG")
            self._make_sample_image("forest", size=(240, 160)).save(src_dir / "SAN01002.jpg")

            # 1. JPG-only filter
            res_jpg = match_and_process(
                raw_dir=src_dir,
                dest_dir=out_jpg,
                queries=["SAN01001", "1002"],
                action="copy",
                raw_extensions=resolve_source_extensions("jpg"),
            )
            self.assertEqual(res_jpg.total_raw_scanned, 2)
            self.assertEqual(res_jpg.matched_count, 2)
            self.assertTrue((out_jpg / "SAN01001.JPG").is_file())
            self.assertTrue((out_jpg / "SAN01002.jpg").is_file())
            self.assertFalse((out_jpg / "SAN01001.ARW").exists())

            # 2. Both RAW + JPG filter
            res_both = match_and_process(
                raw_dir=src_dir,
                dest_dir=out_both,
                queries=["SAN01001"],
                action="copy",
                raw_extensions=resolve_source_extensions("both"),
            )
            self.assertEqual(res_both.total_raw_scanned, 3)
            self.assertEqual(res_both.matched_count, 1)
            self.assertTrue((out_both / "SAN01001.ARW").is_file())
            self.assertTrue((out_both / "SAN01001.JPG").is_file())


if __name__ == "__main__":
    unittest.main()
