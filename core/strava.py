"""Strava API v3 client: OAuth 2.0 (with local callback), token refresh,
activity listing, and pure in-memory FIT upload with status polling.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import re
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from core.config import StravaConfig

STRAVA_WEB_BASE = "https://www.strava.com"
STRAVA_AUTH_URL = "https://www.strava.com/oauth/authorize"
STRAVA_TOKEN_URL = "https://www.strava.com/oauth/token"
STRAVA_API_BASE = "https://www.strava.com/api/v3"

_WEB_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class StravaError(Exception):
    """Raised on Strava API / OAuth / network errors."""


class StravaRateLimitError(StravaError):
    """Raised when Strava responds with HTTP 429 rate limiting."""


@dataclass
class StravaActivity:
    activity_id: str
    name: str
    start_dt_utc: Optional[datetime]
    start_date_local: str  # "YYYY-MM-DDTHH:MM:SSZ"
    distance_m: float
    elapsed_time: float
    moving_time: float
    external_id: str = ""


@dataclass
class UploadResult:
    status: str  # "uploaded", "duplicate", "processing", "failed"
    strava_activity_id: str = ""
    message: str = ""


@dataclass
class UploadSubmission:
    status: str  # "uploaded", "duplicate", "pending"
    upload_id: str = ""
    strava_activity_id: str = ""
    message: str = ""


class OAuthCallbackServer:
    """Ephemeral localhost HTTP server to capture Strava OAuth redirect `code`."""

    def __init__(self, preferred_port: int = 53682) -> None:
        self.code: Optional[str] = None
        self.error: Optional[str] = None
        self._event = threading.Event()
        self._server: Optional[HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0
        self._preferred_port = preferred_port

    def start(self) -> str:
        """Start listening and return the callback redirect_uri."""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != "/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                params = parse_qs(parsed.query)
                if "error" in params:
                    outer.error = params["error"][0]
                    html = (
                        "<html><meta charset='utf-8'><body style='font-family:Segoe UI,sans-serif;"
                        "text-align:center;padding:60px;background:#f8fafc;color:#1e293b;'>"
                        "<h2 style='color:#dc2626;'>Strava 授权已取消或失败</h2>"
                        f"<p>原因：{outer.error}</p>"
                        "<p>您可以关闭此页面并返回软件。</p></body></html>"
                    )
                elif "code" in params:
                    outer.code = params["code"][0]
                    html = (
                        "<html><meta charset='utf-8'><body style='font-family:Segoe UI,sans-serif;"
                        "text-align:center;padding:60px;background:#f8fafc;color:#1e293b;'>"
                        "<h2 style='color:#16a34a;'>Strava 授权成功！</h2>"
                        "<p>授权凭证已自动传回桌面软件，您可以直接关闭此标签页。</p>"
                        "</body></html>"
                    )
                else:
                    outer.error = "未收到授权码 code"
                    html = (
                        "<html><meta charset='utf-8'><body style='font-family:Segoe UI,sans-serif;"
                        "text-align:center;padding:60px;'><h2>未收到授权码</h2></body></html>"
                    )

                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                outer._event.set()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return  # silence console HTTP logs

        try:
            self._server = HTTPServer(("127.0.0.1", self._preferred_port), Handler)
        except OSError:
            self._server = HTTPServer(("127.0.0.1", 0), Handler)

        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://localhost:{self.port}/callback"

    def wait(self, timeout: float = 180.0, is_cancelled: Optional[Callable[[], bool]] = None) -> str:
        """Block until OAuth callback arrives, times out, or is cancelled."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if is_cancelled and is_cancelled():
                raise StravaError("已取消 Strava 授权")
            if self._event.wait(timeout=0.3):
                if self.error:
                    raise StravaError(f"Strava 授权失败：{self.error}")
                if self.code:
                    return self.code
                raise StravaError("未收到有效的 Strava 授权码")
        raise StravaError("等待浏览器授权超时（3 分钟），请重试")

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None


