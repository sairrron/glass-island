"""Drawing the two presentations of the same state, without a tree of labels."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QLinearGradient, QPainterPath, QPen, QColor, QRadialGradient

from drawing import CENTER, RIGHT, cover, dial, dot, font, icon, label, pen, rect, tint

WEEKDAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
SHORT_DAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
SHORT_MONTHS = "янв фев мар апр мая июн июл авг сен окт ноя дек".split()


def ramp(x, start, end):
    v = max(0., min(1., (x-start)/(end-start)))
    return v*v*(3.-2.*v)


def stamp(seconds):
    m, s = divmod(max(0, int(seconds)), 60)
    h, m = divmod(m, 60)
    return (f"{h}:" if h else "") + f"{m:02d}:{s:02d}"


def draw_surface(p, w, h, progress, ui):
    theme = ui.theme
    box = QRectF(3, 2, w-6, h-6)
    r = min(box.height()/2, ui.options.radius*(1-.12*progress))
    path = QPainterPath()
    path.addRoundedRect(box, r, r)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for width, a in ((5., 10), (3., 14), (1., 18)):
        p.setPen(QPen(QColor(0, 0, 0, a), width))
        p.drawPath(path.translated(0, 1.4))
    p.fillPath(path, tint(theme.bg, theme.opacity / 100))
    if theme.glow:
        wash = QRadialGradient(QPointF(24, -10), w*.7)
        wash.setColorAt(0., tint(theme.accent, .10 if theme.dark else .07))
        wash.setColorAt(1., tint(theme.accent, 0))
        p.fillPath(path, wash)
    edge = QLinearGradient(box.topLeft(), box.bottomRight())
    edge.setColorAt(0, tint(theme.fg, .26 if ui.underMouse() else .18))
    edge.setColorAt(1, tint(theme.fg, .08))
    p.setPen(QPen(edge, 1.))
    p.drawPath(path)
    p.setClipPath(path)


def power(p, x, y, reading, theme):
    level, plugged = reading
    shade = theme.accent if plugged or level > 20 else (QColor("#FFBA89") if theme.dark else QColor("#933409"))
    p.setPen(pen(shade, 1.25))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(x-22, y-5.5, 19, 11), 3, 3)
    p.drawLine(QPointF(x-.7, y-1.3), QPointF(x-.7, y+1.3))
    if level:
        rect(p, x-20, y-3.5, max(1., 15*level/100), 7, shade, 1.5)
    offset = 26
    if plugged:
        icon(p, "bolt", x-31, y, 14, shade)
        offset = 39
    label(p, x-offset-47, y-11, 45, 22, f"{level}%", theme.fg, 13, True, RIGHT)



def scaled_label(p, x, cy, width, value, color, base, target):
    """Scale a constant font outline around its baseline during a morph."""
    p.save()
    s = target/base
    p.translate(x, cy)
    p.scale(s, s)
    label(p, 0, -base*.76, width/s, base*1.52, value, color, base, True)
    p.restore()


def home(p, w, ui, v, cy):
    t = ui.theme
    now = ui.now
    dial(p, 25 + 29*v, cy + (53-cy)*v, 18 + 40*v, now, t)
    scaled_label(p, 40 + 57*v, cy+(38-cy)*v, 64 + 69*v, now.strftime("%H:%M"),
                 t.fg, 34, 16 + 18*v)
    if v < .38 and not ui.mini:
        p.setOpacity(ui.blend*(1-ramp(v, 0., .38))*ramp(w, 163, 188))
        if ui.power:
            if w >= 190:
                power(p, w-18, cy, ui.power, t)
        else:
            date = f"{SHORT_DAYS[now.weekday()]}, {now.day} {SHORT_MONTHS[now.month-1]}"
            label(p, 96+88*v, cy-11, w-114-88*v, 22, date, t.secondary, 13, False, RIGHT)
    if v > .48:
        p.setOpacity(ui.blend*ramp(v, .48, .87))
        date = f"{WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month-1]}"
        label(p, 99, 60-6*(1-v), w-113, 24, date, t.secondary, 14)
        if ui.power and w >= 308:
            power(p, w-24, 38, ui.power, t)


def media(p, w, ui, v, cy):
    t, info = ui.theme, ui.info
    progress = info.progress_at()
    cover(p, 10+11*v, cy-14+9*v, 28+28*v, ui.art, t)
    left = 48+43*v
    right = 46-24*v
    y = cy if progress is None else cy-2
    scaled_label(p, left, y+(32-y)*v, w-left-right, info.title or "Без названия",
                 t.fg, 17, 14+3*v)
    if v < .44:
        p.setOpacity(ui.blend*(1-ramp(v, .03, .44)))
        if progress is not None:
            x = left+1
            length = max(1, w-left-48)
            rect(p, x, cy+10+8*v, length, 2, t.edge, 1)
            if progress > 0:
                rect(p, x, cy+10+8*v, max(2, progress*length), 2, t.accent, 1)
        icon(p, "playing" if info.is_playing else "pause", w-26, cy, 17, t.accent)
    if v > .36:
        p.setOpacity(ui.blend*ramp(v, .36, .75))
        label(p, left, 44-6*(1-v), w-left-22, 24, info.artist or "Исполнитель неизвестен",
              t.secondary, 14)


def notification(p, w, ui, v, cy):
    t = ui.theme
    item = ui.current_item()
    call = ui.page == "call"
    symbol = "phone" if call else item.icon if item else "bell"
    x, y, size = 10+11*v, cy-14+11*v, 28+10*v
    rect(p, x, y, size, size, tint(t.accent, .13), 12+3*v)
    icon(p, symbol, x+size/2, y+size/2, 17+4*v, t.accent)
    if call:
        title, detail = (item.source, item.status) if item else ("Вызов завершён", "")
        suffix = "Вызов" if not item or item.incoming else "Связь"
    else:
        title = item.title if item else "Событий пока нет"
        detail = item.description if item else "Новые уведомления появятся здесь"
        suffix = item.stamp if item else "События"
    left = 48+24*v
    if call and v < .5:
        p.setOpacity(ui.blend*(1-ramp(v, 0., .5))*ramp(w, 205, 291))
        label(p, 136, cy-11, w-155, 22, detail, t.accent, 13, False, RIGHT)
    p.setOpacity(ui.blend)
    short = "Телефон" if title == "Телефон Windows" and v < .48 else title
    scaled_label(p, left, cy+(43-cy)*v, w-left-22, short, t.fg, 17, 14+3*v)
    if v > .5:
        p.setOpacity(ui.blend*ramp(v, .5, .82))
        label(p, 72, 11, w-98, 21, suffix, t.accent, 12, True)
        p.setFont(font(14))
        if p.fontMetrics().horizontalAdvance(detail) <= w-44:
            label(p, 22, 63, w-44, 22, detail, t.secondary, 14)
        else:
            p.setFont(font(13))
            p.setPen(t.secondary)
            p.drawText(QRectF(22, 56, w-44, 36),
                       Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignVCenter, detail)

def timeline(p, w, ui):
    progress = ui.info.progress_at()
    if progress is None:
        return
    t = ui.theme
    if ui.drag is not None:
        progress = ui.drag
    seconds = ui.info.duration*progress
    left, right = ui.rail_bounds(w)
    label(p, 14, 77, left-20, 20, stamp(seconds), t.secondary, 12, False, CENTER)
    label(p, right+6, 77, w-right-20, 20, stamp(ui.info.duration), t.secondary, 12, False, CENTER)
    hot = ui.rail_hot or ui.drag is not None
    h = 4 if hot else 3
    rect(p, left, 87-h/2, right-left, h, t.edge, h/2)
    end = left + (right-left)*progress
    if progress:
        rect(p, left, 87-h/2, max(h, end-left), h, t.accent, h/2)
    if ui.info.can_seek and hot:
        dot(p, end, 87, 5 if ui.drag is not None else 4, t.accent)


def layer(p, ui, w, h):
    v = ui.progress
    p.save()
    p.setOpacity(ui.blend)
    cy = ui.compact_height/2-1
    render = home if ui.page == "home" else media if ui.page == "media" else notification
    render(p, w, ui, v, cy)
    if v > .65:
        p.setOpacity(ramp(v, .65, .88)*ui.blend)
        if ui.page == "media":
            timeline(p, w, ui)
        else:
            p.setPen(QPen(tint(ui.theme.fg, .10), 1))
            p.drawLine(QPointF(22, 94), QPointF(w-22, 94))
    p.restore()
