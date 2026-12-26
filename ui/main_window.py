"""Minimalist macOS / Bauhaus desktop window for OnelapStravaSync."""

from __future__ import annotations

import ctypes
from datetime import datetime
import os
from typing import Dict, List, Optional, Set
import webbrowser

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig, ConfigStore, get_resource_path
from core.matcher import (
    ActivityRow,
    STATUS_FAILED,
    STATUS_NOT_UPLOADED,
    STATUS_UNKNOWN,
    STATUS_UPLOADED,
    STATUS_UPLOADING,
)
from ui.dialogs import LogDialog, OnelapLoginDialog, SettingsDialog, StravaLoginDialog
from ui.workers import FetchActivitiesWorker, UploadWorker


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _apply_win11_rounded_corners(hwnd: int) -> None:
    """Enable native Windows 11 hardware-composited rounded corners & subtle border."""
    if os.name != "nt" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        corner_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(33),
            ctypes.byref(corner_pref),
            ctypes.sizeof(corner_pref),
        )
        # DWMWA_BORDER_COLOR = 34 (COLORREF 0x00BBGGRR => #D1D1D6)
        border_color = ctypes.c_uint32(0x00D6D1D1)
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(34),
            ctypes.byref(border_color),
            ctypes.sizeof(border_color),
        )
    except Exception:
        pass


class _WindowControlButton(QPushButton):
    """Pixel-perfect vector-drawn Windows 11 titlebar button (min / max / close)."""

    def __init__(self, kind: str, parent=None) -> None:
        super().__init__(parent)
        self.kind = kind  # "min", "max", "close"
        self._maximized = False
        self._hovered = False
        self.setFixedSize(46, 38)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setStyleSheet("border:none; background:transparent;")

    def set_maximized(self, is_max: bool) -> None:
        if self._maximized != is_max:
            self._maximized = is_max
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Background hover fill
        if self._hovered:
            bg = QColor("#e81123") if self.kind == "close" else QColor("#e5e5ea")
            p.fillRect(self.rect(), bg)

        fg = QColor("#ffffff") if (self._hovered and self.kind == "close") else QColor("#3a3a3c")
        pen = QPen(fg, 1.25)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self.kind == "min":
            p.drawLine(QPointF(cx - 5.0, cy), QPointF(cx + 5.0, cy))
        elif self.kind == "max":
            if self._maximized:
                # Overlapping restore squares
                front = QRectF(cx - 4.5, cy - 2.5, 7.5, 7.5)
                p.drawRoundedRect(front, 1.2, 1.2)
                back = QPainterPath()
                back.moveTo(cx - 2.5, cy - 2.5)
                back.lineTo(cx - 2.5, cy - 4.5)
                back.lineTo(cx + 5.0, cy - 4.5)
                back.lineTo(cx + 5.0, cy + 3.0)
                back.lineTo(cx + 3.0, cy + 3.0)
                p.drawPath(back)
            else:
                p.drawRoundedRect(QRectF(cx - 4.8, cy - 4.8, 9.6, 9.6), 1.4, 1.4)
        elif self.kind == "close":
            r = 4.6
            p.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
            p.drawLine(QPointF(cx + r, cy - r), QPointF(cx - r, cy + r))


