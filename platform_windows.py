"""Windows-only helpers for the dynamic-island overlay.

Standard library only (ctypes). Importing is safe on any platform: on non-Windows
systems every function returns a neutral value (NONE / False / None) and nothing is loaded.

Public interface
----------------
ForegroundKind                         enum: NONE, OWN, DESKTOP, TASKBAR, APP
classify_foreground(own_hwnd=None)     -> ForegroundKind (root window of foreground)
is_shell_foreground(own_hwnd=None)     -> bool, True for DESKTOP or TASKBAR
enable_blur_behind(hwnd, enable=True)  -> bool, DwmEnableBlurBehindWindow
enable_acrylic(hwnd, tint_abgr)        -> bool, undocumented SetWindowCompositionAttribute
make_non_activating(hwnd)              -> bool, adds WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
show_no_activate(hwnd)                 -> bool, shows without taking focus
toggle_visibility(hwnd)                -> bool, returns the new visible state
parse_hotkey(combo)                    -> (modifiers, virtual_key), raises ValueError
GlobalHotkey(combo, callback)          start() -> bool, stop(); own message-loop thread
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import traceback
from ctypes import wintypes
from enum import Enum
from typing import Callable, Optional, Tuple

__all__ = [
    "ForegroundKind",
    "classify_foreground",
    "is_shell_foreground",
    "enable_blur_behind",
    "enable_acrylic",
    "make_non_activating",
    "ensure_topmost",
    "show_no_activate",
    "toggle_visibility",
    "parse_hotkey",
    "GlobalHotkey",
    "IS_WINDOWS",
]

IS_WINDOWS = sys.platform == "win32"


class PowerStatus(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flags", ctypes.c_ubyte),
                ("percent", ctypes.c_ubyte), ("saving", ctypes.c_ubyte),
                ("remaining", wintypes.DWORD), ("lifetime", wintypes.DWORD)]


def battery():
    if not IS_WINDOWS:
        return None
    sample = PowerStatus()
    if not kernel32.GetSystemPowerStatus(ctypes.byref(sample)):
        return None
    if sample.flags & 128 or sample.percent > 100 or sample.ac not in (0, 1):
        return None
    return sample.percent, bool(sample.ac)


def reduced_motion():
    """Respect Windows' client-area animation preference."""
    if not IS_WINDOWS:
        return False
    enabled = wintypes.BOOL()
    if user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
        return not enabled.value  # SPI_GETCLIENTAREAANIMATION
    return False

GA_ROOT = 2
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_NOOWNERZORDER = 0x0200
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
DWM_BB_ENABLE = 0x1
WCA_ACCENT_POLICY = 19
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_SWITCHSTART = 0x0014   # Alt+Tab switcher opened
EVENT_SYSTEM_SWITCHEND = 0x0015     # Alt+Tab switcher closed
EVENT_SYSTEM_MINIMIZESTART = 0x0016
EVENT_SYSTEM_MINIMIZEEND = 0x0017
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
# Two narrow ranges instead of one wide range: only the z-order/focus-relevant events are delivered.
_WINEVENT_RANGES = ((EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND), (EVENT_SYSTEM_SWITCHSTART, EVENT_SYSTEM_MINIMIZEEND))
WATCHED_WINEVENTS = frozenset({
    EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_SWITCHSTART, EVENT_SYSTEM_SWITCHEND,
    EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND,
})


class ForegroundKind(Enum):
    NONE = "none"          # no foreground window or not on Windows
    OWN = "own"            # a window of this process (e.g. the island itself)
    DESKTOP = "desktop"    # Progman, or WorkerW (desktop is clicked)
    TASKBAR = "taskbar"    # Shell_TrayWnd and friends
    APP = "app"            # any other application window