def build_authorize_url(client_id: str, redirect_uri: str) -> str:
    params = {
        "client_id": client_id.strip(),
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "approval_prompt": "auto",
        "scope": "read,activity:read_all,activity:write",
    }
    return f"{STRAVA_AUTH_URL}?{urlencode(params)}"


def extract_code_from_input(raw_input: str) -> str:
    """Accept either a bare authorization code or a full callback URL."""
    text = raw_input.strip()
    if not text:
        return ""
    if "code=" in text:
        parsed = urlparse(text)
        params = parse_qs(parsed.query)
        if "code" in params and params["code"]:
            return params["code"][0].strip()
        match = re.search(r"code=([^&\s]+)", text)
        if match:
            return match.group(1).strip()
    return text


class StravaClient:
    """Strava API v3 client supporting proxy configuration and in-memory uploads."""

    def __init__(
        self,
        config: StravaConfig,
        proxies: Optional[Dict[str, str]] = None,
        timeout: int = 30,
        on_token_refreshed: Optional[Callable[[StravaConfig], None]] = None,
    ) -> None:
        self.config = config
        self.proxies = proxies
        self.timeout = timeout
        self.on_token_refreshed = on_token_refreshed
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        if self.proxies is not None:
            kwargs["proxies"] = self.proxies
        try:
            return self.session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            raise StravaError(
                f"连接 Strava 失败（请确认梯子已开启或代理设置正确）：{exc}"
            ) from exc

    def exchange_code(self, client_id: str, client_secret: str, code: str) -> StravaConfig:
        """Exchange OAuth authorization code for tokens and athlete profile."""
        resp = self._request(
            "POST",
            STRAVA_TOKEN_URL,
            data={
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "code": code.strip(),
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code != 200:
            raise StravaError(
                f"换取 Strava Token 失败（HTTP {resp.status_code}）：{resp.text[:250]}"
            )

        data = resp.json()
        athlete = data.get("athlete") or {}
        first = str(athlete.get("firstname") or "").strip()
        last = str(athlete.get("lastname") or "").strip()
        full_name = f"{first} {last}".strip() or str(athlete.get("username") or "Strava 用户")

        self.config.auth_mode = "api"
        self.config.client_id = client_id.strip()
        self.config.client_secret = client_secret.strip()
        self.config.access_token = str(data.get("access_token", ""))
        self.config.refresh_token = str(data.get("refresh_token", ""))
        self.config.expires_at = int(data.get("expires_at", 0) or 0)
        self.config.athlete_name = full_name
        self.config.athlete_id = str(athlete.get("id", ""))

        if not self.config.access_token or not self.config.refresh_token:
            raise StravaError("Strava 授权返回中缺少有效 Token")

        if self.on_token_refreshed:
            self.on_token_refreshed(self.config)
        return self.config

    def ensure_valid_token(self) -> str:
        """Return a valid access token, refreshing automatically if near expiry."""
        if not self.config.is_logged_in:
            raise StravaError("尚未登录 Strava")

        if self.config.access_token and time.time() < (self.config.expires_at - 120):
            return self.config.access_token

        resp = self._request(
            "POST",
            STRAVA_TOKEN_URL,
            data={
                "client_id": self.config.client_id,
                "client_secret": self.config.client_secret,
                "grant_type": "refresh_token",
                "refresh_token": self.config.refresh_token,
            },
        )
        if resp.status_code != 200:
            raise StravaError(
                f"刷新 Strava 授权失败（HTTP {resp.status_code}），请重新授权登录：{resp.text[:200]}"
            )

        data = resp.json()
        self.config.access_token = str(data.get("access_token", ""))
        if data.get("refresh_token"):
            self.config.refresh_token = str(data["refresh_token"])
        self.config.expires_at = int(data.get("expires_at", 0) or 0)

        if self.on_token_refreshed:
            self.on_token_refreshed(self.config)
        return self.config.access_token

    def get_athlete(self) -> Tuple[str, str]:
        """Verify token and return (athlete_name, athlete_id)."""
        token = self.ensure_valid_token()
        resp = self._request(
            "GET",
            f"{STRAVA_API_BASE}/athlete",
            headers={"Authorization": f"Bearer {token}"},
        )
        if resp.status_code != 200:
            raise StravaError(f"获取 Strava 账号信息失败（HTTP {resp.status_code}）")
        data = resp.json()
        first = str(data.get("firstname") or "").strip()
        last = str(data.get("lastname") or "").strip()
        name = f"{first} {last}".strip() or str(data.get("username") or "Strava 用户")
        aid = str(data.get("id", ""))
        self.config.athlete_name = name
        self.config.athlete_id = aid
        return name, aid

    def list_activities(
        self,
        after_epoch: Optional[int] = None,
        max_pages: int = 10,
        per_page: int = 200,
    ) -> List[StravaActivity]:
        """Fetch existing Strava activities to accurately detect already-uploaded rides."""
        token = self.ensure_valid_token()
        results: List[StravaActivity] = []

        for page in range(1, max_pages + 1):
            params: Dict[str, object] = {"page": page, "per_page": per_page}
            if after_epoch is not None and after_epoch > 0:
                params["after"] = int(after_epoch)

            resp = self._request(
                "GET",
                f"{STRAVA_API_BASE}/athlete/activities",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
            )
            if resp.status_code == 401:
                raise StravaError("Strava 授权已过期或缺少 activity:read_all 权限，请重新授权")
            if resp.status_code == 429:
                raise StravaError("触发 Strava API 频率限制（每 15 分钟上限），请稍后再试")
            if resp.status_code != 200:
                raise StravaError(
                    f"获取 Strava 活动列表失败（HTTP {resp.status_code}）：{resp.text[:200]}"
                )

            batch = resp.json()
            if not isinstance(batch, list) or not batch:
                break

            for item in batch:
                start_utc = None
                raw_utc = str(item.get("start_date") or "")
                if raw_utc:
                    try:
                        start_utc = datetime.fromisoformat(raw_utc.replace("Z", "+00:00")).astimezone(
                            timezone.utc
                        )
                    except ValueError:
                        start_utc = None

                results.append(
                    StravaActivity(
                        activity_id=str(item.get("id", "")),
                        name=str(item.get("name", "")),
                        start_dt_utc=start_utc,
                        start_date_local=str(item.get("start_date_local") or ""),
                        distance_m=float(item.get("distance") or 0.0),
                        elapsed_time=float(item.get("elapsed_time") or 0.0),
                        moving_time=float(item.get("moving_time") or 0.0),
                        external_id=str(item.get("external_id") or ""),
                    )
                )

            if len(batch) < per_page:
                break

        return results

    def submit_fit_bytes(
        self,
        fit_bytes: bytes,
        filename: str,
        external_id: str,
        name: str = "",
        trainer: bool = False,
    ) -> UploadSubmission:
        """Submit raw FIT bytes to Strava API v3 without blocking for async parsing."""
        token = self.ensure_valid_token()
        form_data: Dict[str, str] = {
            "data_type": "fit",
            "external_id": external_id,
        }
        if name.strip():
            form_data["name"] = name.strip()
        if trainer:
            form_data["trainer"] = "1"

        resp = self._request(
            "POST",
            f"{STRAVA_API_BASE}/uploads",
            headers={"Authorization": f"Bearer {token}"},
            data=form_data,
            files={"file": (filename, io.BytesIO(fit_bytes), "application/octet-stream")},
            timeout=90,
        )

        if resp.status_code == 401:
            raise StravaError("Strava 授权缺少 activity:write 权限或已失效，请重新授权")
        if resp.status_code == 429:
            raise StravaRateLimitError(
                "触发 Strava 频率限制（HTTP 429），已暂停后续提交。请等待约 15 分钟或切换梯子节点后再试。"
            )
        if resp.status_code not in (200, 201, 202):
            raise StravaError(
                f"提交 FIT 到 Strava 失败（HTTP {resp.status_code}）：{resp.text[:250]}"
            )

        payload = resp.json()
        upload_id = str(payload.get("id") or "")
        if payload.get("activity_id"):
            return UploadSubmission(
                status="uploaded",
                upload_id=upload_id,
                strava_activity_id=str(payload["activity_id"]),
                message="上传成功",
            )
        if payload.get("error"):
            res = self._handle_upload_error(str(payload["error"]))
            return UploadSubmission(
                status=res.status,
                upload_id=upload_id,
                strava_activity_id=res.strava_activity_id,
                message=res.message,
            )
        if not upload_id:
            return UploadSubmission(status="uploaded", message="已提交，等待 Strava 处理")
        return UploadSubmission(status="pending", upload_id=upload_id, message="已提交，解析中")

    def poll_uploads_once(self, upload_ids: List[str]) -> Dict[str, UploadResult]:
        """Check current status of pending Strava API upload IDs once."""
        token = self.ensure_valid_token()
        resolved: Dict[str, UploadResult] = {}
        for uid in upload_ids:
            poll_resp = self._request(
                "GET",
                f"{STRAVA_API_BASE}/uploads/{uid}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if poll_resp.status_code != 200:
                continue
            status_data = poll_resp.json()
            if status_data.get("activity_id"):
                resolved[uid] = UploadResult(
                    status="uploaded",
                    strava_activity_id=str(status_data["activity_id"]),
                    message="上传并处理完成",
                )
            elif status_data.get("error"):
                try:
                    resolved[uid] = self._handle_upload_error(str(status_data["error"]))
                except StravaError as exc:
                    resolved[uid] = UploadResult(status="failed", message=str(exc))
        return resolved

    def upload_fit_bytes(
        self,
        fit_bytes: bytes,
        filename: str,
        external_id: str,
        name: str = "",
        trainer: bool = False,
        poll_timeout: float = 60.0,
    ) -> UploadResult:
        """Upload raw FIT bytes from memory and poll Strava until processed."""
        sub = self.submit_fit_bytes(
            fit_bytes=fit_bytes,
            filename=filename,
            external_id=external_id,
            name=name,
            trainer=trainer,
        )
        if sub.status != "pending" or not sub.upload_id:
            return UploadResult(
                status=sub.status,
                strava_activity_id=sub.strava_activity_id,
                message=sub.message,
            )

        deadline = time.monotonic() + poll_timeout
        first = True
        while time.monotonic() < deadline:
            time.sleep(1.0 if first else 1.5)
            first = False
            res_map = self.poll_uploads_once([sub.upload_id])
            if sub.upload_id in res_map:
                res = res_map[sub.upload_id]
                if res.status == "failed":
                    raise StravaError(res.message)
                return res

        return UploadResult(
            status="processing",
            message="已提交给 Strava，后台仍在解析中（稍后刷新即可看到）",
        )

    @staticmethod
    def _handle_upload_error(error_text: str) -> UploadResult:
        lower = error_text.lower()
        if "duplicate" in lower:
            match = re.search(r"activity\s+(\d+)", lower)
            dup_id = match.group(1) if match else ""
            return UploadResult(
                status="duplicate",
                strava_activity_id=dup_id,
                message="Strava 已存在相同记录（自动跳过重复）",
            )
        raise StravaError(f"Strava 处理失败：{error_text}")


def extract_cookie_header(raw_input: str) -> str:
    """Extract a clean Cookie header value from raw cookie pairs, `Cookie: ...`,
    or browser `Copy as cURL` / `Copy as fetch` snippets.
    """
    text = raw_input.strip()
    if not text:
        return ""

    # 1. Copy as cURL: -b '...' or --cookie '...' or -H 'cookie: ...'
    curl_b = re.search(r"(?:^|\s)(?:-b|--cookie)\s+['\"]([^'\"]+)['\"]", text, re.IGNORECASE)
    if curl_b:
        return curl_b.group(1).strip()

    curl_h = re.search(r"-H\s+['\"]cookie\s*:\s*([^'\"]+)['\"]", text, re.IGNORECASE)
    if curl_h:
        return curl_h.group(1).strip()

    # 2. PowerShell Copy as cURL / Invoke-WebRequest or raw header lines
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("cookie:"):
            return stripped[len("cookie:"):].strip()

    # 3. Bare `_strava4_session` value pasted directly without key name
    if "=" not in text and ";" not in text and len(text) >= 16 and " " not in text:
        return f"_strava4_session={text}"

    # 4. Raw `key=val; key2=val2` (collapse newlines if pasted across lines)
    cleaned = " ".join(part.strip() for part in text.splitlines() if part.strip())
    if "=" in cleaned:
        return cleaned
    return ""


def _parse_cookie_dict(cookie_header: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for part in cookie_header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k:
            cookies[k] = v.strip()
    return cookies


def extract_csrf_token(html_text: str) -> str:
    """Extract Rails CSRF token from Strava HTML."""
    for pattern in (
        r'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']csrf-token["\']',
        r'<input[^>]+name=["\']authenticity_token["\'][^>]+value=["\']([^"\']+)["\']',
        r'<input[^>]+value=["\']([^"\']+)["\'][^>]+name=["\']authenticity_token["\']',
    ):
        m = re.search(pattern, html_text, re.IGNORECASE)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return ""


def _extract_athlete_from_html(html_text: str) -> Tuple[str, str]:
    """Best-effort extraction of (athlete_name, athlete_id) from Strava HTML."""
    aid = ""
    name = ""
    m_link = re.search(
        r'href=["\']/athletes/(\d+)["\'][^>]*>\s*(?:<img[^>]+alt=["\']([^"\']+)["\'])?',
        html_text,
        re.IGNORECASE,
    )
    if m_link:
        aid = m_link.group(1)
        if m_link.group(2):
            name = m_link.group(2).strip()
    if not aid:
        m_id = re.search(r"/athletes/(\d+)", html_text)
        if m_id:
            aid = m_id.group(1)
    return name or (f"Strava #{aid}" if aid else "Strava 网页用户"), aid


class StravaWebClient:
    """Strava Web session client (works with FREE Strava accounts, no API key needed).

    Uses browser session cookies to:
    - Verify login & fetch CSRF token via GET /upload/select
    - List existing activities via GET /athlete/training_activities
    - Upload FIT files strictly from memory via POST /upload/files
    """

    def __init__(
        self,
        config: StravaConfig,
        proxies: Optional[Dict[str, str]] = None,
        timeout: int = 30,
        cached_csrf: str = "",
        csrf_fetched_at: float = 0.0,
    ) -> None:
        self.config = config
        self.proxies = proxies
        self.timeout = timeout
        self._cached_csrf = cached_csrf
        self._csrf_fetched_at = csrf_fetched_at
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": _WEB_USER_AGENT})
        if config.web_cookie:
            for k, v in _parse_cookie_dict(config.web_cookie).items():
                self.session.cookies.set(k, v, domain="www.strava.com", path="/")

    @property
    def csrf_state(self) -> Tuple[str, float]:
        """Return (cached_csrf, fetched_timestamp) for in-memory reuse across uploads."""
        return self._cached_csrf, self._csrf_fetched_at

    def get_csrf_token(self, force_refresh: bool = False) -> str:
        """Return cached CSRF token if valid (<= 10 min), otherwise fetch /upload/select once."""
        if (
            not force_refresh
            and self._cached_csrf
            and (time.monotonic() - self._csrf_fetched_at) < 600.0
        ):
            return self._cached_csrf
        csrf, _ = self._fetch_upload_page_and_csrf()
        self._cached_csrf = csrf
        self._csrf_fetched_at = time.monotonic()
        return csrf

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        kwargs.setdefault("allow_redirects", False)
        if self.proxies is not None:
            kwargs["proxies"] = self.proxies
        url = f"{STRAVA_WEB_BASE}{path}" if path.startswith("/") else path
        try:
            return self.session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            raise StravaError(
                f"连接 Strava 失败（请确认梯子已开启或代理设置正确）：{exc}"
            ) from exc

    def _fetch_upload_page_and_csrf(self) -> Tuple[str, str]:
        if not self.config.web_cookie.strip():
            raise StravaError("尚未设置 Strava 网页 Cookie")

        resp = self._request("GET", "/upload/select")
        if 300 <= resp.status_code < 400:
            loc = resp.headers.get("Location", "")
            if "/login" in loc or "/session" in loc:
                raise StravaError("Strava 网页 Cookie 已失效或未登录，请重新复制 Cookie")
            raise StravaError(f"访问 Strava 上传页面被重定向至：{loc}")
        if resp.status_code != 200:
            raise StravaError(f"访问 Strava 失败（HTTP {resp.status_code}）")

        csrf = extract_csrf_token(resp.text)
        if not csrf:
            raise StravaError("无法从 Strava 页面解析 CSRF Token，请确认 Cookie 完整且处于登录状态")
        return csrf, resp.text

    def verify_cookie(self, raw_cookie_input: str) -> StravaConfig:
        """Validate a browser Cookie header and return updated StravaConfig."""
        cleaned = extract_cookie_header(raw_cookie_input)
        parsed = _parse_cookie_dict(cleaned)
        if not parsed:
            raise StravaError("未能识别有效的 Cookie，请复制浏览器 Request Headers 中的 Cookie 内容")

        self.config.auth_mode = "web"
        self.config.web_cookie = cleaned
        self.session.cookies.clear()
        for k, v in parsed.items():
            self.session.cookies.set(k, v, domain="www.strava.com", path="/")

        _, html_text = self._fetch_upload_page_and_csrf()
        name, aid = _extract_athlete_from_html(html_text)
        self.config.athlete_name = name
        self.config.athlete_id = aid
        return self.config

    def list_activities(
        self,
        after_epoch: Optional[int] = None,
        max_pages: int = 10,
        per_page: int = 20,
    ) -> List[StravaActivity]:
        """Fetch existing Strava activities via web JSON endpoint."""
        results: List[StravaActivity] = []
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{STRAVA_WEB_BASE}/athlete/training",
        }

        for page in range(1, max_pages + 1):
            resp = self._request(
                "GET",
                "/athlete/training_activities",
                headers=headers,
                params={"page": page, "per_page": per_page},
            )
            if 300 <= resp.status_code < 400 or resp.status_code == 401:
                raise StravaError("Strava 网页登录状态已过期，请重新粘贴 Cookie")
            if resp.status_code != 200:
                raise StravaError(f"获取 Strava 活动列表失败（HTTP {resp.status_code}）")

            try:
                data = resp.json()
            except ValueError as exc:
                raise StravaError("Strava 活动列表响应异常，可能登录状态已过期") from exc

            models = data.get("models") or []
            if not models:
                break

            reached_before_after = False
            for item in models:
                start_utc: Optional[datetime] = None
                raw_time = str(item.get("start_time") or "")
                if raw_time:
                    try:
                        # Format: "2026-12-25T14:08:18+0000" or ISO8601
                        norm = raw_time.replace("Z", "+00:00")
                        if re.search(r"[+-]\d{4}$", norm):
                            norm = norm[:-2] + ":" + norm[-2:]
                        start_utc = datetime.fromisoformat(norm).astimezone(timezone.utc)
                    except ValueError:
                        start_utc = None

                if after_epoch and start_utc and start_utc.timestamp() < after_epoch:
                    reached_before_after = True

                local_ts = item.get("start_date_local_raw")
                start_local_str = ""
                if local_ts:
                    try:
                        start_local_str = datetime.fromtimestamp(
                            int(local_ts), tz=timezone.utc
                        ).strftime("%Y-%m-%dT%H:%M:%SZ")
                    except (TypeError, ValueError, OSError):
                        start_local_str = ""

                results.append(
                    StravaActivity(
                        activity_id=str(item.get("id_str") or item.get("id") or ""),
                        name=str(item.get("name") or ""),
                        start_dt_utc=start_utc,
                        start_date_local=start_local_str,
                        distance_m=float(item.get("distance_raw") or 0.0),
                        elapsed_time=float(item.get("elapsed_time_raw") or 0.0),
                        moving_time=float(item.get("moving_time_raw") or 0.0),
                        external_id="",
                    )
                )

            if len(models) < per_page or reached_before_after:
                break

        return results

    def submit_fit_batch(
        self,
        items: List[Tuple[str, bytes]],
    ) -> List[UploadSubmission]:
        """Submit multiple FIT files in ONE POST /upload/files request (up to 25 files).

        `items` is a list of `(filename, fit_bytes)`. Dramatically reduces HTTP 429
        rate-limit pressure when uploading batches.
        """
        if not items:
            return []

        def _post_with_csrf(csrf_token: str) -> requests.Response:
            headers = {
                "Accept": "application/json, text/plain, */*; q=0.01",
                "Origin": STRAVA_WEB_BASE,
                "Referer": f"{STRAVA_WEB_BASE}/upload/select",
                "X-CSRF-Token": csrf_token,
                "X-Requested-With": "XMLHttpRequest",
            }
            multipart_files = [
                ("files[]", (fname, io.BytesIO(fbytes), "application/octet-stream"))
                for fname, fbytes in items
            ]
            return self._request(
                "POST",
                "/upload/files",
                headers=headers,
                data={"_method": "post", "authenticity_token": csrf_token},
                files=multipart_files,
                timeout=180,
            )

        csrf = self.get_csrf_token(force_refresh=False)
        resp = _post_with_csrf(csrf)

        if resp.status_code in (403, 422):
            csrf = self.get_csrf_token(force_refresh=True)
            resp = _post_with_csrf(csrf)

        if resp.status_code == 429 or "rate-limit" in (resp.text or "").lower():
            raise StravaRateLimitError(
                "触发 Strava 频率限制（HTTP 429），已暂停后续提交。请等待约 15 分钟或切换梯子节点后再试。"
            )
        if 300 <= resp.status_code < 400:
            loc = resp.headers.get("Location", "")
            self._cached_csrf = ""
            raise StravaError(f"Strava 网页上传被重定向至 {loc}，Cookie 可能已失效")
        if resp.status_code < 200 or resp.status_code >= 300:
            raise StravaError(
                f"Strava 网页上传失败（HTTP {resp.status_code}）：{resp.text[:250]}"
            )

        entries: List[dict] = []
        try:
            body = resp.json()
            if isinstance(body, list):
                entries = [e for e in body if isinstance(e, dict)]
            elif isinstance(body, dict):
                entries = [body]
        except ValueError:
            entries = []

        if not entries:
            return [UploadSubmission(status="uploaded", message="已成功提交至 Strava") for _ in items]

        # Match returned entries by filename first, then fall back to positional order
        by_name: Dict[str, dict] = {}
        for entry in entries:
            ename = str(entry.get("filename") or entry.get("name") or "").strip().lower()
            if ename:
                by_name[ename] = entry

        results: List[UploadSubmission] = []
        for idx, (fname, _) in enumerate(items):
            entry = by_name.get(fname.lower())
            if entry is None and idx < len(entries):
                entry = entries[idx]
            if not isinstance(entry, dict):
                results.append(UploadSubmission(status="uploaded", message="已成功提交至 Strava"))
                continue

            if entry.get("error"):
                try:
                    res = StravaClient._handle_upload_error(str(entry["error"]))
                    results.append(
                        UploadSubmission(
                            status=res.status,
                            upload_id=str(entry.get("id") or ""),
                            strava_activity_id=res.strava_activity_id,
                            message=res.message,
                        )
                    )
                except StravaError as exc:
                    results.append(
                        UploadSubmission(
                            status="failed",
                            upload_id=str(entry.get("id") or ""),
                            message=str(exc),
                        )
                    )
            elif entry.get("activity_id"):
                results.append(
                    UploadSubmission(
                        status="uploaded",
                        upload_id=str(entry.get("id") or ""),
                        strava_activity_id=str(entry["activity_id"]),
                        message="上传并处理完成",
                    )
                )
            elif entry.get("id"):
                results.append(
                    UploadSubmission(
                        status="pending",
                        upload_id=str(entry["id"]),
                        message="已提交，等待 Strava 解析",
                    )
                )
            else:
                results.append(UploadSubmission(status="uploaded", message="已成功提交至 Strava"))

        return results

    def submit_fit_bytes(
        self,
        fit_bytes: bytes,
        filename: str,
        external_id: str = "",
        name: str = "",
        trainer: bool = False,
    ) -> UploadSubmission:
        """Submit a single raw FIT bytes payload via /upload/files, reusing cached CSRF."""
        _ = (external_id, name, trainer)
        res = self.submit_fit_batch([(filename, fit_bytes)])[0]
        if res.status == "failed":
            raise StravaError(res.message)
        return res

    def poll_uploads_once(self, upload_ids: List[str]) -> Dict[str, UploadResult]:
        """Batch-poll multiple web upload IDs in a single HTTP request."""
        if not upload_ids:
            return {}
        p_resp = self._request(
            "GET",
            "/upload/progress.json",
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{STRAVA_WEB_BASE}/upload/select",
            },
            params=[("ids[]", uid) for uid in upload_ids],
        )
        if p_resp.status_code != 200:
            return {}
        try:
            p_body = p_resp.json()
        except ValueError:
            return {}

        entries = p_body if isinstance(p_body, list) else ([p_body] if isinstance(p_body, dict) else [])
        resolved: Dict[str, UploadResult] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            uid = str(entry.get("id") or (upload_ids[0] if len(upload_ids) == 1 else ""))
            if not uid:
                continue
            if entry.get("error"):
                try:
                    resolved[uid] = StravaClient._handle_upload_error(str(entry["error"]))
                except StravaError as exc:
                    resolved[uid] = UploadResult(status="failed", message=str(exc))
            elif entry.get("activity_id"):
                resolved[uid] = UploadResult(
                    status="uploaded",
                    strava_activity_id=str(entry["activity_id"]),
                    message="上传并处理完成",
                )
            elif str(entry.get("workflow") or "").lower() in ("uploaded", "complete", "finished"):
                resolved[uid] = UploadResult(
                    status="uploaded",
                    strava_activity_id=str(entry.get("activity_id") or ""),
                    message="上传完成",
                )
        return resolved

    def upload_fit_bytes(
        self,
        fit_bytes: bytes,
        filename: str,
        external_id: str = "",
        name: str = "",
        trainer: bool = False,
        poll_timeout: float = 45.0,
    ) -> UploadResult:
        """Upload raw FIT bytes from memory via Strava web /upload/files and wait for result."""
        sub = self.submit_fit_bytes(
            fit_bytes=fit_bytes,
            filename=filename,
            external_id=external_id,
            name=name,
            trainer=trainer,
        )
        if sub.status != "pending" or not sub.upload_id:
            return UploadResult(
                status=sub.status,
                strava_activity_id=sub.strava_activity_id,
                message=sub.message,
            )

        deadline = time.monotonic() + poll_timeout
        first = True
        while time.monotonic() < deadline:
            time.sleep(1.0 if first else 1.5)
            first = False
            res_map = self.poll_uploads_once([sub.upload_id])
            if sub.upload_id in res_map:
                res = res_map[sub.upload_id]
                if res.status == "failed":
                    raise StravaError(res.message)
                return res

        return UploadResult(status="uploaded", message="已成功提交至 Strava（后台仍在处理）")


def create_strava_client(
    config: StravaConfig,
    proxies: Optional[Dict[str, str]] = None,
    on_token_refreshed: Optional[Callable[[StravaConfig], None]] = None,
    cached_csrf: str = "",
    csrf_fetched_at: float = 0.0,
) -> StravaClient | StravaWebClient:
    """Return StravaWebClient (free account) or StravaClient (OAuth API) per config."""
    if config.auth_mode == "api":
        return StravaClient(config, proxies=proxies, on_token_refreshed=on_token_refreshed)
    return StravaWebClient(
        config,
        proxies=proxies,
        cached_csrf=cached_csrf,
        csrf_fetched_at=csrf_fetched_at,
    )
