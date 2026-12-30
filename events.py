"""State shared by compact banners, the call view and the local inbox."""
from dataclasses import dataclass
from datetime import datetime
from PySide6.QtCore import QObject, QTimer, Signal


@dataclass(frozen=True, slots=True)
class Notice:
    key: str
    title: str
    description: str
    stamp: str
    priority: int
    icon: str


@dataclass(frozen=True, slots=True)
class Call:
    source: str
    status: str
    incoming: bool = False


class Events(QObject):
    changed = Signal()

    def __init__(self, options, parent=None):
        super().__init__(parent)
        self.options = options
        self.power = None
        self.calls = {}
        self.items = []
        self.banner = None
        self._expiry = QTimer(self, singleShot=True)
        self._expiry.timeout.connect(self.expire)

    def configure(self, options):
        self.options = options
        if not options.banners:
            self.expire()
        elif self.banner:
            self._expiry.start(options.duration * 1000)
        if not options.power_alerts:
            self.dismiss("power")
        if not options.tracks or not options.media:
            self.dismiss("track")

    def post(self, key, title, description="", priority=0, icon="bell"):
        item = Notice(key, title[:180], description[:250], datetime.now().strftime("%H:%M"),
                      priority, icon)
        self.items = [item] + [n for n in self.items if n.key != key][:7]
        if self.options.banners and (not self.banner or self.banner.key == key
                                     or self.banner.priority <= priority):
            self.banner = item
            self._expiry.start(self.options.duration * 1000)
        self.changed.emit()

    def expire(self):
        self._expiry.stop()
        if self.banner:
            self.banner = None
            self.changed.emit()

    def dismiss(self, key):
        previous = len(self.items)
        self.items = [n for n in self.items if n.key != key]
        if self.banner and self.banner.key == key:
            self.expire()
        elif previous != len(self.items):
            self.changed.emit()

    def clear(self):
        self.items.clear()
        self.banner = None
        self._expiry.stop()
        self.changed.emit()

    def set_power(self, reading):
        old = self.power
        if reading == old:
            return
        self.power = reading
        if reading is None:
            self.dismiss("power")
        elif self.options.power_alerts:
            percent, plugged = reading
            if (not plugged and percent <= 20 and
                    (not old or old[1] or old[0] > 20 or old[0] > 10 >= percent)):
                self.post("power", f"Осталось {percent} %", "Подключите питание", 2, "battery")
                return
            if old and old[1] != plugged:
                self.post("power", "Питание подключено" if plugged else "От батареи",
                          f"Заряд {percent} %", 0, "battery")
                return
        self.changed.emit()

    @property
    def active(self):
        return sorted(self.calls.values(), key=lambda c: not c.incoming)

    def call(self, key, value, ended=False):
        old = self.calls.get(key)
        if old == value:
            return
        if value is None:
            self.calls.pop(key, None)
            if old and ended:
                self.post("call-" + key.split("/")[0], old.source,
                          "Выход из голосового канала" if key == "discord" else "Вызов завершён",
                          1, "phone")
                return
        else:
            self.calls[key] = value
            self.dismiss("call-" + key.split("/")[0])
        self.changed.emit()

    def forget_source(self, source):
        for key in list(self.calls):
            if key.split("/")[0] == source:
                self.call(key, None)
