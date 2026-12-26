"""Dialogs for Onelap login, Strava OAuth login, and app settings."""

from __future__ import annotations

import webbrowser
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig, StravaConfig
from core.strava import extract_code_from_input
from ui.workers import (
    OnelapLoginWorker,
    StravaCodeExchangeWorker,
    StravaCookieVerifyWorker,
    StravaOAuthWorker,
)


class OnelapLoginDialog(QDialog):
    """Dialog to log in or switch Onelap (顽鹿运动) account."""

    def __init__(self, cfg: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.logged_out = False
        self._worker: Optional[OnelapLoginWorker] = None

        self.setWindowTitle("Onelap")
        self.setMinimumWidth(380)
        self.setModal(True)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(22, 20, 22, 20)

        hint = QLabel("使用顽鹿运动 App 账号密码登录，凭证经 Windows 系统加密保存。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#6e6e73; font-size:12px;")
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)

        self.account_input = QLineEdit(self.cfg.onelap.account)
        self.account_input.setPlaceholderText("请输入手机号或邮箱")

        self.password_input = QLineEdit(self.cfg.onelap.password)
        self.password_input.setPlaceholderText("请输入顽鹿登录密码")
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)

        show_pwd_cb = QCheckBox("显示密码")
        show_pwd_cb.toggled.connect(
            lambda checked: self.password_input.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )

        form.addRow("顽鹿账号：", self.account_input)
        form.addRow("登录密码：", self.password_input)
        form.addRow("", show_pwd_cb)
        layout.addLayout(form)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color:#dc2626; font-size:12px;")
        layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        if self.cfg.onelap.is_logged_in:
            self.logout_btn = QPushButton("退出当前账号")
            self.logout_btn.setObjectName("DangerButton")
            self.logout_btn.clicked.connect(self._on_logout)
            btn_row.addWidget(self.logout_btn)

        btn_row.addStretch()
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        self.login_btn = QPushButton("登录顽鹿")
        self.login_btn.setObjectName("SecondaryBlue")
        self.login_btn.clicked.connect(self._on_login)
        self.login_btn.setDefault(True)

        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.login_btn)
        layout.addLayout(btn_row)

    def _on_logout(self) -> None:
        self.cfg.onelap.token = ""
        self.cfg.onelap.uid = ""
        self.cfg.onelap.nickname = ""
        self.cfg.onelap.password = ""
        self.logged_out = True
        self.accept()

    def _on_login(self) -> None:
        account = self.account_input.text().strip()
        password = self.password_input.text()
        if not account or not password:
            self.status_label.setText("请输入完整的顽鹿账号和密码。")
            return

        self.login_btn.setEnabled(False)
        self.login_btn.setText("登录中...")
        self.status_label.setStyleSheet("color:#2563eb; font-size:12px;")
        self.status_label.setText("正在连接顽鹿服务器验证账号...")

        self._worker = OnelapLoginWorker(account, password, self.cfg.get_proxies("onelap"))
        self._worker.succeeded.connect(self._on_login_ok)
        self._worker.failed.connect(self._on_login_err)
        self._worker.start()

    def _on_login_ok(self, token: str, uid: str, nickname: str) -> None:
        self.cfg.onelap.account = self.account_input.text().strip()
        self.cfg.onelap.password = self.password_input.text()
        self.cfg.onelap.token = token
        self.cfg.onelap.uid = uid
        self.cfg.onelap.nickname = nickname
        self.accept()

    def _on_login_err(self, msg: str) -> None:
        self.login_btn.setEnabled(True)
        self.login_btn.setText("登录顽鹿")
        self.status_label.setStyleSheet("color:#dc2626; font-size:12px;")
        self.status_label.setText(msg)


