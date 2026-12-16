"""桌面提醒：下载失败时发系统托盘通知，并让任务栏闪烁。

不弹模态对话框：下载在后台跑，突然抢焦点或打断输入都不合适。托盘气泡在 Windows
上会进通知中心，任务栏闪烁在窗口最小化时也看得见；点托盘图标可把主窗口拉回前台。
没有系统托盘的环境（比如离屏测试）只闪烁任务栏，不会报错。
"""

from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QStyle, QSystemTrayIcon, QWidget


class TrayNotifier(QObject):
    """按需创建系统托盘图标；第一次提醒后留在托盘里，点它回到主窗口。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tray: QSystemTrayIcon | None = None
        self._window: QWidget | None = None

    def attach(self, window: QWidget | None) -> None:
        self._window = window
        if self._tray is not None and window is not None:
            title = window.windowTitle().strip()
            self._tray.setToolTip(title or "mx_anime_tool")

    @property
    def tray_available(self) -> bool:
        try:
            return bool(QSystemTrayIcon.isSystemTrayAvailable())
        except Exception:  # noqa: BLE001 - 个别平台没有托盘
            return False

    def notify(self, title: str, body: str, *, msecs: int = 10000) -> bool:
        """发一条提醒，返回是否弹出了托盘通知（没托盘时只闪任务栏）。"""
        shown = False
        if self.tray_available:
            try:
                tray = self._ensure_tray()
                tray.show()
                tray.showMessage(title, body, QSystemTrayIcon.MessageIcon.Warning, msecs)
                shown = True
            except Exception:  # noqa: BLE001 - 提醒失败不能影响下载任务本身
                shown = False
        if self._window is not None:
            try:
                QApplication.alert(self._window, 0)  # 任务栏闪烁直到窗口被激活
            except Exception:  # noqa: BLE001
                pass
        return shown

    def _ensure_tray(self) -> QSystemTrayIcon:
        if self._tray is None:
            tray = QSystemTrayIcon(self)
            style = self._window.style() if self._window is not None else QApplication.style()
            tray.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
            if self._window is not None:
                tray.setToolTip(self._window.windowTitle().strip() or "mx_anime_tool")
            else:
                tray.setToolTip("mx_anime_tool")
            tray.activated.connect(self._on_activated)
            self._tray = tray
        return self._tray

    def _on_activated(self, _reason) -> None:
        if self._window is not None:
            self._window.showNormal()
            self._window.raise_()
            self._window.activateWindow()

    def close(self) -> None:
        if self._tray is not None:
            try:
                self._tray.hide()
                self._tray.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            self._tray = None
