"""Minimal single-file configuration manager with Windows DPAPI secret protection.

Zero cache files, zero temp files, zero log files on disk.
All persistent state lives in a single `config.json` next to the application.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional


def get_app_dir() -> Path:
    """Return directory containing the application (works both from source and PyInstaller exe)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_path(relative_path: str) -> Path:
    """Resolve bundled asset path in both PyInstaller frozen mode and source mode."""
    base = Path(getattr(sys, "_MEIPASS", "")) if getattr(sys, "frozen", False) else get_app_dir()
    candidate = base / relative_path
    if candidate.exists():
        return candidate
    return get_app_dir() / relative_path


# --- Windows DPAPI helpers (no third-party packages, no extra files) ---

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(plaintext: str) -> str:
    if not plaintext:
        return ""
    if os.name != "nt":
        return "plain:" + plaintext
    try:
        raw = plaintext.encode("utf-8")
        in_blob = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
        out_blob = _DATA_BLOB()
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        if crypt32.CryptProtectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        ):
            try:
                encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
            finally:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:
        pass
    return "plain:" + plaintext


def _dpapi_unprotect(stored: str) -> str:
    if not stored:
        return ""
    if stored.startswith("plain:"):
        return stored[6:]
    if not stored.startswith("dpapi:"):
        return stored
    if os.name != "nt":
        return ""
    try:
        raw = base64.b64decode(stored[6:])
        in_blob = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
        out_blob = _DATA_BLOB()
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        if crypt32.CryptUnprotectData(
            ctypes.byref(in_blob),
            None,
            None,
            None,
            None,
            0x01,  # CRYPTPROTECT_UI_FORBIDDEN
            ctypes.byref(out_blob),
        ):
            try:
                decrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
                return decrypted.decode("utf-8")
            finally:
                kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return ""
    return ""


@dataclass
class OnelapConfig:
    account: str = ""
    password: str = ""
    token: str = ""
    uid: str = ""
    nickname: str = ""

    @property
    def is_logged_in(self) -> bool:
        return bool(self.token and self.uid)


@dataclass
class StravaConfig:
    # "web" (free account via browser Cookie, no API key needed) or "api" (paid subscriber OAuth2)
    auth_mode: str = "web"
    web_cookie: str = ""
    client_id: str = ""
    client_secret: str = ""
    access_token: str = ""
    refresh_token: str = ""
    expires_at: int = 0
    athlete_name: str = ""
    athlete_id: str = ""

    @property
    def is_logged_in(self) -> bool:
        if self.auth_mode == "web":
            return bool(self.web_cookie.strip())
        return bool(self.client_id and self.client_secret and self.refresh_token)


@dataclass
class AppSettings:
    # "system" (follow Windows proxy / TUN), "custom_strava" (only Strava uses custom proxy), "custom_all"
    proxy_mode: str = "system"
    proxy_url: str = ""
    convert_gcj02: bool = False
    default_load_pages: int = 2  # 20 items/page => 40 recent rides by default


@dataclass
class AppConfig:
    onelap: OnelapConfig = field(default_factory=OnelapConfig)
    strava: StravaConfig = field(default_factory=StravaConfig)
    settings: AppSettings = field(default_factory=AppSettings)
    # Minimal mapping of onelap_id -> strava_activity_id for instant local tracking
    synced_map: Dict[str, str] = field(default_factory=dict)

    def get_proxies(self, target: str = "strava") -> Optional[Dict[str, str]]:
        """Return requests-compatible proxies dict, or None to use system defaults."""
        mode = self.settings.proxy_mode
        url = self.settings.proxy_url.strip()
        if mode == "custom_all" and url:
            return {"http": url, "https": url}
        if mode == "custom_strava" and target == "strava" and url:
            return {"http": url, "https": url}
        if mode == "custom_strava" and target == "onelap":
            return {"http": "", "https": ""}  # bypass system proxy for domestic Onelap
        return None  # follow system proxy / TUN


class ConfigStore:
    """Manages loading and saving the single `config.json` file."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path: Path = path or (get_app_dir() / "config.json")

    def load(self) -> AppConfig:
        if not self.path.exists():
            return AppConfig()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return AppConfig()

        ol_raw = data.get("onelap", {})
        st_raw = data.get("strava", {})
        set_raw = data.get("settings", {})

        onelap = OnelapConfig(
            account=ol_raw.get("account", ""),
            password=_dpapi_unprotect(ol_raw.get("password", "")),
            token=_dpapi_unprotect(ol_raw.get("token", "")),
            uid=str(ol_raw.get("uid", "")),
            nickname=ol_raw.get("nickname", ""),
        )
        strava = StravaConfig(
            auth_mode=str(st_raw.get("auth_mode", "web") or "web"),
            web_cookie=_dpapi_unprotect(st_raw.get("web_cookie", "")),
            client_id=str(st_raw.get("client_id", "")),
            client_secret=_dpapi_unprotect(st_raw.get("client_secret", "")),
            access_token=_dpapi_unprotect(st_raw.get("access_token", "")),
            refresh_token=_dpapi_unprotect(st_raw.get("refresh_token", "")),
            expires_at=int(st_raw.get("expires_at", 0) or 0),
            athlete_name=st_raw.get("athlete_name", ""),
            athlete_id=str(st_raw.get("athlete_id", "")),
        )
        settings = AppSettings(
            proxy_mode=set_raw.get("proxy_mode", "system"),
            proxy_url=set_raw.get("proxy_url", ""),
            convert_gcj02=bool(set_raw.get("convert_gcj02", False)),
            default_load_pages=int(set_raw.get("default_load_pages", 2) or 2),
        )
        synced_map = {
            str(k): str(v) for k, v in (data.get("synced_map") or {}).items()
        }
        return AppConfig(
            onelap=onelap,
            strava=strava,
            settings=settings,
            synced_map=synced_map,
        )

    def save(self, cfg: AppConfig) -> None:
        payload = {
            "onelap": {
                "account": cfg.onelap.account,
                "password": _dpapi_protect(cfg.onelap.password),
                "token": _dpapi_protect(cfg.onelap.token),
                "uid": cfg.onelap.uid,
                "nickname": cfg.onelap.nickname,
            },
            "strava": {
                "auth_mode": cfg.strava.auth_mode,
                "web_cookie": _dpapi_protect(cfg.strava.web_cookie),
                "client_id": cfg.strava.client_id,
                "client_secret": _dpapi_protect(cfg.strava.client_secret),
                "access_token": _dpapi_protect(cfg.strava.access_token),
                "refresh_token": _dpapi_protect(cfg.strava.refresh_token),
                "expires_at": cfg.strava.expires_at,
                "athlete_name": cfg.strava.athlete_name,
                "athlete_id": cfg.strava.athlete_id,
            },
            "settings": {
                "proxy_mode": cfg.settings.proxy_mode,
                "proxy_url": cfg.settings.proxy_url,
                "convert_gcj02": cfg.settings.convert_gcj02,
                "default_load_pages": cfg.settings.default_load_pages,
            },
            "synced_map": cfg.synced_map,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def delete(self) -> None:
        if self.path.exists():
            self.path.unlink()
