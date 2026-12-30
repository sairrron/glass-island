"""Standalone lyrics panel for the Dynamic Island (Windows, PySide6 + stdlib).

Public API
----------
Data / parsing (no Qt, no network):
    parse_lrc(text) -> list[LyricLine]          LRC timestamps -> sorted lines
    LyricLine(time, text)
    TrackInfo(artist, title, album="", duration=None)
    LyricsStatus, LyricsResult
    fetch_lyrics(artist, title, album="", duration=None, timeout=8.0) -> LyricsResult
        Blocking HTTP request to the public lrclib.net API (stdlib urllib).
        Never raises: every failure is mapped to a LyricsStatus.
    status_message(status, detail="") -> str    Russian UI text
    compute_panel_geometry(anchor, size, screen, gap=10) -> QRect
        Right of the island; falls back to the left, then below; clamped to screen.

Widget:
    LyricsPanel(QWidget)
        open_for(track, anchor=None, screen=None)  show panel; ONLY here a request may start
        close_panel()                               hide, invalidates pending requests
        set_track(track | None)                     change track (no network while closed)
        update_position(seconds)                    feed playback position; smooth line change
        is_open, current_index, current_text, result, status_text

Network is performed only while the panel is open, in a daemon worker thread.
Results are delivered to the GUI thread through a Qt signal and are dropped if the
panel was closed or the track changed in the meantime (token check).

Run `python -m unittest discover -s tests -p test_lyrics.py` for the tests.
"""

from __future__ import annotations

import bisect
import json
import math
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import (QEvent, QObject, QPropertyAnimation, QRect, QSize, Qt,
                            Signal)
from PySide6.QtGui import QColor, QGuiApplication, QTextCursor, QTextFormat
from PySide6.QtWidgets import (QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QPlainTextEdit, QPushButton, QTextEdit, QVBoxLayout,
                               QWidget)

API_BASE = "https://lrclib.net/api"
USER_AGENT = "DynamicIsland-Lyrics/1.0 (standalone; https://lrclib.net)"
DEFAULT_TIMEOUT = 8.0
MAX_RESPONSE_BYTES = 1_000_000


# ---------------------------------------------------------------------------
# LRC parsing
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LyricLine:
    time: float
    text: str


_TIMESTAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE)


def parse_lrc(text: Optional[str]) -> List[LyricLine]:
    """Parse LRC text into time-sorted lines.

    Supports [mm:ss], [mm:ss.x], [mm:ss.xx], [mm:ss.xxx], several timestamps per
    line ([00:01.00][00:20.00]text) and the [offset:ms] tag. Metadata tags
    ([ar:..], [ti:..]) and lines without timestamps are ignored.
    """
    if not text:
        return []
    offset = 0.0
    entries: List[LyricLine] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m_offset = _OFFSET.match(line)
        if m_offset:
            offset = int(m_offset.group(1)) / 1000.0
            continue
        stamps = list(_TIMESTAMP.finditer(line))
        if not stamps:
            continue
        content = line[stamps[-1].end():].strip()
        for m in stamps:
            minutes, seconds, fraction = m.groups()
            value = int(minutes) * 60 + int(seconds)
            if fraction:
                value += int(fraction) / (10 ** len(fraction))
            entries.append(LyricLine(max(0.0, value + offset), content))
    entries.sort(key=lambda entry: entry.time)  # stable: keeps original order on ties
    return entries


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TrackInfo:
    artist: str
    title: str
    album: str = ""
    duration: Optional[float] = None


class LyricsStatus(Enum):
    OK = "ok"
    NOT_FOUND = "not_found"
    NO_TRACK = "no_track"
    TIMEOUT = "timeout"
    NETWORK = "network"
    UNAUTHORIZED = "unauthorized"
    HTTP = "http"
    BAD_RESPONSE = "bad_response"
    ERROR = "error"
    LOADING = "loading"


@dataclass(frozen=True)
class LyricsResult:
    status: LyricsStatus
    synced: Tuple[LyricLine, ...] = ()
    plain: str = ""
    detail: str = ""

    @property
    def has_synced(self) -> bool:
        return bool(self.synced)


