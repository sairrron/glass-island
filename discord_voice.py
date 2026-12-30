"""Optional Discord REST integration. Uses a configured bot, never a user token."""
import json
import math
import os
import threading
from http.client import HTTPSConnection
from PySide6.QtCore import QObject, QTimer, Signal
from events import Call

INTERVAL = 20
IDLE = "Подключено · вне голосового канала"
FAILED = "Discord недоступен. Повтор через минуту."


def snowflake(value):
    return isinstance(value, str) and value.isascii() and value.isdigit() and (
        1 <= len(value) <= 20 and 0 < int(value) < 2**64)


def result(status, body, who, retry=None):
    """Call, diagnostic text, retry delay and whether absence is confirmed."""
    if not isinstance(body, dict):
        body = {}
    if status == 200 and body.get("user_id") == who and snowflake(body.get("channel_id")):
        message = ("Канал · звук выключен" if body.get("self_deaf") or body.get("deaf") else
                   "Канал · микрофон выключен" if body.get("self_mute") or body.get("mute")
                   else "В голосовом канале")
        return Call("Discord", message), message, INTERVAL, True
    if status == 404 and body.get("code") == 10065:
        return None, IDLE, INTERVAL, True
    if status == 429:
        try:
            delay = max(INTERVAL, math.ceil(float(retry or body.get("retry_after", 60))))
        except (ValueError, TypeError, OverflowError):
            delay = 60
        return None, "Лимит запросов Discord. Ожидаю разрешённый интервал.", delay, False
    if status in (401, 403, 404):
        reason = {401: "Проверьте токен бота", 403: "Нет доступа к каналу или серверу",
                  404: "Проверьте сервер и ID пользователя"}[status]
        return None, reason + ". Запросы остановлены.", 0, False
    return None, FAILED, 60, False


def fetch(guild, who, token):
    # Fixed host and numeric IDs only. http.client does not follow redirects.
    conn = HTTPSConnection("discord.com", timeout=7)
    try:
        conn.request("GET", f"/api/v10/guilds/{guild}/voice-states/{who}", headers={
            "Authorization": "Bot " + token,
            "User-Agent": "DiscordBot (https://github.com/sairrron/glass-island, 11.0)",
            "Accept": "application/json",
        })
        response = conn.getresponse()
        try:
            body = json.loads(response.read(32768))
        except (ValueError, UnicodeError):
            body = {}
        return result(response.status, body, who, response.getheader("Retry-After"))
    finally:
        conn.close()


class DiscordMonitor(QObject):
    done = Signal(int, object)

    def __init__(self, events, report):
        super().__init__(events)
        self.events = events
        self.report = report
        self.generation = 0
        self.schedule = QTimer(self, singleShot=True)
        self.schedule.timeout.connect(self.poll)
        self.done.connect(self.finish)

    def start(self):
        self.generation += 1
        self.poll()

    def poll(self):
        guild = os.getenv("GLASS_DISCORD_GUILD_ID")
        who = os.getenv("GLASS_DISCORD_USER_ID")
        token = os.getenv("GLASS_DISCORD_BOT_TOKEN", "")
        if not (snowflake(guild) and snowflake(who) and token.isascii()
                and token and not any(ch.isspace() for ch in token)):
            self.events.call("discord", None)
            self.report("Нужны параметры бота и ID из README")
            self.events.post("access-discord", "Discord не подключён", "Укажите параметры бота из README", 1, "phone")
            return
        version = self.generation

        def worker():
            try:
                reply = fetch(guild, who, token)
            except Exception:
                reply = None, FAILED, 60, False
            try:
                self.done.emit(version, reply)
            except RuntimeError:
                pass  # Qt has already shut down

        threading.Thread(target=worker, daemon=True, name="discord-voice").start()

    def finish(self, version, reply):
        if self.generation != version:
            return
        value, note, delay, confirmed = reply
        self.events.call("discord", value, ended=confirmed and value is None)
        if not delay:
            self.events.post("access-discord", "Discord не подключён", note, 1, "phone")
        elif confirmed:
            self.events.dismiss("access-discord")
        self.report(note)
        if 0 < delay <= 2_000_000:
            self.schedule.start(delay*1000)

    def stop(self):
        self.generation += 1
        self.schedule.stop()
        self.events.forget_source("discord")
