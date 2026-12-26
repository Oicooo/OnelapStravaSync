"""Automated unit tests and offscreen GUI smoke tests."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from urllib.request import urlopen

from core.config import AppConfig, ConfigStore
from core.fitconv import (
    convert_fit_gcj02_to_wgs84,
    fit_crc16,
    gcj02_to_wgs84,
    is_valid_fit_bytes,
)
from core.matcher import (
    STATUS_NOT_UPLOADED,
    STATUS_UNKNOWN,
    STATUS_UPLOADED,
    match_activities,
)
from core.onelap import OnelapActivity, OnelapClient, compute_login_signature
from core.strava import (
    OAuthCallbackServer,
    StravaActivity,
    StravaClient,
    StravaRateLimitError,
    StravaWebClient,
    build_authorize_url,
    extract_code_from_input,
    extract_cookie_header,
    extract_csrf_token,
)


def _build_minimal_fit(lat_deg: float, lon_deg: float) -> bytes:
    """Create a valid minimal binary FIT file containing one Record message."""
    lat_semi = int(lat_deg * (1 << 31) / 180.0)
    lon_semi = int(lon_deg * (1 << 31) / 180.0)

    # Definition message for local msg 0 -> global msg 20 (Record), 2 fields: lat (0), lon (1)
    defn = bytearray()
    defn.append(0x40)  # definition header, local msg 0
    defn.append(0x00)  # reserved
    defn.append(0x00)  # little-endian
    defn.extend(struct.pack("<H", 20))  # global msg num = Record
    defn.append(2)  # 2 fields
    defn.extend(bytes([0, 4, 0x85]))  # field 0: lat sint32
    defn.extend(bytes([1, 4, 0x85]))  # field 1: lon sint32

    # Data message for local msg 0
    data_msg = bytearray([0x00])
    data_msg.extend(struct.pack("<ii", lat_semi, lon_semi))

    records = bytes(defn + data_msg)
    header = bytearray(14)
    header[0] = 14  # header size
    header[1] = 0x20  # protocol version
    struct.pack_into("<H", header, 2, 2100)  # profile version
    struct.pack_into("<I", header, 4, len(records))
    header[8:12] = b".FIT"
    header_crc = fit_crc16(header[:12])
    struct.pack_into("<H", header, 12, header_crc)

    body = bytes(header) + records
    file_crc = fit_crc16(body)
    return body + struct.pack("<H", file_crc)


class TestCore(unittest.TestCase):
    def test_onelap_signature_and_parse(self) -> None:
        pwd_md5, sign = compute_login_signature("13800138000", "secret123", "AbCdEf1234567890", "1700000000")
        self.assertEqual(len(pwd_md5), 32)
        self.assertEqual(len(sign), 32)

        client = OnelapClient()
        act = client._parse_activity(
            {
                "id": "998877",
                "start_riding_time": "2026-05-07 08:30:00",
                "distance_km": 42.5,
                "time_seconds": 5400,
                "name": "滨海晨骑",
            }
        )
        self.assertIsNotNone(act)
        assert act is not None
        self.assertEqual(act.activity_id, "998877")
        self.assertAlmostEqual(act.distance_km, 42.5)
        self.assertAlmostEqual(act.avg_speed_kmh or 0.0, 28.3, places=1)
        self.assertEqual(act.start_dt_utc, datetime(2026, 5, 7, 0, 30, 0, tzinfo=timezone.utc))

    def test_fit_gcj02_conversion_in_memory(self) -> None:
        # Beijing Tiananmen approx GCJ-02
        gcj_lat, gcj_lon = 39.9087, 116.3975
        raw_fit = _build_minimal_fit(gcj_lat, gcj_lon)
        self.assertTrue(is_valid_fit_bytes(raw_fit))

        converted, changed = convert_fit_gcj02_to_wgs84(raw_fit)
        self.assertTrue(changed)
        self.assertEqual(len(converted), len(raw_fit))
        self.assertTrue(is_valid_fit_bytes(converted))

        # Verify trailing CRC is valid
        expected_crc = fit_crc16(converted[:-2])
        actual_crc = struct.unpack_from("<H", converted, len(converted) - 2)[0]
        self.assertEqual(actual_crc, expected_crc)

        # Verify coordinates actually shifted toward WGS-84
        exp_lat, exp_lon = gcj02_to_wgs84(gcj_lat, gcj_lon)
        lat_semi, lon_semi = struct.unpack_from("<ii", converted, 14 + 12 + 1)
        got_lat = lat_semi * 180.0 / (1 << 31)
        got_lon = lon_semi * 180.0 / (1 << 31)
        self.assertAlmostEqual(got_lat, exp_lat, places=5)
        self.assertAlmostEqual(got_lon, exp_lon, places=5)

        # Out-of-China coordinates should remain untouched
        us_fit = _build_minimal_fit(37.7749, -122.4194)
        same_fit, changed_us = convert_fit_gcj02_to_wgs84(us_fit)
        self.assertFalse(changed_us)
        self.assertEqual(same_fit, us_fit)

    def test_activity_matching(self) -> None:
        ol_list = [
            OnelapActivity("101", "2026-05-01 08:00:00", 30.0, 3600, title="骑行1"),
            OnelapActivity("102", "2026-05-02 09:00:00", 50.0, 6000, title="骑行2"),
            OnelapActivity("103", "2026-05-03 10:00:00", 20.0, 2400, title="骑行3"),
            OnelapActivity("104", "2026-05-04 11:00:00", 15.0, 1800, title="骑行4"),
        ]
        strava_list = [
            # Matched by external_id
            StravaActivity(
                "9001", "Ride 1", datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc),
                "2026-05-01T08:00:00Z", 30000, 3600, 3500, external_id="onelap_101.fit",
            ),
            # Matched by timestamp (+45s) + distance
            StravaActivity(
                "9002", "Ride 2", datetime(2026, 5, 2, 1, 0, 45, tzinfo=timezone.utc),
                "2026-05-02T09:00:45Z", 49800, 6050, 5900, external_id="garmin_legacy.fit",
            ),
        ]

        rows = match_activities(ol_list, strava_list, synced_map={"103": "9003"})
        self.assertEqual(rows[0].status, STATUS_UPLOADED)
        self.assertEqual(rows[0].strava_id, "9001")
        self.assertEqual(rows[1].status, STATUS_UPLOADED)
        self.assertEqual(rows[1].strava_id, "9002")
        self.assertEqual(rows[2].status, STATUS_UPLOADED)
        self.assertEqual(rows[2].match_source, "local")
        self.assertEqual(rows[3].status, STATUS_NOT_UPLOADED)

        # When Strava is not connected, unmatched rows are STATUS_UNKNOWN
        rows_offline = match_activities(ol_list, None, synced_map={"103": "9003"})
        self.assertEqual(rows_offline[2].status, STATUS_UPLOADED)
        self.assertEqual(rows_offline[3].status, STATUS_UNKNOWN)

    def test_config_dpapi_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            store = ConfigStore(cfg_path)
            cfg = AppConfig()
            cfg.onelap.account = "13800001111"
            cfg.onelap.password = "MySecretPwd!"
            cfg.onelap.token = "jwt_token_abc"
            cfg.onelap.uid = "42"
            cfg.strava.client_id = "99999"
            cfg.strava.client_secret = "strava_secret_xyz"
            cfg.strava.refresh_token = "ref_tok_123"
            cfg.settings.proxy_mode = "custom_strava"
            cfg.settings.proxy_url = "http://127.0.0.1:7890"
            cfg.synced_map["101"] = "9001"
            store.save(cfg)

            raw_text = cfg_path.read_text(encoding="utf-8")
            if os.name == "nt":
                self.assertNotIn("MySecretPwd!", raw_text)
                self.assertNotIn("strava_secret_xyz", raw_text)

            loaded = store.load()
            self.assertEqual(loaded.onelap.password, "MySecretPwd!")
            self.assertEqual(loaded.onelap.token, "jwt_token_abc")
            self.assertEqual(loaded.strava.client_secret, "strava_secret_xyz")
            self.assertEqual(loaded.strava.refresh_token, "ref_tok_123")
            self.assertEqual(loaded.get_proxies("strava"), {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
            self.assertEqual(loaded.get_proxies("onelap"), {"http": "", "https": ""})
            self.assertEqual(loaded.synced_map["101"], "9001")

    def test_strava_helpers_and_oauth_callback(self) -> None:
        self.assertEqual(
            extract_code_from_input("http://localhost:53682/callback?state=&code=abc123&scope=read"),
            "abc123",
        )
        self.assertEqual(extract_code_from_input("raw_code_999"), "raw_code_999")
        url = build_authorize_url("12345", "http://localhost:53682/callback")
        self.assertIn("activity%3Aread_all", url)
        self.assertIn("activity%3Awrite", url)

        dup = StravaClient._handle_upload_error("test.fit duplicate of activity 123456789")
        self.assertEqual(dup.status, "duplicate")
        self.assertEqual(dup.strava_activity_id, "123456789")

        # Web cookie & CSRF extraction tests
        self.assertEqual(
            extract_cookie_header("curl 'https://www.strava.com/upload/select' -b '_strava4_session=xyz123; a=1'"),
            "_strava4_session=xyz123; a=1",
        )
        self.assertEqual(
            extract_cookie_header("Cookie: _strava4_session=abc999; foo=bar"),
            "_strava4_session=abc999; foo=bar",
        )
        self.assertEqual(
            extract_cookie_header("0123456789abcdef0123456789abcdef"),
            "_strava4_session=0123456789abcdef0123456789abcdef",
        )
        self.assertEqual(
            extract_csrf_token('<meta name="csrf-token" content="tok_hello_123" />'),
            "tok_hello_123",
        )

        server = OAuthCallbackServer(preferred_port=0)
        redirect_uri = server.start()
        try:
            def _hit_callback() -> None:
                with urlopen(f"{redirect_uri}?code=test_oauth_code_42", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)

            t = threading.Thread(target=_hit_callback, daemon=True)
            t.start()
            got_code = server.wait(timeout=5.0)
            t.join(timeout=5.0)
            self.assertEqual(got_code, "test_oauth_code_42")
        finally:
            server.stop()

    def test_strava_web_csrf_cache_and_batch_poll(self) -> None:
        from unittest.mock import MagicMock
        from core.config import StravaConfig

        cfg = StravaConfig(auth_mode="web", web_cookie="_strava4_session=test123")
        client = StravaWebClient(cfg)

        calls = []

        def fake_request(method, path, **kwargs):
            calls.append((method, path, kwargs.get("params")))
            resp = MagicMock()
            if method == "GET" and path == "/upload/select":
                resp.status_code = 200
                resp.text = '<meta name="csrf-token" content="csrf_tok_1" />'
                return resp
            if method == "POST" and path == "/upload/files":
                resp.status_code = 200
                idx = sum(1 for m, p, _ in calls if p == "/upload/files")
                resp.json.return_value = [{"id": f"up_{idx}"}]
                return resp
            if method == "GET" and path == "/upload/progress.json":
                resp.status_code = 200
                resp.json.return_value = [
                    {"id": "up_1", "activity_id": 1111},
                    {"id": "up_2", "error": "duplicate of activity 2222"},
                ]
                return resp
            raise AssertionError(f"Unexpected call: {method} {path}")

        client._request = fake_request

        # Submit 2 rides: /upload/select should only be fetched ONCE!
        s1 = client.submit_fit_bytes(b"fit1", "a.fit")
        s2 = client.submit_fit_bytes(b"fit2", "b.fit")
        self.assertEqual(s1.status, "pending")
        self.assertEqual(s1.upload_id, "up_1")
        self.assertEqual(s2.upload_id, "up_2")
        select_calls = [c for c in calls if c[1] == "/upload/select"]
        self.assertEqual(len(select_calls), 1)

        # Batch poll both IDs in a single GET request
        res = client.poll_uploads_once(["up_1", "up_2"])
        self.assertEqual(res["up_1"].status, "uploaded")
        self.assertEqual(res["up_1"].strava_activity_id, "1111")
        self.assertEqual(res["up_2"].status, "duplicate")
        self.assertEqual(res["up_2"].strava_activity_id, "2222")
        poll_calls = [c for c in calls if c[1] == "/upload/progress.json"]
        self.assertEqual(len(poll_calls), 1)
        self.assertEqual(poll_calls[0][2], [("ids[]", "up_1"), ("ids[]", "up_2")])

        # Multi-file batch submit sends 1 POST with 2 files[] and handles HTTP 429 cleanly
        batch_calls = []

        def fake_batch_req(method, path, **kwargs):
            batch_calls.append((method, path, len(kwargs.get("files") or [])))
            resp = MagicMock()
            resp.text = ""
            if path == "/upload/files" and len(batch_calls) == 1:
                resp.status_code = 200
                resp.json.return_value = [
                    {"id": "b1", "filename": "one.fit"},
                    {"id": "b2", "filename": "two.fit"},
                ]
                return resp
            resp.status_code = 429
            resp.text = "rate-limited"
            return resp

        client._request = fake_batch_req
        subs = client.submit_fit_batch([("one.fit", b"1"), ("two.fit", b"2")])
        self.assertEqual(len(batch_calls), 1)
        self.assertEqual(batch_calls[0][2], 2)
        self.assertEqual([s.upload_id for s in subs], ["b1", "b2"])

        with self.assertRaises(StravaRateLimitError):
            client.submit_fit_batch([("three.fit", b"3")])

    def test_gui_offscreen_smoke(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.dialogs import OnelapLoginDialog, SettingsDialog, StravaLoginDialog
        from ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "config.json")
            win = MainWindow(store=store)
            win.cfg.strava.auth_mode = "web"
            win.cfg.strava.web_cookie = "_strava4_session=dummy"

            ol_list = [
                OnelapActivity("101", "2026-05-01 08:00:00", 30.0, 3600, title="骑行1"),
                OnelapActivity("102", "2026-05-02 09:00:00", 50.0, 6000, title="骑行2"),
            ]
            rows = match_activities(ol_list, [], synced_map={"101": "9001"})
            win._on_fetch_succeeded(rows, 2, False, "")
            self.assertEqual(win.table.rowCount(), 2)

            win._on_select_all_pending()
            self.assertEqual(win.selected_ids, {"102"})

            # Filter: only not_uploaded
            win.set_filter("not_uploaded")
            self.assertEqual(win.table.rowCount(), 1)

            # Instantiate dialogs cleanly
            d1 = OnelapLoginDialog(win.cfg, win)
            d2 = StravaLoginDialog(win.cfg, win)
            d3 = SettingsDialog(win.cfg, str(store.path), win)
            d1.close()
            d2.close()
            d3.close()
            win.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
