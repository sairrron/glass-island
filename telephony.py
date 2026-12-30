"""Event-driven TAPI 2.x observer. No dialing, call control or caller-ID lookup."""
import ctypes as ct
from ctypes import c_uint32 as DWORD
from PySide6.QtCore import QObject, QWinEventNotifier
from events import Call

MONITOR = 0x2
INTERACTIVE_VOICE = 0x4
USE_EVENT = 0x2
CALL_STATE = 2
LINE_CLOSE = 3
IDLE, OFFERING, DISCONNECTED = 1, 2, 0x4000
STATUS = {2: "Входящий вызов", 4: "Принят", 0x10: "Набор номера",
          0x20: "Ожидание ответа", 0x100: "Идёт разговор",
          0x400: "На удержании", 0x800: "Конференция"}


class Init(ct.Structure):
    _fields_ = [("total", DWORD), ("needed", DWORD), ("used", DWORD),
                ("options", DWORD), ("event", ct.c_void_p), ("completion", DWORD)]


class Message(ct.Structure):
    # TAPI handles are opaque 32-bit values even on Win64. The callback
    # instance and message parameters, unlike those handles, use DWORD_PTR.
    _fields_ = [("device", DWORD), ("kind", DWORD), ("instance", ct.c_size_t),
                ("state", ct.c_size_t), ("detail", ct.c_size_t), ("privilege", ct.c_size_t)]


def unpack_call(state, voice):
    if not voice or state not in STATUS:
        return None
    return Call("Телефон Windows", STATUS[state], state == OFFERING)


def buffer():
    # Only the fixed DWORD prefixes of LINEDEVCAPS / LINECALLINFO are used.
    data = (DWORD * 1024)()
    data[0] = ct.sizeof(data)
    return data


class PhoneMonitor(QObject):
    def __init__(self, events, report):
        super().__init__(events)
        self.events = events
        self.report = report
        self.notifier = None
        self.handle = DWORD()
        self.lines = []
        self.api = None

    def unavailable(self, message):
        self.report(message)
        self.events.post("access-phone", "Телефония Windows", message, 1, "phone")

    def start(self):
        try:
            self.api = ct.WinDLL("tapi32.dll")
            args = Init(ct.sizeof(Init), 0, 0, USE_EVENT)
            devices, version = DWORD(), DWORD(0x20000)
            result = self.api.lineInitializeExW(
                ct.byref(self.handle), None, None, "Glass Island", ct.byref(devices),
                ct.byref(version), ct.byref(args))
            if result != 0:
                self.handle = DWORD()
                self.unavailable("Windows не предоставила доступ к телефонии")
                return
            for index in range(devices.value):
                self._open_line(index)
            if not self.lines:
                self.stop()
                self.unavailable("Нет доступной голосовой линии TAPI")
                return
            self.notifier = QWinEventNotifier(args.event, self)
            self.notifier.activated.connect(self.drain)
            self.report("Подключено линий TAPI — " + str(len(self.lines)))
        except (AttributeError, OSError, TypeError, ValueError):
            self.stop()
            self.unavailable("Телефония Windows недоступна")

    def _open_line(self, index):
        version, extension = DWORD(), (DWORD * 4)()
        if self.api.lineNegotiateAPIVersion(self.handle, index, 0x10004, 0x20000,
                                            ct.byref(version), extension):
            return
        caps = buffer()
        if self.api.lineGetDevCapsW(self.handle, index, version, 0, caps):
            return
        # dwMediaModes in the fixed part of LINEDEVCAPS.
        if caps[2] < 64 or not caps[15] & INTERACTIVE_VOICE:
            return
        line = DWORD()
        if not self.api.lineOpenW(self.handle, index, ct.byref(line), version, 0,
                                  ct.c_size_t(index), MONITOR, 0, None):
            self.lines.append(line)

    def drain(self):
        msg = Message()
        # Bound each delivery so a busy switchboard cannot block painting.
        for _ in range(64):
            if not self.handle.value or self.api.lineGetMessage(self.handle, ct.byref(msg), 0):
                break
            if msg.kind == LINE_CLOSE:
                self.stop()
                self.unavailable("Линия отключена. Подключите её заново в настройках.")
                break
            if msg.kind != CALL_STATE:
                continue
            key = f"phone/{msg.device}"
            if msg.state in (IDLE, DISCONNECTED):
                self.events.call(key, None, ended=True)
                if msg.state == IDLE:
                    self.api.lineDeallocateCall(DWORD(msg.device))
                continue
            info = buffer()
            ok = self.api.lineGetCallInfoW(DWORD(msg.device), info) == 0
            # dwMediaMode is DWORD 8 in LINECALLINFO. Never treat a modem's
            # data/fax connection or an unknown media type as a voice call.
            voice = ok and info[2] >= 36 and bool(info[8] & INTERACTIVE_VOICE)
            self.events.call(key, unpack_call(msg.state, voice))

    def stop(self):
        if self.notifier:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
            self.notifier = None
        for line in self.lines:
            self.api.lineClose(line)
        self.lines.clear()
        if self.handle.value:
            self.api.lineShutdown(self.handle)
            self.handle = DWORD()
        self.events.forget_source("phone")