DESKTOP_CLASSES = frozenset({"Progman"})
# WorkerW is the wallpaper host; it is foreground only when the desktop is clicked.
DESKTOP_WORKER_CLASSES = frozenset({"WorkerW"})
TASKBAR_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow"})

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    _WINEVENTPROC = ctypes.WINFUNCTYPE(
        None, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
    )

    class DWM_BLURBEHIND(ctypes.Structure):
        _fields_ = [
            ("dwFlags", wintypes.DWORD),
            ("fEnable", wintypes.BOOL),
            ("hRgnBlur", ctypes.c_void_p),
            ("fTransitionOnMaximized", wintypes.BOOL),
        ]

    class ACCENT_POLICY(ctypes.Structure):
        _fields_ = [
            ("AccentState", ctypes.c_int),
            ("AccentFlags", ctypes.c_int),
            ("GradientColor", ctypes.c_uint),
            ("AnimationId", ctypes.c_int),
        ]

    class WINCOMPATTRDATA(ctypes.Structure):
        _fields_ = [
            ("Attribute", ctypes.c_int),
            ("Data", ctypes.c_void_p),
            ("SizeOfData", ctypes.c_size_t),
        ]

    def _bind() -> None:
        """Declare signatures so 64-bit HWND values are not truncated."""
        HWND = ctypes.c_void_p
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = HWND
        user32.GetAncestor.argtypes = [HWND, wintypes.UINT]
        user32.GetAncestor.restype = HWND
        user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = [HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SetWindowPos.restype = wintypes.BOOL
        get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        get_long.argtypes = [HWND, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.SetWinEventHook.argtypes = [
            wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, _WINEVENTPROC,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ]
        user32.SetWinEventHook.restype = ctypes.c_void_p
        user32.UnhookWinEvent.argtypes = [ctypes.c_void_p]
        user32.UnhookWinEvent.restype = wintypes.BOOL

    _bind()


# ---------------------------------------------------------------- detection

def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    return buf.value if user32.GetClassNameW(hwnd, buf, 256) else ""


def _root(hwnd: int) -> int:
    return user32.GetAncestor(hwnd, GA_ROOT) or hwnd


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def classify_foreground(own_hwnd: Optional[int] = None) -> ForegroundKind:
    """Classify the current foreground window (root level).

    OWN is checked first: a window owned by this process, or the root of
    ``own_hwnd`` (the island), is never reported as desktop/app. Then the
    shell windows Progman / WorkerW (desktop) and Shell_TrayWnd (taskbar) are
    recognised; everything else is APP.
    """
    if not IS_WINDOWS:
        return ForegroundKind.NONE
    fg = user32.GetForegroundWindow()
    if not fg:
        return ForegroundKind.NONE
    root = _root(fg)
    if _pid_of(root) == os.getpid():
        return ForegroundKind.OWN
    if own_hwnd and root == _root(int(own_hwnd)):
        return ForegroundKind.OWN
    cls = _class_name(root)
    if cls in DESKTOP_CLASSES or cls in DESKTOP_WORKER_CLASSES:
        return ForegroundKind.DESKTOP
    if cls in TASKBAR_CLASSES:
        return ForegroundKind.TASKBAR
    return ForegroundKind.APP


def is_shell_foreground(own_hwnd: Optional[int] = None) -> bool:
    """True when the desktop or the taskbar is in the foreground."""
    return classify_foreground(own_hwnd) in (ForegroundKind.DESKTOP, ForegroundKind.TASKBAR)


# ---------------------------------------------------------------- glass / blur

def enable_blur_behind(hwnd: int, enable: bool = True) -> bool:
    """Enable/disable DWM blur-behind for the whole window.

    Works on Windows 7+ but is a no-op visually unless the Qt window is
    translucent (WA_TranslucentBackground) and its background is transparent.
    """
    if not IS_WINDOWS or not hwnd:
        return False
    bb = DWM_BLURBEHIND(DWM_BB_ENABLE, bool(enable), None, False)
    hr = dwmapi.DwmEnableBlurBehindWindow(ctypes.c_void_p(hwnd), ctypes.byref(bb))
    return hr == 0


def enable_acrylic(hwnd: int, tint_abgr: int = 0x99202020) -> bool:
    """Best-effort acrylic (Windows 10 1803+) via undocumented API.

    Returns False when the API is missing. Do not combine with enable_blur_behind.
    """
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        fn = user32.SetWindowCompositionAttribute
    except AttributeError:
        return False
    fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(WINCOMPATTRDATA)]
    fn.restype = wintypes.BOOL
    accent = ACCENT_POLICY(ACCENT_ENABLE_ACRYLICBLURBEHIND, 0, tint_abgr, 0)
    data = WINCOMPATTRDATA(
        WCA_ACCENT_POLICY,
        ctypes.cast(ctypes.pointer(accent), ctypes.c_void_p),
        ctypes.sizeof(accent),
    )
    return bool(fn(ctypes.c_void_p(hwnd), ctypes.pointer(data)))


# ---------------------------------------------------------------- focus safety

def make_non_activating(hwnd: int) -> bool:
    """Mark the island so it never activates (takes focus) and stays off Alt+Tab/taskbar.

    Effective the next time the window is shown. Pair with show_no_activate.
    """
    if not IS_WINDOWS or not hwnd:
        return False
    get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
    ex = get_long(hwnd, GWL_EXSTYLE)
    if not ex:
        return False
    set_long(hwnd, GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
    return True


def ensure_topmost(hwnd: int, restore_minimized: bool = True, force: bool = False) -> bool:
    """Keep a visible overlay above ordinary windows, without taking focus.

    Invoke on the GUI thread only, and never for an intentionally hidden window.
    This cannot override protected desktops or exclusive fullscreen rendering.
    ``force=True`` re-issues HWND_TOPMOST even when WS_EX_TOPMOST is already set:
    z-order changes (Alt+Tab, minimize, activation of another app) do not clear that
    flag, so the early return would otherwise skip the re-raise.
    """
    if not IS_WINDOWS or not hwnd:
        return False
    if restore_minimized and user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    if not user32.IsWindowVisible(hwnd):
        return False
    get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
    if not force and get_long(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST:
        return True
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
    return bool(user32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0, flags))


def show_no_activate(hwnd: int) -> bool:
    """Show the window without activating it (foreground focus is not taken)."""
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE))


