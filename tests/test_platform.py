"""Integration checks for Windows and simulated transport sessions."""
import asyncio
import unittest
from datetime import timedelta
from types import SimpleNamespace
from media import MediaController, MediaInfo
from platform_windows import GlobalHotkey, parse_hotkey


class SystemTests(unittest.TestCase):
    def test_position(self):
        info = MediaInfo(available=True, status='playing', position=10, duration=20, anchor=5)
        self.assertEqual(info.position_at(8), 13)
        self.assertEqual(info.progress_at(8), .65)
        self.assertEqual(info.position_at(100), 20)

    def test_seek_respects_timeline_bounds_and_winrt_ticks(self):
        from media import _seconds_to_ticks
        class Session:
            enabled = True
            received = None
            def get_playback_info(self):
                return SimpleNamespace(controls=SimpleNamespace(is_playback_position_enabled=self.enabled))
            def get_timeline_properties(self):
                return SimpleNamespace(start_time=timedelta(seconds=10), end_time=timedelta(seconds=110),
                                       min_seek_time=timedelta(seconds=20), max_seek_time=timedelta(seconds=100))
            async def try_change_playback_position_async(self, ticks):
                self.received = ticks
                return True
        sess = Session()
        controller = MediaController()
        controller._manager = SimpleNamespace(get_current_session=lambda: sess)
        async def run():
            self.assertTrue(await controller._seek(.5))
            self.assertEqual(sess.received, _seconds_to_ticks(60))
            self.assertTrue(await controller._seek(0))
            self.assertEqual(sess.received, _seconds_to_ticks(20))
            self.assertTrue(await controller._seek(1))
            self.assertEqual(sess.received, _seconds_to_ticks(100))
            sess.enabled = False
            self.assertFalse(await controller._seek(.5))
        asyncio.run(run())
        self.assertFalse(controller.seek(float('nan')).result())

    def test_closed_status_maps_to_empty(self):
        from media import _status_name
        self.assertEqual(_status_name(0), 'closed')

    def test_hotkey(self):
        self.assertEqual(parse_hotkey('Ctrl+Alt+I'), (3, 73))
        hk = GlobalHotkey('Ctrl+Alt+Shift+F24', lambda: None)
        self.assertTrue(hk.start())
        hk.stop()

    def test_topmost_flags_and_minimized_restore(self):
        from unittest.mock import patch
        import platform_windows as platform
        getter = 'GetWindowLongPtrW' if hasattr(platform.user32, 'GetWindowLongPtrW') else 'GetWindowLongW'
        with patch.object(platform.user32, 'IsIconic', return_value=1), \
             patch.object(platform.user32, 'ShowWindow', return_value=1) as show, \
             patch.object(platform.user32, 'IsWindowVisible', return_value=1), \
             patch.object(platform.user32, getter, return_value=0), \
             patch.object(platform.user32, 'SetWindowPos', return_value=1) as position:
            self.assertTrue(platform.ensure_topmost(123))
            show.assert_called_once_with(123, platform.SW_SHOWNOACTIVATE)
            args = position.call_args.args
            self.assertEqual(args[0], 123)
            self.assertTrue(args[-1] & platform.SWP_NOACTIVATE)
            self.assertTrue(args[-1] & platform.SWP_NOMOVE)

    def test_topmost_does_not_reorder_unnecessarily(self):
        from unittest.mock import patch
        import platform_windows as platform
        getter = 'GetWindowLongPtrW' if hasattr(platform.user32, 'GetWindowLongPtrW') else 'GetWindowLongW'
        with patch.object(platform.user32, 'IsIconic', return_value=0), \
             patch.object(platform.user32, 'IsWindowVisible', return_value=1), \
             patch.object(platform.user32, getter, return_value=platform.WS_EX_TOPMOST), \
             patch.object(platform.user32, 'SetWindowPos') as position:
            self.assertTrue(platform.ensure_topmost(123))
            position.assert_not_called()

    def test_topmost_can_reassert_on_system_event(self):
        from unittest.mock import patch
        import platform_windows as platform
        getter = 'GetWindowLongPtrW' if hasattr(platform.user32, 'GetWindowLongPtrW') else 'GetWindowLongW'
        with patch.object(platform.user32, 'IsWindowVisible', return_value=1), \
             patch.object(platform.user32, getter, return_value=platform.WS_EX_TOPMOST), \
             patch.object(platform.user32, 'SetWindowPos', return_value=1) as position:
            self.assertTrue(platform.ensure_topmost(123, restore_minimized=False, force=True))
            self.assertTrue(position.call_args.args[-1] & platform.SWP_NOACTIVATE)

    def test_manager(self):
        controller = MediaController()
        controller.start()
        try:
            # get_sessions tests the dynamically loaded Foundation.Collections package.
            async def run():
                return list(controller._manager.get_sessions())
            result = asyncio.run_coroutine_threadsafe(run(), controller._loop).result(5)
            self.assertIsInstance(result, list)
        finally:
            controller.stop()

    def test_media_snapshot_and_commands(self):
        controls = SimpleNamespace(is_play_pause_toggle_enabled=False, is_play_enabled=True,
                                   is_pause_enabled=True, is_next_enabled=True, is_previous_enabled=True)
        class Session:
            source_app_user_model_id = 'test-player'
            async def try_get_media_properties_async(self):
                return SimpleNamespace(title='Song', artist='Artist', album_title='Album', thumbnail=None)
            def get_playback_info(self):
                return SimpleNamespace(controls=controls, playback_status=4, playback_rate=1.0)
            def get_timeline_properties(self):
                return SimpleNamespace(position=timedelta(seconds=17), start_time=timedelta(seconds=2),
                                       end_time=timedelta(seconds=102), last_updated_time=None)
            async def try_pause_async(self):
                return True
        session = Session()
        manager = SimpleNamespace(get_sessions=lambda: [session], get_current_session=lambda: session)
        controller = MediaController()
        controller._manager = manager
        async def run():
            info = await controller._read_state()
            self.assertEqual((info.title, info.artist, info.duration, info.position), ('Song', 'Artist', 100, 15))
            self.assertTrue(info.is_playing)
            self.assertTrue(await controller._invoke('toggle'))
        asyncio.run(run())

    def test_subscription_handlers_and_artwork_refresh(self):
        class Session:
            def __init__(self):
                self.handlers = {}
            def add_media_properties_changed(self, fn):
                self.handlers['media'] = fn
                return 1
            def add_playback_info_changed(self, fn):
                self.handlers['playback'] = fn
                return 2
            def add_timeline_properties_changed(self, fn):
                self.handlers['timeline'] = fn
                return 3
            def remove_media_properties_changed(self, token): pass
            def remove_playback_info_changed(self, token): pass
            def remove_timeline_properties_changed(self, token): pass
        session = Session()
        controller = MediaController()
        controller._manager = SimpleNamespace(get_sessions=lambda: [session])
        controller._schedule = lambda fn: fn()
        controller._thumb_key = ('old',)
        controller._attach_sessions()
        self.assertEqual(set(session.handlers), {'media', 'playback', 'timeline'})
        session.handlers['media'](None, None)
        self.assertIsNone(controller._thumb_key)
        controller._detach_sessions()
        self.assertEqual(controller._subscribed, [])

        def fail(fn):
            raise RuntimeError('subscription failed')
        session.add_media_properties_changed = fail
        session.handlers.clear()
        controller._attach_sessions()
        self.assertTrue(controller._subscriptions_incomplete)
        self.assertEqual(set(session.handlers), {'playback', 'timeline'})
        controller._detach_sessions()

    def test_stale_artwork_does_not_poison_cache(self):
        from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream
        controller = MediaController()
        key = ('app', 'song')
        async def run():
            stream = InMemoryRandomAccessStream()
            writer = DataWriter(stream.get_output_stream_at(0))
            writer.write_bytes(b'cover')
            await writer.store_async()
            writer.detach_stream()
            class Ref:
                async def open_read_async(self):
                    controller._thumb_generation += 1
                    return stream
            data, _ = await controller._thumbnail(Ref(), key)
            self.assertEqual(data, b'cover')
            self.assertIsNone(controller._thumb_key)
        asyncio.run(run())

    def test_media_event_during_metadata_read_discards_result(self):
        controller = MediaController()
        class Session:
            source_app_user_model_id = 'test-player'
            async def try_get_media_properties_async(self):
                controller._thumb_generation += 1
                return SimpleNamespace(title='old', artist='old', album_title='old', thumbnail=None)
            def get_playback_info(self):
                return SimpleNamespace(controls=None, playback_status=4, playback_rate=1)
            def get_timeline_properties(self): return None
        session = Session()
        controller._manager = SimpleNamespace(get_sessions=lambda: [session], get_current_session=lambda: session)
        controller._info = MediaInfo(available=True, title='prior')
        info = asyncio.run(controller._read_state())
        self.assertEqual(info.title, 'prior')
        self.assertIsNone(controller._thumb_key)

    def test_artwork_read(self):
        from winrt.windows.storage.streams import DataReader, DataWriter, InMemoryRandomAccessStream

        async def run():
            stream = InMemoryRandomAccessStream()
            writer = DataWriter(stream.get_output_stream_at(0))
            writer.write_bytes(b'cover')
            await writer.store_async()
            writer.detach_stream()
            reader = DataReader(stream.get_input_stream_at(0))
            await reader.load_async(5)
            data = bytearray(5)
            reader.read_bytes(data)
            self.assertEqual(bytes(data), b'cover')
            reader.detach_stream()
            stream.close()
        asyncio.run(run())


if __name__ == '__main__':
    unittest.main()
