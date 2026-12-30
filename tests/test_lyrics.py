"""Tests for lyrics.py using local responses only."""

import io
import json
import os
import socket
import threading
import time
import unittest
import urllib.error
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, QSize  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import lyrics  # noqa: E402
from lyrics import (LyricLine, LyricsPanel, LyricsResult, LyricsStatus,  # noqa: E402
                    TrackInfo, compute_panel_geometry, fetch_lyrics, parse_lrc,
                    status_message)

LRC = """[ar:Artist]
[ti:Song]
[offset:500]
[00:01.00]First line
[00:05.50][00:30.00]Repeated
[00:10.123]Third
no timestamp here
"""


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen(responses):
    """responses: list of callables/values consumed per call (value or exception)."""
    calls = []

    def opener(request, timeout=None):
        calls.append((request.full_url, timeout))
        item = responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, (bytes, str)):
            data = item.encode("utf-8") if isinstance(item, str) else item
            return _Resp(data)
        return _Resp(json.dumps(item).encode("utf-8"))

    opener.calls = calls
    return opener


def _http(code):
    return urllib.error.HTTPError("https://lrclib.net", code, "x", None, None)


class ParseLrcTests(unittest.TestCase):
    def test_parses_sorted_with_offset_and_multi_stamps(self):
        lines = parse_lrc(LRC)
        self.assertEqual([round(l.time, 3) for l in lines],
                         [1.5, 6.0, 10.623, 30.5])
        self.assertEqual([l.text for l in lines], ["First line", "Repeated", "Third", "Repeated"])

    def test_empty_and_plain(self):
        self.assertEqual(parse_lrc(""), [])
        self.assertEqual(parse_lrc(None), [])
        self.assertEqual(parse_lrc("just text\nno stamps"), [])

    def test_fraction_digits_and_negative_offset_clamped(self):
        lines = parse_lrc("[offset:-2000]\n[00:01.5]a\n[00:00.2]b\n[01:00:50]c")
        self.assertEqual([l.time for l in lines[:2]], [0.0, 0.0])  # negative offset clamped
        self.assertAlmostEqual(lines[2].time, 60.5 - 2.0, places=3)  # [01:00:50] -> 60.5


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.track = TrackInfo("A", "T", "Al", 200)

    def test_get_success_synced(self):
        opener = _fake_urlopen([{"syncedLyrics": LRC, "plainLyrics": "p"}])
        with mock.patch("urllib.request.urlopen", opener):
            res = fetch_lyrics("A", "T", "Al", 200, timeout=3)
        self.assertEqual(res.status, LyricsStatus.OK)
        self.assertTrue(res.has_synced)
        self.assertEqual(res.plain, "p")
        url, timeout = opener.calls[0]
        self.assertIn("/api/get?", url)
        self.assertIn("track_name=T", url)
        self.assertIn("artist_name=A", url)
        self.assertIn("duration=200", url)
        self.assertEqual(timeout, 3)
        self.assertEqual(len(opener.calls), 1)  # no search needed

    def test_plain_only_is_ok_without_synced(self):
        opener = _fake_urlopen([{"syncedLyrics": None, "plainLyrics": "line1\nline2"}])
        with mock.patch("urllib.request.urlopen", opener):
            res = fetch_lyrics("A", "T")
        self.assertEqual(res.status, LyricsStatus.OK)
        self.assertFalse(res.has_synced)
        self.assertEqual(res.plain, "line1\nline2")

    def test_404_falls_back_to_search(self):
        opener = _fake_urlopen([_http(404), [{"instrumental": True},
                                              {"syncedLyrics": "[00:01.00]x", "plainLyrics": ""}]])
        with mock.patch("urllib.request.urlopen", opener):
            res = fetch_lyrics("A", "T")
        self.assertEqual(res.status, LyricsStatus.OK)
        self.assertEqual(res.synced[0].text, "x")
        self.assertIn("/api/search?", opener.calls[1][0])

    def test_not_found_everywhere(self):
        opener = _fake_urlopen([_http(404), _http(404)])
        with mock.patch("urllib.request.urlopen", opener):
            self.assertEqual(fetch_lyrics("A", "T").status, LyricsStatus.NOT_FOUND)

    def test_empty_search_list_is_not_found(self):
        opener = _fake_urlopen([_http(404), []])
        with mock.patch("urllib.request.urlopen", opener):
            self.assertEqual(fetch_lyrics("A", "T").status, LyricsStatus.NOT_FOUND)

    def test_unauthorized(self):
        for code in (401, 403):
            opener = _fake_urlopen([_http(code)])
            with mock.patch("urllib.request.urlopen", opener):
                res = fetch_lyrics("A", "T")
            self.assertEqual(res.status, LyricsStatus.UNAUTHORIZED, code)
            self.assertIn(str(code), res.detail)

    def test_server_error(self):
        opener = _fake_urlopen([_http(500)])
        with mock.patch("urllib.request.urlopen", opener):
            res = fetch_lyrics("A", "T")
        self.assertEqual(res.status, LyricsStatus.HTTP)
        self.assertEqual(res.detail, "HTTP 500")

    def test_timeout_variants(self):
        for exc in (socket.timeout("t"), TimeoutError("t"),
                    urllib.error.URLError(socket.timeout("t"))):
            opener = _fake_urlopen([exc])
            with mock.patch("urllib.request.urlopen", opener):
                self.assertEqual(fetch_lyrics("A", "T").status, LyricsStatus.TIMEOUT)

    def test_network_error(self):
        opener = _fake_urlopen([urllib.error.URLError("dns down")])
        with mock.patch("urllib.request.urlopen", opener):
            res = fetch_lyrics("A", "T")
        self.assertEqual(res.status, LyricsStatus.NETWORK)

    def test_bad_json_and_bad_shape(self):
        for body in (b"<html>", b"[1,2]"):
            opener = _fake_urlopen([body])
            with mock.patch("urllib.request.urlopen", opener):
                self.assertEqual(fetch_lyrics("A", "T").status, LyricsStatus.BAD_RESPONSE)

    def test_oversized_response(self):
        big = b"{" + b" " * (lyrics.MAX_RESPONSE_BYTES + 10) + b"}"
        opener = _fake_urlopen([big])
        with mock.patch("urllib.request.urlopen", opener):
            self.assertEqual(fetch_lyrics("A", "T").status, LyricsStatus.BAD_RESPONSE)

    def test_no_title_makes_no_request(self):
        opener = _fake_urlopen([])
        with mock.patch("urllib.request.urlopen", opener):
            self.assertEqual(fetch_lyrics("A", "  ").status, LyricsStatus.NO_TRACK)
        self.assertEqual(opener.calls, [])

    def test_unexpected_exception_is_mapped(self):
        with mock.patch("urllib.request.urlopen", side_effect=RuntimeError("boom")):
            self.assertEqual(fetch_lyrics("A", "T").status, LyricsStatus.ERROR)

    def test_status_messages_are_russian(self):
        self.assertIn("не найден", status_message(LyricsStatus.NOT_FOUND))
        self.assertIn("Сервис", status_message(LyricsStatus.TIMEOUT))
        self.assertIn("401", status_message(LyricsStatus.UNAUTHORIZED))


