"""Windows GSMTC (System Media Transport Controls) integration for dynamic-island.

Design:
* All WinRT work runs on a private worker thread that owns an asyncio loop.
  Qt's GUI thread is never blocked.
* Every state change is turned into an immutable ``MediaInfo`` snapshot and
  delivered to ``on_change`` (called from the worker thread). Use
  ``QtMediaBridge`` (optional, needs PySide6) to get a thread-safe Qt signal.
* ``snapshot()`` returns the last known state without any I/O.
* ``position_at(now)`` extrapolates the playback position for a progress bar
  (call it from a QTimer; no extra WinRT calls are needed).
* Playback commands check the session's advertised controls first and return
  ``False`` instead of raising when a command is unsupported or the session
  disappeared.

Dependencies (Windows 10 1809+ / 11 only):
    pip install winrt-runtime winrt-Windows.Media.Control winrt-Windows.Storage.Streams
    pip install PySide6   # optional, only for QtMediaBridge
"""

from __future__ import annotations

import asyncio
from snapshot import EMPTY, MediaInfo
import concurrent.futures
import dataclasses
import datetime as _dt
import math
import threading
import time
from typing import Any, Awaitable, Callable, Optional

# Import Qt before WinRT: some Windows binary builds crash if imported in reverse.
try:
    from PySide6.QtCore import QObject, Signal
except ImportError:
    QObject = Signal = None

try:  # pragma: no cover - depends on the Windows environment
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as _SessionManager,
    )
    from winrt.windows.storage.streams import DataReader as _DataReader

    _IMPORT_ERROR: Optional[BaseException] = None
except Exception as exc:  # ImportError, or missing WinRT DLLs on non-Windows
    _SessionManager = None
    _DataReader = None
    _IMPORT_ERROR = exc


# GlobalSystemMediaTransportControlsSessionPlaybackStatus numeric values.
_STATUS_NAMES = {
    0: "closed",
    1: "opened",
    2: "changing",
    3: "stopped",
    4: "playing",
    5: "paused",
}


def _seconds(value: Any) -> Optional[float]:
    """Convert a WinRT TimeSpan (timedelta / number) to seconds."""
    if value is None:
        return None
    if isinstance(value, _dt.timedelta):
        return value.total_seconds()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _status_name(status: Any) -> str:
    try:
        raw = int(getattr(status, "value", status))
    except (TypeError, ValueError):
        return "unknown"
    return _STATUS_NAMES.get(raw, "unknown")


# WinRT TimeSpan / Int64 playback position are in 100-nanosecond ticks.
TICKS_PER_SECOND = 10_000_000


def _seconds_to_ticks(seconds: float) -> int:
    """Seconds -> WinRT ticks (100 ns), the Int64 argument of TryChangePlaybackPositionAsync."""
    return int(round(seconds * TICKS_PER_SECOND))


def _seek_range(
    start: Optional[float],
    end: Optional[float],
    min_s: Optional[float],
    max_s: Optional[float],
) -> Optional[tuple[float, float]]:
    """Seekable absolute timeline range (seconds), or None if seeking is unsafe.

    ``start``/``end`` are the raw timeline values (``start_time``/``end_time``);
    ``min_s``/``max_s`` are the session's ``min_seek_time``/``max_seek_time``.
    Unknown bounds fall back to [start, end]; the result is clamped to it.
    """
    if start is None or end is None or not math.isfinite(start) or not math.isfinite(end):
        return None
    if end <= start:
        return None  # unknown or zero duration
    lo = start
    hi = end
    if min_s is not None and math.isfinite(min_s):
        lo = max(start, min(min_s, end))
    if max_s is not None and math.isfinite(max_s):
        hi = min(end, max(max_s, start))
    if hi <= lo:
        return None
    return (lo, hi)


