"""Layout, input, animation, persistence and lifecycle regression tests."""
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSettings, QTemporaryDir, QRect, Qt, QPoint, QBuffer, QIODevice
from PySide6.QtGui import QImage, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from appearance import Settings
from drawing import decode_cover
from events import Call
from main import AppController
from preferences import Options, Palette, THEMES, contrast
from snapshot import MediaInfo, EMPTY
from ui import DynamicIsland

INFO = MediaInfo(available=True, title="Трек", artist="Артист", status="paused",
                 duration=200, position=16, can_play=True, can_seek=True, can_next=True)


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.opts = Options(hover=False, intensity=0)
        self.w = DynamicIsland(options=self.opts)
        self.w._area_changed(QRect(0, 0, 1920, 1040))

    def tearDown(self):
        self.w.close()
        self.w.deleteLater()
        self.app.processEvents()

    def button(self, key):
        return next(b for b in self.w._buttons if not b.isHidden() and b.key == key)

    def test_idle_no_phantom_session(self):
        w = self.w
        self.assertEqual(w.page, "home")
        w.select("home")
        self.assertEqual(w.pages(), ["home", "inbox"])
        self.assertTrue(all(b.isHidden() or b.key != "toggle" for b in w._buttons))

    def test_media_user_actions_and_capabilities(self):
        w = self.w
        w.set_media_info(INFO)
        w.select("media")
        events = []
        w.next_clicked.connect(lambda: events.append("next"))
        w.play_pause_clicked.connect(lambda: events.append("toggle"))
        self.assertFalse(self.button("previous").isEnabled())
        self.button("toggle").click()
        self.button("next").click()
        self.assertEqual(events, ["toggle", "next"])
        w.set_media_info(replace(INFO, status="stopped"))
        self.assertEqual(w.page, "home")

    def test_seek_limited_to_one_command_on_release(self):
        w = self.w
        w.set_media_info(INFO)
        w.select("media")
        values = []
        w.seek_requested.connect(values.append)
        QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=QPoint(120, 87))
        w.set_media_info(replace(INFO, position=17))
        self.assertIsNotNone(w.drag)
        self.assertFalse(values)
        QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=QPoint(182, 87))
        self.assertEqual(values, [.5])

    def test_seek_cancelled_on_track_change(self):
        w = self.w
        w.set_media_info(INFO)
        w.select("media")
        values = []
        w.seek_requested.connect(values.append)
        QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=QPoint(120, 87))
        w.set_media_info(replace(INFO, title="Следующий"))
        QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=QPoint(220, 87))
        self.assertEqual(values, [])
        self.assertIsNone(w.drag)

    def test_alerts_and_calls_preserve_explicit_page(self):
        w = self.w
        w.set_media_info(INFO)
        w.select("media")
        w.events.call("phone/20", Call("Телефон Windows", "Входящий вызов", True))
        self.assertEqual(w.page, "media")
        self.button("call").click()
        self.assertEqual(w.page, "call")
        w._set_expanded(False)
        self.assertEqual(w.page, "call")
        w.events.call("phone/20", None, ended=True)
        self.assertEqual(w.page, "inbox")
        w.events.expire()
        self.assertEqual(w.page, "media")

    def test_expand_matches_banner_even_when_newer_message_is_quiet(self):
        w = self.w
        w.events.post("power", "Заряд", priority=2)
        w.events.post("other", "Плеер")
        w.select("inbox")
        self.assertIsNone(w.events.banner)
        self.assertEqual(w.current_item().key, "power")
        w.dispatch("older")
        self.assertEqual(w.current_item().key, "other")

    def test_preview_does_not_clear_inbox(self):
        w = self.w
        w.events.post("power", "Заряд", priority=2)
        w.preview_options(replace(self.opts, power_alerts=False, banners=False))
        w.preview_options(self.opts)
        self.assertEqual(w.events.banner.key, "power")
        self.assertEqual(len(w.events.items), 1)
        w.apply_options(replace(self.opts, power_alerts=False))
        self.assertFalse(w.events.items)

    def test_compact_animate_after_finish_and_mid_transition(self):
        w = self.w
        w._motion_off = False
        w.apply_options(replace(self.opts, intensity=80))
        w.show()
        w.set_media_info(INFO)
        w._width.setCurrentTime(w._width.duration())
        full = w.geometry()
        self.assertEqual(full.width(), 270)
        w.set_media_info(EMPTY)
        self.assertEqual(w.geometry(), full)
        w._width.setCurrentTime(85)
        mid = w.geometry()
        self.assertTrue(188 < mid.width() < full.width())
        w.set_media_info(INFO)
        self.assertEqual(w.geometry(), mid)
        w._width.setCurrentTime(w._width.duration())
        self.assertEqual(w.geometry(), full)
        w.set_media_info(EMPTY)
        w._width.setCurrentTime(w._width.duration())
        self.assertEqual(w.width(), 188)
        w.apply_options(replace(w.options, mini=True))
        self.assertEqual(w.height(), 46)
        w._width.setCurrentTime(w._width.duration())
        self.assertEqual((w.width(), w.height()), (108, 40))

    def test_order_actions_and_temporary_priority(self):
        w = self.w
        w.set_media_info(INFO)
        tmp = QTemporaryDir()
        db = QSettings(tmp.filePath("order.ini"), QSettings.Format.IniFormat)
        dlg = Settings(self.opts, {}, storage=db)
        dlg.preview.connect(w.preview_options)
        dlg.order_rows[1][1].click()
        combo = dlg.controls["favorite"]
        combo.setCurrentIndex(combo.findData("toggle"))
        dlg.accept()
        self.assertEqual(Options.load(db).order[0], "home")
        self.assertEqual(Options.load(db).favorite, "toggle")
        self.assertEqual(w.page, "home")
        w.events.call("phone/1", Call("Телефон Windows", "Входящий вызов", True))
        self.assertEqual(w.page, "call")
        w.events.call("phone/1", None)
        w.select("home")
        sent = []
        w.play_pause_clicked.connect(lambda: sent.append(True))
        self.button("toggle").click()
        self.assertTrue(sent)
        w.set_media_info(replace(INFO, can_play=False))
        self.assertEqual(self.button("media").caption, "Плеер")
        w.set_media_info(EMPTY)
        self.assertEqual(self.button("inbox").caption, "События")
        dlg.deleteLater()

    def test_position_only_changes_do_not_rebuild_controls(self):
        w = self.w
        w.set_media_info(INFO)
        with patch.object(w, "_configure_buttons") as rebind:
            for offset in range(50):
                w.set_media_info(replace(INFO, position=offset))
            rebind.assert_not_called()
            w.set_media_info(replace(INFO, can_next=False))
            rebind.assert_called_once()

    def test_hide_and_restore(self):
        w = self.w
        w.show_island()
        w.dispatch("pin")
        w.dismiss()
        self.assertTrue(w.isHidden())
        self.assertFalse(w.pinned)
        w.show_island()
        self.assertTrue(w.isVisible())
        self.assertEqual(w.windowOpacity(), 1.)

    def test_all_sizes_layout_and_bounds(self):
        w = self.w
        w.set_media_info(replace(INFO, title="Long title "*150))
        w.events.set_power((100, True))
        w.events.post("a", "Первое")
        w.events.post("b", "Второе")
        w.events.call("phone/2", Call("Телефон Windows", "Входящий вызов", True))
        w.events.call("discord", Call("Discord", "В голосовом канале"))
        for scale in (80, 100, 115, 130):
            for pos in range(6):
                area = QRect(-1600, -120, 1280, 770)
                w._area_changed(area)
                w.apply_options(replace(self.opts, scale=scale, position=pos, margin=29))
                for page in w.pages():
                    w.select(page)
                    self.assertTrue(area.contains(w.geometry()))
                    self.assertEqual(w.geometry().top()-area.top() if pos < 3 else
                                     area.bottom()-w.geometry().bottom(), 29)
                    self.assertFalse(w.grab().isNull())
                    visible = [b for b in w._buttons if not b.isHidden()]
                    self.assertEqual(len(visible), len(w._slots))
                    for i, b in enumerate(visible):
                        self.assertTrue(w.rect().contains(b.geometry()))
                        for other in visible[i+1:]:
                            self.assertFalse(b.geometry().intersects(other.geometry()),
                                             (b.key, other.key, scale, pos))

    def test_rapid_direction_changes_preserve_geometry(self):
        w = self.w
        with patch("ui.reduced_motion", return_value=False):
            w.sync_motion()
        w.apply_options(replace(self.opts, intensity=85))
        w._set_expanded(True)
        for point in [55, 120, 205, 260, 292]*10:
            w._shape.setCurrentTime(point)
            before = w.geometry()
            w._set_expanded(not w.is_expanded())
            self.assertEqual(w.geometry(), before)
            self.assertTrue(w.area.contains(before))
            self.assertFalse(w.grab().isNull())
        w._shape.setCurrentTime(w._shape.duration())
        self.assertEqual(w.progress, 1.)
        w._set_expanded(False)
        w._shape.setCurrentTime(0)
        self.assertEqual(w.progress, 0.)
        self.assertTrue(all(b.isHidden() for b in w._buttons))

    def test_no_gaps_or_width_overshoot_across_frames(self):
        w = self.w
        w._area_changed(QRect(0, 0, 320, 270))
        w._motion_off = False
        w.apply_options(replace(self.opts, intensity=75, position=4, mini=True))
        w._set_expanded(True)
        widths = []
        for ms in range(0, 311, 5):
            w._shape.setCurrentTime(ms)
            widths.append(w.width())
            self.assertTrue(w.area.contains(w.geometry()))
            self.assertEqual(w.area.bottom()-w.geometry().bottom(), self.opts.margin)
            img = w.grab().toImage()
            self.assertGreater(img.pixelColor(img.width()//2, img.height()//2).alpha(), 180)
        self.assertEqual(widths, sorted(widths))

    def test_motion_preference_changes_during_expansion(self):
        w = self.w
        w._motion_off = False
        w.apply_options(replace(self.opts, intensity=100))
        w._set_expanded(True)
        w._shape.setCurrentTime(120)
        with patch("ui.reduced_motion", return_value=True):
            w.sync_motion()
        self.assertEqual(w.progress, 1.)
        self.assertEqual(w._shape.duration(), 0)
        w._set_expanded(False)
        self.assertEqual(w.progress, 0.)

    def test_gestures(self):
        w = self.w
        QTest.mouseClick(w, Qt.MouseButton.LeftButton)
        self.assertTrue(w.pinned and w.is_expanded())
        w.gesture("next")
        self.assertEqual(w.page, "inbox")
        w.gesture("toggle")
        self.assertFalse(w.pinned or w.is_expanded())
        calls = []
        w.settings_requested.connect(lambda: calls.append("settings"))
        QTest.mousePress(w, Qt.MouseButton.LeftButton)
        w.hold_action()
        QTest.mouseRelease(w, Qt.MouseButton.LeftButton)
        self.assertEqual(calls, ["settings"])
        self.assertFalse(w.pinned)

    def test_theme_changes_and_legacy_settings_migration(self):
        tmp = QTemporaryDir()
        db = QSettings(tmp.filePath("prefs.ini"), QSettings.Format.IniFormat)
        db.setValue("base", "#252626")
        db.setValue("accent", "#ff0020")
        db.setValue("scale", 115)
        db.setValue("options/v1", '{"hidden":["media"],"position":4,"click":"tools","phone":true}')
        o = Options.load(db)
        self.assertEqual((o.scale, o.theme, o.media, o.position), (115, "custom", False, 4))
        self.assertFalse(o.phone)
        self.assertEqual(o.click, "pin")
        for key in THEMES:
            setting = replace(o, theme=key)
            self.assertTrue(setting.save(db))
            self.assertEqual(Options.load(db), setting)

    def test_editor_cancel_save_and_reset(self):
        tmp = QTemporaryDir()
        db = QSettings(tmp.filePath("test.ini"), QSettings.Format.IniFormat)
        dlg = Settings(self.opts, {}, storage=db)
        dlg.preview.connect(self.w.apply_options)
        dlg.controls["theme"].setCurrentIndex(dlg.controls["theme"].findData("light"))
        self.assertEqual(self.w.options.theme, "light")
        dlg.controls["scale"].setValue(123)
        self.assertEqual(self.w.unit, 1.23)
        dlg.reject()
        self.assertEqual(self.w.options, self.opts)
        self.assertFalse(db.contains("island/v11"))
        dlg.reset()
        self.assertEqual(self.w.options, Options())
        dlg.controls["theme"].setCurrentIndex(dlg.controls["theme"].findData("dusk"))
        dlg.accept()
        self.assertEqual(Options.load(db).theme, "dusk")
        dlg.deleteLater()

    def test_bad_settings_and_all_preset_contrast(self):
        tmp = QTemporaryDir()
        db = QSettings(tmp.filePath("test.ini"), QSettings.Format.IniFormat)
        db.setValue("island/v11", '{"position":99,"hold":[],"accent":"no","phone":"yes"}')
        o = Options.load(db)
        self.assertEqual(o.position, 5)
        self.assertFalse(o.phone)
        for key in THEMES:
            for dark in (True, False):
                t = Palette(replace(o, theme=key), dark)
                for c in (t.fg, t.secondary, t.accent):
                    self.assertGreaterEqual(contrast(c, t.bg), 4.5)
        self.assertTrue(Palette(Options(), True).dark)
        self.assertFalse(Palette(Options(), False).dark)

    def test_bounded_artwork_and_clear_on_disconnect(self):
        self.assertIsNone(decode_cover(b"not an image"))
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        image = QImage(2048, 1024, QImage.Format.Format_RGB32)
        image.fill(QColor("#fe380d"))
        self.assertTrue(image.save(buf, "JPG"))
        self.w.set_media_info(replace(INFO, thumbnail=bytes(buf.data())))
        self.assertEqual(self.w.art.width(), 192)
        self.w.set_media_info(EMPTY)
        self.assertIsNone(self.w.art)

    def test_progress_only_runs_while_player_is_drawn(self):
        ctrl = AppController(self.app, replace(self.opts, media=False), checking=True)
        try:
            ctrl.island.apply_options(self.opts)
            ctrl.on_media(ctrl._generation, replace(INFO, status="playing"))
            self.assertEqual(ctrl.progress.interval(), 1000)
            self.assertTrue(ctrl.progress.isActive())
            ctrl.island.select("home")
            self.assertFalse(ctrl.progress.isActive())
            ctrl.island.select("media")
            self.assertTrue(ctrl.progress.isActive())
            self.assertEqual(ctrl.progress.interval(), 350)
            ctrl.on_media(ctrl._generation, INFO)
            self.assertFalse(ctrl.progress.isActive())
        finally:
            ctrl.shutdown()
            ctrl.island.deleteLater()
            ctrl.deleteLater()

    def test_controller_suspends_schedules_and_lazy_features(self):
        ctrl = AppController(self.app, replace(self.opts, media=False), checking=True)
        try:
            self.assertIsNone(ctrl.media)
            self.assertIsNone(ctrl.lyrics)
            self.assertFalse(ctrl.monitors)
            self.assertFalse(ctrl.progress.isActive())
            ctrl.toggle_visibility()
            self.assertTrue(ctrl.island.isHidden())
            for t in (ctrl.minute, ctrl.power, ctrl.progress, ctrl.guard):
                self.assertFalse(t.isActive())
            ctrl.toggle_visibility()
            self.assertTrue(ctrl.minute.isActive())
            self.assertTrue(ctrl.guard.isActive())
        finally:
            ctrl.shutdown()
            ctrl.island.deleteLater()
            ctrl.deleteLater()
