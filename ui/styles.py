"""Minimalist macOS / Bauhaus stylesheet.

Design principles:
- Pure architectural white canvas (#FFFFFF) paired with soft macOS sidebar (#F5F5F7)
- Crisp 1px hairlines (#E5E5EA), zero heavy shadows or noisy badges
- Disciplined Bauhaus accent palette: Carbon (#1D1D1F), Strava Orange (#FC4C02), System Blue (#007AFF)
- Explicit dark-on-light text colors everywhere (immune to Windows Dark Mode palette overrides)
"""

APP_STYLESHEET = """
QMainWindow, QDialog, QMessageBox {
    background-color: #ffffff;
    color: #1d1d1f;
    font-family: "Segoe UI Variable", "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QWidget {
    font-family: "Segoe UI Variable", "Microsoft YaHei UI", "Segoe UI", sans-serif;
    color: #1d1d1f;
}

QLabel {
    color: #1d1d1f;
    background-color: transparent;
}

/* Outer frameless window shell: unified #F5F5F7 L-frame (top bar + left sidebar) */
QFrame#WindowShell {
    background-color: #f5f5f7;
    border: none;
}

/* Unified frameless top bar (seamlessly fused with sidebar) */
QFrame#TopBar {
    background-color: #f5f5f7;
    border: none;
}

QLabel#WindowTitle {
    font-size: 13px;
    font-weight: 600;
    color: #1d1d1f;
    letter-spacing: 0.2px;
}

/* Left Sidebar (seamlessly fused into #F5F5F7 L-frame, no border) */
QFrame#Sidebar {
    background-color: #f5f5f7;
    border: none;
}

QLabel#SectionHint {
    font-size: 11px;
    font-weight: 600;
    color: #8e8e93;
    padding-left: 10px;
}

/* Sidebar Navigation Filter Pills */
QPushButton#NavItem {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    color: #3a3a3c;
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    padding: 8px 12px;
}

QPushButton#NavItem:hover {
    background-color: #ebebf0;
    color: #1d1d1f;
}

QPushButton#NavItem[active="true"] {
    background-color: #e5e5ea;
    color: #1d1d1f;
    font-weight: 600;
}

/* Sidebar Subtle Tool Actions */
QPushButton#SideAction {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    color: #3a3a3c;
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    padding: 7px 12px;
}

QPushButton#SideAction:hover {
    background-color: #ebebf0;
    color: #1d1d1f;
}

QPushButton#SideAction:pressed {
    background-color: #dfdFE5;
}

QPushButton#SideAction:disabled {
    color: #aeaeb2;
}

QPushButton#SideAction[active="true"] {
    background-color: #e5e5ea;
    color: #1d1d1f;
}

/* Primary Upload CTA in Sidebar */
QPushButton#PrimaryUploadBtn {
    background-color: #fc4c02;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 9px 14px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#PrimaryUploadBtn:hover {
    background-color: #e34400;
}

QPushButton#PrimaryUploadBtn:pressed {
    background-color: #c73b00;
}

QPushButton#PrimaryUploadBtn:disabled {
    background-color: #e5e5ea;
    color: #aeaeb2;
}

/* Account Cards at Bottom of Sidebar */
QPushButton#AccountTile {
    background-color: #ffffff;
    border: 1px solid #e5e5ea;
    border-radius: 9px;
    padding: 9px 12px;
    text-align: left;
}

QPushButton#AccountTile:hover {
    background-color: #fafafa;
    border-color: #c7c7cc;
}

QPushButton#AccountTile:pressed {
    background-color: #f2f2f7;
}

QPushButton#AccountTile:disabled {
    background-color: #f5f5f7;
    border-color: #e5e5ea;
}

/* Modern Sidebar Range Pill Selector */
QPushButton#RangeButton {
    background-color: #ffffff;
    border: 1px solid #e5e5ea;
    border-radius: 8px;
    padding: 7px 12px;
    color: #3a3a3c;
    font-size: 12px;
    font-weight: 500;
    text-align: left;
}

QPushButton#RangeButton:hover {
    background-color: #fafafa;
    border-color: #c7c7cc;
    color: #1d1d1f;
}

QPushButton#RangeButton:pressed {
    background-color: #f2f2f7;
}

QPushButton#RangeButton:disabled {
    background-color: #f5f5f7;
    color: #aeaeb2;
    border-color: #e5e5ea;
}

/* General Buttons (Dialogs) */
QPushButton {
    background-color: #ffffff;
    color: #1d1d1f;
    border: 1px solid #d1d1d6;
    border-radius: 7px;
    padding: 6px 14px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #f5f5f7;
    border-color: #aeaeb2;
}

QPushButton:pressed {
    background-color: #e5e5ea;
}

QPushButton:disabled {
    background-color: #f5f5f7;
    color: #aeaeb2;
    border-color: #e5e5ea;
}

QPushButton#PrimaryButton {
    background-color: #fc4c02;
    color: #ffffff;
    border: none;
    font-weight: 600;
}

QPushButton#PrimaryButton:hover {
    background-color: #e34400;
}

QPushButton#PrimaryButton:disabled {
    background-color: #f8b496;
    color: #ffffff;
}

QPushButton#SecondaryBlue {
    background-color: #007aff;
    color: #ffffff;
    border: none;
    font-weight: 600;
}

QPushButton#SecondaryBlue:hover {
    background-color: #0066d6;
}

QPushButton#SecondaryBlue:disabled {
    background-color: #99caff;
}

QPushButton#DangerButton {
    background-color: #ffffff;
    color: #ff3b30;
    border: 1px solid #ffd1ce;
}

QPushButton#DangerButton:hover {
    background-color: #fff5f5;
    border-color: #ff3b30;
}

/* Minimalist macOS Row Checkbox */
QPushButton#RowCheckBox {
    background-color: #ffffff;
    border: 1px solid #c7c7cc;
    border-radius: 4px;
    color: transparent;
    font-size: 11px;
    font-weight: 700;
    padding: 0px;
    min-width: 16px;
    max-width: 16px;
    min-height: 16px;
    max-height: 16px;
}

QPushButton#RowCheckBox:hover {
    border-color: #fc4c02;
}

QPushButton#RowCheckBox:checked {
    background-color: #fc4c02;
    border-color: #fc4c02;
    color: #ffffff;
}

QPushButton#RowCheckBox:disabled {
    background-color: #f5f5f7;
    border-color: #e5e5ea;
}

/* Minimal Row Action Buttons */
QPushButton#RowUploadButton {
    background-color: transparent;
    color: #fc4c02;
    border: 1px solid #ffd4c2;
    border-radius: 6px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#RowUploadButton:hover {
    background-color: #fc4c02;
    color: #ffffff;
    border-color: #fc4c02;
}

QPushButton#RowUploadButton:disabled {
    background-color: transparent;
    color: #c7c7cc;
    border-color: #e5e5ea;
}

QPushButton#RowLinkButton {
    background-color: transparent;
    color: #6e6e73;
    border: 1px solid #e5e5ea;
    border-radius: 6px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#RowLinkButton:hover {
    background-color: #f5f5f7;
    color: #1d1d1f;
    border-color: #c7c7cc;
}

/* Inputs & Controls */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
    background-color: #ffffff;
    border: 1px solid #d1d1d6;
    border-radius: 7px;
    padding: 6px 10px;
    color: #1d1d1f;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border-color: #007aff;
}

QComboBox QAbstractItemView {
    background-color: #ffffff;
    color: #1d1d1f;
    border: 1px solid #d1d1d6;
    selection-background-color: #f2f2f7;
    selection-color: #1d1d1f;
    outline: none;
}

QCheckBox, QRadioButton {
    color: #1d1d1f;
    spacing: 6px;
}

/* Tabs in Dialogs */
QTabWidget::pane {
    border: 1px solid #e5e5ea;
    border-radius: 8px;
    background-color: #ffffff;
    top: -1px;
}

QTabBar::tab {
    background-color: #f5f5f7;
    color: #6e6e73;
    padding: 7px 14px;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    margin-right: 4px;
    font-weight: 500;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #1d1d1f;
    font-weight: 600;
    border: 1px solid #e5e5ea;
    border-bottom-color: #ffffff;
}

/* Context Menu */
QMenu {
    background-color: #ffffff;
    color: #1d1d1f;
    border: 1px solid #d1d1d6;
    border-radius: 8px;
    padding: 4px;
}

QMenu::item {
    padding: 6px 14px;
    border-radius: 5px;
}

QMenu::item:selected {
    background-color: #f2f2f7;
    color: #1d1d1f;
}

/* Right Content Canvas nestled inside the L-frame with rounded top-left corner */
QFrame#ContentPane {
    background-color: #ffffff;
    border-top: 1px solid #e5e5ea;
    border-left: 1px solid #e5e5ea;
    border-top-left-radius: 10px;
}

QTableWidget {
    background-color: #ffffff;
    border: none;
    gridline-color: transparent;
    selection-background-color: #f5f5f7;
    selection-color: #1d1d1f;
    outline: none;
}

QTableWidget::item {
    padding: 6px 10px;
    border-bottom: 1px solid #f2f2f5;
}

QTableWidget::item:selected {
    background-color: #f7f7fa;
    color: #1d1d1f;
}

QHeaderView::section {
    background-color: transparent;
    color: #8e8e93;
    font-weight: 600;
    font-size: 11px;
    border: none;
    border-bottom: 1px solid #e5e5ea;
    padding: 10px 10px 8px 10px;
    text-align: left;
}

QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 4px 2px 4px 0px;
}

QScrollBar::handle:vertical {
    background: #d1d1d6;
    border-radius: 4px;
    min-height: 28px;
}

QScrollBar::handle:vertical:hover {
    background: #aeaeb2;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

/* Ultra-thin Safari-style Top Progress Bar */
QProgressBar#ThinProgress {
    border: none;
    background-color: transparent;
    max-height: 2px;
    min-height: 2px;
}

QProgressBar#ThinProgress::chunk {
    background-color: #fc4c02;
}

/* Collapsible Minimal Log Drawer */
QFrame#LogDrawer {
    background-color: #fafafa;
    border-top: 1px solid #e5e5ea;
}

QPlainTextEdit#LogBox {
    background-color: #fafafa;
    color: #3a3a3c;
    border: none;
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI", monospace;
    font-size: 11px;
    padding: 4px 12px;
}

/* Quiet 1-line Footer Status Strip */
QFrame#FooterStrip {
    background-color: #ffffff;
    border-top: 1px solid #f0f0f2;
}

QLabel#FooterText {
    color: #8e8e93;
    font-size: 11px;
}
"""