class MediaController:
    """Non-blocking GSMTC monitor and command sender.

    Usage::

        ctl = MediaController(on_change=lambda info: ...)  # worker thread callback
        ctl.start()
        ...
        fut = ctl.toggle()           # returns concurrent.futures.Future[bool]
        info = ctl.snapshot()
        ctl.stop()
    """

    def __init__(self, on_change: Optional[Callable[[MediaInfo], None]] = None) -> None:
        self._on_change = on_change
        self._lock = threading.Lock()
        self._info: MediaInfo = EMPTY
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ready = threading.Event()
        self._startup_error: Optional[BaseException] = None
        self._manager: Any = None
        self._dirty: Optional[asyncio.Event] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._subscribed: list[tuple[Any, list[tuple[str, Any]]]] = []
        self._subscriptions_incomplete = False
        self._manager_tokens: list[tuple[str, Any]] = []
        self._thumb_key: Optional[tuple] = None
        self._thumb_cache: tuple[Optional[bytes], str] = (None, "")
        self._thumb_generation = 0
        self._stopping = False
        self._started_callback = None

    # ------------------------------------------------------------------ public
    @staticmethod
    def is_supported() -> bool:
        """True if the winrt packages imported (Windows + packages installed)."""
        return _SessionManager is not None

    @staticmethod
    def import_error() -> Optional[BaseException]:
        return _IMPORT_ERROR

    def start_background(self, callback):
        """Report availability on the worker without blocking the Qt thread."""
        self._started_callback = callback
        if not self.is_supported():
            callback(False)
            return
        if not self._thread:
            self._thread = threading.Thread(target=self._thread_main, name="gsmtc", daemon=True)
            self._thread.start()

    def _signal_ready(self):
        self._ready.set()
        if self._started_callback is not None and not self._stopping:
            self._started_callback(self._startup_error is None)

    def start(self, timeout: float = 5.0) -> None:
        """Start the worker thread. Returns once the manager is ready or raises."""
        if not self.is_supported():
            raise RuntimeError(
                "winrt GSMTC packages are not available: %r. Install "
                "winrt-runtime, winrt-Windows.Media.Control, winrt-Windows.Storage.Streams"
                % (_IMPORT_ERROR,)
            )
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._thread_main, name="gsmtc", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            raise TimeoutError("GSMTC session manager did not start in time")
        if self._startup_error is not None:
            raise RuntimeError("GSMTC start failed") from self._startup_error

    def stop(self) -> None:
        self._stopping = True
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._request_stop)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._thread = None

    def snapshot(self) -> MediaInfo:
        """Last known state; never blocks on WinRT."""
        with self._lock:
            return self._info

    def refresh(self) -> None:
        """Request a re-read (non-blocking)."""
        self._schedule(self._mark_dirty)

    # Commands: all return concurrent.futures.Future[bool]; never block.
    def toggle(self) -> concurrent.futures.Future:
        return self._command("toggle")

    def play(self) -> concurrent.futures.Future:
        return self._command("play")

    def pause(self) -> concurrent.futures.Future:
        return self._command("pause")

    def next(self) -> concurrent.futures.Future:
        return self._command("next")

    def previous(self) -> concurrent.futures.Future:
        return self._command("previous")

    def seek(self, percentage: float) -> concurrent.futures.Future:
        """Seek to ``percentage`` (0..1) of the current track's duration.

        Returns ``Future[bool]``; never blocks. The value is clamped to [0, 1]
        and then to the session's seekable range. Session, timeline and bounds
        are read when the command runs on the worker loop. Resolves to False if
        the value is not finite, there is no session, seeking is unsupported, or
        the duration is unknown.
        """
        try:
            fraction = float(percentage)
        except (TypeError, ValueError):
            return _resolved(False)
        if not math.isfinite(fraction):
            return _resolved(False)
        fraction = min(1.0, max(0.0, fraction))
        return self._submit(lambda: self._seek(fraction))

    # ----------------------------------------------------------- worker thread
    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._run())
        except BaseException as exc:  # pragma: no cover - defensive
            if not self._ready.is_set():
                self._startup_error = exc
                self._signal_ready()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            finally:
                loop.close()
                self._loop = None

    async def _run(self) -> None:
        self._dirty = asyncio.Event()
        self._stop_event = asyncio.Event()
        try:
            self._manager = await _SessionManager.request_async()
            self._manager_tokens = [
                ("remove_sessions_changed", self._manager.add_sessions_changed(self._on_manager_event)),
                ("remove_current_session_changed", self._manager.add_current_session_changed(self._on_manager_event)),
            ]
        except Exception as exc:
            self._startup_error = exc
            self._signal_ready()
            return
        self._signal_ready()
        if self._stopping:
            self._stop_event.set()
        self._dirty.set()
        worker = asyncio.create_task(self._update_loop())
        try:
            while not self._stop_event.is_set():
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=20.0)
                except asyncio.TimeoutError:
                    if self._subscriptions_incomplete:
                        self._detach_sessions()
                        self._attach_sessions()
                        self._mark_dirty()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            self._detach_sessions()
            for name, token in self._manager_tokens:
                try:
                    getattr(self._manager, name)(token)
                except Exception:
                    pass

    def _request_stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    def _schedule(self, fn: Callable[[], Any]) -> None:
        """Run ``fn`` on the loop thread from any thread; silently ignored if stopped."""
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(fn)
            except RuntimeError:
                pass  # racing loop shutdown

    def _mark_dirty(self) -> None:
        if self._dirty is not None:
            self._dirty.set()

    # WinRT event handlers arrive on a WinRT thread pool thread.
    def _on_manager_event(self, sender: Any, args: Any) -> None:
        self._schedule(self._on_session_event_loop)

    def _on_session_event_loop(self) -> None:
        self._thumb_generation += 1
        self._thumb_key = None
        self._thumb_cache = (None, "")
        self._detach_sessions()
        self._attach_sessions()
        self._mark_dirty()

    def _detach_sessions(self) -> None:
        for sess, tokens in self._subscribed:
            for name, token in tokens:
                try:
                    getattr(sess, name)(token)
                except Exception:
                    pass
        self._subscribed.clear()

    def _attach_sessions(self) -> None:
        """Subscribe to every session, including multiple sessions from one app."""
        if self._subscribed:
            return
        self._subscriptions_incomplete = False
        try:
            sessions = list(self._manager.get_sessions())
        except Exception:
            return
        for sess in sessions:
            tokens = []
            for add, remove, handler in (
                ("add_media_properties_changed", "remove_media_properties_changed", self._on_media_properties_event),
                ("add_playback_info_changed", "remove_playback_info_changed", self._on_session_event),
                ("add_timeline_properties_changed", "remove_timeline_properties_changed", self._on_session_event),
            ):
                try:
                    tokens.append((remove, getattr(sess, add)(handler)))
                except Exception:
                    self._subscriptions_incomplete = True
            self._subscribed.append((sess, tokens))

    def _on_session_event(self, sender: Any, args: Any) -> None:
        self._schedule(self._mark_dirty)

    def _on_media_properties_event(self, sender: Any, args: Any) -> None:
        def refresh_artwork() -> None:
            self._thumb_generation += 1
            self._thumb_key = None
            self._mark_dirty()
        self._schedule(refresh_artwork)

    @staticmethod
    def _app_id(sess: Any) -> str:
        try:
            return str(sess.source_app_user_model_id or "")
        except Exception:
            return ""

    async def _update_loop(self) -> None:
        """Single consumer: coalesces bursts of events into one read."""
        while True:
            await self._dirty.wait()
            await asyncio.sleep(0.05)  # coalesce bursts
            self._dirty.clear()
            try:
                info = await self._read_state()
            except asyncio.CancelledError:
                raise
            except Exception:
                info = EMPTY
            self._publish(info)

    def _publish(self, info: MediaInfo) -> None:
        with self._lock:
            changed = info != self._info
            self._info = info
        if changed and self._on_change is not None:
            try:
                self._on_change(info)
            except Exception:
                pass  # never let UI callback errors kill the worker

    async def _read_state(self) -> MediaInfo:
        generation = self._thumb_generation
        self._attach_sessions()
        try:
            sessions = list(self._manager.get_sessions())
            current = self._manager.get_current_session()
        except Exception:
            return EMPTY
        if current is None:
            self._thumb_key, self._thumb_cache = None, (None, "")
            return dataclasses.replace(EMPTY, session_count=len(sessions))

        props = None
        try:
            props = await current.try_get_media_properties_async()
        except Exception:
            props = None

        playback = None
        timeline = None
        try:
            playback = current.get_playback_info()
        except Exception:
            pass
        try:
            timeline = current.get_timeline_properties()
        except Exception:
            pass

        controls = getattr(playback, "controls", None)
        status = _status_name(getattr(playback, "playback_status", None))
        rate = 1.0
        try:
            rate = float(getattr(playback, "playback_rate", None) or 1.0)
        except (TypeError, ValueError):
            rate = 1.0
        if not math.isfinite(rate):
            rate = 1.0

        position = 0.0
        duration: Optional[float] = None
        seek_rel: Optional[tuple[float, float]] = None
        anchor = time.monotonic()
        if timeline is not None:
            position = _seconds(getattr(timeline, "position", None)) or 0.0
            start = _seconds(getattr(timeline, "start_time", None))
            end = _seconds(getattr(timeline, "end_time", None))
            if not math.isfinite(position):
                position = 0.0
            if (end is not None and start is not None and end > start
                    and math.isfinite(end-start)):
                duration = end - start
                position = max(0.0, position - start)
            seek_abs = _seek_range(
                start, end,
                _seconds(getattr(timeline, "min_seek_time", None)),
                _seconds(getattr(timeline, "max_seek_time", None)),
            )
            if seek_abs is not None and start is not None:
                seek_rel = (seek_abs[0] - start, seek_abs[1] - start)
            # Correct for the time elapsed since WinRT sampled the position.
            updated = getattr(timeline, "last_updated_time", None)
            if isinstance(updated, _dt.datetime) and status == "playing":
                try:
                    if updated.tzinfo is None:
                        updated = updated.replace(tzinfo=_dt.timezone.utc)
                    age = (_dt.datetime.now(_dt.timezone.utc) - updated).total_seconds()
                    if 0 <= age < 3600:
                        position += age * rate
                except Exception:
                    pass

        title = artist = album = ""
        thumb_ref = None
        if props is not None:
            title = str(getattr(props, "title", "") or "")
            artist = str(getattr(props, "artist", "") or "")
            album = str(getattr(props, "album_title", "") or "")
            thumb_ref = getattr(props, "thumbnail", None)

        if generation != self._thumb_generation:
            self._mark_dirty()
            return self.snapshot()
        thumb, thumb_type = await self._thumbnail(thumb_ref, (self._app_id(current), title, artist, album))
        if generation != self._thumb_generation:
            # Do not publish a stale track or its art while a newer event is pending.
            self._mark_dirty()
            return self.snapshot()

        return MediaInfo(
            available=True,
            app_id=self._app_id(current),
            title=title,
            artist=artist,
            album=album,
            status=status,
            position=max(0.0, position),
            duration=duration,
            rate=rate,
            anchor=anchor,
            can_play_pause=bool(getattr(controls, "is_play_pause_toggle_enabled", False)),
            can_play=bool(getattr(controls, "is_play_enabled", False)),
            can_pause=bool(getattr(controls, "is_pause_enabled", False)),
            can_next=bool(getattr(controls, "is_next_enabled", False)),
            can_previous=bool(getattr(controls, "is_previous_enabled", False)),
            thumbnail=thumb,
            thumbnail_type=thumb_type,
            session_count=len(sessions),
            can_seek=bool(getattr(controls, "is_playback_position_enabled", False)) and seek_rel is not None,
            seek_min=seek_rel[0] if seek_rel is not None else None,
            seek_max=seek_rel[1] if seek_rel is not None else None,
        )

    async def _thumbnail(self, ref: Any, key: tuple) -> tuple[Optional[bytes], str]:
        """Read cover art; cached while the track identity is unchanged."""
        if ref is None:
            self._thumb_key, self._thumb_cache = None, (None, "")
            return self._thumb_cache
        if key == self._thumb_key:
            return self._thumb_cache
        generation = self._thumb_generation
        data: Optional[bytes] = None
        mime = ""
        stream = None
        reader = None
        try:
            stream = await ref.open_read_async()
            mime = str(getattr(stream, "content_type", "") or "")
            size = int(stream.size)
            if 0 < size <= 4 * 1024 * 1024:
                reader = _DataReader(stream.get_input_stream_at(0))
                loaded = int(await reader.load_async(size))
                if loaded > 0:
                    buf = bytearray(loaded)
                    reader.read_bytes(buf)
                    data = bytes(buf)
        except Exception:
            data = None
        finally:
            if reader is not None:
                try:
                    reader.detach_stream()
                except Exception:
                    pass
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        result = (data, mime)
        if generation == self._thumb_generation:
            self._thumb_key = key if data is not None else None
            self._thumb_cache = result
        return result

    async def _invoke(self, kind: str) -> bool:
        """Send one command to the current session if it advertises support."""
        try:
            sess = self._manager.get_current_session()
        except Exception:
            return False
        if sess is None:
            return False
        try:
            controls = sess.get_playback_info().controls
        except Exception:
            return False
        if kind == "toggle":
            if controls.is_play_pause_toggle_enabled:
                ok = True
                method = sess.try_toggle_play_pause_async
            elif _status_name(sess.get_playback_info().playback_status) == "playing":
                ok = controls.is_pause_enabled
                method = sess.try_pause_async
            else:
                ok = controls.is_play_enabled
                method = sess.try_play_async
        elif kind == "play":
            ok = controls.is_play_enabled
            method = sess.try_play_async
        elif kind == "pause":
            ok = controls.is_pause_enabled
            method = sess.try_pause_async
        elif kind == "next":
            ok = controls.is_next_enabled
            method = sess.try_skip_next_async
        elif kind == "previous":
            ok = controls.is_previous_enabled
            method = sess.try_skip_previous_async
        else:
            return False
        if not ok:
            return False
        try:
            result = bool(await method())
        except Exception:
            result = False
        self._mark_dirty()
        return result

    async def _seek(self, fraction: float) -> bool:
        """Seek the current session; all state is read here, at command time."""
        try:
            sess = self._manager.get_current_session()
        except Exception:
            return False
        if sess is None:
            return False
        try:
            controls = sess.get_playback_info().controls
            timeline = sess.get_timeline_properties()
        except Exception:
            return False
        if not getattr(controls, "is_playback_position_enabled", False):
            return False
        start = _seconds(getattr(timeline, "start_time", None))
        end = _seconds(getattr(timeline, "end_time", None))
        bounds = _seek_range(
            start, end,
            _seconds(getattr(timeline, "min_seek_time", None)),
            _seconds(getattr(timeline, "max_seek_time", None)),
        )
        if bounds is None or start is None or end is None:
            return False
        lo, hi = bounds
        target = start + fraction * (end - start)
        target = min(hi, max(lo, target))
        try:
            result = bool(await sess.try_change_playback_position_async(_seconds_to_ticks(target)))
        except Exception:
            result = False
        self._mark_dirty()
        return result

    def _command(self, kind: str) -> concurrent.futures.Future:
        return self._submit(lambda: self._invoke(kind))

    def _submit(self, make: Callable[[], Awaitable[bool]]) -> concurrent.futures.Future:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        loop = self._loop
        if loop is None or not loop.is_running():
            fut.set_result(False)
            return fut

        def _start() -> None:
            task = asyncio.ensure_future(make())

            def _done(t: asyncio.Future) -> None:
                if fut.done():
                    return
                if t.cancelled() or t.exception() is not None:
                    fut.set_result(False)
                else:
                    fut.set_result(bool(t.result()))

            task.add_done_callback(_done)

        loop.call_soon_threadsafe(_start)
        return fut


def _resolved(value: bool) -> concurrent.futures.Future:
    fut: concurrent.futures.Future = concurrent.futures.Future()
    fut.set_result(value)
    return fut


# --------------------------------------------------------------- Qt adapter
if QObject is not None:  # pragma: no cover - optional
    class QtMediaBridge(QObject):
        """Emits ``changed(MediaInfo)`` on the Qt GUI thread (queued connection).

        Create it in the GUI thread, then connect ``bridge.changed`` to UI slots.
        """

        changed = Signal(object)

        def __init__(self, controller: Optional[MediaController] = None, parent: Any = None) -> None:
            super().__init__(parent)
            self.controller = controller or MediaController(on_change=self._emit)
            if controller is not None and controller._on_change is None:
                controller._on_change = self._emit

        def _emit(self, info: MediaInfo) -> None:
            self.changed.emit(info)  # AutoConnection -> queued to the GUI thread

else:  # PySide6 not installed
    QtMediaBridge = None  # type: ignore[assignment,misc]


__all__ = ["MediaInfo", "MediaController", "QtMediaBridge", "EMPTY"]