_MESSAGES = {
    LyricsStatus.LOADING: "Ищем текст песни…",
    LyricsStatus.NOT_FOUND: "Текст песни не найден",
    LyricsStatus.NO_TRACK: "Нет данных о треке",
    LyricsStatus.TIMEOUT: "Сервис не ответил вовремя",
    LyricsStatus.NETWORK: "Нет соединения с lrclib.net",
    LyricsStatus.UNAUTHORIZED: "Сервис отказал в доступе (401/403)",
    LyricsStatus.HTTP: "Ошибка сервиса",
    LyricsStatus.BAD_RESPONSE: "Некорректный ответ сервиса",
    LyricsStatus.ERROR: "Внутренняя ошибка загрузки текста",
    LyricsStatus.OK: "",
}


def status_message(status: LyricsStatus, detail: str = "") -> str:
    """Russian user-facing text for a status (detail is appended when useful)."""
    base = _MESSAGES.get(status, "Ошибка")
    if detail and status in (LyricsStatus.HTTP, LyricsStatus.NOT_FOUND):
        return f"{base}: {detail}"
    return base


# ---------------------------------------------------------------------------
# Network (lrclib.net public API, no authorization)
# ---------------------------------------------------------------------------

class _Failure(Exception):
    def __init__(self, status: LyricsStatus, detail: str = "") -> None:
        super().__init__(detail or status.value)
        self.status = status
        self.detail = detail


def _http_failure(code: int) -> _Failure:
    if code == 404:
        return _Failure(LyricsStatus.NOT_FOUND)
    if code in (401, 403):
        return _Failure(LyricsStatus.UNAUTHORIZED, f"HTTP {code}")
    return _Failure(LyricsStatus.HTTP, f"HTTP {code}")


def _request_json(path: str, params: dict, timeout: float):
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    url = f"{API_BASE}/{path}?{query}"
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise _http_failure(exc.code) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise _Failure(LyricsStatus.TIMEOUT) from None
        raise _Failure(LyricsStatus.NETWORK, str(exc.reason)) from None
    except (socket.timeout, TimeoutError):
        raise _Failure(LyricsStatus.TIMEOUT) from None
    except OSError as exc:
        raise _Failure(LyricsStatus.NETWORK, str(exc)) from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise _Failure(LyricsStatus.BAD_RESPONSE, "слишком большой ответ")
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise _Failure(LyricsStatus.BAD_RESPONSE, "не JSON") from None


def _extract_texts(item: dict) -> Optional[Tuple[str, str]]:
    if item.get("instrumental"):
        return None
    synced = item.get("syncedLyrics") or ""
    plain = item.get("plainLyrics") or ""
    if not isinstance(synced, str) or not isinstance(plain, str):
        raise _Failure(LyricsStatus.BAD_RESPONSE, "неверные поля")
    if not synced.strip() and not plain.strip():
        return None
    return synced, plain


def _build_result(synced_text: str, plain_text: str) -> LyricsResult:
    lines = parse_lrc(synced_text)
    if not lines:
        # "syncedLyrics" without timestamps: treat as plain text.
        plain = plain_text.strip() or synced_text.strip()
        return LyricsResult(LyricsStatus.OK, plain=plain)
    plain = plain_text.strip() or "\n".join(line.text for line in lines)
    return LyricsResult(LyricsStatus.OK, synced=tuple(lines), plain=plain)


