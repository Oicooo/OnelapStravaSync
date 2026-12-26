"""Entry point for Onelap -> Strava Windows desktop application."""

import ctypes
import os
import sys

# Prevent Python from writing __pycache__ folders into the project directory
sys.dont_write_bytecode = True

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

from core.config import get_resource_path
from ui.main_window import MainWindow
from ui.styles import APP_STYLESHEET


def _build_light_palette() -> QPalette:
    """Explicit light palette so Windows Dark Mode never renders white text on light surfaces."""
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor("#f4f6f9"))
    p.setColor(QPalette.ColorRole.WindowText, QColor("#1e293b"))
    p.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor("#f8fafc"))
    p.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1e293b"))
    p.setColor(QPalette.ColorRole.ToolTipText, QColor("#f8fafc"))
    p.setColor(QPalette.ColorRole.Text, QColor("#0f172a"))
    p.setColor(QPalette.ColorRole.PlaceholderText, QColor("#94a3b8"))
    p.setColor(QPalette.ColorRole.Button, QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.ButtonText, QColor("#1d1d1f"))
    p.setColor(QPalette.ColorRole.Light, QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.Midlight, QColor("#f5f5f7"))
    p.setColor(QPalette.ColorRole.Mid, QColor("#c7c7cc"))
    p.setColor(QPalette.ColorRole.Dark, QColor("#8e8e93"))
    p.setColor(QPalette.ColorRole.Shadow, QColor("#d1d1d6"))
    p.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    p.setColor(QPalette.ColorRole.Link, QColor("#2563eb"))
    p.setColor(QPalette.ColorRole.Highlight, QColor("#fc4c02"))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor("#94a3b8"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#94a3b8"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#94a3b8"))
    return p


def _load_app_icon() -> QIcon:
    for rel in ("assets/app_icon.ico", "assets/app_icon.png"):
        path = get_resource_path(rel)
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon()


def main() -> int:
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "OnelapStravaSync.Desktop.1"
            )
        except Exception:
            pass

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setPalette(_build_light_palette())
    app.setApplicationName("OnelapStravaSync")
    app.setStyleSheet(APP_STYLESHEET)

    icon = _load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    window = MainWindow()
    if not icon.isNull():
        window.setWindowIcon(icon)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
