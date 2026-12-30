"""Focus-safe overlay with one reversible geometry animation and native buttons."""
from datetime import datetime
from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QPropertyAnimation,
                            QRect, QSignalBlocker, Qt, QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import QCursor, QGuiApplication, QPainter
from PySide6.QtWidgets import QAbstractButton, QWidget

from drawing import CENTER, decode_cover, dot, icon, label, rect, tint
from events import Events
from snapshot import MediaInfo
from platform_windows import reduced_motion
from preferences import Options, Palette
from scene import draw_surface, layer, ramp


class Action(QAbstractButton):
    """Native hit area and accessible name, drawn without Qt stylesheet overhead."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.key = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(lambda: owner.dispatch(self.key))
        self.hide()

    def configure(self, key, symbol, hint, caption, enabled, primary, mark):
        if self.key != key or self.accessibleName() != hint:
            self.setDown(False)
            self.setAccessibleName(hint)
            self.setToolTip(hint)
        self.key = key
        self.symbol = symbol
        self.caption = caption
        self.primary = primary
        self.mark = mark
        self.setEnabled(enabled)
        self.update()

    def paintEvent(self, event):
        ui = self.owner
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(ui.unit, ui.unit)
        w, h = self.width()/ui.unit, self.height()/ui.unit
        t = ui.theme
        p.setOpacity(ramp(ui.progress, .83, .99)*ui.blend*(1 if self.isEnabled() else .3))
        hot = self.underMouse() and self.isEnabled()
        active = self.key == "pin" and ui.pinned
        color = t.action_text if self.primary else t.accent if active or self.mark == "call" else t.fg
        size = min(w, h)-2
        if self.isDown():
            size -= 4
        if self.primary or hot or self.caption or active:
            bg = t.accent if self.primary else tint(t.accent, .16) if active else tint(
                t.fg, .16 if self.isDown() else .105 if hot else .056)
            width = size if not self.caption else w-2
            rect(p, (w-width)/2, (h-size)/2, width, size, bg, size/2 if not self.caption else 12)
        if self.caption:
            if self.symbol:
                icon(p, self.symbol, 18, h/2, 17, color)
            off = 26 if self.symbol else 0
            label(p, off, 0, w-off-5, h, self.caption, color, 13, True, CENTER)
        else:
            icon(p, self.symbol, w/2, h/2, (23 if self.primary else 20) - int(self.isDown())*2, color)
        if self.mark:
            dot(p, w-7, 7, 3, t.accent)
        p.end()


class DynamicIsland(QWidget):
    play_pause_clicked = Signal()
    previous_clicked = Signal()
    next_clicked = Signal()
    seek_requested = Signal(float)
    expanded_changed = Signal(bool)
    page_changed = Signal()
    theme_changed = Signal()
    close_requested = Signal()
    settings_requested = Signal()
    lyrics_requested = Signal()

    def __init__(self, parent=None, options=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Glass Island")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.options = options or Options.load()
        self.now = datetime.now()
        self.theme = Palette(self.options)
        self.events = Events(self.options, self)
        self.events.changed.connect(self.refresh)
        self.info = MediaInfo()
        self.art = None
        self.mode = "app"
        self.page = "home"
        self.previous_page = "home"
        self.selected = None
        self.item_index = 0
        self.item_key = None
        self.progress = 0.
        self.blend = 1.
        self._expanded = False
        self.pinned = False
        self.editor_open = False
        self.hiding = False
        self.held = False
        self.press_origin = None
        self.rail_hot = False
        self.drag = None
        self.unit = 1.
        self._screen = None
        self._margin = None
        self._buttons = [Action(self) for _ in range(7)]
        self._slots = []
        self._motion_off = reduced_motion()
        self._open = self._delay(lambda: self._set_expanded(True))
        self._leave = self._delay(self.collapse_outside)
        self._hold = self._delay(self.hold_action)
        self._shape = self._animation(self._morph, QEasingCurve.Type.Linear)
        self._shape.setStartValue(0.)
        self._shape.setEndValue(1.)
        self._shape.finished.connect(self._settled)
        self._width = self._animation(self._resize_base)
        self._base = float(self.compact_width)
        self._fade = self._animation(self._mix)
        self._visibility = QPropertyAnimation(self, b"windowOpacity", self)
        self._visibility.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._visibility.finished.connect(self._finish_visibility)
        self._durations()
        app = QGuiApplication.instance()
        self.watch_screen(app.primaryScreen())
        app.primaryScreenChanged.connect(self.watch_screen)
        app.screenRemoved.connect(self.screen_removed)
        app.styleHints().colorSchemeChanged.connect(self.system_changed)
        app.paletteChanged.connect(self.system_changed)
        self.refresh()

    def _delay(self, handler):
        t = QTimer(self, singleShot=True)
        t.timeout.connect(handler)
        return t

    def _animation(self, handler, easing=QEasingCurve.Type.OutCubic):
        a = QVariantAnimation(self)
        a.setEasingCurve(easing)
        a.valueChanged.connect(handler)
        return a

    def motion_ms(self, ms):
        if self._motion_off or not self.options.intensity:
            return 0
        return round(ms*100/self.options.speed)

    def sync_motion(self):
        flag = reduced_motion()
        if flag != self._motion_off:
            self._motion_off = flag
            self._durations()

    def _durations(self):
        for animation, ms in ((self._shape, 310), (self._width, 245),
                              (self._fade, 170), (self._visibility, 160)):
            duration = self.motion_ms(ms)
            if animation.duration() != duration:
                animation.setDuration(duration)
        if not self.motion_ms(100):
            self._shape.stop()
            self._width.stop()
            self._fade.stop()
            self.blend = 1.
            self.progress = float(self._expanded)
            self._base = float(self.compact_width)
            if self._screen is not None:
                self._geometry()

    def system_changed(self, *_):
        if self.options.theme == "system":
            self.theme = Palette(self.options)
            self.theme_changed.emit()
            self.update()
            for b in self._buttons:
                b.update()

    def preview_options(self, options):
        self.apply_options(options, transient=True)

    def apply_options(self, options, transient=False):
        old = self.options
        self.options = options
        self._margin = None
        if (old.theme, old.base, old.accent, old.glow, old.opacity) != (
                options.theme, options.base, options.accent, options.glow, options.opacity):
            self.theme = Palette(options)
            self.theme_changed.emit()
        self._durations()
        if not transient:
            self.events.configure(options)
        if not options.hover:
            self._open.stop()
        self.refresh()

    def watch_screen(self, screen):
        if screen is None or self._screen == screen:
            return
        if self._screen is not None:
            try:
                self._screen.availableGeometryChanged.disconnect(self._area_changed)
            except (RuntimeError, TypeError):
                pass
        self._screen = screen
        screen.availableGeometryChanged.connect(self._area_changed)
        self._area_changed(screen.availableGeometry())

    def screen_removed(self, screen):
        if screen == self._screen:
            self._screen = None
            self.watch_screen(QGuiApplication.primaryScreen())

    def _area_changed(self, area):
        if not area.isEmpty():
            self.area = QRect(area)
            self._geometry()

    @property
    def power(self):
        return self.events.power if self.options.battery else None

    @property
    def mini(self):
        return self.options.mini and self.mode == "app" and self.page == "home"

    @property
    def compact_height(self):
        return 40 + 6*ramp(self._base, 108., 188.)

    @property
    def compact_width(self):
        if self.page == "home":
            return 108 if self.mini else (201 if self.power else 188)
        if self.page == "call":
            return 326
        return 270 if self.mode == "app" else 304

    @property
    def full_width(self):
        return 364

    def target_rect(self, w, h):
        a = self.area
        m = self._margin if self._margin is not None else self.options.margin
        dx = max(0, min(m, a.width()-w))
        dy = max(0, min(m, a.height()-h))
        side = self.options.position % 3
        x = (a.left()+dx, a.left()+(a.width()-w)//2, a.right()+1-w-dx)[side]
        y = a.top()+dy if self.options.position < 3 else a.bottom()+1-h-dy
        return QRect(x, y, w, h)

    def _geometry(self):
        s = self.unit = min(self.options.scale/100, self.area.width()/390, self.area.height()/158)
        v = self.progress
        w = round((self._base + (self.full_width - self._base)*v)*s)
        h = round((self.compact_height + (158-self.compact_height)*v)*s)
        area = self.target_rect(w, h)
        if self.geometry() != area:
            self.setGeometry(area)
        self._place_buttons()
        self.update()

    def _morph(self, value):
        # Both curves come to rest at their endpoints without overshoot.
        # Reversing uses the same timeline, even after a burst of hover events.
        light = value*value*(3.-2.*value)
        strong = 4*value**3 if value < .5 else 1.-4*(1.-value)**3
        self.progress = light + (strong-light)*self.options.intensity/100
        if self._screen is not None:
            self._geometry()

    def _resize_base(self, value):
        self._base = value
        self._geometry()

    def _mix(self, value):
        self.blend = value
        self.update()
        for b in self._buttons:
            if not b.isHidden():
                b.update()

    def _transition(self):
        if self.isVisible() and self.motion_ms(100):
            self._fade.stop()
            self._fade.setStartValue(1.-self.options.intensity*.007)
            self._fade.setEndValue(1.)
            self._fade.start()

    @property
    def has_media(self):
        return (self.options.media and self.info.available
                and self.info.status not in ("stopped", "closed"))

    def pages(self):
        pages = ["home"]
        if self.has_media:
            pages.append("media")
        if self.events.calls:
            pages.append("call")
        pages.append("inbox")
        return [key for key in self.options.order if key in pages]

    def current_item(self):
        if self.page == "call":
            calls = self.events.active
            return calls[self.item_index % len(calls)] if calls else None
        if not self._expanded and self.events.banner:
            return self.events.banner
        items = self.events.items
        return next((n for n in items if n.key == self.item_key), items[0] if items else None)

    def primary(self):
        if self.events.calls:
            return "call"
        if self.events.banner:
            return "inbox"
        return next(key for key in self.pages() if key in ("media", "home"))

    def refresh(self):
        if self.selected not in self.pages():
            self.selected = None
        page = self.selected or self.primary()
        if page != self.page:
            self.drag = None
            self.rail_hot = False
            self.unsetCursor()
            self.page = page
            self.page_changed.emit()
            self._transition()
        width = float(self.compact_width)
        if self._width.endValue() != width or not self._width.duration():
            # Qt evaluates new keyframes at the old currentTime, including at
            # the end of a finished animation. Rewind before showing any frame.
            with QSignalBlocker(self._width):
                self._width.stop()
                self._width.setStartValue(self._base)
                self._width.setEndValue(width)
                self._width.setCurrentTime(0)
            if self.isVisible() and self._width.duration() and self._base != width:
                self._width.start()
            else:
                self._base = width
        self._configure_buttons()
        self._geometry()

    def _configure_buttons(self):
        self._slots = []
        mark = "call" if self.events.calls and self.page != "call" else (
            "events" if self.events.items else "")

        def add(offset, key, symbol, hint, width=34, caption="", enabled=True, primary=False, badge=""):
            height = 42 if primary else 34
            button = self._buttons[len(self._slots)]
            button.configure(key, symbol, hint, caption, enabled, primary, badge)
            self._slots.append((offset, width, height))

        def inbox(x):
            if mark == "call":
                add(x, "call", "phone", "Текущий вызов", badge=mark)
            else:
                add(x, "inbox", "bell", "События", badge=mark)

        def pin(x):
            add(x, "pin", "pinned" if self.pinned else "pin",
                "Открепить" if self.pinned else "Оставить раскрытым")

        if self.page == "media":
            m = self.info
            can_toggle = m.can_play_pause or (m.can_pause if m.is_playing else m.can_play)
            add(-147, "home", "clock", "Часы")
            if m.title and m.artist:
                add(-111, "lyrics", "lyrics", "Текст песни · поиск на lrclib.net")
            add(-57, "previous", "prev", "Предыдущий трек", enabled=m.can_previous)
            add(0, "toggle", "pause" if m.is_playing else "play",
                "Пауза" if m.is_playing else "Продолжить", 42, enabled=can_toggle, primary=True)
            add(57, "next", "next", "Следующий трек", enabled=m.can_next)
            inbox(111)
            add(147, "settings", "settings", "Настройки")
        elif self.page == "home":
            m = self.info
            favorite = self.options.favorite
            can_toggle = m.can_play_pause or (m.can_pause if m.is_playing else m.can_play)
            if mark == "call":
                add(-106, "call", "phone", "Текущий вызов", 120, "Вызов", badge=mark)
                if self.has_media:
                    add(-23, "media", "media", "Плеер")
                add(14, "inbox", "bell", "События", badge="events" if self.events.items else "")
            elif not self.has_media or favorite == "inbox":
                n = len(self.events.items)
                add(-106, "inbox", "bell", "События", 120, f"События  {n}" if n else "События")
                if self.has_media:
                    add(14, "media", "media", "Плеер")
            else:
                if favorite == "toggle" and can_toggle:
                    caption = "Пауза" if m.is_playing else "Слушать"
                    add(-106, "toggle", "pause" if m.is_playing else "play", caption, 120, caption)
                elif favorite == "next" and m.can_next:
                    add(-106, "next", "next", "Следующий трек", 120, "Дальше")
                elif favorite == "lyrics" and m.title and m.artist:
                    add(-106, "lyrics", "lyrics", "Поиск на lrclib.net", 120, "Текст")
                else:
                    add(-106, "media", "media", "Плеер", 120, "Плеер")
                if self._buttons[0].key != "media":
                    add(-23, "media", "media", "Плеер")
                inbox(14)
            pin(65)
            add(106, "settings", "settings", "Настройки")
            add(147, "hide", "close", "Скрыть островок")
        elif self.page == "inbox":
            add(-146, "back", "left", "Назад")
            if self.events.items:
                if len(self.events.items) > 1:
                    add(-78, "older", "", "Следующее событие", 78, "Далее")
                    add(7, "clear", "", "Очистить список", 86, "Очистить")
                add(92, "dismiss", "", "Убрать событие", 76, "Убрать")
            if self.events.calls:
                add(148, "call", "phone", "Текущий вызов", badge="call")
            else:
                add(148, "settings", "settings", "Настройки")
        elif self.page == "call":
            add(-147, "home", "clock", "Часы")
            if self.has_media:
                add(-105, "media", "media", "Медиа")
            if len(self.events.calls) > 1:
                add(-18, "cycle-call", "", "Следующий вызов", 104, "Другой вызов")
            inbox(65)
            pin(106)
            add(147, "settings", "settings", "Настройки")

    def _place_buttons(self):
        s = self.unit
        for i, button in enumerate(self._buttons):
            if i >= len(self._slots) or self.progress <= .83:
                button.hide()
                continue
            dx, width, height = self._slots[i]
            # Ease the strip into place inside the available space, keeping
            # even the outer actions completely inside the rounded border.
            cy = min(124, self.height()/s-26)
            span = min(1., (self.width()/s-62)/294)
            left = self.width()/2 + (dx*span-width/2)*s
            if left < 3*s or left+width*s > self.width()-3*s or self.height() < (cy+height/2+3)*s:
                button.hide()
                continue
            button.setGeometry(round(left), round((cy-height/2)*s), round(width*s), round(height*s))
            button.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                                not self._expanded or self.progress < .94)
            button.show()
            button.update()

    def select(self, page):
        if page not in self.pages():
            return
        banner = self.events.banner
        if page == "inbox" and self.page != "inbox":
            self.previous_page = self.page
        self._set_expanded(True)
        self.selected = page
        self.item_index = 0
        if page == "inbox":
            self.item_key = banner.key if banner else None
            self.events.expire()
        self.refresh()

    def cycle(self, direction=1):
        order = self.pages()
        self.select(order[(order.index(self.page)+direction) % len(order)])

    def dispatch(self, key):
        if key in ("home", "media", "call", "inbox"):
            self.select(key)
        elif key == "back":
            self.select(self.previous_page if self.previous_page in self.pages() else "home")
        elif key == "cycle-call":
            self.item_index += 1
            self._transition()
            self.refresh()
        elif key == "older" and self.events.items:
            items = self.events.items
            self.item_key = items[(items.index(self.current_item())+1) % len(items)].key
            self._transition()
            self.refresh()
        elif key == "dismiss" and self.events.items:
            self.events.dismiss(self.current_item().key)
        elif key == "clear":
            self.events.clear()
        elif key == "pin":
            self.pinned = not self.pinned
            self._set_expanded(True)
            self.refresh()
        else:
            signals = {"toggle": self.play_pause_clicked, "previous": self.previous_clicked,
                       "next": self.next_clicked, "lyrics": self.lyrics_requested,
                       "settings": self.settings_requested, "hide": self.close_requested}
            if key in signals:
                signals[key].emit()

    def set_mode(self, mode):
        if mode not in ("app", "desktop"):
            raise ValueError(mode)
        if mode != self.mode:
            self.mode = mode
            self.refresh()

    def set_media_info(self, info):
        previous = self.info
        new_track = ((previous.app_id, previous.title, previous.artist) !=
                     (info.app_id, info.title, info.artist))
        self.info = info
        if new_track or not info.can_seek or not info.duration:
            self.drag = None
        if not info.available or info.status in ("closed", "stopped"):
            self.art = None
        elif (info.thumbnail != previous.thumbnail or
              previous.status in ("closed", "stopped") or not previous.available):
            self.art = decode_cover(info.thumbnail)
        if (not new_track and previous.available == info.available
                and previous.status == info.status and previous.can_play == info.can_play
                and previous.can_pause == info.can_pause and previous.can_play_pause == info.can_play_pause
                and previous.can_next == info.can_next and previous.can_previous == info.can_previous):
            if self.page == "media":
                self.update()
            return
        if new_track and self.page == "media":
            self._transition()
        self.refresh()

    def set_now(self, now):
        if self.now.replace(second=0, microsecond=0) != now.replace(second=0, microsecond=0):
            self.now = now
            if self.page == "home":
                self.update()

    def rail_bounds(self, width):
        margin = 76 if (self.info.duration or 0) >= 3600 else 60
        return margin, width-margin

    def _rail(self, position, clamp=False):
        if not (self.page == "media" and self.info.can_seek and self.info.duration
                and self._expanded and self.progress > .95):
            return None
        x, y = position.x()/self.unit, position.y()/self.unit
        left, right = self.rail_bounds(self.width()/self.unit)
        if not clamp and (abs(y-87) > 10 or x < left-3 or x > right+3):
            return None
        return max(0., min(1., (x-left)/(right-left)))

    def _settled(self):
        if not self._expanded:
            self.selected = self.item_key = None
            self.item_index = 0
            self.refresh()

    def _set_expanded(self, on):
        if on == self._expanded or self.hiding and on:
            return
        self._expanded = on
        if on:
            self.selected = self.page
            if self.page == "inbox" and self.events.banner:
                self.item_key = self.events.banner.key
                self.events.expire()
        else:
            self.pinned = False
            self.drag = None
            self.rail_hot = False
            self.unsetCursor()
        self.expanded_changed.emit(on)
        self._configure_buttons()
        if not self._shape.duration():
            self._morph(float(on))
            self._settled()
            return
        # Changing direction preserves the current time on the very same curve.
        direction = QAbstractAnimation.Direction
        self._shape.setDirection(direction.Forward if on else direction.Backward)
        if self._shape.state() != QAbstractAnimation.State.Running:
            self._shape.start()

    def is_expanded(self):
        return self._expanded

    def collapse_outside(self):
        if (not self.pinned and not self.editor_open and self.drag is None and
                not self.geometry().contains(QCursor.pos())):
            self._set_expanded(False)

    def enterEvent(self, event):
        self._leave.stop()
        if self.options.hover and not self._expanded and not self.hiding:
            self._open.start(self.options.delay)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._open.stop()
        self._leave.start(190)
        self.rail_hot = False
        self.update()
        super().leaveEvent(event)

    def gesture(self, name):
        if name == "toggle":
            self._set_expanded(not self._expanded)
        elif name == "next":
            self.cycle()
        else:
            self.dispatch(name)

    def hold_action(self):
        if self.press_origin is not None:
            self.held = True
            self.gesture(self.options.hold)

    def wheelEvent(self, event):
        y = event.angleDelta().y()
        if y and self.drag is None:
            self._open.stop()
            self.cycle(-1 if y > 0 else 1)
            event.accept()

    def mousePressEvent(self, event):
        self._open.stop()
        if event.button() == Qt.MouseButton.RightButton:
            self.settings_requested.emit()
        elif event.button() == Qt.MouseButton.LeftButton:
            self.drag = self._rail(event.position())
            if self.drag is None:
                self.press_origin = event.globalPosition()
                self.held = False
                self._hold.start(510)
            self.update()

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.drag = self._rail(event.position(), True)
            self.update()
            return
        if self.press_origin is not None and (event.globalPosition()-self.press_origin).manhattanLength() > 10:
            self._hold.stop()
            self.press_origin = None
        hot = self._rail(event.position()) is not None
        if self.rail_hot != hot:
            self.rail_hot = hot
            self.setCursor(Qt.CursorShape.PointingHandCursor if hot else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._hold.stop()
        if self.drag is not None:
            value = self._rail(event.position(), True)
            self.drag = None
            if value is not None:
                self.seek_requested.emit(value)
            self.collapse_outside()
        elif self.press_origin is not None and not self.held and self.rect().contains(event.position().toPoint()):
            self.gesture(self.options.click)
        self.press_origin = None
        self.update()

    def show_island(self, top_margin=None, screen=None):
        self.hiding = False
        self._margin = top_margin
        self.watch_screen(screen or QGuiApplication.primaryScreen())
        self._geometry()
        self._visibility.stop()
        if not self.isVisible():
            self.setWindowOpacity(0. if self._visibility.duration() else 1.)
            self.show()
        self._visibility.setStartValue(self.windowOpacity())
        self._visibility.setEndValue(1.)
        self._visibility.start()

    def dismiss(self):
        self.hiding = True
        self.press_origin = None
        self._open.stop()
        self._hold.stop()
        self._leave.stop()
        self._set_expanded(False)
        self._visibility.stop()
        self._visibility.setStartValue(self.windowOpacity())
        self._visibility.setEndValue(0.)
        self._visibility.start()

    def _finish_visibility(self):
        if self.hiding:
            self.hide()
            self._shape.stop()
            self._morph(0.)
            self._settled()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(self.unit, self.unit)
            w, h = self.width()/self.unit, self.height()/self.unit
            draw_surface(p, w, h, self.progress, self)
            layer(p, self, w, h)
        finally:
            p.end()
