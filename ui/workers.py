"""Background QThread workers so network/OAuth/upload operations never freeze the GUI."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import threading
import time
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from core.config import AppConfig, StravaConfig
from core.fitconv import convert_fit_gcj02_to_wgs84
from core.matcher import ActivityRow, match_activities
from core.onelap import OnelapActivity, OnelapClient, OnelapError
from core.strava import (
    OAuthCallbackServer,
    StravaActivity,
    StravaClient,
    StravaError,
    StravaRateLimitError,
    StravaWebClient,
    build_authorize_url,
    create_strava_client,
)


class OnelapLoginWorker(QThread):
    succeeded = Signal(str, str, str)  # token, uid, nickname
    failed = Signal(str)

    def __init__(self, account: str, password: str, proxies: Optional[Dict[str, str]] = None) -> None:
        super().__init__()
        self.account = account
        self.password = password
        self.proxies = proxies

    def run(self) -> None:
        try:
            client = OnelapClient(proxies=self.proxies)
            token, uid, nickname = client.login(self.account, self.password)
            self.succeeded.emit(token, uid, nickname)
        except Exception as exc:
            self.failed.emit(str(exc))


class StravaOAuthWorker(QThread):
    auth_url_ready = Signal(str)
    status_changed = Signal(str)
    succeeded = Signal(object)  # StravaConfig
    failed = Signal(str)

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        proxies: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__()
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.proxies = proxies
        self._cancel_event = threading.Event()
        self._server: Optional[OAuthCallbackServer] = None

    def cancel(self) -> None:
        self._cancel_event.set()
        if self._server is not None:
            self._server.stop()

    def run(self) -> None:
        server = OAuthCallbackServer()
        self._server = server
        try:
            redirect_uri = server.start()
            auth_url = build_authorize_url(self.client_id, redirect_uri)
            self.status_changed.emit("请在打开的浏览器页面中点击“Authorize / 授权”...")
            self.auth_url_ready.emit(auth_url)

            code = server.wait(timeout=180.0, is_cancelled=self._cancel_event.is_set)
            self.status_changed.emit("已收到授权码，正在换取 Strava 访问令牌...")
            client = StravaClient(StravaConfig(), proxies=self.proxies)
            new_cfg = client.exchange_code(self.client_id, self.client_secret, code)
            self.succeeded.emit(new_cfg)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            server.stop()
            self._server = None


class StravaCookieVerifyWorker(QThread):
    succeeded = Signal(object)  # StravaConfig
    failed = Signal(str)

    def __init__(self, raw_cookie: str, proxies: Optional[Dict[str, str]] = None) -> None:
        super().__init__()
        self.raw_cookie = raw_cookie
        self.proxies = proxies

    def run(self) -> None:
        try:
            client = StravaWebClient(StravaConfig(auth_mode="web"), proxies=self.proxies)
            new_cfg = client.verify_cookie(self.raw_cookie)
            self.succeeded.emit(new_cfg)
        except Exception as exc:
            self.failed.emit(str(exc))


class StravaCodeExchangeWorker(QThread):
    succeeded = Signal(object)  # StravaConfig
    failed = Signal(str)

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        code: str,
        proxies: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__()
        self.client_id = client_id
        self.client_secret = client_secret
        self.code = code
        self.proxies = proxies

    def run(self) -> None:
        try:
            client = StravaClient(StravaConfig(), proxies=self.proxies)
            new_cfg = client.exchange_code(self.client_id, self.client_secret, self.code)
            self.succeeded.emit(new_cfg)
        except Exception as exc:
            self.failed.emit(str(exc))


class FetchActivitiesWorker(QThread):
    log_message = Signal(str)
    config_updated = Signal()
    # rows, total_onelap, has_more, warning_msg
    succeeded = Signal(list, int, bool, str)
    failed = Signal(str)

    def __init__(self, cfg: AppConfig, max_pages: int = 5) -> None:
        super().__init__()
        self.cfg = cfg
        self.max_pages = max_pages

    def _ensure_onelap_activities(self) -> tuple[List[OnelapActivity], int, bool]:
        client = OnelapClient(
            token=self.cfg.onelap.token,
            uid=self.cfg.onelap.uid,
            proxies=self.cfg.get_proxies("onelap"),
        )
        sync_rounds = 12 if self.max_pages >= 50 else 4
        try:
            self.log_message.emit("正在触发顽鹿 App 云端最新数据同步...")
            client.sync_cloud_records(max_rounds=sync_rounds, on_progress=self.log_message.emit)
            return client.list_activities(max_pages=self.max_pages)
        except OnelapError as exc:
            # Auto re-login once if token expired and credentials are saved
            if ("过期" in str(exc) or "失效" in str(exc)) and self.cfg.onelap.account and self.cfg.onelap.password:
                self.log_message.emit("顽鹿 Token 已过期，正在自动重新登录...")
                token, uid, nickname = client.login(self.cfg.onelap.account, self.cfg.onelap.password)
                self.cfg.onelap.token = token
                self.cfg.onelap.uid = uid
                self.cfg.onelap.nickname = nickname
                self.config_updated.emit()
                client.sync_cloud_records(max_rounds=sync_rounds, on_progress=self.log_message.emit)
                return client.list_activities(max_pages=self.max_pages)
            raise

    def run(self) -> None:
        try:
            if not self.cfg.onelap.is_logged_in:
                raise OnelapError("请先登录顽鹿运动账号")

            self.log_message.emit(f"正在拉取顽鹿骑行记录（最多 {self.max_pages} 页）...")
            ol_activities, total_count, has_more = self._ensure_onelap_activities()
            self.log_message.emit(f"已拉取 {len(ol_activities)} 条顽鹿记录（账号共 {total_count} 条）。")

            strava_activities: Optional[List[StravaActivity]] = None
            warning_msg = ""

            if self.cfg.strava.is_logged_in:
                try:
                    self.log_message.emit("正在拉取 Strava 活动列表以核对上传状态...")
                    after_epoch: Optional[int] = None
                    if ol_activities:
                        oldest_dts = [a.start_dt_utc for a in ol_activities if a.start_dt_utc is not None]
                        if oldest_dts:
                            oldest = min(oldest_dts)
                            after_epoch = max(0, int(oldest.timestamp()) - 86400)

                    def _on_refresh(_st: StravaConfig) -> None:
                        self.config_updated.emit()

                    st_client = create_strava_client(
                        self.cfg.strava,
                        proxies=self.cfg.get_proxies("strava"),
                        on_token_refreshed=_on_refresh,
                    )
                    strava_activities = st_client.list_activities(after_epoch=after_epoch, max_pages=15)
                    self.log_message.emit(
                        f"已获取 Strava 对应时间段内的 {len(strava_activities)} 条活动，正在自动比对..."
                    )
                except StravaError as exc:
                    warning_msg = f"Strava 列表拉取失败（仅参考本地记录）：{exc}"
                    self.log_message.emit(f"警告：{warning_msg}")
            else:
                warning_msg = "尚未登录 Strava，当前仅展示顽鹿记录与本地已同步标记。"

            rows: List[ActivityRow] = match_activities(
                ol_activities,
                strava_activities,
                self.cfg.synced_map,
            )

            # Backfill synced_map with newly confirmed Strava matches for snappy local reference
            updated_map = False
            for row in rows:
                if row.match_source == "strava" and row.strava_id:
                    if self.cfg.synced_map.get(row.onelap.activity_id) != row.strava_id:
                        self.cfg.synced_map[row.onelap.activity_id] = row.strava_id
                        updated_map = True
            if updated_map:
                self.config_updated.emit()

            self.succeeded.emit(rows, total_count, has_more, warning_msg)
        except Exception as exc:
            self.failed.emit(str(exc))


class UploadWorker(QThread):
    log_message = Signal(str)
    progress_changed = Signal(int, int)  # current, total
    item_started = Signal(str)  # onelap_activity_id
    # onelap_id, ok, status ("uploaded"|"duplicate"|"processing"|"failed"), strava_id, message
    item_finished = Signal(str, bool, str, str, str)
    config_updated = Signal()
    csrf_updated = Signal(str, float)  # cached_csrf, fetched_monotonic_ts
    all_finished = Signal(int, int, int)  # success_count, duplicate_count, failed_count

    def __init__(
        self,
        cfg: AppConfig,
        activities: List[OnelapActivity],
        cached_csrf: str = "",
        csrf_fetched_at: float = 0.0,
    ) -> None:
        super().__init__()
        self.cfg = cfg
        self.activities = activities
        self._cached_csrf = cached_csrf
        self._csrf_fetched_at = csrf_fetched_at
        self._stop_event = threading.Event()
        self._onelap_auth_lock = threading.Lock()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _prefetch_fit(self, act: OnelapActivity) -> Tuple[bytes, Optional[int], str]:
        """Download FIT bytes into memory (thread-safe per worker) and apply optional GCJ-02 fix."""
        ol_client = OnelapClient(
            token=self.cfg.onelap.token,
            uid=self.cfg.onelap.uid,
            proxies=self.cfg.get_proxies("onelap"),
        )
        try:
            fit_bytes, ride_type, filename = ol_client.download_fit_bytes(act.activity_id)
        except OnelapError as exc:
            if (
                ("过期" in str(exc) or "失效" in str(exc))
                and self.cfg.onelap.account
                and self.cfg.onelap.password
            ):
                with self._onelap_auth_lock:
                    # Re-check whether another prefetch thread already refreshed the token
                    if ol_client.token == self.cfg.onelap.token:
                        self.log_message.emit("顽鹿 Token 已过期，自动重新登录后重试...")
                        token, uid, nickname = ol_client.login(
                            self.cfg.onelap.account, self.cfg.onelap.password
                        )
                        self.cfg.onelap.token = token
                        self.cfg.onelap.uid = uid
                        self.cfg.onelap.nickname = nickname
                        self.config_updated.emit()
                    else:
                        ol_client.token = self.cfg.onelap.token
                        ol_client.uid = self.cfg.onelap.uid
                fit_bytes, ride_type, filename = ol_client.download_fit_bytes(act.activity_id)
            else:
                raise

        if self.cfg.settings.convert_gcj02:
            fit_bytes, _ = convert_fit_gcj02_to_wgs84(fit_bytes)

        return fit_bytes, ride_type, filename

    def run(self) -> None:
        total = len(self.activities)
        if total == 0:
            self.all_finished.emit(0, 0, 0)
            return

        success_count = 0
        dup_count = 0
        fail_count = 0
        completed = 0
        config_dirty = False

        def _on_refresh(_st: StravaConfig) -> None:
            self.config_updated.emit()

        st_client = create_strava_client(
            self.cfg.strava,
            proxies=self.cfg.get_proxies("strava"),
            on_token_refreshed=_on_refresh,
            cached_csrf=self._cached_csrf,
            csrf_fetched_at=self._csrf_fetched_at,
        )

        # Sliding-window prefetch (max 3 FITs in memory at once) overlapped with Strava upload
        prefetch_window = min(3, total)
        pending_uploads: Dict[str, Tuple[OnelapActivity, str]] = {}
        futures: Dict[int, Future] = {}

        with ThreadPoolExecutor(max_workers=prefetch_window) as pool:
            # Start prefetching first window immediately
            next_to_prefetch = 0
            while next_to_prefetch < prefetch_window:
                futures[next_to_prefetch] = pool.submit(
                    self._prefetch_fit, self.activities[next_to_prefetch]
                )
                next_to_prefetch += 1

            # Warm CSRF once while first FITs are already downloading in parallel
            if isinstance(st_client, StravaWebClient):
                try:
                    st_client.get_csrf_token(force_refresh=False)
                except Exception as exc:
                    # Cancel prefetches and fail cleanly
                    for fut in futures.values():
                        fut.cancel()
                    err = str(exc)
                    self.log_message.emit(f"✖ 初始化 Strava 上传会话失败：{err}")
                    for act in self.activities:
                        self.item_finished.emit(act.activity_id, False, "failed", "", err)
                        fail_count += 1
                    self.all_finished.emit(success_count, dup_count, fail_count)
                    return

            # Phase 1: Submit activities to Strava
            # - Web mode: pack up to 15 FIT files per single POST /upload/files to minimize 429 rate-limits
            # - API mode: submit individually using pipelined prefetch
            if isinstance(st_client, StravaWebClient):
                chunk_size = 15
                rate_limited = False
                for start in range(0, total, chunk_size):
                    if self._stop_event.is_set() or rate_limited:
                        if self._stop_event.is_set():
                            self.log_message.emit("已收到停止指令，停止提交剩余记录。")
                        for rem_fut in futures.values():
                            rem_fut.cancel()
                        break

                    end = min(total, start + chunk_size)
                    ready_chunk: List[Tuple[OnelapActivity, str, str, bytes]] = []

                    for idx in range(start, end):
                        if self._stop_event.is_set():
                            break
                        act = self.activities[idx]
                        self.item_started.emit(act.activity_id)
                        label = f"[{idx + 1}/{total}] {act.start_time_str} ({act.distance_km:.2f} km)"
                        fut = futures.pop(idx)

                        if next_to_prefetch < total and not self._stop_event.is_set():
                            futures[next_to_prefetch] = pool.submit(
                                self._prefetch_fit, self.activities[next_to_prefetch]
                            )
                            next_to_prefetch += 1

                        try:
                            fit_bytes, _ride_type, filename = fut.result()
                            ready_chunk.append((act, label, filename, fit_bytes))
                        except Exception as exc:
                            fail_count += 1
                            completed += 1
                            err = str(exc)
                            self.progress_changed.emit(completed, total)
                            self.log_message.emit(f"{label} ✖ 拉取 FIT 失败：{err}")
                            self.item_finished.emit(act.activity_id, False, "failed", "", err)

                    if not ready_chunk:
                        continue

                    total_kb = sum(len(b) for _, _, _, b in ready_chunk) / 1024.0
                    if len(ready_chunk) == 1:
                        act, label, fname, _ = ready_chunk[0]
                        self.log_message.emit(
                            f"{label} 正在提交到 Strava（{total_kb:.1f} KB，纯内存直传）..."
                        )
                    else:
                        self.log_message.emit(
                            f"正在合并打包提交 {len(ready_chunk)} 条记录到 Strava"
                            f"（共 {total_kb:.1f} KB，仅消耗 1 次上传配额）..."
                        )

                    try:
                        subs = st_client.submit_fit_batch(
                            [(fname, fbytes) for _, _, fname, fbytes in ready_chunk]
                        )
                        # Release all FIT bytes in this chunk immediately
                        chunk_meta = [(act, label) for act, label, _, _ in ready_chunk]
                        ready_chunk.clear()

                        for (act, label), sub in zip(chunk_meta, subs):
                            if sub.status == "failed":
                                fail_count += 1
                                completed += 1
                                self.progress_changed.emit(completed, total)
                                self.log_message.emit(f"{label} ✖ 失败：{sub.message}")
                                self.item_finished.emit(
                                    act.activity_id, False, "failed", "", sub.message
                                )
                            elif sub.status == "pending" and sub.upload_id:
                                pending_uploads[sub.upload_id] = (act, label)
                                self.log_message.emit(f"{label} 已提交（等待 Strava 统一确认结果）")
                            elif sub.status in ("uploaded", "duplicate"):
                                if sub.strava_activity_id:
                                    self.cfg.synced_map[act.activity_id] = sub.strava_activity_id
                                else:
                                    self.cfg.synced_map.setdefault(act.activity_id, "")
                                config_dirty = True

                                if sub.status == "uploaded":
                                    success_count += 1
                                else:
                                    dup_count += 1
                                completed += 1
                                self.progress_changed.emit(completed, total)
                                self.log_message.emit(f"{label} ✔ {sub.message}")
                                self.item_finished.emit(
                                    act.activity_id,
                                    True,
                                    sub.status,
                                    sub.strava_activity_id,
                                    sub.message,
                                )
                            else:
                                success_count += 1
                                completed += 1
                                self.progress_changed.emit(completed, total)
                                self.log_message.emit(f"{label} ⏳ {sub.message}")
                                self.item_finished.emit(
                                    act.activity_id, True, "processing", "", sub.message
                                )
                    except StravaRateLimitError as exc:
                        err = str(exc)
                        rate_limited = True
                        self.log_message.emit(f"⚠ {err}")
                        for act, label, _, _ in ready_chunk:
                            fail_count += 1
                            completed += 1
                            self.progress_changed.emit(completed, total)
                            self.item_finished.emit(act.activity_id, False, "failed", "", err)
                        ready_chunk.clear()
                        for rem_fut in futures.values():
                            rem_fut.cancel()
                        break
                    except Exception as exc:
                        err = str(exc)
                        for act, label, _, _ in ready_chunk:
                            fail_count += 1
                            completed += 1
                            self.progress_changed.emit(completed, total)
                            self.log_message.emit(f"{label} ✖ 失败：{err}")
                            self.item_finished.emit(act.activity_id, False, "failed", "", err)
                        ready_chunk.clear()
            else:
                for idx, act in enumerate(self.activities):
                    if self._stop_event.is_set():
                        self.log_message.emit("已收到停止指令，停止提交剩余记录。")
                        for rem_fut in futures.values():
                            rem_fut.cancel()
                        break

                    self.item_started.emit(act.activity_id)
                    label = f"[{idx + 1}/{total}] {act.start_time_str} ({act.distance_km:.2f} km)"
                    fut = futures.pop(idx)

                    if next_to_prefetch < total and not self._stop_event.is_set():
                        futures[next_to_prefetch] = pool.submit(
                            self._prefetch_fit, self.activities[next_to_prefetch]
                        )
                        next_to_prefetch += 1

                    try:
                        fit_bytes, ride_type, filename = fut.result()
                        size_kb = len(fit_bytes) / 1024.0
                        is_trainer = (ride_type == 15) or (act.ride_type == 15)
                        self.log_message.emit(
                            f"{label} 正在提交到 Strava（{size_kb:.1f} KB，纯内存直传）..."
                        )
                        sub = st_client.submit_fit_bytes(
                            fit_bytes=fit_bytes,
                            filename=filename,
                            external_id=f"onelap_{act.activity_id}.fit",
                            name=act.title,
                            trainer=is_trainer,
                        )
                        del fit_bytes

                        if sub.status == "pending" and sub.upload_id:
                            pending_uploads[sub.upload_id] = (act, label)
                            self.log_message.emit(f"{label} 已提交（等待 Strava 统一确认结果）")
                        elif sub.status in ("uploaded", "duplicate"):
                            if sub.strava_activity_id:
                                self.cfg.synced_map[act.activity_id] = sub.strava_activity_id
                            else:
                                self.cfg.synced_map.setdefault(act.activity_id, "")
                            config_dirty = True

                            if sub.status == "uploaded":
                                success_count += 1
                            else:
                                dup_count += 1
                            completed += 1
                            self.progress_changed.emit(completed, total)
                            self.log_message.emit(f"{label} ✔ {sub.message}")
                            self.item_finished.emit(
                                act.activity_id, True, sub.status, sub.strava_activity_id, sub.message
                            )
                        else:
                            success_count += 1
                            completed += 1
                            self.progress_changed.emit(completed, total)
                            self.log_message.emit(f"{label} ⏳ {sub.message}")
                            self.item_finished.emit(
                                act.activity_id, True, "processing", "", sub.message
                            )
                    except StravaRateLimitError as exc:
                        fail_count += 1
                        completed += 1
                        err = str(exc)
                        self.progress_changed.emit(completed, total)
                        self.log_message.emit(f"⚠ {err}")
                        self.item_finished.emit(act.activity_id, False, "failed", "", err)
                        for rem_fut in futures.values():
                            rem_fut.cancel()
                        break
                    except Exception as exc:
                        fail_count += 1
                        completed += 1
                        err = str(exc)
                        self.progress_changed.emit(completed, total)
                        self.log_message.emit(f"{label} ✖ 失败：{err}")
                        self.item_finished.emit(act.activity_id, False, "failed", "", err)

        # Share fresh CSRF token back to MainWindow (in-memory only) for fast next upload
        if isinstance(st_client, StravaWebClient):
            csrf_tok, csrf_ts = st_client.csrf_state
            if csrf_tok:
                self.csrf_updated.emit(csrf_tok, csrf_ts)

        # Phase 2: Batch-poll all submitted pending uploads together in unified requests
        if pending_uploads:
            self.log_message.emit(
                f"全部提交完成，正在合并查询 {len(pending_uploads)} 条记录的 Strava 处理结果..."
            )
            deadline = time.monotonic() + 60.0
            first_poll = True
            while pending_uploads and time.monotonic() < deadline:
                time.sleep(1.0 if first_poll else 1.5)
                first_poll = False
                try:
                    resolved = st_client.poll_uploads_once(list(pending_uploads.keys()))
                except Exception as exc:
                    self.log_message.emit(f"查询进度暂遇波动，将自动重试：{exc}")
                    continue

                for uid, res in resolved.items():
                    pair = pending_uploads.pop(uid, None)
                    if not pair:
                        continue
                    act, label = pair
                    completed += 1
                    self.progress_changed.emit(completed, total)

                    if res.status == "failed":
                        fail_count += 1
                        self.log_message.emit(f"{label} ✖ 失败：{res.message}")
                        self.item_finished.emit(act.activity_id, False, "failed", "", res.message)
                    else:
                        if res.strava_activity_id:
                            self.cfg.synced_map[act.activity_id] = res.strava_activity_id
                        else:
                            self.cfg.synced_map.setdefault(act.activity_id, "")
                        config_dirty = True

                        if res.status == "duplicate":
                            dup_count += 1
                        else:
                            success_count += 1
                        self.log_message.emit(f"{label} ✔ {res.message}")
                        self.item_finished.emit(
                            act.activity_id, True, res.status, res.strava_activity_id, res.message
                        )

            # Any remaining after timeout were already accepted by Strava; mark processing
            for uid, (act, label) in list(pending_uploads.items()):
                completed += 1
                success_count += 1
                msg = "已成功提交至 Strava（后台仍在解析，稍后刷新可查看）"
                self.progress_changed.emit(completed, total)
                self.log_message.emit(f"{label} ⏳ {msg}")
                self.item_finished.emit(act.activity_id, True, "processing", "", msg)

        if config_dirty:
            self.config_updated.emit()

        self.all_finished.emit(success_count, dup_count, fail_count)
