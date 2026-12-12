"""Cross-platform OCR text reader for screenshots (macOS Vision & Windows OCR)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def _get_macos_ocr_binary() -> Path | None:
    candidates = [
        Path(getattr(sys, "_MEIPASS", "")) / "bin" / "ocr_helper",
        Path(__file__).resolve().parent / "bin" / "ocr_helper",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def _ocr_macos_batch(paths: list[Path]) -> dict[Path, list[str]]:
    binary = _get_macos_ocr_binary()
    if binary is None or not paths:
        return {}
    res = subprocess.run(
        [str(binary), *[str(p) for p in paths]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    out: dict[Path, list[str]] = {}
    if res.returncode != 0:
        return out
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            out[Path(obj["path"])] = [str(x) for x in (obj.get("lines") or [])]
        except Exception:
            continue
    return out


def _ocr_windows_batch(paths: list[Path]) -> dict[Path, list[str]]:
    if not paths:
        return {}
    ps_paths = ",".join(f"'{str(p).replace(chr(39), chr(39)*2)}'" for p in paths)
    ps_script = f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {{ exit 0 }}

foreach ($p in @({ps_paths})) {{
    try {{
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @($res.Lines | ForEach-Object {{ $_.Text }})
        @{{"path" = $p; "lines" = $lines}} | ConvertTo-Json -Compress
        $stream.Dispose()
    }} catch {{
        @{{"path" = $p; "lines" = @()}} | ConvertTo-Json -Compress
    }}
}}
"""
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "check": False,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], **kwargs)
    out: dict[Path, list[str]] = {}
    if res.returncode != 0:
        return out
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            out[Path(obj["path"])] = [str(x) for x in (obj.get("lines") or [])]
        except Exception:
            continue
    return out


def extract_text_from_images(items: list[tuple[str, Path | None, object | None]]) -> dict[int, list[str]]:
    """Run OCR on a list of (label, optional_path, optional_pil_image). Returns {index: [lines]}."""
    result: dict[int, list[str]] = {}
    if not items:
        return result

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        paths_to_ocr: list[Path] = []
        path_to_indices: dict[Path, list[int]] = {}

        for idx, (_label, c_path, c_img) in enumerate(items):
            target: Path | None = None
            if c_path is not None and c_path.is_file():
                target = c_path
            elif c_img is not None:
                target = tmp_dir / f"img_{idx}.jpg"
                try:
                    c_img.convert("RGB").save(target, format="JPEG", quality=92)
                except Exception:
                    target = None
            if target is not None:
                if target not in path_to_indices:
                    paths_to_ocr.append(target)
                path_to_indices.setdefault(target, []).append(idx)

        if not paths_to_ocr:
            return result

        if sys.platform == "darwin":
            ocr_map = _ocr_macos_batch(paths_to_ocr)
        elif sys.platform.startswith("win"):
            ocr_map = _ocr_windows_batch(paths_to_ocr)
        else:
            ocr_map = {}

        for p, lines in ocr_map.items():
            for idx in path_to_indices.get(p, []):
                result[idx] = lines

    return result
