import pyautogui
pyautogui.FAILSAFE = False
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout


def screenshot_and_show(region=None, title="Screenshot Preview"):
    """
    Take a screenshot (optionally of a region), display it in a modal window, and wait for user to click OK.
    region: (left, top, width, height) or None for full screen
    """
    screenshot = pyautogui.screenshot(region=region)
    dialog = QDialog()
    dialog.setWindowTitle(title)
    dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(10, 10, 10, 10)
    rgb = screenshot.convert("RGB")
    image = QImage(
        rgb.tobytes(), rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888
    ).copy()
    panel = QLabel()
    panel.setPixmap(QPixmap.fromImage(image))
    layout.addWidget(panel)
    ok_btn = QPushButton("OK")
    ok_btn.clicked.connect(dialog.accept)
    layout.addWidget(ok_btn, alignment=Qt.AlignmentFlag.AlignCenter)
    dialog.exec()  # Modal: wait until closed
    return screenshot
