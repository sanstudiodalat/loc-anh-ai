"""License & Trial Key manager for Lọc Ảnh AI by Sanstudiodalat."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
from pathlib import Path

APP_DATA_DIR = Path.home() / ".loc_anh_ai"
LICENSE_FILE = APP_DATA_DIR / "license.json"

# Secret used for HMAC-SHA256 key signing & local state integrity
_KEY_SECRET = b"SANStudioDaLat-LocAnhAI-2026-SecretKey!"


def _sign_payload(payload: str) -> str:
    return hmac.new(_KEY_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:8].upper()


def generate_key(days: int | None = 7, tier: str | None = None) -> str:
    """Generate a signed key. days=None creates a LIFETIME key."""
    if days is None:
        t = (tier or "PRO").upper()
        exp = "LIFETIME"
    else:
        if days <= 0:
            raise ValueError("Số ngày phải lớn hơn 0.")
        t = (tier or ("TRIAL" if days <= 30 else "PRO")).upper()
        exp = (date.today() + timedelta(days=days)).strftime("%Y%m%d")
    sig = _sign_payload(f"{t}:{exp}")
    return f"SAN-{t}-{exp}-{sig}"


def verify_key(raw_key: str, today: date | None = None) -> dict:
    """Validate a license/trial key and return parsed info."""
    key = raw_key.strip().upper()
    parts = key.split("-")
    if len(parts) != 4 or parts[0] != "SAN":
        raise ValueError("Định dạng Key không hợp lệ (VD: SAN-TRIAL-20261217-XXXXXXXX).")

    _, tier, exp, sig = parts
    if tier not in {"TRIAL", "PRO"}:
        raise ValueError("Loại Key không hợp lệ.")

    expected_sig = _sign_payload(f"{tier}:{exp}")
    if not hmac.compare_digest(sig, expected_sig):
        raise ValueError("Key không hợp lệ hoặc đã bị chỉnh sửa.")

    ref_today = today or date.today()
    if exp == "LIFETIME":
        return {
            "valid": True,
            "key": key,
            "tier": tier,
            "expires_at": "LIFETIME",
            "days_left": None,
        }

    try:
        exp_date = datetime.strptime(exp, "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError("Ngày hết hạn trong Key không hợp lệ.") from exc

    days_left = (exp_date - ref_today).days
    if days_left < 0:
        raise ValueError(f"Key đã hết hạn vào ngày {exp_date.strftime('%d/%m/%Y')}.")

    return {
        "valid": True,
        "key": key,
        "tier": tier,
        "expires_at": exp_date.strftime("%d/%m/%Y"),
        "days_left": days_left,
    }


def _state_hmac(state: dict) -> str:
    msg = f"{state.get('key','')}|{state.get('last_seen','')}"
    return hmac.new(_KEY_SECRET, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def activate_key(raw_key: str) -> dict:
    info = verify_key(raw_key)
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    state = {
        "key": info["key"],
        "last_seen": now_iso,
    }
    state["hmac"] = _state_hmac(state)
    LICENSE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return get_license_status()


def get_license_status() -> dict:
    if not LICENSE_FILE.is_file():
        return {
            "activated": False,
            "tier": "",
            "expires_at": "",
            "days_left": 0,
            "key_masked": "",
            "message": "Chưa kích hoạt Key dùng thử hoặc bản quyền.",
        }

    try:
        state = json.loads(LICENSE_FILE.read_text(encoding="utf-8"))
        if not hmac.compare_digest(str(state.get("hmac") or ""), _state_hmac(state)):
            return {
                "activated": False,
                "tier": "",
                "expires_at": "",
                "days_left": 0,
                "key_masked": "",
                "message": "Dữ liệu bản quyền bị thay đổi, vui lòng nhập lại Key.",
            }
        # Basic clock rollback check
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        last_seen = str(state.get("last_seen") or "")
        if last_seen and today_utc < last_seen:
            return {
                "activated": False,
                "tier": "",
                "expires_at": "",
                "days_left": 0,
                "key_masked": "",
                "message": "Phát hiện thời gian hệ thống không hợp lệ, vui lòng chỉnh lại ngày giờ.",
            }

        key = str(state.get("key") or "")
        info = verify_key(key)
        parts = key.split("-")
        masked = f"{parts[0]}-{parts[1]}-****-{parts[3]}"

        # Update last_seen
        if today_utc > last_seen:
            state["last_seen"] = today_utc
            state["hmac"] = _state_hmac(state)
            LICENSE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

        return {
            "activated": True,
            "tier": info["tier"],
            "expires_at": info["expires_at"],
            "days_left": info["days_left"],
            "key_masked": masked,
            "message": "Đã kích hoạt",
        }
    except Exception as exc:
        return {
            "activated": False,
            "tier": "",
            "expires_at": "",
            "days_left": 0,
            "key_masked": "",
            "message": str(exc),
        }
