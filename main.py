"""Glass Island · Windows 11. Python 3.12 x64."""
import sys
from datetime import datetime

from PySide6.QtCore import QObject, QEvent, QTimer, Signal, Slot, Qt
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from branding import app_icon
from platform_windows import (ForegroundKind, GlobalHotkey, WinEventWatcher,
                              battery, classify_foreground, ensure_topmost, make_non_activating)
from preferences import Options
from snapshot import EMPTY
from ui import DynamicIsland


class AppController(QObject):
    toggle_requested = Signal()
    media_changed = Signal(int, object)
    media_ready = Signal(int, bool)
    command_failed = Signal(int)

    def __init__(self, app, options=None, checking=False):
        super().__init__()
        self.app = app
        self.options = options or Options.load()
        self._manually_hidden = False
        self._closing = False
        self._checking = checking
        self._generation = 0
        self.media = None
        self.media_ok = False
        self.lyrics = None
        self.lyrics_queue = None
        self.editor = None
        self.monitors = {}
        self.status = {}
        self.island = w = DynamicIsland(options=self.options)
        self.events = w.events
        self.tray = None
        w.installEventFilter(self)
        w.close_requested.connect(self.toggle_visibility)
        w.settings_requested.connect(self.open_settings)
        w.lyrics_requested.connect(self.open_lyrics)
        w.expanded_changed.connect(self.sync_progress)
        w.play_pause_clicked.connect(lambda: self.command("toggle"))
        w.previous_clicked.connect(lambda: self.command("previous"))
        w.next_clicked.connect(lambda: self.command("next"))
        w.seek_requested.connect(lambda pos: self.command("seek", pos))
        self.toggle_requested.connect(self.toggle_visibility)
        self.media_changed.connect(self.on_media)
        self.media_ready.connect(self.on_ready)
        self.command_failed.connect(self.on_failure)
        self.hotkey = GlobalHotkey("Ctrl+Alt+I", self.toggle_requested.emit)
        self.hotkey_ok = self.hotkey.start() if not checking else False
        self._setup_tray()
        make_non_activating(int(w.winId()))
        self.watcher = WinEventWatcher(self._foreground)
        self.hooked = self.watcher.start()
        self.guard = QTimer(self, interval=3000 if self.hooked else 1000)
        self.guard.timeout.connect(self.maintain)
        self.minute = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self.minute.timeout.connect(self.update_time)
        self.power = QTimer(self)
        self.power.timeout.connect(self.update_power)
        self.progress = QTimer(self)
        self.progress.timeout.connect(self.update_progress)
        w.page_changed.connect(self.sync_progress)
        w.theme_changed.connect(self.panel_theme)
        self.update_time()
        self.configure(self.options)
        w.show_island()
        self.maintain()
        if not self.hotkey_ok and not checking:
            self.events.post("hotkey", "Ctrl+Alt+I занят", "Меню доступно в трее" if self.tray else
                             "Для выхода нажмите крестик", 1)
        app.aboutToQuit.connect(self.shutdown)

    def _setup_tray(self):
        if self._checking or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.app.windowIcon(), self)
        self.tray.setToolTip("Glass Island · Ctrl+Alt+I" if self.hotkey_ok else "Glass Island")
        self.menu = QMenu()
        self.tray_toggle = self.menu.addAction("Скрыть островок")
        self.tray_toggle.triggered.connect(self.toggle_visibility)
        self.menu.addAction("Настройки").triggered.connect(self.open_settings)
        self.menu.addAction("События").triggered.connect(self.open_inbox)
        self.menu.addSeparator()
        self.menu.addAction("Выход").triggered.connect(self.app.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.tray_event)
        self.tray.show()

    def tray_event(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.toggle_visibility()

    def _set_media(self, enabled):
        if enabled == (self.media is not None):
            return
        self._generation += 1
        version = self._generation
        if enabled:
            from media import MediaController
            self.media = MediaController(on_change=lambda info: self.media_changed.emit(version, info))
            self.media.start_background(lambda ok: self.media_ready.emit(version, ok))
        else:
            if self.lyrics:
                self.lyrics.close_panel()
            self.media.stop()
            self.media = None
            self.media_ok = False
            self.island.set_media_info(EMPTY)
            self.progress.stop()

    @Slot(int, bool)
    def on_ready(self, version, ok):
        if version != self._generation:
            return
        self.media_ok = ok
        if not ok:
            self.events.post("access", "Медиа недоступны",
                             "Проверьте доступ к WinRT и перезапустите плеер", 2)

    @Slot(int, object)
    def on_media(self, version, info):
        if version != self._generation or self._closing:
            return
        w = self.island
        previous = w.info
        if previous == info:
            return
        w.set_media_info(info)
        if (self.options.tracks and w.has_media and info.title and previous.title and
                (info.title, info.artist) != (previous.title, previous.artist)):
            self.events.post("track", info.title, info.artist or "Новый трек", icon="media")
        if self.lyrics:
            self.lyrics.set_track(self.lyric_track())
        self.sync_progress()
        self.update_progress()

    def command(self, name, *args):
        if self.media is None or not self.island.has_media:
            return
        version = self._generation

        def complete(future):
            if future.cancelled() or future.exception() or not future.result():
                self.command_failed.emit(version)

        try:
            getattr(self.media, name)(*args).add_done_callback(complete)
        except RuntimeError:
            self.on_failure(version)

    @Slot(int)
    def on_failure(self, version):
        if version == self._generation:
            self.events.post("command", "Плеер отклонил команду",
                             "Проверьте воспроизведение в плеере", 1, "media")

    def lyric_track(self):
        from lyrics import TrackInfo
        info = self.island.info
        if self.island.has_media and info.title and info.artist:
            return TrackInfo(info.artist, info.title, info.album, info.duration)
        return None

    @Slot()
    def open_lyrics(self):
        if self.lyrics and self.lyrics.is_open:
            self.lyrics.close_panel()
            return
        track = self.lyric_track()
        if not track:
            return
        if not self.lyrics:
            from lyrics import LyricsPanel, LyricsQueue
            if self.lyrics_queue is None:
                self.lyrics_queue = LyricsQueue(self)
            self.lyrics = LyricsPanel(queue=self.lyrics_queue)
            self.lyrics.closed.connect(self.release_lyrics)
        self.lyrics.set_motion_duration(self.island.motion_ms(180))
        self.lyrics.set_theme(self.island.theme)
        self.lyrics.open_for(track, self.island.geometry())
        self.sync_progress()
        self.update_progress()

    def release_lyrics(self):
        if self.lyrics:
            panel, self.lyrics = self.lyrics, None
            panel.deleteLater()
        self.sync_progress()

    def panel_theme(self):
        if self.lyrics:
            self.lyrics.set_theme(self.island.theme)

    def sync_progress(self, *_):
        if (self._manually_hidden or self._closing or not self.island.has_media
                or not self.island.info.is_playing
                or not (self.lyrics or self.island.page == "media" and self.island.info.duration)):
            self.progress.stop()
            return
        interval = 350 if self.lyrics or self.island.is_expanded() else 1000
        if not self.progress.isActive() or self.progress.interval() != interval:
            self.progress.start(interval)

    def update_progress(self):
        if self.island.page == "media" and not self._manually_hidden:
            self.island.update()
        if self.lyrics and self.lyrics.is_open:
            self.lyrics.update_position(self.island.info.position_at())

    def update_time(self):
        now = datetime.now()
        self.island.set_now(now)
        self.minute.start((60-now.second)*1000 - now.microsecond//1000 + 30)

    def update_power(self):
        if self._manually_hidden or not (self.options.battery or self.options.power_alerts):
            self.power.stop()
            return
        sample = battery()
        self.events.set_power(sample)
        self.power.start(15000 if sample is not None else 120000)

    def _foreground(self, _event, _hwnd):
        if not self._manually_hidden and self.island.isVisible() and not self._closing:
            self.maintain(True)

    def maintain(self, force=False):
        if self._manually_hidden or self._closing:
            return
        w = self.island
        if w.isMinimized():
            w.setWindowState(w.windowState() & ~Qt.WindowState.WindowMinimized)
            w.show()
        hwnd = int(w.winId())
        ensure_topmost(hwnd, restore_minimized=False, force=force)
        kind = classify_foreground(hwnd)
        if kind not in (ForegroundKind.OWN, ForegroundKind.NONE):
            w.set_mode("desktop" if kind in (ForegroundKind.DESKTOP, ForegroundKind.TASKBAR) else "app")
        if not force:
            w.sync_motion()
            if self.lyrics:
                self.lyrics.set_motion_duration(w.motion_ms(180))
            # A suspended machine may miss the expected minute boundary.
            if datetime.now().replace(second=0, microsecond=0) != w.now.replace(second=0, microsecond=0):
                self.update_time()

    def eventFilter(self, watched, event):
        if watched is self.island and event.type() == QEvent.Type.WindowStateChange:
            if not self._manually_hidden and self.island.isMinimized():
                QTimer.singleShot(0, self.maintain)
        return super().eventFilter(watched, event)

    def source_status(self, key, message):
        self.status[key] = message
        if self.editor:
            self.editor.set_status(self.status)

    def configure(self, options):
        self.options = options
        self.island.apply_options(options)
        self._set_media(options.media)
        if not self._manually_hidden:
            self.guard.start()
            self.update_power()
        for key in ("phone", "discord"):
            required = getattr(options, key)
            current = self.monitors.get(key)
            if required and not current:
                if key == "phone":
                    from telephony import PhoneMonitor as Monitor
                else:
                    from discord_voice import DiscordMonitor as Monitor
                monitor = Monitor(self.events, lambda note, name=key: self.source_status(name, note))
                self.monitors[key] = monitor
                self.status[key] = "Подключение…"
                monitor.start()
            elif not required and current:
                current.stop()
                current.deleteLater()
                self.monitors.pop(key)
                self.status.pop(key, None)
                self.events.dismiss("access-" + key)
        self.sync_progress()

    @Slot()
    def open_inbox(self):
        if self._manually_hidden:
            self.toggle_visibility()
        self.island.select("inbox")
        if not self.island.pinned:
            self.island.dispatch("pin")

    @Slot()
    def open_settings(self):
        if self._manually_hidden:
            self.toggle_visibility()
        if self.editor is not None:
            self.editor.raise_()
            self.editor.activateWindow()
            return
        from appearance import Settings
        w = self.island
        w.editor_open = True
        w._set_expanded(True)
        self.editor = dlg = Settings(self.options, self.status, w)
        dlg.preview.connect(w.preview_options)
        dlg.finished.connect(self._editor_finished)
        area = w.area
        anchor = w.target_rect(round(w.full_width*w.unit), round(158*w.unit))
        x = anchor.center().x()-dlg.width()//2
        y = anchor.bottom()+12 if self.options.position < 3 else anchor.top()-dlg.height()-50
        if y < area.top() or y+dlg.height()+46 >= area.bottom():
            x = (anchor.right()+12 if anchor.right()+dlg.width()+24 < area.right()
                 else anchor.left()-dlg.width()-18)
            y = area.center().y()-dlg.height()//2-20
        dlg.move(max(area.left(), min(x, area.right()-dlg.width()-10)), max(area.top(), y))
        dlg.show()
        dlg.activateWindow()

    def _editor_finished(self, result):
        dlg, self.editor = self.editor, None
        self.island.editor_open = False
        if result:
            self.configure(dlg.options)
        dlg.deleteLater()
        self.island.collapse_outside()

    @Slot()
    def toggle_visibility(self):
        if self._closing:
            return
        if not self.tray and not self.hotkey_ok and not self._checking:
            self.app.quit()
            return
        self._manually_hidden = not self._manually_hidden
        if self._manually_hidden:
            if self.editor:
                self.editor.reject()
            if self.lyrics:
                self.lyrics.close_panel()
            self.island.dismiss()
            for schedule in (self.minute, self.guard, self.power, self.progress):
                schedule.stop()
        else:
            self.island.show_island()
            self.guard.start()
            self.update_time()
            self.update_power()
            self.sync_progress()
            self.maintain()
        if self.tray:
            self.tray_toggle.setText("Показать островок" if self._manually_hidden else "Скрыть островок")

    @Slot()
    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        self._generation += 1
        self.watcher.stop()
        self.hotkey.stop()
        for schedule in (self.minute, self.guard, self.power, self.progress):
            schedule.stop()
        for monitor in self.monitors.values():
            monitor.stop()
        if self.editor:
            self.editor.reject()
        if self.lyrics:
            self.lyrics.close_panel()
        if self.media:
            self.media.stop()
        if self.tray:
            self.tray.hide()
        self.island.hide()


def main():
    if sys.platform != "win32":
        return 1
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    checking = "--check" in sys.argv
    errors = []
    if checking:
        def capture(kind, error, tb):
            errors.append(kind.__name__)
            if sys.stderr:
                sys.__excepthook__(kind, error, tb)
        sys.excepthook = capture
    ctrl = AppController(app, Options(hover=False) if checking else None, checking)
    if checking:
        # Only the real Windows media service is contacted. No credentials,
        # changes to the user profile, calls, lyrics or transport commands.
        w = ctrl.island
        QTimer.singleShot(80, lambda: w.select("home"))
        QTimer.singleShot(205, lambda: w._set_expanded(False))
        QTimer.singleShot(260, lambda: w.select("home"))

        def verify():
            code = 1
            try:
                valid = (w.isVisible() and w.is_expanded() and w.progress == 1.
                         and not w.grab().isNull() and ctrl.media_ok)
                code = 0 if valid and not errors else 2
            finally:
                app.exit(code)
        QTimer.singleShot(2200, verify)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
