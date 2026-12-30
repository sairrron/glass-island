"""Call sources are tested offline. No bot account, phone or audio is needed."""
import os
import unittest
from dataclasses import replace
from unittest.mock import patch, Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from discord_voice import DiscordMonitor, result, fetch, snowflake
from events import Call, Events
from preferences import Options
from telephony import PhoneMonitor, CALL_STATE, DISCONNECTED, IDLE, unpack_call


class EventsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.events = Events(Options())

    def tearDown(self):
        self.events.deleteLater()
        self.app.processEvents()

    def test_priority_and_latest_item_per_source(self):
        e = self.events
        e.post("power", "Low", priority=2)
        e.post("media", "Track")
        e.post("media", "Next")
        self.assertEqual(e.banner.title, "Low")
        self.assertEqual(len(e.items), 2)
        self.assertEqual(e.items[0].title, "Next")
        e.dismiss("power")
        self.assertIsNone(e.banner)
        self.assertFalse(e._expiry.isActive())
        e.clear()
        self.assertFalse(e.items)

    def test_power_no_data_charging_low_thresholds(self):
        e = self.events
        e.set_power((43, False))
        self.assertIsNone(e.banner)
        e.set_power((20, False))
        self.assertEqual(e.banner.priority, 2)
        e.expire()
        e.set_power((18, False))
        self.assertIsNone(e.banner)
        e.set_power((8, False))
        self.assertIn("8 %", e.banner.title)
        e.set_power((11, True))
        self.assertIn("подключено", e.banner.title)
        e.set_power(None)
        self.assertFalse(e.items)

    def test_no_notifications_if_disabled(self):
        e = self.events
        e.configure(Options(banners=False, power_alerts=False))
        e.set_power((7, False))
        self.assertFalse(e.items)
        for i in range(11):
            e.post(str(i), str(i))
        self.assertEqual(len(e.items), 8)
        self.assertIsNone(e.banner)

    def test_incoming_call_preempts_voice_channel(self):
        e = self.events
        e.call("discord", Call("Discord", "В голосовом канале"))
        e.call("phone/3", unpack_call(2, True))
        self.assertTrue(e.active[0].incoming)
        self.assertEqual(len(e.active), 2)
        e.call("phone/3", unpack_call(0x100, True))
        self.assertFalse(any(c.incoming for c in e.active))
        e.call("phone/3", None, ended=True)
        self.assertEqual(e.banner.icon, "phone")
        self.assertEqual(e.active[0].source, "Discord")
        e.forget_source("discord")
        self.assertFalse(e.active)
        self.assertEqual(len(e.items), 1)

    def test_ignore_non_voice_and_unrecognized_status(self):
        self.assertIsNone(unpack_call(2, False))
        self.assertIsNone(unpack_call(0x8000, True))
        self.assertIsNone(unpack_call(DISCONNECTED, True))

    def test_tapi_event_queue_and_handle_release(self):
        monitor = PhoneMonitor(self.events, lambda note: None)
        states = []
        monitor.handle.value = 6
        class Line:
            media = 4
            released = []
            def lineGetMessage(self, app, pointer, timeout):
                if not states:
                    return -1
                msg = pointer._obj
                msg.kind, msg.device, msg.state = CALL_STATE, 42, states.pop(0)
                return 0
            def lineGetCallInfoW(self, device, data):
                data[2], data[8] = 200, self.media
                return 0
            def lineDeallocateCall(self, call):
                self.released.append(call.value)
            def lineShutdown(self, app):
                pass
        monitor.api = Line()
        states.append(2)
        monitor.drain()
        self.assertTrue(self.events.active[0].incoming)
        states.extend([0x100, DISCONNECTED, IDLE])
        monitor.drain()
        self.assertEqual(monitor.api.released, [42])
        self.assertFalse(self.events.calls)
        self.assertEqual(len(self.events.items), 1)
        monitor.api.media = 0x10
        states.append(2)
        monitor.drain()
        self.assertFalse(self.events.calls)
        monitor.stop()

    def test_discord_requires_explicit_configuration(self):
        report = Mock()
        d = DiscordMonitor(self.events, report)
        with patch.dict(os.environ, {}, clear=True), patch("discord_voice.fetch") as request:
            d.start()
            request.assert_not_called()
            self.assertFalse(d.schedule.isActive())
            self.assertIn("README", report.call_args.args[0])
        d.stop()

    def test_discord_invalid_ids(self):
        for bad in ("0", "abc", "-3", "٢", "../", "2"*22, None):
            self.assertFalse(snowflake(bad))

    def test_discord_only_reports_validated_response(self):
        data = dict(channel_id="23", user_id="15", self_mute=True)
        connected, _, _, confirmed = result(200, data, "15")
        self.assertTrue(confirmed)
        self.assertEqual(connected.source, "Discord")
        self.assertIn("микрофон", connected.status)
        for invalid in ([], {}, dict(data, user_id="16"), dict(data, channel_id=None)):
            self.assertIsNone(result(200, invalid, "15")[0])
        self.assertTrue(result(404, {"code": 10065}, "15")[3])
        self.assertFalse(result(404, {"code": 10004}, "15")[3])

    def test_discord_permissions_and_rate_limit(self):
        for code in (401, 403, 404):
            call, note, delay, verified = result(code, {}, "1")
            self.assertEqual(delay, 0)
            self.assertFalse(verified)
            self.assertIsNone(call)
            self.assertIn("остановлены", note)
        self.assertEqual(result(429, {}, "1", "61.8")[2], 62)
        self.assertGreaterEqual(result(429, {}, "1", "invalid")[2], 60)

    def test_discord_http_target_and_redirect_rejection(self):
        with patch("discord_voice.HTTPSConnection") as host:
            client = host.return_value
            response = client.getresponse.return_value
            response.status, response.read.return_value = 302, b""
            reply = fetch("22", "23", "test-value")
            host.assert_called_once_with("discord.com", timeout=7)
            self.assertEqual(client.request.call_args.args, ("GET", "/api/v10/guilds/22/voice-states/23"))
            self.assertEqual(client.request.call_count, 1)
            client.close.assert_called_once()
            self.assertIsNone(reply[0])

    def test_stale_response_cannot_restore_call(self):
        d = DiscordMonitor(self.events, Mock())
        d.finish(0, (Call("Discord", "online"), "OK", 20, True))
        self.assertTrue(self.events.calls)
        d.stop()
        d.finish(0, (Call("Discord", "online"), "OK", 20, True))
        self.assertFalse(self.events.calls)
        self.assertFalse(d.schedule.isActive())

    def test_offline_does_not_report_false_disconnect(self):
        d = DiscordMonitor(self.events, Mock())
        d.finish(0, (Call("Discord", "online"), "OK", 20, True))
        d.finish(0, result(503, {}, "1"))
        self.assertFalse(self.events.calls)
        self.assertFalse(self.events.items)
        d.stop()
