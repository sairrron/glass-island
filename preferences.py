"""Persist a small, validated set of overlay preferences in the original profile."""
from dataclasses import asdict, dataclass, fields
import json

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QGuiApplication

THEMES = {
    "system": ("Системная", None),
    "dark": ("Тёмная", ("#15171D", "#9CE2CB")),
    "light": ("Светлая", ("#F6F7F9", "#126960")),
    "dusk": ("Сумерки", ("#211E32", "#C1B5FF")),
    "ocean": ("Океан", ("#112633", "#86D8FF")),
    "sand": ("Лён", ("#FCF5EA", "#964523")),
    "custom": ("Своя", None),
}
POSITIONS = ("Сверху слева", "Сверху по центру", "Сверху справа",
             "Снизу слева", "Снизу по центру", "Снизу справа")
VIEWS = {"media": "Плеер", "home": "Часы", "call": "Звонки", "inbox": "События"}
FAVORITES = {"auto": "По активности", "inbox": "События", "media": "Плеер",
             "toggle": "Пуск и пауза", "next": "Следующий трек", "lyrics": "Текст песни"}
GESTURES = {"pin": "Закрепить", "toggle": "Раскрыть / свернуть", "next": "Сменить вид",
            "settings": "Настройки", "inbox": "События"}
LIMITS = {"scale": (80, 130), "position": (0, 5), "margin": (0, 120), "radius": (10, 32),
          "opacity": (85, 100), "speed": (60, 170), "intensity": (0, 100),
          "duration": (2, 30), "delay": (0, 800)}


def store():
    return QSettings("Glass Island", "Appearance")


def valid_color(raw):
    return isinstance(raw, str) and QColor.isValidColorName(raw)


@dataclass(frozen=True, slots=True)
class Options:
    theme: str = "system"
    base: str = "#15171D"
    accent: str = "#9CE2CB"
    scale: int = 100
    position: int = 1
    margin: int = 10
    radius: int = 26
    opacity: int = 97
    speed: int = 100
    intensity: int = 80
    delay: int = 110
    duration: int = 6
    mini: bool = False
    hover: bool = True
    glow: bool = True
    battery: bool = True
    media: bool = True
    power_alerts: bool = True
    tracks: bool = False
    banners: bool = True
    phone: bool = False
    discord: bool = False
    click: str = "pin"
    hold: str = "settings"
    order: tuple = tuple(VIEWS)
    favorite: str = "auto"

    @classmethod
    def load(cls, storage=None):
        db = storage if storage is not None else store()
        legacy = not db.contains("island/v11")
        try:
            raw = json.loads(db.value("options/v1" if legacy else "island/v11", "{}"))
        except (ValueError, TypeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        if legacy:
            raw["phone"] = raw["discord"] = False
            if isinstance(raw.get("hidden"), list):
                raw["media"] = "media" not in raw["hidden"]
                if "inbox" in raw["hidden"]:
                    raw["banners"] = False
            if isinstance(raw.get("pins"), list):
                raw["favorite"] = next((v for v in raw["pins"] if v in ("inbox", "media")), "auto")
            if db.contains("base") and db.contains("accent"):
                raw.update(base=db.value("base"), accent=db.value("accent"), theme="custom")
            try:
                raw["scale"] = int(db.value("scale", 100))
            except (TypeError, ValueError, OverflowError):
                pass
        clean = {}
        if isinstance(raw.get("order"), list):
            keys = (v for v in raw["order"] if isinstance(v, str) and v in VIEWS)
            clean["order"] = tuple(dict.fromkeys((*keys, *VIEWS)))
        for field in fields(cls):
            key = field.name
            value = raw.get(key)
            if type(value) is not type(field.default):
                continue
            if key in LIMITS:
                lo, hi = LIMITS[key]
                clean[key] = max(lo, min(hi, value))
            elif key in ("base", "accent"):
                if valid_color(value):
                    clean[key] = QColor(value).name().upper()
            elif (isinstance(value, bool) or key == "theme" and value in THEMES
                  or key == "favorite" and value in FAVORITES
                  or key in ("click", "hold") and value in GESTURES):
                clean[key] = value
        return cls(**clean)

    def save(self, storage=None):
        db = storage if storage is not None else store()
        db.setValue("island/v11", json.dumps(asdict(self)))
        db.sync()
        return db.status() == QSettings.Status.NoError


def mix(a, b, t):
    return QColor.fromRgbF(*(x + (y-x)*t for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def luminance(color):
    rgb = color.getRgbF()[:3]
    return sum(k*(v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4)
               for k, v in zip((.2126, .7152, .0722), rgb))


def contrast(a, b):
    x, y = sorted((luminance(a), luminance(b)))
    return (y+.05)/(x+.05)


def ink(bg):
    return QColor("#000000" if luminance(bg) > .179 else "#ffffff")


def readable(color, bg, minimum=4.5):
    fg = ink(bg)
    for i in range(21):
        c = mix(color, fg, i/20)
        if contrast(c, bg) >= minimum:
            return c
    return fg


class Palette:
    def __init__(self, options, system_dark=None):
        name = options.theme
        if name == "system":
            if system_dark is None:
                hints = QGuiApplication.styleHints()
                scheme = hints.colorScheme()
                system_dark = (scheme == Qt.ColorScheme.Dark or
                               scheme == Qt.ColorScheme.Unknown and
                               QGuiApplication.palette().window().color().lightness() < 128)
            name = "dark" if system_dark else "light"
        base, accent = THEMES[name][1] or (options.base, options.accent)
        self.bg = QColor(base)
        fg = ink(self.bg)
        self.dark = fg.lightness() > 128
        self.fg = readable(QColor("#F6F8FD" if self.dark else "#171A21"), self.bg, 7.)
        self.secondary = readable(mix(self.bg, self.fg, .72), self.bg, 5.5)
        self.accent = readable(QColor(accent), self.bg, 5.)
        self.surface = mix(self.bg, self.fg, .075)
        self.edge = mix(self.bg, self.fg, .135)
        self.action_text = ink(self.accent)
        self.opacity = options.opacity
        # Avoid translucent washes on medium greys where contrast is already marginal.
        if contrast(self.fg, self.bg) < 7:
            self.opacity = 100
        self.glow = options.glow and contrast(self.fg, self.bg) >= 7
