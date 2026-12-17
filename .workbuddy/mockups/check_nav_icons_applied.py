"""离屏截图核对：真实主窗口导航轨里的动漫管理(A) / 动漫仓库(D) 新图标。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QRect, Qt, QTimer
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from minxi.gui import theme  # noqa: E402
from minxi.gui.main_window import MainWindow  # noqa: E402

OUT = Path(__file__).resolve().parent


def pump(ms: int = 180) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def grab_rail(window, name: str) -> None:
    rail = window.rail
    img = rail.grab().toImage()
    # 放大 2 倍方便核对
    img.scaled(img.width() * 2, img.height() * 2, Qt.AspectRatioMode.KeepAspectRatio,
               Qt.TransformationMode.SmoothTransformation).save(str(OUT / name))
    print("saved", name, img.width(), "x", img.height())


def main() -> None:
    app = QApplication(sys.argv)
    theme.apply_theme(app, "dark")
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    window.resize(1360, 900)
    window.show()
    pump(240)

    window._on_tool("library")
    pump(220)
    grab_rail(window, "nav_applied_library_dark.png")
    window.grab().save(str(OUT / "nav_applied_library_window_dark.png"))

    window._on_tool("warehouse")
    pump(220)
    grab_rail(window, "nav_applied_warehouse_dark.png")

    theme.apply_theme(app, "light")
    window._refresh_theme_all()
    pump(220)
    window._on_tool("library")
    pump(200)
    grab_rail(window, "nav_applied_library_light.png")
    window._on_tool("warehouse")
    pump(200)
    grab_rail(window, "nav_applied_warehouse_light.png")


if __name__ == "__main__":
    main()
