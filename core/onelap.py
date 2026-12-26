"""Onelap (顽鹿运动 / onelap.cn) API client.

Supports:
- Account + password login with MD5 signature
- Paginated ride record fetching
- Pure in-memory FIT binary download (zero temporary files)
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import secrets
import string
import time
from typing import Dict, List, Optional, Tuple

import requests

from core.fitconv import is_valid_fit_bytes

ONELAP_SECRET = "fe9f8382418fcdeb136461cac6acae7b"
LOGIN_URL = "https://u.onelap.cn/api/login"
RIDE_RECORD_BASE = "https://u.onelap.cn/api/otm/ride_record"
CHINA_TZ = timezone(timedelta(hours=8))

_NONCE_CHARS = string.digits + string.ascii_uppercase + string.ascii_lowercase


class OnelapError(Exception):
    """Raised when Onelap API returns an error or network failure occurs."""


@dataclass
class OnelapActivity:
    activity_id: str
    start_time_str: str  # "YYYY-MM-DD HH:MM:SS" (UTC+8)
    distance_km: float
    duration_sec: float
    title: str = ""
    elevation_m: Optional[float] = None
    avg_speed_kmh: Optional[float] = None
    avg_hr: Optional[float] = None
    avg_power: Optional[float] = None
    ride_type: Optional[int] = None  # 27 = outdoor device, 15 = indoor trainer

    @property
    def start_dt_utc(self) -> Optional[datetime]:
        if not self.start_time_str:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt_local = datetime.strptime(self.start_time_str[:19], fmt).replace(tzinfo=CHINA_TZ)
                return dt_local.astimezone(timezone.utc)
            except ValueError:
                continue
        return None

    @property
    def display_title(self) -> str:
        if self.title and self.title.strip():
            return self.title.strip()
        date_part = self.start_time_str[:10] if len(self.start_time_str) >= 10 else ""
        return f"户外骑行 {date_part}".strip()


def _md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _random_nonce(length: int = 16) -> str:
    return "".join(secrets.choice(_NONCE_CHARS) for _ in range(length))


def compute_login_signature(account: str, password: str, nonce: str, timestamp: str) -> Tuple[str, str]:
    """Return (password_md5, sign_md5) matching Onelap's login contract."""
    password_md5 = _md5_hex(password)
    sign_str = (
        f"account={account}&nonce={nonce}&password={password_md5}"
        f"&timestamp={timestamp}&key={ONELAP_SECRET}"
    )
    return password_md5, _md5_hex(sign_str)