class _DragHeader(QFrame):
    """Draggable window header region supporting native Windows move & double-click maximize."""

    def __init__(self, window: "MainWindow", parent=None) -> None:
        super().__init__(parent)
        self._win = window

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            wh = self._win.windowHandle()
            if wh is not None and wh.startSystemMove():
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._win.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _RangeSelectorButton(QPushButton):
    """Modern macOS-style pill selector replacing the dated native QComboBox."""

    OPTIONS = (
        ("最近 40 条", 2),
        ("最近 100 条", 5),
        ("最近 200 条", 10),
        ("全部记录", 200),
    )

    def __init__(self, initial_pages: int = 2, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("RangeButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)
        self._value = initial_pages
        self._label_text = self._label_for(initial_pages)
        self.clicked.connect(self._open_menu)

    def _label_for(self, pages: int) -> str:
        for text, val in self.OPTIONS:
            if val == pages:
                return text
        return f"最近 {pages * 20} 条"

    def current_pages(self) -> int:
        return self._value

    def set_pages(self, pages: int) -> None:
        self._value = pages
        self._label_text = self._label_for(pages)
        self.update()

    def _open_menu(self) -> None:
        menu = QMenu(self)
        menu.setMinimumWidth(self.width())
        for text, val in self.OPTIONS:
            prefix = "✓  " if val == self._value else "     "
            act = menu.addAction(f"{prefix}{text}")
            act.triggered.connect(lambda _=False, v=val: self.set_pages(v))
        pos = self.mapToGlobal(QPoint(0, self.height() + 4))
        menu.exec(pos)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Left label
        text_color = QColor("#aeaeb2") if not self.isEnabled() else QColor("#3a3a3c")
        p.setPen(text_color)
        font = self.font()
        font.setPointSizeF(9.0)
        font.setWeight(QFont.Weight.Medium)
        p.setFont(font)
        p.drawText(
            QRectF(12, 0, self.width() - 34, self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._label_text,
        )

        # Crisp vector chevron on right
        chev_color = QColor("#c7c7cc") if not self.isEnabled() else QColor("#8e8e93")
        pen = QPen(chev_color, 1.35)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 16.0
        cy = self.height() / 2.0 + 0.5
        path = QPainterPath()
        path.moveTo(cx - 3.6, cy - 1.8)
        path.lineTo(cx, cy + 1.8)
        path.lineTo(cx + 3.6, cy - 1.8)
        p.drawPath(path)


class _NavButton(QPushButton):
    """macOS sidebar filter item with left label and right-aligned tabular count."""

    def __init__(self, label: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("NavItem")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(6)

        self._title_lbl = QLabel(label)
        self._title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._title_lbl.setStyleSheet("font-size:13px; color:#1d1d1f;")

        self._count_lbl = QLabel("0")
        self._count_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._count_lbl.setStyleSheet("font-size:12px; color:#8e8e93;")

        lay.addWidget(self._title_lbl)
        lay.addStretch()
        lay.addWidget(self._count_lbl)

    def set_count(self, count: int, accent_color: str = "") -> None:
        self._count_lbl.setText(str(count))
        color = accent_color if (accent_color and count > 0) else "#8e8e93"
        weight = "600" if (accent_color and count > 0) else "400"
        self._count_lbl.setStyleSheet(f"font-size:12px; color:{color}; font-weight:{weight};")

    def set_active(self, active: bool) -> None:
        self.setProperty("active", "true" if active else "false")
        weight = "600" if active else "500"
        self._title_lbl.setStyleSheet(f"font-size:13px; color:#1d1d1f; font-weight:{weight};")
        self.style().unpolish(self)
        self.style().polish(self)


class _AccountTile(QPushButton):
    """Minimalist sidebar account card: status dot + platform name + account subtitle."""

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AccountTile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(50)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 7, 12, 7)
        lay.setSpacing(10)

        self._dot = QLabel("●")
        self._dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._dot.setFixedWidth(12)
        self._dot.setAlignment(Qt.AlignmentFlag.AlignCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        self._title_lbl = QLabel(title)
        self._title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._title_lbl.setStyleSheet("font-size:13px; font-weight:600; color:#1d1d1f;")

        self._sub_lbl = QLabel("未登录")
        self._sub_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._sub_lbl.setStyleSheet("font-size:11px; color:#8e8e93;")

        text_col.addWidget(self._title_lbl)
        text_col.addWidget(self._sub_lbl)

        lay.addWidget(self._dot)
        lay.addLayout(text_col, 1)

    def set_state(self, connected: bool, subtitle: str) -> None:
        dot_color = "#34c759" if connected else "#c7c7cc"
        self._dot.setStyleSheet(f"font-size:10px; color:{dot_color};")
        self._sub_lbl.setText(subtitle)


class MainWindow(QMainWindow):
    _RESIZE_MARGIN = 6

    def __init__(self, store: Optional[ConfigStore] = None) -> None:
        super().__init__()
        self.store = store or ConfigStore()
        self.cfg: AppConfig = self.store.load()

        self.rows: List[ActivityRow] = []
        self.row_by_id: Dict[str, ActivityRow] = {}
        self.selected_ids: Set[str] = set()
        self.total_onelap_count: int = 0
        self.has_more_onelap: bool = False
        self._current_filter: str = "all"
        self._dwm_applied: bool = False

        self._fetch_worker: Optional[FetchActivitiesWorker] = None
        self._upload_worker: Optional[UploadWorker] = None
        self._is_fetching: bool = False
        self._is_uploading: bool = False
        self._strava_csrf: str = ""
        self._strava_csrf_ts: float = 0.0

        self.setWindowTitle("OnelapStravaSync")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.resize(1020, 680)
        self.setMinimumSize(820, 540)
        self.setMouseTracking(True)

        self._build_ui()
        self._refresh_account_cards()
        self._update_stats_and_buttons()

        if self.cfg.onelap.is_logged_in:
            QTimer.singleShot(220, self._on_refresh_clicked)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._dwm_applied:
            _apply_win11_rounded_corners(int(self.winId()))
            self._dwm_applied = True

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "max_btn"):
            self.max_btn.set_maximized(self.isMaximized())

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # ------------------------------------------------------------------ Frameless Resize

    def _edges_at(self, pos: QPoint) -> Qt.Edge:
        if self.isMaximized():
            return Qt.Edge(0)
        m = self._RESIZE_MARGIN
        edges = Qt.Edge(0)
        if pos.x() <= m:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= m:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.MouseMove and not self.isMaximized():
            global_pos = event.globalPosition().toPoint()
            local_pos = self.mapFromGlobal(global_pos)
            edges = self._edges_at(local_pos)
            if edges in (
                Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
                Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
            ):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif edges in (
                Qt.Edge.RightEdge | Qt.Edge.TopEdge,
                Qt.Edge.LeftEdge | Qt.Edge.BottomEdge,
            ):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
            elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            else:
                self.unsetCursor()
        elif event.type() == QEvent.Type.MouseButtonPress and not self.isMaximized():
            if event.button() == Qt.MouseButton.LeftButton:
                local_pos = self.mapFromGlobal(event.globalPosition().toPoint())
                edges = self._edges_at(local_pos)
                if edges != Qt.Edge(0):
                    wh = self.windowHandle()
                    if wh is not None and wh.startSystemResize(edges):
                        return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ UI Build

    def _build_ui(self) -> None:
        shell = QFrame()
        shell.setObjectName("WindowShell")
        shell.setMouseTracking(True)
        shell.installEventFilter(self)
        self.setCentralWidget(shell)

        # Unified #F5F5F7 L-frame: TopBar seamlessly fused with Left Sidebar,
        # and pure white ContentPane nestled inside with a 10px rounded top-left corner.
        outer = QVBoxLayout(shell)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Unified TopBar (brand on left, crisp vector window controls on right)
        top_bar = _DragHeader(self)
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(40)
        tb_lay = QHBoxLayout(top_bar)
        tb_lay.setContentsMargins(16, 0, 0, 0)
        tb_lay.setSpacing(8)

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(18, 18)
        icon_path = get_resource_path("assets/app_icon.png")
        if icon_path.exists():
            icon_lbl.setPixmap(QIcon(str(icon_path)).pixmap(18, 18))
        icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        title_lbl = QLabel("OnelapStravaSync")
        title_lbl.setObjectName("WindowTitle")
        title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.min_btn = _WindowControlButton("min")
        self.min_btn.clicked.connect(self.showMinimized)

        self.max_btn = _WindowControlButton("max")
        self.max_btn.clicked.connect(self.toggle_maximize)

        self.close_btn = _WindowControlButton("close")
        self.close_btn.clicked.connect(self.close)

        tb_lay.addWidget(icon_lbl)
        tb_lay.addWidget(title_lbl)
        tb_lay.addStretch()
        tb_lay.addWidget(self.min_btn)
        tb_lay.addWidget(self.max_btn)
        tb_lay.addWidget(self.close_btn)
        outer.addWidget(top_bar)

        # Lower split: Left Sidebar + Right White Canvas
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # ---- Left Sidebar (seamlessly fused with TopBar) ----
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(212)
        sidebar.setMouseTracking(True)
        sidebar.installEventFilter(self)

        s_lay = QVBoxLayout(sidebar)
        s_lay.setContentsMargins(12, 8, 12, 12)
        s_lay.setSpacing(4)

        # Filter Navigation
        self.nav_all = _NavButton("全部")
        self.nav_pending = _NavButton("未上传")
        self.nav_uploaded = _NavButton("已上传")
        self.nav_all.clicked.connect(lambda: self.set_filter("all"))
        self.nav_pending.clicked.connect(lambda: self.set_filter("not_uploaded"))
        self.nav_uploaded.clicked.connect(lambda: self.set_filter("uploaded"))
        self.nav_all.set_active(True)

        s_lay.addWidget(self.nav_all)
        s_lay.addWidget(self.nav_pending)
        s_lay.addWidget(self.nav_uploaded)

        # Hairline divider
        div1 = QFrame()
        div1.setFixedHeight(1)
        div1.setStyleSheet("background-color:#e5e5ea; margin:0px 4px;")
        s_lay.addSpacing(12)
        s_lay.addWidget(div1)
        s_lay.addSpacing(12)

        # Primary Batch Upload CTA
        self.batch_upload_btn = QPushButton("上传已选")
        self.batch_upload_btn.setObjectName("PrimaryUploadBtn")
        self.batch_upload_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.batch_upload_btn.clicked.connect(self._on_batch_upload_clicked)
        s_lay.addWidget(self.batch_upload_btn)
        s_lay.addSpacing(8)

        # Clean pure-typography action buttons
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("SideAction")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)

        self.log_toggle_btn = QPushButton("日志")
        self.log_toggle_btn.setObjectName("SideAction")
        self.log_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_toggle_btn.clicked.connect(self._on_toggle_log_drawer)

        s_lay.addWidget(self.refresh_btn)
        s_lay.addWidget(self.log_toggle_btn)
        s_lay.addSpacing(8)

        # Modern Range Pill Selector (default: 40 items)
        self.range_btn = _RangeSelectorButton(self.cfg.settings.default_load_pages)
        s_lay.addWidget(self.range_btn)

        s_lay.addStretch(1)

        # Bottom Stack: Onelap -> Strava -> Settings
        self.ol_tile = _AccountTile("Onelap")
        self.ol_tile.clicked.connect(self._on_onelap_login_clicked)

        self.st_tile = _AccountTile("Strava")
        self.st_tile.clicked.connect(self._on_strava_login_clicked)

        self.settings_btn = QPushButton("设置")
        self.settings_btn.setObjectName("SideAction")
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.clicked.connect(self._on_settings_clicked)

        s_lay.addWidget(self.ol_tile)
        s_lay.addSpacing(6)
        s_lay.addWidget(self.st_tile)
        s_lay.addSpacing(6)
        s_lay.addWidget(self.settings_btn)

        # ---- Right Content Canvas (pure white, rounded top-left corner inside L-frame) ----
        content = QFrame()
        content.setObjectName("ContentPane")
        content.setMouseTracking(True)
        content.installEventFilter(self)

        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(2, 2, 0, 0)
        c_lay.setSpacing(0)

        # Ultra-thin top progress line
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("ThinProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        c_lay.addWidget(self.progress_bar)

        # Minimal warning banner (hidden unless needed)
        self.banner_lbl = QLabel("")
        self.banner_lbl.setWordWrap(True)
        self.banner_lbl.setStyleSheet(
            "background:#fff8eb; color:#9a5b13; border-bottom:1px solid #fde6c4; "
            "padding:7px 18px; font-size:12px;"
        )
        self.banner_lbl.setVisible(False)
        c_lay.addWidget(self.banner_lbl)

        # Clean Activity Table
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["", "时间", "记录", "距离", "时长", "状态", ""])
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)

        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setFixedHeight(38)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)

        self.table.setColumnWidth(0, 48)
        self.table.setColumnWidth(1, 154)
        self.table.setColumnWidth(3, 106)
        self.table.setColumnWidth(4, 86)
        self.table.setColumnWidth(5, 100)
        self.table.setColumnWidth(6, 92)

        # Header Select-All Checkbox embedded cleanly in Column 0 of the table header
        self.header_check = QPushButton("✓", header)
        self.header_check.setObjectName("RowCheckBox")
        self.header_check.setCheckable(True)
        self.header_check.setFixedSize(18, 18)
        self.header_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_check.setToolTip("全选 / 取消全选当前列表")
        self.header_check.clicked.connect(self._on_header_check_clicked)
        header.sectionResized.connect(lambda *_: self._position_header_checkbox())
        self._position_header_checkbox()

        c_lay.addWidget(self.table, 1)

        # Standalone non-modal log window (created once, shown on demand)
        self.log_dialog = LogDialog(self)

        # Quiet 1-line Footer Strip
        footer = QFrame()
        footer.setObjectName("FooterStrip")
        footer.setFixedHeight(26)
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(16, 0, 16, 0)
        self.footer_lbl = QLabel("")
        self.footer_lbl.setObjectName("FooterText")
        f_lay.addWidget(self.footer_lbl)
        f_lay.addStretch()
        c_lay.addWidget(footer)

        body.addWidget(sidebar)
        body.addWidget(content, 1)
        outer.addLayout(body, 1)

    def _position_header_checkbox(self) -> None:
        header = self.table.horizontalHeader()
        col_w = header.sectionSize(0) or 48
        x = header.sectionViewportPosition(0) + (col_w - self.header_check.width()) // 2
        y = (header.height() - self.header_check.height()) // 2
        self.header_check.move(max(0, x), max(0, y))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "header_check"):
            self._position_header_checkbox()

    # ------------------------------------------------------------------ Helpers

    def _log(self, msg: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self.log_dialog.append_line(f"[{now}] {msg}")
        self.footer_lbl.setText(msg)

    def _save_config(self) -> None:
        try:
            self.store.save(self.cfg)
        except Exception as exc:
            self._log(f"保存配置失败：{exc}")

    def _is_busy(self) -> bool:
        return self._is_fetching or self._is_uploading

    def set_filter(self, mode: str) -> None:
        self._current_filter = mode
        self.nav_all.set_active(mode == "all")
        self.nav_pending.set_active(mode == "not_uploaded")
        self.nav_uploaded.set_active(mode == "uploaded")
        self._render_table()

    def _on_toggle_log_drawer(self) -> None:
        if self.log_dialog.isVisible():
            self.log_dialog.raise_()
            self.log_dialog.activateWindow()
        else:
            self.log_dialog.show()
            self.log_dialog.raise_()
            self.log_dialog.activateWindow()

    def _refresh_account_cards(self) -> None:
        if self.cfg.onelap.is_logged_in:
            name = self.cfg.onelap.nickname or self.cfg.onelap.account
            self.ol_tile.set_state(True, name)
        else:
            self.ol_tile.set_state(False, "未登录")

        if self.cfg.strava.is_logged_in:
            name = self.cfg.strava.athlete_name or (
                f"#{self.cfg.strava.athlete_id}" if self.cfg.strava.athlete_id else "已连接"
            )
            self.st_tile.set_state(True, name)
        else:
            self.st_tile.set_state(False, "未连接")

    def _update_stats_and_buttons(self) -> None:
        uploaded = sum(1 for r in self.rows if r.status == STATUS_UPLOADED)
        pending = sum(
            1 for r in self.rows if r.status in (STATUS_NOT_UPLOADED, STATUS_FAILED, STATUS_UNKNOWN)
        )
        total_loaded = len(self.rows)

        self.nav_all.set_count(total_loaded)
        self.nav_pending.set_count(pending, accent_color="#fc4c02")
        self.nav_uploaded.set_count(uploaded)

        uploading = self._is_uploading
        fetching = self._is_fetching

        self.refresh_btn.setEnabled(not uploading and not fetching and self.cfg.onelap.is_logged_in)
        self.ol_tile.setEnabled(not uploading and not fetching)
        self.st_tile.setEnabled(not uploading and not fetching)
        self.settings_btn.setEnabled(not uploading and not fetching)
        self.range_btn.setEnabled(not uploading and not fetching)

        # Sync table header select-all checkbox state
        visible = self._visible_rows()
        visible_ids = [r.onelap.activity_id for r in visible]
        all_checked = bool(visible_ids) and all(aid in self.selected_ids for aid in visible_ids)
        self.header_check.blockSignals(True)
        self.header_check.setChecked(all_checked)
        self.header_check.setEnabled(not uploading and bool(visible_ids))
        self.header_check.blockSignals(False)
        self._position_header_checkbox()

        if uploading:
            self.batch_upload_btn.setText("停止上传")
            self.batch_upload_btn.setEnabled(True)
        else:
            count = len(self.selected_ids)
            self.batch_upload_btn.setText(f"上传已选 ({count})" if count > 0 else "上传已选")
            self.batch_upload_btn.setEnabled(
                count > 0 and self.cfg.strava.is_logged_in and not fetching
            )

    # ------------------------------------------------------------------ Table Render

    def _visible_rows(self) -> List[ActivityRow]:
        if self._current_filter == "not_uploaded":
            return [r for r in self.rows if r.status != STATUS_UPLOADED]
        if self._current_filter == "uploaded":
            return [r for r in self.rows if r.status == STATUS_UPLOADED]
        return self.rows

    def _render_table(self) -> None:
        visible = self._visible_rows()
        uploading = self._is_uploading
        self.table.clearContents()
        self.table.setRowCount(0)
        self.table.setRowCount(len(visible))

        medium_font = QFont()
        medium_font.setWeight(QFont.Weight.DemiBold)

        for idx, row in enumerate(visible):
            ol = row.onelap
            act_id = ol.activity_id

            # Col 0: Minimalist macOS Checkbox
            self.table.setItem(idx, 0, QTableWidgetItem(""))
            cb_container = QWidget()
            cb_container.setObjectName("CellWrap")
            cb_container.setStyleSheet("QWidget#CellWrap { background: transparent; }")
            cb_lay = QHBoxLayout(cb_container)
            cb_lay.setContentsMargins(0, 0, 0, 0)
            cb_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QPushButton("✓")
            cb.setObjectName("RowCheckBox")
            cb.setCheckable(True)
            cb.setFixedSize(18, 18)
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setChecked(act_id in self.selected_ids)
            cb.setEnabled(not uploading)
            cb.toggled.connect(lambda checked, aid=act_id: self._on_row_checked(aid, checked))
            cb_lay.addWidget(cb)
            self.table.setCellWidget(idx, 0, cb_container)

            # Col 1: Start time
            time_text = ol.start_time_str[:16] if len(ol.start_time_str) >= 16 else ol.start_time_str
            time_item = QTableWidgetItem(time_text)
            time_item.setForeground(QColor("#6e6e73"))
            time_item.setData(Qt.ItemDataRole.UserRole, act_id)
            self.table.setItem(idx, 1, time_item)

            # Col 2: Title
            title_item = QTableWidgetItem(ol.display_title)
            title_item.setFont(medium_font)
            title_item.setForeground(QColor("#1d1d1f"))
            spd_hint = f" · 均速 {ol.avg_speed_kmh:.1f} km/h" if ol.avg_speed_kmh else ""
            title_item.setToolTip(f"ID: {act_id}{spd_hint}")
            self.table.setItem(idx, 2, title_item)

            # Col 3: Distance
            dist_item = QTableWidgetItem(f"{ol.distance_km:.2f} km")
            dist_item.setForeground(QColor("#1d1d1f"))
            dist_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(idx, 3, dist_item)

            # Col 4: Duration
            dur_item = QTableWidgetItem(_format_duration(ol.duration_sec))
            dur_item.setForeground(QColor("#6e6e73"))
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(idx, 4, dur_item)

            # Col 5: Status
            status_item = QTableWidgetItem()
            status_item.setFont(medium_font)
            if row.status == STATUS_UPLOADED:
                status_item.setText("● 已上传")
                status_item.setForeground(QColor("#248a3d"))
                if row.strava_id:
                    status_item.setToolTip(f"Strava #{row.strava_id}")
            elif row.status == STATUS_NOT_UPLOADED:
                status_item.setText("○ 未上传")
                status_item.setForeground(QColor("#fc4c02"))
            elif row.status == STATUS_UPLOADING:
                status_item.setText("↻ 上传中")
                status_item.setForeground(QColor("#007aff"))
            elif row.status == STATUS_FAILED:
                status_item.setText("✕ 失败")
                status_item.setForeground(QColor("#ff3b30"))
                status_item.setToolTip(row.error_message or "上传失败")
            else:
                status_item.setText("· 待核对")
                status_item.setForeground(QColor("#8e8e93"))
                status_item.setToolTip("连接 Strava 后自动核对")
            self.table.setItem(idx, 5, status_item)

            # Col 6: Minimal Action Button
            self.table.setItem(idx, 6, QTableWidgetItem(""))
            act_container = QWidget()
            act_container.setObjectName("CellWrap")
            act_container.setStyleSheet("QWidget#CellWrap { background: transparent; }")
            act_lay = QHBoxLayout(act_container)
            act_lay.setContentsMargins(4, 6, 10, 6)
            act_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

            if row.status == STATUS_UPLOADED and row.strava_id:
                btn = QPushButton("查看 ↗")
                btn.setObjectName("RowLinkButton")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(
                    lambda _=False, sid=row.strava_id: webbrowser.open(
                        f"https://www.strava.com/activities/{sid}"
                    )
                )
            elif row.status == STATUS_UPLOADED:
                btn = QPushButton("完成")
                btn.setObjectName("RowLinkButton")
                btn.setEnabled(False)
            elif row.status == STATUS_UPLOADING:
                btn = QPushButton("...")
                btn.setObjectName("RowLinkButton")
                btn.setEnabled(False)
            else:
                btn = QPushButton("重试" if row.status == STATUS_FAILED else "上传")
                btn.setObjectName("RowUploadButton")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setEnabled(not uploading and self.cfg.strava.is_logged_in)
                btn.clicked.connect(lambda _=False, aid=act_id: self._upload_single(aid))

            act_lay.addWidget(btn)
            self.table.setCellWidget(idx, 6, act_container)

        self._update_stats_and_buttons()

    # ------------------------------------------------------------------ Actions

    def _on_row_checked(self, activity_id: str, checked: bool) -> None:
        if checked:
            self.selected_ids.add(activity_id)
        else:
            self.selected_ids.discard(activity_id)
        self._update_stats_and_buttons()

    def _on_select_all_pending(self) -> None:
        for row in self._visible_rows():
            if row.status in (STATUS_NOT_UPLOADED, STATUS_FAILED, STATUS_UNKNOWN):
                self.selected_ids.add(row.onelap.activity_id)
        self._render_table()

    def _on_clear_selection(self) -> None:
        self.selected_ids.clear()
        self._render_table()

    def _on_header_check_clicked(self, checked: bool) -> None:
        visible_ids = [r.onelap.activity_id for r in self._visible_rows()]
        if checked:
            for aid in visible_ids:
                self.selected_ids.add(aid)
        else:
            for aid in visible_ids:
                self.selected_ids.discard(aid)
        self._render_table()

    def _on_table_context_menu(self, pos) -> None:
        if self._is_busy():
            return
        item = self.table.itemAt(pos)
        if not item:
            return
        time_item = self.table.item(item.row(), 1)
        if not time_item:
            return
        act_id = time_item.data(Qt.ItemDataRole.UserRole)
        row = self.row_by_id.get(act_id)
        if not row:
            return

        menu = QMenu(self)
        if self.cfg.strava.is_logged_in:
            force_act = menu.addAction("上传 / 重传到 Strava")
            force_act.triggered.connect(lambda: self._upload_single(act_id))
        if row.strava_id:
            open_act = menu.addAction("在浏览器打开 Strava")
            open_act.triggered.connect(
                lambda: webbrowser.open(f"https://www.strava.com/activities/{row.strava_id}")
            )
        if menu.actions():
            menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_onelap_login_clicked(self) -> None:
        dlg = OnelapLoginDialog(self.cfg, self)
        if dlg.exec():
            self._save_config()
            self._refresh_account_cards()
            if dlg.logged_out:
                self.rows.clear()
                self.row_by_id.clear()
                self.selected_ids.clear()
                self._render_table()
                self._log("已退出 Onelap")
            else:
                self._log(f"Onelap 已登录：{self.cfg.onelap.nickname or self.cfg.onelap.account}")
                self._on_refresh_clicked()

    def _on_strava_login_clicked(self) -> None:
        dlg = StravaLoginDialog(self.cfg, self)
        if dlg.exec():
            self._strava_csrf = ""
            self._strava_csrf_ts = 0.0
            self._save_config()
            self._refresh_account_cards()
            if dlg.logged_out:
                self._log("已断开 Strava")
                self._update_stats_and_buttons()
            else:
                self._log(f"Strava 已连接：{self.cfg.strava.athlete_name}")
                if self.cfg.onelap.is_logged_in:
                    self._on_refresh_clicked()
                else:
                    self._update_stats_and_buttons()

    def _on_settings_clicked(self) -> None:
        dlg = SettingsDialog(self.cfg, str(self.store.path), self)
        if dlg.exec():
            if dlg.reset_requested:
                self.store.delete()
                self.cfg = AppConfig()
                self._strava_csrf = ""
                self._strava_csrf_ts = 0.0
                self.rows.clear()
                self.row_by_id.clear()
                self.selected_ids.clear()
                self.banner_lbl.setVisible(False)
                self.range_btn.set_pages(self.cfg.settings.default_load_pages)
                self._refresh_account_cards()
                self._render_table()
                self._log("已清空本地配置")
            else:
                self._save_config()
                self.range_btn.set_pages(self.cfg.settings.default_load_pages)
                self._log("设置已保存")

    def _on_refresh_clicked(self) -> None:
        if not self.cfg.onelap.is_logged_in:
            self._on_onelap_login_clicked()
            return
        if self._is_busy():
            return

        max_pages = self.range_btn.current_pages()
        self._is_fetching = True
        self.banner_lbl.setVisible(False)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)

        worker = FetchActivitiesWorker(self.cfg, max_pages=max_pages)
        self._fetch_worker = worker
        worker.log_message.connect(self._log)
        worker.config_updated.connect(self._save_config)
        worker.succeeded.connect(self._on_fetch_succeeded)
        worker.failed.connect(self._on_fetch_failed)
        worker.finished.connect(self._on_fetch_thread_done)
        worker.start()
        self._update_stats_and_buttons()

    def _on_fetch_thread_done(self) -> None:
        self._is_fetching = False
        if self._fetch_worker is not None:
            self._fetch_worker.deleteLater()
            self._fetch_worker = None
        self.progress_bar.setVisible(False)
        self._update_stats_and_buttons()

    def _on_fetch_succeeded(
        self,
        rows: List[ActivityRow],
        total_count: int,
        has_more: bool,
        warning_msg: str,
    ) -> None:
        self._is_fetching = False
        self.rows = rows
        self.row_by_id = {r.onelap.activity_id: r for r in rows}
        self.total_onelap_count = total_count
        self.has_more_onelap = has_more
        self.selected_ids = {
            aid
            for aid in self.selected_ids
            if aid in self.row_by_id and self.row_by_id[aid].status != STATUS_UPLOADED
        }

        self.progress_bar.setVisible(False)
        if warning_msg:
            self.banner_lbl.setText(warning_msg)
            self.banner_lbl.setVisible(True)
        else:
            self.banner_lbl.setVisible(False)

        self._refresh_account_cards()
        self._render_table()
        self._log(f"已同步 {len(rows)} / {total_count} 条记录")

    def _on_fetch_failed(self, err: str) -> None:
        self._is_fetching = False
        self.progress_bar.setVisible(False)
        self._log(f"刷新失败：{err}")
        self._update_stats_and_buttons()
        QMessageBox.warning(self, "刷新失败", err)

    def _upload_single(self, activity_id: str) -> None:
        if not self.cfg.strava.is_logged_in:
            self._on_strava_login_clicked()
            return
        row = self.row_by_id.get(activity_id)
        if not row:
            return
        self._start_upload([row.onelap])

    def _on_batch_upload_clicked(self) -> None:
        if self._is_uploading and self._upload_worker is not None:
            self._upload_worker.request_stop()
            self.batch_upload_btn.setEnabled(False)
            self.batch_upload_btn.setText("停止中...")
            return

        if not self.cfg.strava.is_logged_in:
            self._on_strava_login_clicked()
            return

        selected_rows = [r for r in self.rows if r.onelap.activity_id in self.selected_ids]
        if not selected_rows:
            return

        already_uploaded = [r for r in selected_rows if r.status == STATUS_UPLOADED]
        if already_uploaded:
            reply = QMessageBox.question(
                self,
                "确认上传",
                f"已选 {len(selected_rows)} 条中有 {len(already_uploaded)} 条已上传，确定全部提交吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        activities = [r.onelap for r in reversed(selected_rows)]
        self._start_upload(activities)

    def _start_upload(self, activities) -> None:
        if self._is_busy():
            return

        self._is_uploading = True
        self.progress_bar.setRange(0, len(activities))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)

        worker = UploadWorker(
            self.cfg,
            activities,
            cached_csrf=self._strava_csrf,
            csrf_fetched_at=self._strava_csrf_ts,
        )
        self._upload_worker = worker
        worker.log_message.connect(self._log)
        worker.progress_changed.connect(
            lambda cur, tot: (self.progress_bar.setMaximum(tot), self.progress_bar.setValue(cur))
        )
        worker.item_started.connect(self._on_upload_item_started)
        worker.item_finished.connect(self._on_upload_item_finished)
        worker.config_updated.connect(self._save_config)
        worker.csrf_updated.connect(self._on_csrf_updated)
        worker.all_finished.connect(self._on_upload_all_finished)
        worker.finished.connect(self._on_upload_thread_done)
        worker.start()
        self._render_table()

    def _on_csrf_updated(self, csrf_token: str, fetched_ts: float) -> None:
        self._strava_csrf = csrf_token
        self._strava_csrf_ts = fetched_ts

    def _on_upload_thread_done(self) -> None:
        self._is_uploading = False
        if self._upload_worker is not None:
            self._upload_worker.deleteLater()
            self._upload_worker = None
        self.progress_bar.setVisible(False)
        self._update_stats_and_buttons()

    def _on_upload_item_started(self, activity_id: str) -> None:
        row = self.row_by_id.get(activity_id)
        if row:
            row.status = STATUS_UPLOADING
            row.error_message = ""
            self._render_table()

    def _on_upload_item_finished(
        self,
        activity_id: str,
        ok: bool,
        status: str,
        strava_id: str,
        message: str,
    ) -> None:
        row = self.row_by_id.get(activity_id)
        if row:
            if ok:
                row.status = STATUS_UPLOADED
                if strava_id:
                    row.strava_id = strava_id
                row.match_source = "strava" if strava_id else "local"
                row.error_message = ""
                self.selected_ids.discard(activity_id)
            else:
                row.status = STATUS_FAILED
                row.error_message = message
            self._render_table()

    def _on_upload_all_finished(self, ok_cnt: int, dup_cnt: int, fail_cnt: int) -> None:
        self._is_uploading = False
        self.progress_bar.setVisible(False)
        self._render_table()
        summary = f"完成：成功 {ok_cnt}"
        if dup_cnt:
            summary += f"，跳过重复 {dup_cnt}"
        if fail_cnt:
            summary += f"，失败 {fail_cnt}"
        self._log(summary)
        if fail_cnt > 0:
            self.banner_lbl.setText(f"{summary}（点击左侧「日志」查看详情）")
            self.banner_lbl.setVisible(True)
        else:
            self.banner_lbl.setVisible(False)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._is_uploading and self._upload_worker is not None:
            reply = QMessageBox.question(
                self,
                "正在上传",
                "当前有上传任务进行中，确定退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._upload_worker.request_stop()
            self._upload_worker.wait(3000)
        super().closeEvent(event)