def fetch_lyrics(artist: str, title: str, album: str = "",
                 duration: Optional[float] = None,
                 timeout: float = DEFAULT_TIMEOUT) -> LyricsResult:
    """Blocking lookup on lrclib.net. Call it from a worker thread, never the GUI.

    Tries /api/get (exact match, 404 -> not found) and then /api/search as a fallback.
    The timeout applies to each HTTP request separately, so the worst case is 2x.
    Never raises.
    """
    artist = (artist or "").strip()
    title = (title or "").strip()
    if not title or not artist:
        return LyricsResult(LyricsStatus.NO_TRACK)
    try:
        timeout = float(timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = DEFAULT_TIMEOUT
        params = {
            "track_name": title,
            "artist_name": artist,
            "album_name": (album or "").strip(),
            "duration": int(round(duration)) if duration and 1 <= duration <= 3600 else None,
        }
        found: Optional[Tuple[str, str]] = None
        try:
            data = _request_json("get", params, timeout)
            if not isinstance(data, dict):
                raise _Failure(LyricsStatus.BAD_RESPONSE, "ожидался объект")
            found = _extract_texts(data)
        except _Failure as failure:
            if failure.status is not LyricsStatus.NOT_FOUND:
                return LyricsResult(failure.status, detail=failure.detail)

        if found is None:
            try:
                items = _request_json("search", {"track_name": title, "artist_name": artist},
                                      timeout)
            except _Failure as failure:
                if failure.status is LyricsStatus.NOT_FOUND:
                    return LyricsResult(LyricsStatus.NOT_FOUND)
                return LyricsResult(failure.status, detail=failure.detail)
            if not isinstance(items, list):
                return LyricsResult(LyricsStatus.BAD_RESPONSE, detail="ожидался список")
            for item in items:
                if isinstance(item, dict):
                    found = _extract_texts(item)
                    if found is not None:
                        break
            if found is None:
                return LyricsResult(LyricsStatus.NOT_FOUND)
        return _build_result(*found)
    except _Failure as failure:
        return LyricsResult(failure.status, detail=failure.detail)
    except Exception as exc:  # never let a worker thread die silently
        return LyricsResult(LyricsStatus.ERROR, detail=type(exc).__name__)


# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------

def compute_panel_geometry(anchor: QRect, size: QSize, screen: QRect, gap: int = 10) -> QRect:
    """Right of the anchor (island); else left of it; else below. Kept inside screen."""
    w = min(size.width(), screen.width())
    h = min(size.height(), screen.height())
    max_x = screen.right() - w + 1
    max_y = screen.bottom() - h + 1

    def clamp(value: int, low: int, high: int) -> int:
        return max(low, min(value, high))

    y = clamp(anchor.top(), screen.top(), max_y)
    right_x = anchor.right() + gap + 1
    if right_x + w - 1 <= screen.right():
        return QRect(right_x, y, w, h)
    left_x = anchor.left() - gap - w
    if left_x >= screen.left():
        return QRect(left_x, y, w, h)
    below_y = clamp(anchor.bottom() + gap + 1, screen.top(), max_y)
    return QRect(clamp(anchor.left(), screen.left(), max_x), below_y, w, h)


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

class LyricsQueue(QObject):
    """One active request, one replaceable pending track, even across panel reopenings."""
    ready = Signal(object)
    _finished = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._busy = False
        self._next = None
        self._finished.connect(self._deliver)

    def request(self, token, track, fetcher, timeout):
        if self._busy:
            self._next = (token, track, fetcher, timeout)
            return
        self._busy = True

        def run():
            try:
                result = fetcher(track, timeout)
            except Exception as exc:
                result = LyricsResult(LyricsStatus.ERROR, detail=type(exc).__name__)
            try:
                self._finished.emit((token, track, result))
            except RuntimeError:
                pass  # Qt has already disposed of the queue.

        threading.Thread(target=run, name="lyrics-fetch", daemon=True).start()

    def cancel(self, token):
        if self._next and self._next[0] is token:
            self._next = None

    def _deliver(self, payload):
        self._busy = False
        pending, self._next = self._next, None
        if pending:
            self.request(*pending)
        self.ready.emit(payload)


_STYLE = """
#lyricsPanel { background-color: rgba(22, 22, 26, 238); border-radius: 14px; }
#lyricsPanel QLabel { color: #f2f2f2; background: transparent; }
#lyricsTitle { font-weight: 600; font-size: 13px; }
#lyricsStatus { color: #9a9aa3; font-size: 11px; }
#lyricsCurrent { font-size: 16px; font-weight: 600; padding: 4px 2px; }
#lyricsPanel QPlainTextEdit { background: transparent; border: none; color: #d6d6dc;
    font-size: 12px; selection-background-color: #3a3a46; }
#lyricsPanel QPushButton { color: #f2f2f2; background: transparent; border: none;
    font-size: 13px; padding: 2px 6px; }
#lyricsPanel QPushButton:hover { background: rgba(255,255,255,30); border-radius: 6px; }
"""

_HIGHLIGHT = QColor(255, 255, 255, 28)


class LyricsPanel(QWidget):
    """Frameless, non-activating lyrics window placed next to the island."""

    closed = Signal()

    def __init__(self, parent: Optional[QWidget] = None,
                 fetcher: Optional[Callable[[TrackInfo, float], LyricsResult]] = None,
                 timeout: float = DEFAULT_TIMEOUT, width: int = 320, height: int = 420,
                 queue: Optional[LyricsQueue] = None) -> None:
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("lyricsPanel")
        self.setStyleSheet(_STYLE)
        self.resize(width, height)

        self._fetcher = fetcher or (
            lambda track, t: fetch_lyrics(track.artist, track.title, track.album,
                                          track.duration, t))
        self._timeout = timeout
        self._queue = queue if queue is not None else LyricsQueue(self)
        self._queue.ready.connect(self._on_done)

        self._open = False
        self._track: Optional[TrackInfo] = None
        self._token = None
        self._loaded_track: Optional[TrackInfo] = None
        self._loaded_result: Optional[LyricsResult] = None  # OK / NOT_FOUND only
        self._result: Optional[LyricsResult] = None
        self._lines: Tuple[LyricLine, ...] = ()
        self._times: List[float] = []
        self._index = -1
        self._position = 0.0

        self._build_ui()
        self._fade = QPropertyAnimation(self._opacity, b"opacity", self)
        self._fade.setDuration(220)
        self._fade.setStartValue(0.25)
        self._fade.setEndValue(1.0)

        self._set_status(status_message(LyricsStatus.NO_TRACK))
        self._clear_view()

    # ----- UI construction ------------------------------------------------
    def _build_ui(self) -> None:
        self._title = QLabel("", self)
        self._title.setObjectName("lyricsTitle")
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setWordWrap(False)
        self._status = QLabel("", self)
        self._status.setObjectName("lyricsStatus")
        self._status.setWordWrap(True)
        self._privacy = QLabel("Для поиска lrclib.net получает название, исполнителя, альбом и длительность.", self)
        self._privacy.setObjectName("lyricsStatus")
        self._privacy.setWordWrap(True)
        self._current = QLabel("", self)
        self._current.setObjectName("lyricsCurrent")
        self._current.setTextFormat(Qt.TextFormat.PlainText)
        self._current.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._current.setWordWrap(True)
        self._opacity = QGraphicsOpacityEffect(self._current)
        self._opacity.setOpacity(1.0)
        self._current.setGraphicsEffect(self._opacity)
        self._text = QPlainTextEdit(self)
        self._text.setReadOnly(True)
        self._text.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self._close_button = QPushButton("✕", self)
        self._close_button.setToolTip("Закрыть")
        self._close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_button.clicked.connect(self.close_panel)

        header = QHBoxLayout()
        header.addWidget(self._title, 1)
        header.addWidget(self._close_button, 0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 12)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addWidget(self._privacy)
        layout.addWidget(self._status)
        layout.addWidget(self._current)
        layout.addWidget(self._text, 1)

    # ----- public API -----------------------------------------------------
    def set_motion_duration(self, ms):
        self._fade.setDuration(ms)

    def set_theme(self, theme):
        self.setStyleSheet(f"""
            #lyricsPanel {{background: {theme.bg.name()};}}
            #lyricsPanel QLabel {{color: {theme.fg.name()}; font: 14px 'Segoe UI';}}
            #lyricsPanel #lyricsStatus {{color: {theme.secondary.name()}; font-size: 12px;}}
            #lyricsPanel #lyricsCurrent {{color: {theme.accent.name()}; font: 600 17px 'Segoe UI'; padding: 7px;}}
            #lyricsPanel QPlainTextEdit {{background: {theme.surface.name()}; border: none;
                color: {theme.fg.name()}; font: 14px 'Segoe UI'; border-radius: 10px; padding: 8px;}}
            #lyricsPanel QPushButton {{color: {theme.fg.name()}; background: transparent; padding: 5px; border: none;}}
            #lyricsPanel QPushButton:hover {{background: {theme.edge.name()}; border-radius: 6px;}}
        """)
        self._highlight = theme.edge

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def result(self) -> Optional[LyricsResult]:
        return self._result

    @property
    def status_text(self) -> str:
        return self._status.text()

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def current_text(self) -> str:
        return self._current.text()

    def open_for(self, track: Optional[TrackInfo], anchor: Optional[QRect] = None,
                 screen: Optional[QRect] = None) -> None:
        """Show the panel for a track. The only place where a request can start."""
        if screen is None:
            screen_obj = None
            if anchor is not None:
                screen_obj = QGuiApplication.screenAt(anchor.center())
            screen_obj = screen_obj or QGuiApplication.primaryScreen()
            if screen_obj is None:
                screen = QRect(0, 0, 1920, 1080)
            else:
                screen = screen_obj.availableGeometry()
        if anchor is None:
            anchor = QRect(screen.center(), QSize(1, 1))
        self.setGeometry(compute_panel_geometry(anchor, self.size(), screen))

        self._track = track
        self._open = True
        self._load_current()
        self.show()
        self.raise_()

    def close_panel(self) -> None:
        """Hide the panel and invalidate any in-flight request."""
        if not self._open and not self.isVisible():
            return
        self._open = False
        self._queue.cancel(self._token)
        self._token = None
        self._fade.stop()
        self.hide()
        self.closed.emit()

    def set_track(self, track: Optional[TrackInfo]) -> None:
        """Change track. Starts a request only if the panel is currently open."""
        if track == self._track:
            return
        self._track = track
        if self._open:
            self._load_current()
        else:
            self._clear_view()
            self._set_status(status_message(LyricsStatus.NO_TRACK))

    def update_position(self, seconds: float) -> None:
        """Feed the playback position in seconds (call it from your ticker, e.g. QTimer)."""
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        self._position = max(0.0, value)
        if self._lines:
            self._set_index(self._index_for(self._position))

    def closeEvent(self, event: QEvent) -> None:  # noqa: N802 (Qt override)
        self.close_panel()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.key() == Qt.Key.Key_Escape:
            self.close_panel()
            return
        super().keyPressEvent(event)

    # ----- loading --------------------------------------------------------
    def _load_current(self) -> None:
        self._queue.cancel(self._token)
        self._token = object()
        self._clear_view()
        track = self._track
        self._title.setText(_track_caption(track))
        if track is None:
            self._set_status(status_message(LyricsStatus.NO_TRACK))
            return
        if self._loaded_track == track and self._loaded_result is not None:
            self._apply(self._loaded_result)
            return
        if not track.title.strip() or not track.artist.strip():
            self._apply(LyricsResult(LyricsStatus.NO_TRACK))
            return
        self._set_status(status_message(LyricsStatus.LOADING))
        self._queue.request(self._token, track, self._fetcher, self._timeout)

    def _on_done(self, payload) -> None:
        token, track, result = payload
        if not self._open or token is not self._token or track != self._track:
            return  # stale: panel closed, track changed or a newer request exists
        self._apply(result, track)

    def _apply(self, result: LyricsResult, track: Optional[TrackInfo] = None) -> None:
        track = track if track is not None else self._track
        if result.status in (LyricsStatus.OK, LyricsStatus.NOT_FOUND) and track is not None:
            self._loaded_track = track
            self._loaded_result = result
        self._clear_view()
        self._result = result
        if result.status is LyricsStatus.OK and result.has_synced:
            self._lines = result.synced
            self._times = [line.time for line in self._lines]
            self._text.setPlainText("\n".join(line.text for line in self._lines))
            self._set_status("")
            self._current.show()
            self._set_index(self._index_for(self._position))
        elif result.status is LyricsStatus.OK:
            self._text.setPlainText(result.plain)
            self._set_status("Текст без таймкодов — прокрутка вручную")
        else:
            self._set_status(status_message(result.status, result.detail))

    # ----- view helpers ---------------------------------------------------
    def _index_for(self, seconds: float) -> int:
        return bisect.bisect_right(self._times, seconds) - 1

    def _set_index(self, index: int) -> None:
        if index == self._index:
            return
        self._index = index
        if index < 0 or index >= len(self._lines):
            self._current.setText("")
            self._text.setExtraSelections([])
            return
        text = self._lines[index].text or "♪"
        self._current.setText(text)
        self._fade.stop()
        self._fade.start()
        block = self._text.document().findBlockByNumber(index)
        if block.isValid():
            cursor = QTextCursor(block)
            selection = QTextEdit.ExtraSelection()
            selection.format.setBackground(getattr(self, "_highlight", _HIGHLIGHT))
            selection.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
            selection.cursor = cursor
            self._text.setExtraSelections([selection])
            self._text.setTextCursor(cursor)
            self._text.centerCursor()

    def _clear_view(self) -> None:
        self._result = None
        self._lines = ()
        self._times = []
        self._index = -1
        self._fade.stop()
        self._current.setText("")
        self._text.setPlainText("")
        self._text.setExtraSelections([])
        self._current.hide()
        self._opacity.setOpacity(1.0)

    def _set_status(self, text: str) -> None:
        self._status.setText(text)
        self._status.setVisible(bool(text))


def _track_caption(track: Optional[TrackInfo]) -> str:
    if track is None:
        return "Нет трека"
    artist = track.artist.strip()
    title = track.title.strip() or "Без названия"
    return f"{artist} — {title}" if artist else title