class OnelapClient:
    """HTTP client for Onelap (顽鹿运动) cloud API."""

    def __init__(
        self,
        token: str = "",
        uid: str = "",
        proxies: Optional[Dict[str, str]] = None,
        timeout: int = 30,
    ) -> None:
        self.token = token
        self.uid = uid
        self.proxies = proxies
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
            }
        )

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        if self.proxies is not None:
            kwargs["proxies"] = self.proxies
        try:
            return self.session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            raise OnelapError(f"连接顽鹿服务器失败：{exc}") from exc

    def login(self, account: str, password: str) -> Tuple[str, str, str]:
        """Login with account & password. Returns (token, uid, nickname)."""
        account = account.strip()
        if not account or not password:
            raise OnelapError("顽鹿账号和密码不能为空")

        timestamp = str(int(time.time()))
        nonce = _random_nonce(16)
        password_md5, sign = compute_login_signature(account, password, nonce, timestamp)

        headers = {
            "Content-Type": "application/json;charset=utf-8",
            "Origin": "https://u.onelap.cn",
            "Referer": "https://u.onelap.cn/login",
            "nonce": nonce,
            "timestamp": timestamp,
            "sign": sign,
        }
        resp = self._request(
            "POST",
            LOGIN_URL,
            headers=headers,
            json={"account": account, "password": password_md5},
        )
        if resp.status_code != 200:
            raise OnelapError(f"顽鹿登录失败（HTTP {resp.status_code}）：{resp.text[:200]}")

        try:
            body = resp.json()
        except ValueError as exc:
            raise OnelapError(f"顽鹿登录返回数据无法解析：{resp.text[:200]}") from exc

        code = body.get("code")
        if code is not None and str(code) not in ("200", "0"):
            msg = body.get("error") or body.get("message") or body.get("msg") or str(body)
            raise OnelapError(f"顽鹿登录失败：{msg}")

        data = body.get("data")
        if isinstance(data, list) and data:
            entry = data[0]
        elif isinstance(data, dict) and data:
            entry = data
        else:
            msg = body.get("error") or body.get("message") or body.get("msg") or "账号或密码错误"
            raise OnelapError(f"顽鹿登录失败：{msg}")

        token = str(entry.get("token", "")).strip()
        userinfo = entry.get("userinfo") or entry.get("userInfo") or {}
        uid = str(userinfo.get("uid") or entry.get("uid") or "").strip()
        nickname = str(
            userinfo.get("nick")
            or userinfo.get("nickname")
            or userinfo.get("username")
            or account
        ).strip()

        if not token or not uid:
            raise OnelapError("顽鹿登录响应中缺少 token 或 uid")

        self.token = token
        self.uid = uid
        return token, uid, nickname

    def _auth_kwargs(self) -> Dict[str, object]:
        if not self.token or not self.uid:
            raise OnelapError("尚未登录顽鹿账号")
        return {
            "headers": {
                "Authorization": self.token,
                "Origin": "https://u.onelap.cn",
                "Referer": "https://u.onelap.cn/recordPage",
            },
            "cookies": {"ouid": self.uid},
        }

    def sync_cloud_records(
        self,
        max_rounds: int = 4,
        on_progress=None,
    ) -> int:
        """Trigger Onelap OTM cloud sync so newly uploaded App rides appear in /list.

        Onelap's `u.onelap.cn` OTM backend lazily syncs from the OnelapFit App in
        30-day backfill windows when `/capability_list` is called with `refresh=1`.
        Returns the number of newly synced records detected.
        """
        auth = self._auth_kwargs()
        headers = dict(auth["headers"])
        headers["Content-Type"] = "application/json"

        def _get_sync_state() -> Dict:
            r = self._request(
                "GET",
                f"{RIDE_RECORD_BASE}/sync_state",
                headers=auth["headers"],
                cookies=auth["cookies"],
            )
            if r.status_code in (401, 403):
                raise OnelapError("顽鹿登录状态已过期或失效，请重新登录")
            if r.status_code != 200:
                return {}
            try:
                return (r.json().get("data") or {}) if r.text else {}
            except ValueError:
                return {}

        before_state = _get_sync_state()
        initial_count = int(before_state.get("local_count") or 0)
        prev_count = initial_count
        stagnant_rounds = 0

        for round_idx in range(1, max(1, max_rounds) + 1):
            r_cap = self._request(
                "POST",
                f"{RIDE_RECORD_BASE}/capability_list",
                headers=headers,
                cookies=auth["cookies"],
                json={"uid": self.uid, "refresh": 1},
                timeout=30,
            )
            if r_cap.status_code in (401, 403):
                raise OnelapError("顽鹿登录状态已过期或失效，请重新登录")
            if r_cap.status_code != 200:
                break

            after_state = _get_sync_state()
            cur_count = int(after_state.get("local_count") or prev_count)
            backfill_done = bool(after_state.get("backfill_done", True))
            added_this_round = max(0, cur_count - prev_count)

            if on_progress and added_this_round > 0:
                on_progress(f"已从顽鹿 App 云端同步 {added_this_round} 条新记录（累计 {cur_count} 条）...")

            if backfill_done:
                break
            if added_this_round == 0:
                stagnant_rounds += 1
                # Stop quickly on normal daily refresh when no new historical gap is found
                if stagnant_rounds >= 2:
                    break
            else:
                stagnant_rounds = 0

            prev_count = cur_count
            if round_idx < max_rounds:
                time.sleep(0.4)

        return max(0, prev_count - initial_count)

    def list_activities(
        self,
        max_pages: int = 5,
        page_size: int = 20,
    ) -> Tuple[List[OnelapActivity], int, bool]:
        """Fetch recent ride records (newest first).

        Returns (activities, total_count, has_more).
        """
        activities: List[OnelapActivity] = []
        total_count = 0
        has_more = False

        for page in range(1, max_pages + 1):
            auth = self._auth_kwargs()
            headers = dict(auth["headers"])
            headers["Content-Type"] = "application/json"

            resp = self._request(
                "POST",
                f"{RIDE_RECORD_BASE}/list",
                headers=headers,
                cookies=auth["cookies"],
                json={"page": page, "limit": page_size},
            )
            if resp.status_code in (401, 403):
                raise OnelapError("顽鹿登录状态已过期或失效，请重新登录")
            if resp.status_code != 200:
                raise OnelapError(
                    f"获取顽鹿记录列表失败（HTTP {resp.status_code}）：{resp.text[:200]}"
                )

            try:
                body = resp.json()
            except ValueError as exc:
                raise OnelapError(f"顽鹿记录列表解析失败：{resp.text[:200]}") from exc

            if body.get("code") != 200:
                msg = body.get("message") or body.get("msg") or str(body)
                if body.get("code") in (401, 403, 1001, 1002):
                    raise OnelapError(f"顽鹿登录已失效（{msg}），请重新登录")
                raise OnelapError(f"获取顽鹿记录失败：{msg}")

            data = body.get("data") or {}
            items = data.get("list") or []
            pagination = data.get("pagination") or {}
            total_count = int(pagination.get("total", len(items)) or 0)
            has_more = bool(pagination.get("has_more", False))

            for raw in items:
                act = self._parse_activity(raw)
                if act:
                    activities.append(act)

            if not has_more or not items:
                break

        return activities, total_count, has_more

    @staticmethod
    def _safe_float(val, default: Optional[float] = None) -> Optional[float]:
        if val is None or val == "":
            return default
        try:
            return float(val)
        except (TypeError, ValueError):
            return default

    def _parse_activity(self, raw: Dict) -> Optional[OnelapActivity]:
        act_id = str(raw.get("id", "")).strip()
        if not act_id:
            return None

        start_time = str(
            raw.get("start_riding_time")
            or raw.get("startTime")
            or raw.get("created_at")
            or ""
        ).strip()

        dist_km = self._safe_float(raw.get("distance_km"))
        if dist_km is None:
            dist_m = self._safe_float(raw.get("distance"), 0.0) or 0.0
            dist_km = dist_m / 1000.0 if dist_m > 300 else dist_m

        duration = self._safe_float(
            raw.get("time_seconds") or raw.get("total_time") or raw.get("duration"),
            0.0,
        ) or 0.0

        title = str(
            raw.get("name")
            or raw.get("title")
            or raw.get("ride_name")
            or raw.get("course_name")
            or ""
        ).strip()

        elevation = self._safe_float(
            raw.get("elevation") or raw.get("climb") or raw.get("total_ascent") or raw.get("ascent")
        )
        avg_speed = self._safe_float(
            raw.get("avg_speed_kmh") or raw.get("avg_speed") or raw.get("average_speed")
        )
        if avg_speed is None and duration > 0 and dist_km > 0:
            avg_speed = round(dist_km / (duration / 3600.0), 1)

        avg_hr = self._safe_float(
            raw.get("avg_heart_bpm") or raw.get("avg_heart_rate") or raw.get("avg_hr")
        )
        avg_power = self._safe_float(
            raw.get("avg_power_w") or raw.get("avg_power") or raw.get("power")
        )
        ride_type = raw.get("type")
        try:
            ride_type = int(ride_type) if ride_type is not None else None
        except (TypeError, ValueError):
            ride_type = None

        return OnelapActivity(
            activity_id=act_id,
            start_time_str=start_time,
            distance_km=round(dist_km, 2),
            duration_sec=duration,
            title=title,
            elevation_m=elevation,
            avg_speed_kmh=avg_speed,
            avg_hr=avg_hr,
            avg_power=avg_power,
            ride_type=ride_type,
        )

    def download_fit_bytes(self, activity_id: str) -> Tuple[bytes, Optional[int], str]:
        """Download raw FIT file strictly into memory.

        Returns (fit_bytes, ride_type, suggested_filename).
        """
        auth = self._auth_kwargs()
        analysis_resp = self._request(
            "GET",
            f"{RIDE_RECORD_BASE}/analysis/{activity_id}",
            headers=auth["headers"],
            cookies=auth["cookies"],
        )
        if analysis_resp.status_code in (401, 403):
            raise OnelapError("顽鹿登录状态已过期或失效，请重新登录")
        if analysis_resp.status_code != 200:
            raise OnelapError(
                f"获取运动详情失败（HTTP {analysis_resp.status_code}）"
            )

        try:
            body = analysis_resp.json()
        except ValueError as exc:
            raise OnelapError("运动详情返回数据解析失败") from exc

        if body.get("code") != 200:
            raise OnelapError(f"获取运动详情失败：{body.get('message') or body}")

        record = (body.get("data") or {}).get("ridingRecord") or {}
        file_key = str(record.get("fileKey") or "").strip()
        fit_url = str(record.get("fitUrl") or "").strip()
        ride_type = record.get("type")
        try:
            ride_type = int(ride_type) if ride_type is not None else None
        except (TypeError, ValueError):
            ride_type = None

        key = file_key or fit_url
        if not key:
            raise OnelapError(f"记录 {activity_id} 没有可下载的 FIT 文件路径（fileKey/fitUrl 为空）")

        encoded = base64.b64encode(key.encode("utf-8")).decode("ascii")
        download_url = f"{RIDE_RECORD_BASE}/analysis/fit_content/{encoded}"

        fit_resp = self._request(
            "GET",
            download_url,
            headers=auth["headers"],
            cookies=auth["cookies"],
            timeout=60,
        )
        if fit_resp.status_code in (401, 403):
            raise OnelapError("顽鹿登录状态已过期或失效，请重新登录")
        if fit_resp.status_code != 200:
            raise OnelapError(f"下载 FIT 文件失败（HTTP {fit_resp.status_code}）")

        raw = fit_resp.content
        # Handle gzip-wrapped FIT if server ever returns compressed stream
        if len(raw) >= 2 and raw[0] == 0x1F and raw[1] == 0x8B:
            try:
                raw = gzip.decompress(raw)
            except Exception as exc:
                raise OnelapError(f"解压 FIT 文件失败：{exc}") from exc

        if not is_valid_fit_bytes(raw):
            snippet = raw[:120].decode("utf-8", errors="ignore")
            raise OnelapError(f"下载的内容不是有效的 FIT 文件：{snippet}")

        filename = f"onelap_{activity_id}.fit"
        return raw, ride_type, filename
