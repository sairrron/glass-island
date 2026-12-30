"""Application and tray glyph, also rendered to ICO by the build."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap


def app_icon():
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        canvas = QPixmap(size, size)
        canvas.fill(Qt.GlobalColor.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size / 64, size / 64)
        g = QLinearGradient(8, 6, 48, 56)
        g.setColorAt(0, QColor("#34545c"))
        g.setColorAt(1, QColor("#11152a"))
        p.setPen(QPen(QColor("#8198ab"), 1.5))
        p.setBrush(g)
        p.drawRoundedRect(QRectF(2, 2, 60, 60), 17, 17)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#94efd6"))
        p.drawRoundedRect(QRectF(9, 20, 46, 24), 12, 12)
        p.setBrush(QColor("#192b39"))
        p.drawEllipse(QRectF(15, 26, 12, 12))
        for x, height in ((33, 6), (38, 14), (43, 9)):
            p.drawRoundedRect(QRectF(x, 32-height/2, 3, height), 1.5, 1.5)
        p.end()
        icon.addPixmap(canvas)
    return icon


if __name__ == "__main__":
    import sys
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    if not app_icon().pixmap(256, 256).save(sys.argv[1], "ICO"):
        raise RuntimeError("Cannot write icon")
