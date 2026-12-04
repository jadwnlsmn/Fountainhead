"""Live checks on this script's own windows (it opens and closes them itself):
A. A bare Win32 window logs each WM_KEYDOWN's scan code and extended bit from lParam, the way GLFW and SDL read keys.
   ctrl+a, home and shift+end go in by the old path (uiautomation.SendKeys) and the new one (desktop._press).
B. A Tk window (self-drawn: no accessible fields) with a text field, driven through desktop.run like the AI does it:
   ocr, click the empty field, type, home, type again. Prints each result, with the "Field now reads" line.
Run: python live_window.py"""
import ctypes
import threading
import time
from ctypes import wintypes

import uiautomation as uia
import desktop

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32")
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)
u32.DefWindowProcW.argtypes = (wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)
u32.DefWindowProcW.restype = LRESULT
u32.CreateWindowExW.restype = wintypes.HWND
u32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", ctypes.c_uint), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


log, ready = [], threading.Event()
win = {}


@WNDPROC
def proc(hwnd, msg, wp, lp):
    if msg in (0x100, 0x104):  # WM_KEYDOWN, WM_SYSKEYDOWN: scan code bits 16-23, extended bit 24
        log.append((wp, (lp >> 16) & 0xFF | (0x100 if lp >> 24 & 1 else 0)))
        return 0
    if msg == 0x10:  # WM_CLOSE
        u32.DestroyWindow(hwnd)
        return 0
    if msg == 0x2:  # WM_DESTROY
        u32.PostQuitMessage(0)
        return 0
    return u32.DefWindowProcW(hwnd, msg, wp, lp)


def window_thread():
    wc = WNDCLASS(lpfnWndProc=proc, hInstance=k32.GetModuleHandleW(None), lpszClassName="FHRawKeyTest",
                  hbrBackground=ctypes.c_void_p(6))
    u32.RegisterClassW(ctypes.byref(wc))
    win["hwnd"] = u32.CreateWindowExW(0, "FHRawKeyTest", "FH raw key test", 0x10CF0000, 200, 200, 420, 200,
                                      None, None, wc.hInstance, None)
    ready.set()
    msg = wintypes.MSG()
    while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u32.TranslateMessage(ctypes.byref(msg))
        u32.DispatchMessageW(ctypes.byref(msg))


def front(hwnd):
    with uia.UIAutomationInitializerInThread():
        desktop._focus(uia.ControlFromHandle(hwnd))
    end = time.time() + 5
    while desktop._root(desktop.user32.GetForegroundWindow()) != desktop._root(hwnd):
        if time.time() > end:
            raise SystemExit("couldn't bring the test window to the front")
        time.sleep(0.1)


NAMES = {0x11: "ctrl", 0x41: "a", 0x24: "home", 0x10: "shift", 0x23: "end"}
t = threading.Thread(target=window_thread, daemon=True)
t.start()
ready.wait()
try:
    for name, send in (("old SendKeys", lambda: uia.SendKeys("{Ctrl}a{Home}{Shift}{End}", waitTime=0)),
                       ("new SendInput", lambda: desktop._press("ctrl+a home shift+end"))):
        front(win["hwnd"])
        log.clear()
        send()
        time.sleep(0.4)
        print(f"A. {name}: " + ", ".join(f"{NAMES.get(v, hex(v))} sc={s:#05x}" for v, s in log))
    assert log == [(0x11, 0x1D), (0x41, 0x1E), (0x24, 0x147), (0x10, 0x2A), (0x23, 0x14F)], log
    print("A. new path: WM_KEYDOWN lParam has a real keyboard's scan codes")
finally:
    u32.PostMessageW(win["hwnd"], 0x10, 0, 0)
    t.join(3)

# ---- B: a self-drawn field, driven like the AI drives it
import tkinter as tk
tk_ready, tk_box = threading.Event(), {}


def tk_thread():
    root = tk.Tk()
    root.title("FH field test")
    root.geometry("520x160+220+220")
    root.configure(bg="#202020")
    e = tk.Entry(root, font=("Courier New", 20, "bold"), width=28, bg="black", fg="white", insertbackground="white")
    e.pack(pady=50)
    tk_box["root"] = root
    tk_box["hwnd"] = int(root.wm_frame(), 16)
    root.after(300, lambda: (tk_box.update(x=e.winfo_rootx() + 60, y=e.winfo_rooty() + e.winfo_height() // 2), tk_ready.set()))
    root.mainloop()


tt = threading.Thread(target=tk_thread, daemon=True)
tt.start()
tk_ready.wait(10)
try:
    def act(**a):
        with uia.UIAutomationInitializerInThread():
            out, _ = desktop.run(a, {})
        print(f"B. {a['action']} {a.get('keys') or a.get('text') or ''}: {out[:400]}")
        return out
    front(tk_box["hwnd"])
    act(action="ocr", window="FH field test")
    act(action="click", x=tk_box["x"], y=tk_box["y"])
    r1 = act(action="type", text="Fountainhead")
    r2 = act(action="key", keys="home")
    r3 = act(action="type", text="The ")
    assert "matches what you typed" in r1, r1
    assert 'by OCR (not certain' in r2, r2
    assert "what you typed is in it, with other text" in r3, r3
    r4 = act(action="key", keys="f9")  # a Tk entry has no F9 binding: nothing changes on screen
    assert "didn't visibly change" in r4 and "didn't visibly change" not in r1 + r3, (r1, r3, r4)
    print("B. ok")
finally:
    tk_box["root"].after(0, tk_box["root"].destroy)
    tt.join(3)
    with uia.UIAutomationInitializerInThread():
        desktop.run({"action": "done"}, {})