class StravaLoginDialog(QDialog):
    """Dialog to connect Strava via Web Cookie (free accounts, default) or OAuth API (subscribers)."""

    def __init__(self, cfg: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.logged_out = False
        self._cookie_worker: Optional[StravaCookieVerifyWorker] = None
        self._oauth_worker: Optional[StravaOAuthWorker] = None
        self._code_worker: Optional[StravaCodeExchangeWorker] = None

        self.setWindowTitle("Strava")
        self.setMinimumWidth(500)
        self.setModal(True)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 18, 20, 18)

        self.tabs = QTabWidget()

        # --- Tab 1: Web Cookie Mode (Default, works for FREE Strava accounts!) ---
        web_tab = QWidget()
        w_lay = QVBoxLayout(web_tab)
        w_lay.setSpacing(10)
        w_lay.setContentsMargins(10, 12, 10, 10)

        w_guide = QFrame()
        w_guide.setStyleSheet(
            "QFrame { background:#f5f5f7; border:1px solid #e5e5ea; border-radius:8px; }"
        )
        wg_lay = QVBoxLayout(w_guide)
        wg_lay.setContentsMargins(12, 10, 12, 10)
        wg_lay.setSpacing(6)

        wg_title = QLabel("网页会话登录（免费账号可用，免 API Key）")
        wg_title.setStyleSheet("font-weight:600; color:#1d1d1f; border:none; background:transparent;")
        wg_text = QLabel(
            "1. 打开下方页面并确认已登录 → 按 F12 → 网络 (Network) → F5 刷新。\n"
            "2. 右键 select 请求「复制为 cURL」或复制 Request Headers 中的 Cookie。\n"
            "3. 粘贴至下方并验证。"
        )
        wg_text.setWordWrap(True)
        wg_text.setStyleSheet("color:#6e6e73; font-size:12px; border:none; background:transparent;")

        open_web_btn = QPushButton("打开 strava.com/upload/select ↗")
        open_web_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_web_btn.clicked.connect(lambda: webbrowser.open("https://www.strava.com/upload/select"))

        wg_lay.addWidget(wg_title)
        wg_lay.addWidget(wg_text)
        wg_lay.addWidget(open_web_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        w_lay.addWidget(w_guide)

        cookie_lbl = QLabel("粘贴 Cookie 内容或「复制为 cURL」命令：")
        cookie_lbl.setStyleSheet("font-weight:600; color:#334155;")
        self.cookie_input = QPlainTextEdit()
        self.cookie_input.setPlaceholderText(
            "支持直接粘贴：\n"
            "• 浏览器右键「复制为 cURL」的整段内容\n"
            "• Request Headers 里的 Cookie: _strava4_session=...\n"
            "• 或单独的 _strava4_session=... 值"
        )
        self.cookie_input.setFixedHeight(96)
        if self.cfg.strava.web_cookie:
            self.cookie_input.setPlainText(self.cfg.strava.web_cookie)

        w_lay.addWidget(cookie_lbl)
        w_lay.addWidget(self.cookie_input)

        self.web_connect_btn = QPushButton("验证并连接 Strava")
        self.web_connect_btn.setObjectName("PrimaryButton")
        self.web_connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.web_connect_btn.clicked.connect(self._on_verify_cookie)
        w_lay.addWidget(self.web_connect_btn, alignment=Qt.AlignmentFlag.AlignRight)

        # --- Tab 2: Official API Mode (For Strava Paid Subscribers) ---
        api_tab = QWidget()
        a_lay = QVBoxLayout(api_tab)
        a_lay.setSpacing(10)
        a_lay.setContentsMargins(10, 12, 10, 10)

        guide_frame = QFrame()
        guide_frame.setStyleSheet(
            "QFrame { background:#fff7ed; border:1px solid #fed7aa; border-radius:8px; }"
        )
        g_layout = QVBoxLayout(guide_frame)
        g_layout.setContentsMargins(12, 10, 12, 10)
        g_layout.setSpacing(6)

        g_title = QLabel("官方 API 模式（Strava 现仅向付费订阅会员开放创建 API 应用）")
        g_title.setStyleSheet("font-weight:700; color:#9a3412; border:none; background:transparent;")
        g_text = QLabel(
            "如果你已是 Strava 订阅会员，可在 strava.com/settings/api 创建应用（Website 填 http://localhost，"
            "Authorization Callback Domain 填 localhost），将 Client ID 与 Client Secret 填在下方后一键授权。"
        )
        g_text.setWordWrap(True)
        g_text.setStyleSheet("color:#7c2d12; font-size:12px; border:none; background:transparent;")

        open_api_btn = QPushButton("打开 Strava API 设置页 (strava.com/settings/api)")
        open_api_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_api_btn.clicked.connect(lambda: webbrowser.open("https://www.strava.com/settings/api"))

        g_layout.addWidget(g_title)
        g_layout.addWidget(g_text)
        g_layout.addWidget(open_api_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        a_lay.addWidget(guide_frame)

        form = QFormLayout()
        form.setSpacing(10)

        self.client_id_input = QLineEdit(self.cfg.strava.client_id)
        self.client_id_input.setPlaceholderText("例如：123456")

        self.client_secret_input = QLineEdit(self.cfg.strava.client_secret)
        self.client_secret_input.setPlaceholderText("40 位字符的 Client Secret")
        self.client_secret_input.setEchoMode(QLineEdit.EchoMode.Password)

        show_secret_cb = QCheckBox("显示 Client Secret")
        show_secret_cb.toggled.connect(
            lambda checked: self.client_secret_input.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )

        form.addRow("Client ID：", self.client_id_input)
        form.addRow("Client Secret：", self.client_secret_input)
        form.addRow("", show_secret_cb)
        a_lay.addLayout(form)

        self.manual_toggle = QCheckBox("手动粘贴回调链接 / 授权码（浏览器无法自动回调时使用）")
        self.manual_toggle.setStyleSheet("font-size:12px; color:#64748b;")
        a_lay.addWidget(self.manual_toggle)

        self.manual_row = QFrame()
        m_layout = QHBoxLayout(self.manual_row)
        m_layout.setContentsMargins(0, 0, 0, 0)
        self.manual_code_input = QLineEdit()
        self.manual_code_input.setPlaceholderText("粘贴 http://localhost/...?code=xxx 或直接粘贴 code")
        self.manual_submit_btn = QPushButton("使用授权码登录")
        self.manual_submit_btn.clicked.connect(self._on_manual_code)
        m_layout.addWidget(self.manual_code_input, 1)
        m_layout.addWidget(self.manual_submit_btn)
        self.manual_row.setVisible(False)
        self.manual_toggle.toggled.connect(self.manual_row.setVisible)
        a_lay.addWidget(self.manual_row)

        self.auth_btn = QPushButton("打开浏览器授权登录")
        self.auth_btn.setObjectName("PrimaryButton")
        self.auth_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auth_btn.clicked.connect(self._on_start_oauth)
        a_lay.addWidget(self.auth_btn, alignment=Qt.AlignmentFlag.AlignRight)

        self.tabs.addTab(web_tab, "网页会话登录（免费账号推荐）")
        self.tabs.addTab(api_tab, "官方 API（订阅会员）")
        if self.cfg.strava.auth_mode == "api" and self.cfg.strava.client_id:
            self.tabs.setCurrentIndex(1)
        layout.addWidget(self.tabs)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("font-size:12px; color:#475569;")
        layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        if self.cfg.strava.is_logged_in:
            self.logout_btn = QPushButton("断开 Strava 连接")
            self.logout_btn.setObjectName("DangerButton")
            self.logout_btn.clicked.connect(self._on_logout)
            btn_row.addWidget(self.logout_btn)

        btn_row.addStretch()
        self.cancel_btn = QPushButton("关闭")
        self.cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self.cancel_btn)
        layout.addLayout(btn_row)

    def _on_logout(self) -> None:
        self.cfg.strava.web_cookie = ""
        self.cfg.strava.access_token = ""
        self.cfg.strava.refresh_token = ""
        self.cfg.strava.expires_at = 0
        self.cfg.strava.athlete_name = ""
        self.cfg.strava.athlete_id = ""
        self.logged_out = True
        self.accept()

    def _on_cancel(self) -> None:
        if self._oauth_worker and self._oauth_worker.isRunning():
            self._oauth_worker.cancel()
            self._oauth_worker.wait(1500)
        self.reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._oauth_worker and self._oauth_worker.isRunning():
            self._oauth_worker.cancel()
            self._oauth_worker.wait(1500)
        super().closeEvent(event)

    def _on_verify_cookie(self) -> None:
        raw = self.cookie_input.toPlainText().strip()
        if not raw:
            self.status_label.setStyleSheet("color:#dc2626; font-size:12px;")
            self.status_label.setText("请先粘贴 Strava 浏览器的 Cookie 或 cURL 内容。")
            return

        self.web_connect_btn.setEnabled(False)
        self.web_connect_btn.setText("验证中...")
        self.status_label.setStyleSheet("color:#2563eb; font-size:12px;")
        self.status_label.setText("正在连接 Strava 验证登录状态...")

        self._cookie_worker = StravaCookieVerifyWorker(raw, self.cfg.get_proxies("strava"))
        self._cookie_worker.succeeded.connect(self._on_oauth_ok)
        self._cookie_worker.failed.connect(self._on_oauth_err)
        self._cookie_worker.start()

    def _validate_inputs(self) -> tuple[str, str] | None:
        cid = self.client_id_input.text().strip()
        secret = self.client_secret_input.text().strip()
        if not cid or not secret:
            self.status_label.setStyleSheet("color:#dc2626; font-size:12px;")
            self.status_label.setText("请先填写 Client ID 和 Client Secret。")
            return None
        return cid, secret

    def _on_start_oauth(self) -> None:
        pair = self._validate_inputs()
        if not pair:
            return
        cid, secret = pair

        self.auth_btn.setEnabled(False)
        self.auth_btn.setText("等待浏览器授权...")
        self.status_label.setStyleSheet("color:#2563eb; font-size:12px;")
        self.status_label.setText("正在启动本地回调服务并打开浏览器...")

        self._oauth_worker = StravaOAuthWorker(cid, secret, self.cfg.get_proxies("strava"))
        self._oauth_worker.auth_url_ready.connect(lambda url: webbrowser.open(url))
        self._oauth_worker.status_changed.connect(self.status_label.setText)
        self._oauth_worker.succeeded.connect(self._on_oauth_ok)
        self._oauth_worker.failed.connect(self._on_oauth_err)
        self._oauth_worker.start()

    def _on_manual_code(self) -> None:
        pair = self._validate_inputs()
        if not pair:
            return
        cid, secret = pair
        code = extract_code_from_input(self.manual_code_input.text())
        if not code:
            self.status_label.setStyleSheet("color:#dc2626; font-size:12px;")
            self.status_label.setText("请输入有效的回调链接或授权码。")
            return

        if self._oauth_worker and self._oauth_worker.isRunning():
            self._oauth_worker.cancel()

        self.manual_submit_btn.setEnabled(False)
        self.auth_btn.setEnabled(False)
        self.status_label.setStyleSheet("color:#2563eb; font-size:12px;")
        self.status_label.setText("正在使用授权码换取 Strava 令牌...")

        self._code_worker = StravaCodeExchangeWorker(
            cid, secret, code, self.cfg.get_proxies("strava")
        )
        self._code_worker.succeeded.connect(self._on_oauth_ok)
        self._code_worker.failed.connect(self._on_oauth_err)
        self._code_worker.start()

    def _on_oauth_ok(self, new_strava_cfg: StravaConfig) -> None:
        # Preserve unused mode's fields cleanly
        if new_strava_cfg.auth_mode == "web":
            self.cfg.strava.auth_mode = "web"
            self.cfg.strava.web_cookie = new_strava_cfg.web_cookie
            self.cfg.strava.athlete_name = new_strava_cfg.athlete_name
            self.cfg.strava.athlete_id = new_strava_cfg.athlete_id
        else:
            self.cfg.strava.auth_mode = "api"
            self.cfg.strava.client_id = new_strava_cfg.client_id
            self.cfg.strava.client_secret = new_strava_cfg.client_secret
            self.cfg.strava.access_token = new_strava_cfg.access_token
            self.cfg.strava.refresh_token = new_strava_cfg.refresh_token
            self.cfg.strava.expires_at = new_strava_cfg.expires_at
            self.cfg.strava.athlete_name = new_strava_cfg.athlete_name
            self.cfg.strava.athlete_id = new_strava_cfg.athlete_id
        self.accept()

    def _on_oauth_err(self, msg: str) -> None:
        self.web_connect_btn.setEnabled(True)
        self.web_connect_btn.setText("验证并连接 Strava")
        self.auth_btn.setEnabled(True)
        self.auth_btn.setText("打开浏览器授权登录")
        self.manual_submit_btn.setEnabled(True)
        self.status_label.setStyleSheet("color:#dc2626; font-size:12px;")
        self.status_label.setText(msg)


class SettingsDialog(QDialog):
    """Settings for proxy mode, GCJ-02 correction, page size, and config reset."""

    def __init__(self, cfg: AppConfig, config_path_str: str, parent=None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.config_path_str = config_path_str
        self.reset_requested = False

        self.setWindowTitle("设置")
        self.setMinimumWidth(440)
        self.setModal(True)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        layout.setContentsMargins(20, 20, 20, 20)

        form = QFormLayout()
        form.setSpacing(12)

        self.proxy_mode_combo = QComboBox()
        self.proxy_mode_combo.addItem("跟随系统代理（推荐：开启梯子系统代理或 TUN 模式）", "system")
        self.proxy_mode_combo.addItem("仅 Strava 走指定代理（顽鹿直连）", "custom_strava")
        self.proxy_mode_combo.addItem("全部请求走指定代理", "custom_all")
        idx = self.proxy_mode_combo.findData(self.cfg.settings.proxy_mode)
        if idx >= 0:
            self.proxy_mode_combo.setCurrentIndex(idx)

        self.proxy_url_input = QLineEdit(self.cfg.settings.proxy_url)
        self.proxy_url_input.setPlaceholderText("例如：http://127.0.0.1:7890 或 socks5h://127.0.0.1:10808")

        def _toggle_proxy_input() -> None:
            mode = self.proxy_mode_combo.currentData()
            self.proxy_url_input.setEnabled(mode != "system")

        self.proxy_mode_combo.currentIndexChanged.connect(_toggle_proxy_input)
        _toggle_proxy_input()

        self.gcj_checkbox = QCheckBox("上传前将 FIT 轨迹从 GCJ-02 转换为 WGS-84")
        self.gcj_checkbox.setChecked(self.cfg.settings.convert_gcj02)
        gcj_note = QLabel("提示：若传到 Strava 后发现户外地图轨迹偏移几百米，勾选此项；若轨迹正常请保持关闭。")
        gcj_note.setWordWrap(True)
        gcj_note.setStyleSheet("color:#64748b; font-size:11px;")

        self.pages_spin = QSpinBox()
        self.pages_spin.setRange(1, 50)
        self.pages_spin.setValue(self.cfg.settings.default_load_pages)
        self.pages_spin.setSuffix(" 页（每页 20 条）")

        form.addRow("网络代理模式：", self.proxy_mode_combo)
        form.addRow("自定义代理地址：", self.proxy_url_input)
        form.addRow("户外轨迹纠偏：", self.gcj_checkbox)
        form.addRow("", gcj_note)
        form.addRow("默认加载页数：", self.pages_spin)
        layout.addLayout(form)

        # Clean storage section
        clean_box = QFrame()
        clean_box.setStyleSheet(
            "QFrame { background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; }"
        )
        c_layout = QVBoxLayout(clean_box)
        c_layout.setContentsMargins(12, 10, 12, 10)
        c_info = QLabel(
            f"零缓存设计：所有 FIT 文件仅在内存中下载并直传，不落盘。\n"
            f"本地唯一保存的文件：{self.config_path_str}"
        )
        c_info.setWordWrap(True)
        c_info.setStyleSheet("color:#475569; font-size:12px; border:none; background:transparent;")

        reset_btn = QPushButton("清空本地配置并退出所有账号")
        reset_btn.setObjectName("DangerButton")
        reset_btn.clicked.connect(self._on_reset)

        c_layout.addWidget(c_info)
        c_layout.addWidget(reset_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(clean_box)

        btn_row = QHBoxLayout()
        github_link = QPushButton("GitHub")
        github_link.setCursor(Qt.CursorShape.PointingHandCursor)
        github_link.setToolTip("https://github.com/Oicooo/OnelapStravaSync")
        github_link.setStyleSheet(
            "QPushButton { border:none; background:transparent; color:#007aff; "
            "padding:4px 2px; font-weight:500; }"
            "QPushButton:hover { text-decoration:underline; color:#005bb5; }"
        )
        github_link.clicked.connect(
            lambda: webbrowser.open("https://github.com/Oicooo/OnelapStravaSync")
        )
        btn_row.addWidget(github_link)
        btn_row.addStretch()
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _on_save(self) -> None:
        mode = self.proxy_mode_combo.currentData()
        url = self.proxy_url_input.text().strip()
        if mode != "system" and not url:
            QMessageBox.warning(self, "提示", "已选择自定义代理模式，请填写代理地址。")
            return
        self.cfg.settings.proxy_mode = mode
        self.cfg.settings.proxy_url = url
        self.cfg.settings.convert_gcj02 = self.gcj_checkbox.isChecked()
        self.cfg.settings.default_load_pages = self.pages_spin.value()
        self.accept()

    def _on_reset(self) -> None:
        reply = QMessageBox.question(
            self,
            "确认清空配置",
            "将删除本地 config.json 并清除已保存的顽鹿和 Strava 登录信息，确定继续吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.reset_requested = True
            self.accept()


class LogDialog(QDialog):
    """Standalone non-modal log viewer window (in-memory only, never writes to disk)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("运行日志")
        self.resize(620, 380)
        self.setMinimumSize(440, 260)
        self.setModal(False)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        top = QHBoxLayout()
        hint = QLabel("仅存于内存，关闭软件即清")
        hint.setStyleSheet("color:#8e8e93; font-size:12px;")

        copy_btn = QPushButton("复制")
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.clicked.connect(self._on_copy)

        clear_btn = QPushButton("清空")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(self.clear)

        top.addWidget(hint)
        top.addStretch()
        top.addWidget(copy_btn)
        top.addWidget(clear_btn)
        layout.addLayout(top)

        self.log_box = QPlainTextEdit()
        self.log_box.setObjectName("LogBox")
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumBlockCount(500)
        self.log_box.setStyleSheet(
            "QPlainTextEdit#LogBox { background:#f5f5f7; color:#1d1d1f; "
            "border:1px solid #e5e5ea; border-radius:8px; padding:10px; "
            "font-family:'Cascadia Mono','Consolas','Microsoft YaHei UI',monospace; font-size:12px; }"
        )
        layout.addWidget(self.log_box, 1)

    def append_line(self, line: str) -> None:
        self.log_box.appendPlainText(line)

    def clear(self) -> None:
        self.log_box.clear()

    def _on_copy(self) -> None:
        from PySide6.QtWidgets import QApplication

        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.log_box.toPlainText())
