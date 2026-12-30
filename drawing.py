"""Lightweight vector primitives. All coordinates are logical pixels."""
from functools import lru_cache
from math import cos, sin, pi
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (QColor, QFont, QImageReader, QPainter, QPainterPath,
                           QPen, QPixmap)

CENTER = Qt.AlignmentFlag.AlignHCenter
RIGHT = Qt.AlignmentFlag.AlignRight
NO_PEN = Qt.PenStyle.NoPen


def tint(value, alpha):
    c = QColor(value)
    c.setAlphaF(max(0., min(1., alpha)))
    return c


def pen(color, width):
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


@lru_cache(maxsize=24)
def font(size, bold=False):
    f = QFont()
    f.setFamilies(["Segoe UI Variable Text", "Segoe UI"])
    f.setPixelSize(size)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def label(p, x, y, width, height, value, color, size=14, bold=False, align=Qt.AlignmentFlag.AlignLeft):
    if not value or width < 4:
        return
    p.setFont(font(size, bold))
    p.setPen(color)
    # Use logical metrics here. Device pixel ratio and the UI scale are
    # already applied to the painter, including fractional Windows scaling.
    line = " ".join(value.split())
    shown = p.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight, int(width))
    p.drawText(QRectF(x, y, width, height), align | Qt.AlignmentFlag.AlignVCenter, shown)


def rect(p, x, y, w, h, color, r):
    p.setPen(NO_PEN)
    p.setBrush(color)
    p.drawRoundedRect(QRectF(x, y, w, h), r, r)


def dot(p, x, y, radius, color):
    p.setPen(NO_PEN)
    p.setBrush(color)
    p.drawEllipse(QPointF(x, y), radius, radius)


def icon(p, name, x, y, size, color):
    p.save()
    p.translate(x, y)
    p.scale(size/24, size/24)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(pen(color, 1.8))
    def line(x1, y1, x2, y2):
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    if name == "close":
        line(-5, -5, 5, 5)
        line(-5, 5, 5, -5)
    elif name == "settings":
        for v, u in ((-6, -3), (0, 4), (6, -2)):
            line(-9, v, u-2, v)
            line(u+2, v, 9, v)
            p.drawEllipse(QPointF(u, v), 2, 2)
    elif name == "bell":
        path = QPainterPath(QPointF(-8, 5))
        path.cubicTo(-4, 0, -9, -8, 0, -8)
        path.cubicTo(9, -8, 4, 0, 8, 5)
        path.closeSubpath()
        p.drawPath(path)
        line(-1.5, 8.5, 1.5, 8.5)
    elif name in ("pin", "pinned"):
        p.rotate(32 if name == "pin" else 0)
        path = QPainterPath(QPointF(-4, -8))
        for pt in [(4, -8), (3, -6), (3, -2), (6, 2), (-6, 2), (-3, -2), (-3, -6)]:
            path.lineTo(*pt)
        path.closeSubpath()
        if name == "pinned":
            p.fillPath(path, color)
        p.drawPath(path)
        line(0, 2, 0, 9)
    elif name == "clock":
        p.drawEllipse(QPointF(), 9, 9)
        line(0, -5, 0, 0)
        line(0, 0, 4, 2)
    elif name == "lyrics":
        p.drawRoundedRect(QRectF(-9, -8, 18, 16), 4, 4)
        line(-5, -2, 5, -2)
        line(-5, 2, 1, 2)
    elif name in ("media", "playing"):
        for i, h in enumerate((2.5, 6, 9, 4, 6)):
            line(i*4-8, -h, i*4-8, h)
    elif name in ("play", "prev", "next"):
        if name == "prev":
            p.scale(-1, 1)
        if name != "play":
            p.scale(.88, .88)
            p.translate(-2, 0)
            p.setPen(pen(color, 3))
            line(10, -7, 10, 7)
        path = QPainterPath(QPointF(-5, -7))
        path.quadTo(-5, -9, -3, -8)
        path.lineTo(8, -1.5)
        path.quadTo(10, 0, 8, 1.5)
        path.lineTo(-3, 8)
        path.quadTo(-5, 9, -5, 7)
        path.closeSubpath()
        p.fillPath(path, color)
    elif name == "pause":
        for cx in (-4, 4):
            rect(p, cx-2.1, -8, 4.2, 16, color, 1.6)
    elif name in ("left", "right"):
        if name == "right":
            p.scale(-1, 1)
        line(3, -6, -3, 0)
        line(-3, 0, 3, 6)
    elif name == "phone":
        path = QPainterPath(QPointF(-9, -8))
        path.quadTo(-11, 0, 1, 8)
        path.quadTo(9, 12, 9, 5)
        path.lineTo(4, 2)
        path.lineTo(1, 4)
        path.quadTo(-3, 2, -4, -1)
        path.lineTo(-2, -4)
        path.lineTo(-5, -9)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "battery":
        p.drawRoundedRect(QRectF(-10, -5.5, 18, 11), 2.5, 2.5)
        line(11, -1, 11, 1)
        rect(p, -7.5, -3, 7, 6, color, 1)
    elif name == "bolt":
        path = QPainterPath(QPointF(2, -10))
        for pt in [(-6, 1), (0, 1), (-2, 10), (6, -1), (0, -1)]:
            path.lineTo(*pt)
        path.closeSubpath()
        p.fillPath(path, color)
    p.restore()


def dial(p, x, y, size, clock, theme):
    p.save()
    p.translate(x, y)
    p.scale(size/56, size/56)
    dot(p, 0, 0, 27, tint(theme.accent, .10))
    for k in range(12):
        dot(p, 22*sin(k*pi/6), -22*cos(k*pi/6), 1.3 if k%3 == 0 else .7,
            tint(theme.accent, 1. if k%3 == 0 else .75))
    for deg, length, color in ((clock.hour*30 + clock.minute/2, 11, theme.fg),
                               (clock.minute*6, 16, theme.accent)):
        angle = deg*pi/180
        p.setPen(pen(color, 2.8))
        p.drawLine(QPointF(0, 0), QPointF(length*sin(angle), -length*cos(angle)))
    dot(p, 0, 0, 2, theme.accent)
    p.restore()


def decode_cover(data):
    """Bound allocation even if a small, compressed thumbnail describes a huge image."""
    if not data:
        return None
    buffer = QBuffer()
    buffer.setData(data)
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        return None
    reader = QImageReader(buffer)
    size = reader.size()
    if not size.isValid() or size.isEmpty() or size.width()*size.height() > 16_777_216:
        return None
    if max(size.width(), size.height()) > 192:
        reader.setScaledSize(size.scaled(QSize(192, 192), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    return None if image.isNull() else QPixmap.fromImage(image)


def cover(p, x, y, size, pixmap, theme):
    r = min(13., size * .29)
    bounds = QRectF(x, y, size, size)
    if pixmap is None or pixmap.isNull():
        rect(p, x, y, size, size, tint(theme.accent, .13), r)
        icon(p, "media", x+size/2, y+size/2, size*.58, theme.accent)
        return
    side = min(pixmap.width(), pixmap.height())
    crop = QRectF((pixmap.width()-side)/2, (pixmap.height()-side)/2, side, side)
    p.save()
    path = QPainterPath()
    path.addRoundedRect(bounds, r, r)
    p.setClipPath(path, Qt.ClipOperation.IntersectClip)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawPixmap(bounds, pixmap, crop)
    p.restore()
