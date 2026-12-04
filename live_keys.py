"""Live check of the scan codes keys go out with, without touching any window: a low-level keyboard hook sees each
injected key the way the system queues it (scan code, extended bit: what WM_KEYDOWN's lParam and raw input get) and
swallows the ones tagged as this test's, so no window, the person's included, ever receives them.
Old path: uiautomation.SendKeys (what desktop.py used). New path: desktop._press. Run: python live_keys.py"""
import ctypes
import threading
import time
from ctypes import wintypes

import uiautomation as uia
import desktop

KEYS = "ctrl+a home shift+end"
user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")


class KBDLL(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, PROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
seen = []


@PROC
def hook(code, wparam, lparam):
    k = ctypes.cast(lparam, ctypes.POINTER(KBDLL)).contents
    if code == 0 and k.dwExtraInfo == desktop.KEY_TAG:
        if wparam in (0x100, 0x104):  # WM_KEYDOWN, WM_SYSKEYDOWN
            seen.append((k.vkCode, k.scanCode | (0x100 if k.flags & 1 else 0)))  # the E0 bit, as GLFW reads lParam
        return 1  # swallowed: no window gets it
    return user32.CallNextHookEx(None, code, wparam, lparam)


def capture(send):
    seen.clear()
    tid = kernel32.GetCurrentThreadId()
    h = user32.SetWindowsHookExW(13, hook, None, 0)  # WH_KEYBOARD_LL
    assert h, ctypes.get_last_error()

    def go():
        time.sleep(0.2)
        try:
            send()
        finally:
            time.sleep(0.2)
            user32.PostThreadMessageW(tid, 0x12, 0, 0)  # WM_QUIT
    threading.Thread(target=go).start()
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        pass
    user32.UnhookWindowsHookEx(h)
    return list(seen)


def old():  # uiautomation.SendKeys exactly as before, only its extra info tagged so the hook takes these keys alone
    real = uia.uiautomation.keybd_event
    uia.uiautomation.keybd_event = lambda vk, sc, fl, ex: real(vk, sc, fl, desktop.KEY_TAG)
    try:
        uia.SendKeys("{Ctrl}a{Home}{Shift}{End}", waitTime=0)
    finally:
        uia.uiautomation.keybd_event = real


# what a real keyboard sends (key down): Ctrl 1D, A 1E, Home E0 47, Shift 2A, End E0 4F
WANT = [(0x11, 0x1D), (0x41, 0x1E), (0x24, 0x147), (0x10, 0x2A), (0x23, 0x14F)]
NAMES = {0x11: "ctrl", 0x41: "a", 0x24: "home", 0x10: "shift", 0x23: "end", 0xA2: "lctrl", 0xA3: "rctrl", 0xA0: "lshift", 0xA1: "rshift"}
for name, send in (("old SendKeys", old), ("new SendInput", lambda: desktop._press(KEYS))):
    got = capture(send)
    print(f"{name}: " + ", ".join(f"{NAMES.get(v, hex(v))} sc={s:#05x}" for v, s in got))
    if name.startswith("new"):
        norm = [({0xA2: 0x11, 0xA3: 0x11, 0xA0: 0x10, 0xA1: 0x10}.get(v, v), s) for v, s in got]
        assert norm == WANT, norm
        print("new path matches a real keyboard")