def toggle_visibility(hwnd: int) -> bool:
    """Hide if visible, otherwise show without activation. Returns the new visible state.

    Call from the Qt thread (e.g. via a queued signal) so Qt's own visibility state stays in sync.
    """
    if not IS_WINDOWS or not hwnd:
        return False
    if user32.IsWindowVisible(hwnd):
        user32.ShowWindow(hwnd, SW_HIDE)
        return False
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    return True


# ---------------------------------------------------------------- window events

class WinEventWatcher:
    """Out-of-context WinEvent hooks for foreground/Alt+Tab/minimize changes.

    Replaces nothing: it only tells the owner that the z-order may have changed,
    so the owner can re-assert topmost immediately instead of waiting for the next
    poll tick. Events are delivered on the thread that called start(), which must
    pump messages (the Qt GUI thread does). WINEVENT_SKIPOWNPROCESS drops this
    process's own events, so our SetWindowPos calls cannot feed back into the hook.
    ``callback(event, hwnd)`` runs synchronously inside message dispatch; keep it cheap.
    """

    def __init__(self, callback: Callable[[int, int], None]):
        self._callback = callback
        self._hooks: list = []
        self._proc = None  # keeps the ctypes thunk alive while hooked

    def start(self) -> bool:
        """Install the hooks. Returns False when unsupported or nothing could be hooked."""
        if not IS_WINDOWS or self._hooks:
            return False
        self._proc = _WINEVENTPROC(self._dispatch)
        flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
        for lo, hi in _WINEVENT_RANGES:
            handle = user32.SetWinEventHook(lo, hi, None, self._proc, 0, 0, flags)
            if handle:
                self._hooks.append(handle)
        if not self._hooks:
            self._proc = None
        return bool(self._hooks)

    def _dispatch(self, _hook, event, hwnd, _id_object, _id_child, _thread, _time) -> None:
        if event not in WATCHED_WINEVENTS:
            return
        try:
            self._callback(int(event), int(hwnd or 0))
        except Exception:
            traceback.print_exc()

    def stop(self) -> None:
        """Unhook everything. Safe to call repeatedly."""
        for handle in self._hooks:
            user32.UnhookWinEvent(handle)
        self._hooks = []
        self._proc = None