class GeometryTests(unittest.TestCase):
    screen = QRect(0, 0, 1920, 1080)
    size = QSize(320, 420)

    def test_right_of_island(self):
        g = compute_panel_geometry(QRect(800, 20, 300, 40), self.size, self.screen, gap=10)
        self.assertEqual(g.left(), 1110)  # island right edge (inclusive 1099) + gap 10 + 1
        self.assertEqual(g.top(), 20)

    def test_falls_back_to_left_near_right_edge(self):
        g = compute_panel_geometry(QRect(1600, 20, 300, 40), self.size, self.screen, gap=10)
        self.assertEqual(g.right(), 1600 - 10 - 1)
        self.assertTrue(self.screen.contains(g))

    def test_falls_back_below_when_no_horizontal_room(self):
        screen = QRect(0, 0, 500, 1080)
        g = compute_panel_geometry(QRect(100, 20, 300, 40), QSize(320, 420), screen, gap=10)
        self.assertGreaterEqual(g.top(), 40 + 10)
        self.assertTrue(screen.contains(g))

    def test_clamped_vertically_to_screen(self):
        g = compute_panel_geometry(QRect(800, 1000, 300, 40), self.size, self.screen, gap=10)
        self.assertTrue(self.screen.contains(g))


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.calls = []
        self.gate = threading.Event()
        self.next_result = LyricsResult(LyricsStatus.OK, synced=tuple(parse_lrc(LRC)),
                                        plain="x")
        self._echo = False

        def fetcher(track, timeout):
            self.calls.append(track)
            self.gate.wait(2)
            if self.next_result is None:  # echo the track so stale results are detectable
                return LyricsResult(LyricsStatus.OK, plain=f"for:{track.title}")
            return self.next_result

        self.panel = LyricsPanel(fetcher=fetcher, timeout=1)
        self.anchor = QRect(100, 100, 300, 40)
        self.screen = QRect(0, 0, 1920, 1080)
        self.track = TrackInfo("A", "T")

    def tearDown(self):
        self.gate.set()
        self.panel.close_panel()
        self.panel.deleteLater()
        self.app.processEvents()

    def _wait_for(self, predicate, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_no_network_before_open(self):
        self.panel.set_track(self.track)
        self.app.processEvents()
        self.assertEqual(self.calls, [])
        self.assertFalse(self.panel.is_open)

    def test_open_fetches_then_shows_synced(self):
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.assertTrue(self.panel.is_open)
        self.gate.set()
        self.assertTrue(self._wait_for(lambda: self.panel.result is not None))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.panel.result.status, LyricsStatus.OK)
        self.panel.update_position(2.0)
        self.assertEqual(self.panel.current_index, 0)
        self.assertEqual(self.panel.current_text, "First line")
        self.panel.update_position(7.0)
        self.assertEqual(self.panel.current_text, "Repeated")
        self.panel.update_position(-5)  # clamped to 0 -> before first line
        self.assertEqual(self.panel.current_index, -1)

    def test_plain_fallback_without_timestamps(self):
        self.next_result = LyricsResult(LyricsStatus.OK, plain="hello")
        self.gate.set()
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.assertTrue(self._wait_for(lambda: self.panel.result is not None))
        self.assertIn("без таймкодов", self.panel.status_text)
        self.assertEqual(self.panel.current_index, -1)

    def test_stale_result_dropped_after_close(self):
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.panel.close_panel()
        self.gate.set()
        self._wait_for(lambda: False, timeout=0.3)
        self.assertIsNone(self.panel.result)
        self.assertFalse(self.panel.isVisible())

    def test_stale_result_dropped_after_track_change(self):
        self.next_result = None  # echo mode: result text names the track it was fetched for
        self.panel.open_for(self.track, self.anchor, self.screen)   # A: request blocked
        self.panel.set_track(TrackInfo("B", "Other"))               # B: newer request
        self.gate.set()
        self.assertTrue(self._wait_for(lambda: self.panel.result is not None
                                       and self.panel.result.plain == "for:Other"))
        self._wait_for(lambda: False, timeout=0.3)  # let A's stale result arrive
        self.assertEqual(self.panel.result.plain, "for:Other")
        self.assertEqual([c.title for c in self.calls], ["T", "Other"])

    def test_rapid_skipping_only_fetches_the_latest_pending_track(self):
        self.next_result = None
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.assertTrue(self._wait_for(lambda: len(self.calls) == 1))
        for number in range(40):
            self.panel.set_track(TrackInfo("A", str(number)))
        self.assertEqual(len(self.calls), 1)
        self.gate.set()
        self.assertTrue(self._wait_for(lambda: self.panel.result is not None))
        self.assertEqual([t.title for t in self.calls], ["T", "39"])
        self.assertEqual(self.panel.result.plain, "for:39")

    def test_closing_discards_pending_track(self):
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.panel.set_track(TrackInfo("B", "Skip"))
        self.panel.close_panel()
        self.gate.set()
        self.assertTrue(self._wait_for(lambda: not self.panel._queue._busy))
        self.assertEqual([t.title for t in self.calls], ["T"])
        self.assertIsNone(self.panel.result)

    def test_reopen_uses_cache_and_retries_errors(self):
        self.gate.set()
        self.panel.open_for(self.track, self.anchor, self.screen)
        self._wait_for(lambda: self.panel.result is not None)
        self.panel.close_panel()
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.assertEqual(len(self.calls), 1)  # cached OK result, no new request
        self.assertEqual(self.panel.result.status, LyricsStatus.OK)

        self.panel.close_panel()
        self.next_result = LyricsResult(LyricsStatus.TIMEOUT)
        self.panel.open_for(TrackInfo("C", "Z"), self.anchor, self.screen)
        self._wait_for(lambda: self.panel.result is not None)
        self.panel.close_panel()
        self.panel.open_for(TrackInfo("C", "Z"), self.anchor, self.screen)
        self.assertEqual(len(self.calls), 3)  # errors are not cached

    def test_error_status_message_shown(self):
        self.next_result = LyricsResult(LyricsStatus.UNAUTHORIZED, detail="HTTP 403")
        self.gate.set()
        self.panel.open_for(self.track, self.anchor, self.screen)
        self.assertTrue(self._wait_for(lambda: self.panel.result is not None))
        self.assertIn("403", self.panel.status_text)

    def test_fetcher_exception_is_contained(self):
        def boom(track, timeout):
            raise RuntimeError("x")

        panel = LyricsPanel(fetcher=boom)
        panel.open_for(self.track, self.anchor, self.screen)
        self.assertTrue(self._wait_for(lambda: panel.result is not None))
        self.assertEqual(panel.result.status, LyricsStatus.ERROR)
        panel.close_panel()
        panel.deleteLater()

    def test_reopen_and_close_do_not_leak_threads(self):
        before = threading.active_count()
        for _ in range(20):
            self.panel.open_for(TrackInfo("L", str(_)), self.anchor, self.screen)
            self.panel.close_panel()
        self.gate.set()
        self._wait_for(lambda: threading.active_count() <= before, timeout=3)
        self.assertLessEqual(threading.active_count(), before)

    def test_no_track_and_empty_title(self):
        self.panel.open_for(None, self.anchor, self.screen)
        self.assertIn("Нет данных", self.panel.status_text)
        self.panel.open_for(TrackInfo("A", " "), self.anchor, self.screen)
        self.assertIn("Нет данных", self.panel.status_text)
        self.assertEqual(self.calls, [])

    def test_position_after_close_is_harmless(self):
        self.panel.update_position(float("nan"))
        self.panel.update_position("bad")
        self.panel.update_position(3)  # no lines yet: must not raise
        self.assertEqual(self.panel.current_index, -1)

    def test_panel_placed_by_geometry(self):
        self.panel.open_for(self.track, self.anchor, self.screen)
        expected = compute_panel_geometry(self.anchor, self.panel.size(), self.screen)
        self.assertEqual(self.panel.geometry().topLeft(), expected.topLeft())
        self.panel.close_panel()


if __name__ == "__main__":
    unittest.main()