# ---------------------------------------------------------------- global hotkey

_MOD_NAMES = {
    "CTRL": MOD_CONTROL, "CONTROL": MOD_CONTROL,
    "ALT": MOD_ALT,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN, "SUPER": MOD_WIN, "META": MOD_WIN,
}
_KEY_NAMES = {
    "SPACE": 0x20, "TAB": 0x09, "ENTER": 0x0D, "RETURN": 0x0D,
    "ESC": 0x1B, "ESCAPE": 0x1B, "INSERT": 0x2D, "DELETE": 0x2E,
    "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27, "DOWN": 0x28,
}


def parse_hotkey(combo: str) -> Tuple[int, int]:
    """Parse e.g. "Ctrl+Alt+I" or "Win+Shift+F12" into (MOD_* flags, virtual-key code)."""
    parts = [p.strip().upper() for p in combo.split("+") if p.strip()]
    if len(parts) < 2:
        raise ValueError(f"hotkey needs at least one modifier and a key: {combo!r}")
    mods = 0
    for part in parts[:-1]:
        if part not in _MOD_NAMES:
            raise ValueError(f"unknown modifier {part!r} in {combo!r}")
        mods |= _MOD_NAMES[part]
    key = parts[-1]
    if len(key) == 1 and (key.isalpha() or key.isdigit()):
        vk = ord(key)
    elif key[:1] == "F" and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    elif key in _KEY_NAMES:
        vk = _KEY_NAMES[key]
    else:
        raise ValueError(f"unknown key {key!r} in {combo!r}")
    return mods, vk


class GlobalHotkey:
    """System-wide hotkey on its own daemon thread (never touches the Qt event loop).

    ``callback`` runs on the hotkey thread. Do not touch Qt widgets there; emit a
    Qt signal (queued connection) or use QTimer.singleShot via a queued slot instead.
    Modifiers include MOD_NOREPEAT, so holding the keys fires only once.
    """

    def __init__(self, combo: str, callback: Callable[[], None], hotkey_id: int = 0x4449):
        self._mods, self._vk = parse_hotkey(combo)
        self._callback = callback
        self._id = hotkey_id
        self._thread: Optional[threading.Thread] = None
        self._tid = 0
        self._ready = threading.Event()
        self._ok = False

    def start(self, timeout: float = 2.0) -> bool:
        """Register the hotkey. Returns False if unsupported, already running, or taken by another app."""
        if not IS_WINDOWS or self._thread is not None:
            return False
        self._ready.clear()
        self._ok = False
        self._thread = threading.Thread(target=self._run, name="dynamic-island-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self._ok

    def _run(self) -> None:
        msg = wintypes.MSG()
        try:
            self._tid = kernel32.GetCurrentThreadId()
            # Create this thread's message queue before signalling readiness,
            # so stop() can post WM_QUIT reliably.
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            self._ok = bool(user32.RegisterHotKey(None, self._id, self._mods | MOD_NOREPEAT, self._vk))
        finally:
            self._ready.set()
        if not self._ok:
            return
        try:
            while True:
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:  # 0 = WM_QUIT, -1 = error
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self._id:
                    try:
                        self._callback()
                    except Exception:
                        traceback.print_exc()
        finally:
            user32.UnregisterHotKey(None, self._id)

    def stop(self, timeout: float = 2.0) -> None:
        """Unregister and join the thread. Safe to call multiple times."""
        t = self._thread
        if t is None:
            return
        if t.is_alive() and self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            t.join(timeout)
        self._thread = None
        self._tid = 0


if __name__ == "__main__":
    if not IS_WINDOWS:
        print("platform_windows: Windows only")
    else:
        print("foreground:", classify_foreground().value)
        if "--hotkey" in sys.argv:
            hk = GlobalHotkey("Ctrl+Alt+Shift+F24", lambda: print("hotkey fired"))
            print("registered:", hk.start())
            hk.stop()
            print("stopped")
