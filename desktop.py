"""The desktop tool: use Windows apps like a person. Reading is text first, like Jitter: Windows UI Automation (the
native one, which also sees inside Chrome, Edge and Electron apps), then Windows' built-in OCR for text the
accessibility tree misses (games, canvas, apps that draw their own UI), marked (OCR). Pictures only when the chat
isn't text-only: a screenshot action, and a picture instead of text when OCR comes out unreadable."""

import contextlib
import ctypes
import os
import re
import tempfile
import threading
import time
from ctypes import wintypes

ACTIONS = ("windows", "ocr", "read", "focus", "click", "type", "key", "screenshot", "move", "drag", "scroll", "scan", "wait",
           "wait_for_change", "human", "done", "routes", "save_route", "run", "close_window", "paste", "ascii", "ascii_colors", "look", "combined")
LOOK = ("windows", "ocr", "read", "screenshot", "wait", "wait_for_change", "routes", "done", "ascii", "ascii_colors", "combined")  # only look; the rest act on the desktop and need the user's OK
MAX = 700  # controls listed per read

# Virtual keys. Keys are sent by scan code, the way a keyboard sends them: games and other apps that read raw
# input (GLFW, SDL, DirectInput, remote desktops) tell keys apart by scan code and drop keys that have none.
KEYS = {"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
        "delete": 0x2E, "del": 0x2E, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24,
        "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "space": 0x20, "insert": 0x2D, "win": 0x5B,
        **{f"f{n}": 0x6F + n for n in range(1, 13)}}
MODS = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5}  # E0-prefixed on a keyboard
KEYUP, SCANCODE, EXTENDEDKEY = 0x2, 0x8, 0x1
KEY_TAG = 0x46480000  # dwExtraInfo on our own keys ("FH"): a keyboard hook can tell them from the person's


class _KBD(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _MOUSE(ctypes.Structure):  # only here so INPUT has its real size (the union's largest member)
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KBD), ("mi", _MOUSE)]
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]
# Our own handles on user32/gdi32 with the types declared: handles are 64-bit, and without declarations ctypes cuts
# them to 32 bits ("int too long to convert"). Own copies, so other libraries' calls into these DLLs are untouched.
user32 = gdi32 = None
if os.name == "nt":
    H, R = ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for dll, name, args, res in (
            (user32, "GetForegroundWindow", (), H), (user32, "GetAncestor", (H, ctypes.c_uint), H),
            (user32, "IsIconic", (H,), ctypes.c_int), (user32, "GetWindowRect", (H, R), ctypes.c_int),
            (user32, "GetWindowDC", (H,), H), (user32, "ReleaseDC", (H, H), ctypes.c_int),
            (user32, "PrintWindow", (H, H, ctypes.c_uint), ctypes.c_int),
            (gdi32, "CreateCompatibleDC", (H,), H), (gdi32, "CreateCompatibleBitmap", (H, ctypes.c_int, ctypes.c_int), H),
            (gdi32, "SelectObject", (H, H), H), (gdi32, "DeleteObject", (H,), ctypes.c_int), (gdi32, "DeleteDC", (H,), ctypes.c_int),
            (gdi32, "GetDIBits", (H, H, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint), ctypes.c_int)):
        f = getattr(dll, name)
        f.argtypes, f.restype = args, res
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = (wintypes.POINT,), H
    user32.GetWindowThreadProcessId.argtypes = (H, ctypes.POINTER(wintypes.DWORD))
    user32.IsWindowVisible.argtypes = (H,)
    user32.SendInput.argtypes, user32.SendInput.restype = (ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int), ctypes.c_uint
    user32.MapVirtualKeyW.argtypes, user32.MapVirtualKeyW.restype = (ctypes.c_uint, ctypes.c_uint), ctypes.c_uint
    user32.VkKeyScanW.argtypes, user32.VkKeyScanW.restype = (ctypes.c_wchar,), ctypes.c_short


def _vk(key):
    """A key name, a modifier or one character -> (virtual key, modifiers the character needs)."""
    if key in KEYS:
        return KEYS[key], []
    if key in MODS:
        return MODS[key], []
    if len(key) == 1:
        got = user32.VkKeyScanW(key)
        if got == -1:
            raise RuntimeError(f"no key on this keyboard layout makes {key!r}; type it with key text=\"...\"")
        return got & 0xFF, [m for bit, m in ((1, 0x10), (2, 0x11), (4, 0x12)) if got >> 8 & bit]  # "?" is shift+/
    raise RuntimeError(f"unknown key {key!r}; use ctrl, shift, alt, win, a key name (enter, home, f5...) or one character")


def key_inputs(keys):
    """ "ctrl+s", "alt+f4", "ctrl+a backspace", "w+shift" -> one list per chord of (virtual key, scan code, flags)
    events: every key of the chord down in order, then up in reverse, all by scan code, extended keys flagged."""
    out = []
    for combo in keys.split():
        *first, last = combo.lower().split("+")
        held = []
        for k in first:
            vk, extra = _vk(k)
            held += [m for m in extra + [vk] if m not in held]
        vk, extra = _vk(last)
        out.append(_chord(held + [m for m in extra if m not in held], vk))
    return out


def _chord(held, vk):
    def ev(v, up):
        return v, user32.MapVirtualKeyW(v, 0), SCANCODE | (EXTENDEDKEY if v in EXTENDED else 0) | (KEYUP if up else 0)
    return [ev(m, False) for m in held] + [ev(vk, False), ev(vk, True)] + [ev(m, True) for m in reversed(held)]


def char_chord(ch):
    """One typed character as the key press a keyboard would make (shift for capitals and symbols), or None when no
    key on this layout makes it."""
    if ch == " ":
        return _chord([], KEYS["space"])
    got = user32.VkKeyScanW(ch) if len(ch) == 1 else -1
    if got == -1 or got & 0xFF == 0xFF:
        return None
    return _chord([m for bit, m in ((1, 0x10), (2, 0x11), (4, 0x12)) if got >> 8 & bit], got & 0xFF)


MOUSE_MOVE, MOUSE_DOWN, MOUSE_UP = 0x1, {"left": 0x2, "right": 0x8}, {"left": 0x4, "right": 0x10}
HOLD_MAX = 10  # seconds a key or button may be held
HOLD_HINT = (" A key tap is short. If this key should act for a while (move, hold, push-to-talk, long-press), press it "
             "with hold=<seconds>.")
TAP = 0.08  # a press is held this long: apps that poll keys each frame or tick (Minecraft: 50 ms) miss shorter taps


def _send_input(inp):
    return user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1


def _key_event(vk, scan, flags):
    return _send_input(INPUT(1, INPUT._U(ki=_KBD(vk, scan, flags, 0, KEY_TAG))))


def _mouse_event(flags, dx=0, dy=0):
    return _send_input(INPUT(0, INPUT._U(mi=_MOUSE(dx, dy, 0, flags, 0, KEY_TAG))))


def _last_input():
    class LastInput(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LastInput(ctypes.sizeof(LastInput), 0)
    return li.dwTime if os.name == "nt" and ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)) else 0


EV_FOREGROUND, EV_CREATE, EV_DESTROY, EV_SHOW, EV_NAME = 0x0003, 0x8000, 0x8001, 0x8002, 0x800C
WinEventProc = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.LONG, wintypes.LONG,
                                  wintypes.DWORD, wintypes.DWORD)


def _until(test=None, secs=1.0, hwnd=None, lo=EV_FOREGROUND, hi=0x800E, act=None):
    """Until test() holds, rechecked each time Windows reports a change (WinEvents: the foreground or focus moved, a
    window was made, shown, closed, renamed, moved, or its value changed); with no test, until hwnd's app (or any app)
    reports its next change. secs bounds it, for an app that reports nothing (a game drawing its own pixels).
    act runs once the hook is set, so a change it causes can't be missed. Returns test()'s answer, or whether a
    change came."""
    if user32 is None:
        if act:
            act()
        return bool(test and test())
    pid = wintypes.DWORD(0)
    if hwnd:
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    hit = []
    proc = WinEventProc(lambda *e: hit.append(e[1]))
    user32.SetWinEventHook.restype, user32.UnhookWinEvent.argtypes = ctypes.c_void_p, (ctypes.c_void_p,)
    hook = user32.SetWinEventHook(lo, hi, None, proc, pid.value, 0, 2)  # out of context, not this process's own windows
    try:
        if act:
            act()
        if test and test():
            return True
        msg, end = wintypes.MSG(), time.monotonic() + secs
        while (left := end - time.monotonic()) > 0:
            user32.MsgWaitForMultipleObjects(0, None, False, int(left * 1000) + 1, 0x04FF)  # until a message or event
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # (delivers the events to proc)
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            if hit:
                if test is None:
                    return True
                hit.clear()
                if test():
                    return True
        return bool(test and test())
    finally:
        user32.UnhookWinEvent(hook)


def _hold(secs):
    """Wait while something is held down. False if the person touched the mouse or keyboard meanwhile (they win)."""
    since, end = _last_input(), time.monotonic() + secs
    while time.monotonic() < end:
        time.sleep(min(0.05, max(0.0, end - time.monotonic())))
        if _last_input() != since:
            return False
    return True


def hold_secs(a):
    """hold= in seconds, 0 for none, at most HOLD_MAX."""
    try:
        h = float(a.get("hold") or 0)
    except (TypeError, ValueError):
        raise RuntimeError("hold is seconds, for example hold=2")
    if not 0 <= h <= HOLD_MAX:
        raise RuntimeError(f"hold is 0 to {HOLD_MAX} seconds")
    return h


def _press(keys, hold=0):
    """Press keys like a keyboard: SendInput by scan code, each chord's keys down together, held 30 ms (or hold
    seconds), then let go. The keys are always let go, even when sending fails or the person takes over.
    Returns False when the person cut a hold short."""
    whole = True
    for chord in key_inputs(keys) if isinstance(keys, str) else keys:
        downs = [e for e in chord if not e[2] & KEYUP]
        try:
            for e in downs:
                if not _key_event(*e):
                    raise RuntimeError("nothing was pressed: Windows blocked the keys (the window may run as administrator, "
                                       "or another program is blocking input)")
                time.sleep(0.01)
            if hold:
                whole = _hold(hold) and whole
            else:
                time.sleep(TAP)
        finally:
            for e in chord:  # never leave a key held down
                if e[2] & KEYUP:
                    _key_event(*e)
                    time.sleep(0.01)
        if not whole:
            break
    return whole


def _look(dx, dy):
    """Relative mouse motion (MOUSEEVENTF_MOVE) in small steps: turns the view in games and 3D apps that capture the
    mouse, where the cursor's position means nothing."""
    steps = max(1, -(-max(abs(dx), abs(dy)) // 20))
    done_x = done_y = 0
    for n in range(1, steps + 1):
        sx, sy = round(dx * n / steps) - done_x, round(dy * n / steps) - done_y
        if not _mouse_event(MOUSE_MOVE, sx, sy):
            raise RuntimeError("Windows blocked the mouse motion (the window may run as administrator)")
        done_x, done_y = done_x + sx, done_y + sy
        time.sleep(0.01)


def _move_to(x, y):
    """Put the cursor at screen pixel (x, y) by SendInput (absolute, over all monitors): exact, unlike relative motion,
    which Windows' pointer acceleration bends."""
    m = ctypes.windll.user32.GetSystemMetrics
    left, top, w, h = m(76), m(77), max(2, m(78)), max(2, m(79))
    return _mouse_event(0x1 | 0x8000 | 0x4000, (x - left) * 65535 // (w - 1), (y - top) * 65535 // (h - 1))  # MOVE|ABSOLUTE|VIRTUALDESK


def _drag(x, y, x2, y2, button="left", grab=0.15):
    """Press at (x, y), wait so the app registers the grab, move in steps of about 20 px to (x2, y2), wait, let go;
    always let go. False when the person used the mouse or keyboard during a pause (it lets go then)."""
    _move_to(x, y)
    time.sleep(0.05)
    if not _mouse_event(MOUSE_DOWN[button]):
        raise RuntimeError("Windows blocked the drag (the window may run as administrator)")
    try:
        if not _hold(grab):
            return False
        steps = max(1, -(-max(abs(x2 - x), abs(y2 - y)) // 20))
        for n in range(1, steps + 1):
            _move_to(x + round((x2 - x) * n / steps), y + round((y2 - y) * n / steps))
            time.sleep(0.008)
        return _hold(0.1)
    finally:
        _mouse_event(MOUSE_UP[button])


def _hold_button(button, secs):
    """Hold a mouse button down where the cursor is for secs, then always let go. False if the person cut it short."""
    if not _mouse_event(MOUSE_DOWN[button]):
        raise RuntimeError("Windows blocked the click (the window may run as administrator)")
    try:
        return _hold(secs)
    finally:
        _mouse_event(MOUSE_UP[button])


def _bare(uia):
    """The keyboard is in a window with no accessible field (a game, a self-drawn UI): only pixels show what keys did."""
    c = _alive(lambda: uia.GetFocusedControl())
    return not c or _alive(lambda: c.ControlTypeName, "") in ("WindowControl", "PaneControl")


def _snap(box):
    from PIL import ImageGrab
    with contextlib.suppress(Exception):
        return ImageGrab.grab(bbox=box)


def _watch(uia):
    """Before type/paste/key in a bare window: (the field round the last click when it was in this window, or None;
    the whole window; a picture of the whole window). Keys aren't positional: what they change can be anywhere in the
    window (#40: F3's overlay), so the change check looks at all of it; the field is only for reading back what was
    typed. None when the window has accessible fields."""
    if not _bare(uia):
        return None
    hwnd = _root(user32.GetForegroundWindow())
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    win = (r.left, r.top, r.right, r.bottom)
    if win[2] - win[0] < 4 or win[3] - win[1] < 4:
        return None
    c = _blind.get("click")
    near = bool(c and c[2] == hwnd and r.left <= c[0] <= r.right and r.top <= c[1] <= r.bottom)
    field = (max(r.left, c[0] - 350), max(r.top, c[1] - 30), min(r.right, c[0] + 350), min(r.bottom, c[1] + 30)) if near else None
    return field, win, _snap(win)


def _changed(a, b):
    """Did the window visibly change? Pixels that differ by more than a little, at full size: changed when they
    span more than a caret's width and height (a blinking caret or cursor is 1 or 2 px wide). Shrinking the pictures
    first (as before) made a dozen typed characters average away (11-23: "didn't visibly change" for text that was in)."""
    from PIL import ImageChops
    if a is None or b is None or a.size != b.size:
        return True  # can't tell: don't claim it was ignored
    box = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0).getbbox()
    return bool(box) and box[2] - box[0] > 3 and box[3] - box[1] > 3


CARET_MARKS = "_|\u2014\u2013-\u258f "  # how OCR reads a text caret at the end of a field


def _uncaret(t):
    return t.rstrip(CARET_MARKS)


def _edits(a, b):
    """Levenshtein distance."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def _ocr_matches(read, typed):
    """OCR of a field matches the text typed into it: case aside, carets stripped, about 1 misread letter in 6 allowed
    (OCR reads pixel and game fonts' F as r, l as I...)."""
    a, b = _uncaret(read).strip().lower(), _uncaret(typed).strip().lower()
    return bool(b) and _edits(a, b) <= max(1, len(b) // 6)


def _ocr_contains(read, typed):
    """The typed text is in the field's OCR along with other text (typed into a field that wasn't empty), with the
    same allowance for misread letters as _ocr_matches."""
    a, b = _uncaret(read).strip().lower(), _uncaret(typed).strip().lower()
    if not b or len(a) <= len(b):
        return False
    room = max(1, len(b) // 6) if len(b) > 3 else 0
    return any(_edits(a[i:i + len(b)], b) <= room for i in range(len(a) - len(b) + 1))


def _watch_note(w, what="key", typed=None):
    """After type/paste/key in a bare window: say when nothing visibly changed, and what the field reads now (OCR),
    checked against the text typed when there is some, since OCR misreads pixel fonts."""
    if not w:
        return ""
    field, win, before = w
    note = "" if _changed(before, _snap(win)) else f" The window didn't visibly change: the {what} may have been ignored."
    if field:
        box = field
        img, found = _snap(box), []
        if img is not None:
            with contextlib.suppress(Exception):
                found = [t for t, _ in _ocr_boxes(img.resize((img.width * 2, img.height * 2)))]  # small text reads better big
        found = [t for t in map(_uncaret, found) if t.strip()]
        if not found:
            return note + " OCR found no text round your click."
        if typed is None:
            return note + f' Field reads "{" | ".join(found)}" by OCR (not certain: OCR can misread pixel or game fonts).'
        hit = next((t for t in found if _ocr_matches(t, typed)), None)
        if hit:
            return note + f' Field now reads "{hit}" by OCR, which matches what you typed (OCR can misread a letter in pixel or game fonts).'
        hit = next((t for t in found if _ocr_contains(t, typed)), None)
        if hit:
            return note + (f' Field now reads "{hit}" by OCR: what you typed is in it, with other text too. If the field should '
                           'hold only your text, select what is there and type again; if you meant to add to it, it worked.')
        note +=(f' Field now reads "{" | ".join(found)}" by OCR, which differs from what you typed. Before retyping, check '
                 f'it with picture mode="ascii" x1={box[0]} y1={box[1]} x2={box[2]} y2={box[3]} (OCR misreads pixel fonts).')
    return note


CAPTURE_HIDDEN = True  # the overlay stays out of screenshots; a check script sets False to photograph the outlines
PURPLE, HOLD = "#a855f7", 3.0  # Jitter's screen border, in purple: shown while the desktop tool acts, and 3 s after
_seen = {"last": 0.0, "thread": None, "paused": False, "off": 0.0, "human": None, "hid": threading.Event()}
_badge = threading.Condition()  # notified when the badge is pressed (pause, resume, "done" on a human step)


def _overlay():
    """A click-through purple border round the whole screen, hidden from screenshots, while the desktop tool is
    in use, with a corner badge (click it to pause or resume). Same as Jitter's, which is orange; this one has
    a diamond logo instead of its zigzag."""
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()  # never shown the normal way: a first window would take focus from the user
    root.overrideredirect(True)
    root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
    root.configure(bg="magenta", highlightthickness=16, highlightbackground=PURPLE, highlightcolor=PURPLE)
    root.attributes("-transparentcolor", "magenta", "-alpha", 0.0, "-topmost", True)
    root.update_idletasks()
    hwnd = int(root.wm_frame(), 16)
    # layered | click-through | no taskbar button | never activated
    user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x80000 | 0x20 | 0x80 | 0x08000000)
    user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE: the AI's own screenshots don't show it
    user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE

    s = user32.GetDpiForSystem() / 96
    size, margin = round(128 * s), round(20 * s)
    badge = tk.Toplevel(root)
    badge.withdraw()
    badge.overrideredirect(True)
    badge.geometry(f"{size}x{size}+{root.winfo_screenwidth() - margin - size}+{margin}")
    badge.attributes("-alpha", 0.94)
    canvas = tk.Canvas(badge, width=size, height=size, bg="#0e0e10", highlightthickness=round(3 * s),
                       highlightbackground=PURPLE, cursor="hand2")
    canvas.pack()
    badge.update_idletasks()
    bh = int(badge.wm_frame(), 16)
    user32.SetWindowLongW(bh, -20, user32.GetWindowLongW(bh, -20) | 0x08000000 | 0x80)  # click without taking focus
    user32.SetWindowDisplayAffinity(bh, 0x11)
    badge.withdraw()
    shown = [False]
    try:  # Fountainhead's own logo
        from pathlib import Path
        from PIL import Image, ImageTk
        logo = ImageTk.PhotoImage(Image.open(Path(__file__).parent / "logo.png").convert("RGBA").resize((round(64 * s),) * 2))
    except Exception:
        logo = None
    hl = tk.Toplevel(root)
    hl.withdraw()
    hl.overrideredirect(True)
    hl.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0")
    hl.configure(bg="magenta")
    hl.attributes("-transparentcolor", "magenta", "-topmost", True, "-alpha", 0.8)  # the fills and art see-through
    hc = tk.Canvas(hl, bg="magenta", highlightthickness=0, width=root.winfo_screenwidth(), height=root.winfo_screenheight())
    hc.pack()
    hl.update_idletasks()
    hh = int(hl.wm_frame(), 16)
    user32.SetWindowLongW(hh, -20, user32.GetWindowLongW(hh, -20) | 0x80000 | 0x20 | 0x80 | 0x08000000)
    user32.SetWindowDisplayAffinity(hh, 0x11 if CAPTURE_HIDDEN else 0)
    hl.withdraw()
    drawn = [None]

    def highlights():  # its own loop: ~30 frames a second while something moves, else a cheap check
        now = time.monotonic()
        want, art = _seen.get("boxes"), _seen.get("art")
        want, art = (want if want and now < want[2] else None), (art if art and now < art[3] else None)
        if want or art:
            moving = (want and now - want[0] < ANIM * 3) or (art and now - art[0] < ART_TYPE + 0.1)
            stamp = (want and want[0], art and art[0])
            if moving or drawn[0] != stamp:
                _draw(hc, want, art, now)
                if drawn[0] is None:
                    user32.ShowWindow(hh, 4)
                    user32.SetWindowPos(hh, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x13)
                drawn[0] = stamp
        elif drawn[0] is not None:
            hc.delete("all")
            user32.ShowWindow(hh, 0)
            drawn[0] = None
        root.after(33 if want or art else 100, highlights)
    before = [None]
    canvas.bind("<Enter>", lambda _: before.__setitem__(0, user32.GetForegroundWindow()))

    def toggle(_):
        with _badge:
            if _seen["human"] is not None:
                _seen["human"] = None  # the user says their step is done
            else:
                _seen["paused"] = not _seen["paused"]
            _badge.notify_all()
        if before[0] and user32.GetForegroundWindow() != before[0]:
            user32.SetForegroundWindow(before[0])
    canvas.bind("<Button-1>", toggle)

    def text(y, label, px, color="#ececf1", weight="normal"):
        canvas.create_text(size / 2, y * s, text=label, fill=color, font=("Segoe UI Variable Display", -round(px * s), weight))

    def draw():
        canvas.delete("all")
        if _seen["human"] is not None:
            canvas.create_oval(50 * s, 18 * s, 78 * s, 46 * s, outline=PURPLE, width=round(4 * s))  # a person
            canvas.create_arc(38 * s, 48 * s, 90 * s, 92 * s, start=0, extent=180, style="arc", outline=PURPLE,
                              width=round(4 * s))
            words = _seen["human"].split()
            text(84, " ".join(words[:2]) if len(words) > 2 else _seen["human"], 13, weight="bold")
            if len(words) > 2:
                text(100, " ".join(words[2:])[:22], 13, weight="bold")
            text(117, "click when done", 10, "#8b8b96")
        elif _seen["paused"]:
            for x in (52, 68):
                canvas.create_rectangle(x * s, 30 * s, (x + 9) * s, 62 * s, fill=PURPLE, width=0)
            text(84, "Paused", 15, weight="bold")
            text(106, "click to resume", 11, "#8b8b96")
        else:
            if logo:
                canvas.create_image(size / 2, 46 * s, image=logo)
            text(88, "AI is working", 13, weight="bold")
            text(108, "click to pause", 10, "#8b8b96")

    def tick():
        on = time.monotonic() - _seen["last"] < HOLD or _seen["paused"] or _seen["human"] is not None
        root.attributes("-alpha", 0.9 if on and _seen["human"] is None else 0.0)  # the user's turn: no border
        on = on and time.monotonic() >= _seen["off"]  # from here: the badge
        if on and not shown[0]:  # Tk's deiconify would steal focus: show it raw
            user32.ShowWindow(bh, 4)
            user32.SetWindowPos(bh, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x13)
        elif not on and shown[0]:
            user32.ShowWindow(bh, 0)
        if not on:
            _seen["hid"].set()
        shown[0] = on
        if on:
            draw()
        root.after(150, tick)
    tick()
    highlights()
    root.mainloop()


def _clear_badge(x, y):
    """Like Jitter: a click under the corner badge hides it for a moment first."""
    if user32 is None:
        return
    s = user32.GetDpiForSystem() / 96
    size, margin, w = round(128 * s), round(20 * s), user32.GetSystemMetrics(0)
    if w - margin - size <= x < w - margin and margin <= y < margin + size:
        _seen["hid"].clear()
        _seen["off"] = time.monotonic() + 1.5
        _seen["hid"].wait(1)  # the overlay hides it on its next tick, and says so


def show_border():
    """Called on every desktop action: the border appears (its window starts on first use) and stays HOLD seconds."""
    _seen["last"] = time.monotonic()
    if os.name == "nt" and _seen["thread"] is None:
        _seen["thread"] = threading.Thread(target=_overlay, daemon=True)
        _seen["thread"].start()


def _com_words(e):
    code = e.args[0] if e.args and isinstance(e.args[0], int) else None
    return {-2146233083: "it timed out", -2147220991: "the element went away", -2147417848: "the app disconnected"}.get(
        code, f"error {code}" if code is not None else type(e).__name__)


PASTE_KEYS = re.compile(r"(?:^|\s)(?:ctrl\+(?:shift\+)?v|shift\+insert)(?:\s|$)", re.I)


def _paste(uia, text):
    """Paste text where the keyboard is, through the clipboard, then put the user's clipboard back as it was."""
    fmts = _alive(lambda: uia.GetClipboardFormats(), {}) or {}
    if 15 in fmts:  # CF_HDROP: copied files can't be put back by this
        raise RuntimeError("nothing was pasted: the user's clipboard holds copied files, which paste can't save and put "
                           "back. Use key text=\"...\" instead, or ask the user to clear the clipboard.")
    saved_bmp = _alive(lambda: uia.GetClipboardBitmap()) if (2 in fmts or 8 in fmts) and 13 not in fmts else None
    saved_text = _alive(lambda: uia.GetClipboardText(), "") if 13 in fmts or 1 in fmts else None
    if not uia.SetClipboardText(text):
        raise RuntimeError("nothing was pasted: Windows wouldn't let the clipboard be set; try again")
    try:
        fg = _root(user32.GetForegroundWindow())
        _until(None, 0.8, fg, act=lambda: _press("ctrl+v"))  # the app's next change (text in, caret moved) comes after it read the clipboard
    finally:
        if saved_bmp is not None:
            uia.SetClipboardBitmap(saved_bmp)
        elif saved_text is not None:
            uia.SetClipboardText(saved_text)
        else:
            uia.SetClipboardText("")


# 3.1.7: a call that works, for each action, shown under its error so the AI copies a right one, not guesses again
EXAMPLES = {
    "click": 'desktop action="click" window="Notepad" element="Save"   (or x=640 y=400)',
    "type": 'desktop action="type" window="Notepad" text="hello"',
    "key": 'desktop action="key" window="Notepad" keys="ctrl+s"',
    "focus": 'desktop action="focus" window="Notepad"',
    "ocr": 'desktop action="ocr" window="Notepad"',
    "read": 'desktop action="read" window="Notepad"',
    "scroll": 'desktop action="scroll" window="Notepad" direction="down" amount=3',
    "drag": 'desktop action="drag" x=100 y=200 to_x=300 to_y=200',
    "move": 'desktop action="move" x=640 y=400',
    "look": 'desktop action="look" dx=200 dy=0',
    "wait": 'desktop action="wait" seconds=2',
    "close_window": 'desktop action="close_window" window="Notepad"',
}


def _example(a):
    act = a.get("action")
    return EXAMPLES.get(act) or ('one of: ' + ", ".join(ACTIONS) + '. For example: ' + EXAMPLES["click"])


def _front():
    """The window in front now, by title: the state every result starts from (3.1.7)."""
    with contextlib.suppress(Exception):
        h = _root(user32.GetForegroundWindow())
        buf = ctypes.create_unicode_buffer(512)
        if user32.GetWindowTextW(h, buf, 512):
            return buf.value
    return ""


def run(args, blocks, pictures=False):
    """One desktop action, as _run, plus the state first (the window in front after it) and, on an error, a call
    that works. Every task gets this: the AI keeps track of where it is from facts, not from guesses (3.1.7)."""
    try:
        text, pics = _run(args, blocks, pictures)
    except RuntimeError as e:
        msg = str(e)
        if "desktop action=" not in msg:
            msg += "\nA call that works: " + _example(args)
        raise RuntimeError(msg) from e
    if args.get("action") not in ("windows", "done") and (front := _front()):
        text = f"[In front now: {front}]\n{text}"
    return text, pics


def _run(args, blocks, pictures=False):
    """Do one desktop action. Returns (text, [picture files to attach]). pictures=False (the chat is text-only):
    never a picture. Raises RuntimeError for anything the AI should fix."""
    import uiautomation as uia  # Windows-only, loaded on first use
    if args.get("action") != "done":
        show_border()
    with _badge:  # the user paused it from the badge: until they press it again
        if not _badge.wait_for(lambda: not _seen["paused"], 900):
            raise RuntimeError("the user paused the desktop tool from its badge 15 minutes ago and hasn't resumed it; "
                               "don't use the desktop tool again in this task")
    if args.get("action") not in LOOK:  # 118: don't fight the person for the cursor
        waited = time.monotonic()
        while _user_busy():
            if time.monotonic() - waited > 60:
                raise RuntimeError("the person is using the mouse or keyboard right now, so nothing was done; try again "
                                   "in a minute, or finish and say what is left")
            time.sleep(0.5)
    a = dict(args)
    a["_attr"] = bool(a.get("text"))  # text came as text="..." (not a <<<CONTENT block)
    if blocks.get("CONTENT") and not a.get("text"):
        a["text"] = blocks["CONTENT"]
    if a.get("action") in ("text", "write", "input", "enter_text") and a.get("text"):
        a["action"] = "type"  # what it meant (11-26 #722: action="text" text="/tick rate 7" was refused)
    if not a.get("action"):
        raise RuntimeError("no action was read from that call: put its arguments on the same line as the tool name, "
                           'like desktop action="key" keys="t"')
    if a.get("action") not in ACTIONS:
        raise RuntimeError(f"action must be one of: {', '.join(ACTIONS)}")
    with uia.UIAutomationInitializerInThread():  # COM, once per worker thread
        uia.SetGlobalSearchTimeout(2)
        try:
            try:
                return _do(uia, a, pictures)
            except (RuntimeError, PermissionError):
                raise
            except Exception as e:  # Windows' accessibility (COM) error, e.g. (-2146233083, None, ...): the window was busy
                if type(e).__name__ != "COMError":  # a bug here, not a busy window: say what it really is
                    raise RuntimeError(f"the desktop tool failed during {a['action']}: {type(e).__name__}: {e}") from e
                if a["action"] not in LOOK:
                    raise RuntimeError(f"Windows' accessibility interface failed during {a['action']} ({_com_words(e)}); "
                                       "check what happened (ocr) before trying again") from e
                _until(None, 2)  # the window's next change
                try:
                    return _do(uia, a, pictures)
                except (RuntimeError, PermissionError):
                    raise
                except Exception as e2:
                    raise RuntimeError(f"couldn't {a['action']} that window: Windows' accessibility interface failed twice "
                                       f"({_com_words(e2)}). The window may be busy or changing: wait, then try again, "
                                       "or use read.") from e2
        finally:
            _seen["tick"] = _tick()  # input from here on is the person's


def _tick():
    return ctypes.windll.kernel32.GetTickCount() if os.name == "nt" else 0


def _user_busy():
    """The person touched the mouse or keyboard in the last 3 s, after this tool's own last action."""
    if os.name != "nt":
        return False

    class LastInput(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return False
    return li.dwTime > _seen.get("tick", 0) + 300 and (_tick() - li.dwTime) & 0xFFFFFFFF < 3000


class _Win:
    """A top-level window as Win32 lists it: its title, handle and class at once; anything else (SetActive, its
    items) from Windows' accessibility interface, fetched on first use."""
    def __init__(self, uia, hwnd, name, cls):
        self._uia, self.NativeWindowHandle, self.Name, self.ClassName, self._c = uia, hwnd, name, cls, None

    def __getattr__(self, k):
        if self._c is None:
            self._c = self._uia.ControlFromHandle(self.NativeWindowHandle)
        return getattr(self._c, k)


def _windows(uia):
    """Top-level windows with a title, front to back, as Win32 lists them (microseconds, where asking the
    accessibility interface for each took about 60 ms a window); not hidden or cloaked (another desktop, a suspended
    app), and not an overlay (a "tk" window: ours or Jitter's)."""
    out, buf, cloaked, r = [], ctypes.create_unicode_buffer(512), ctypes.c_int(0), wintypes.RECT()

    def each(h, _):
        if user32.IsWindowVisible(h) and user32.GetWindowTextW(h, buf, 512):
            name = buf.value
            ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(h), 14, ctypes.byref(cloaked), 4)
            user32.GetClassNameW(h, buf, 512)
            # 3.1.10: not a window parked off screen (Fountainhead's own hidden ChatGPT browser, at -32000): the AI
            # must never drive the browser that carries its own chat
            parked = user32.GetWindowRect(h, ctypes.byref(r)) and r.left <= -30000 and r.top <= -30000
            if not cloaked.value and not parked and not (name == "tk" and buf.value == "TkTopLevel"):
                out.append(_Win(uia, h, name, buf.value))
        return True
    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(each), 0)
    return out


# keys that can move focus (a dialog opens, a window closes or switches): the next type/key must say where it goes
FOCUS_KEYS = re.compile(r"(?:^|\s)(?:enter|return|alt\+tab|alt\+f4|win|ctrl\+(?:shift\+)?[sop]|f12|ctrl\+w)(?:\s|$)", re.I)
_blind = {"key": ""}  # the last focus-moving key not yet followed by a look or an explicit window=


LOOKED = {}  # window root -> when the AI last looked at it (ocr/read): a first focus on an unseen app shows its items
LOOK_FRESH = 600


def _flash(boxes, secs=5, kind="outline"):
    """Outline these screen boxes in purple for a few seconds: [(box, thick)], box = (x1, y1, x2, y2).
    kind (11-27, the user's ask): how it comes in. "sweep" (text found: a see-through fill sweeps over each box),
    "click" (a striped box pulses on the target and a ripple spreads), "keys" (a striped frame on what gets the keys),
    "focus" (a see-through fill over the window coming to the front), "outline" (just the outlines)."""
    boxes = [(tuple(int(v) for v in b), t) for b, t in boxes if b and b[2] > b[0] and b[3] > b[1]]
    if boxes:
        _seen["boxes"] = (time.monotonic(), boxes, time.monotonic() + secs, kind)


def _show_art(box, art):
    """The ascii tool's text art typed in, row by row, over the very spot it was read from (11-27, the user's ask)."""
    if art and box[2] > box[0] and box[3] > box[1]:
        now = time.monotonic()
        _seen["art"] = (now, tuple(int(v) for v in box), list(art), now + ART_TYPE + ART_HOLD)


ANIM, ART_TYPE, ART_HOLD = 0.6, 1.6, 2.0  # seconds: a box's animation, typing the art, the art staying after


def _stripes(x1, y1, x2, y2, gap=8):
    """45-degree stripe segments clipped to a box: [(xa, ya, xb, yb)]."""
    out = []
    for k in range(int(x1 + y1) + gap, int(x2 + y2), gap):  # each stripe is the line x + y = k
        xa, xb = max(x1, k - y2), min(x2, k - y1)
        if xa < xb:
            out.append((xa, k - xa, xb, k - xb))
    return out


def _frame_band(x1, y1, x2, y2, w=8):
    """The four bands of a frame w pixels wide inside a box."""
    w = max(1, min(w, (x2 - x1) // 2, (y2 - y1) // 2))
    return [(x1, y1, x2, y1 + w), (x1, y2 - w, x2, y2), (x1, y1 + w, x1 + w, y2 - w), (x2 - w, y1 + w, x2, y2 - w)]


def _shade(p):
    """A see-through fill that fades as p goes 0 -> 1 (Tk's stipples are the only per-item transparency on Windows)."""
    return "gray50" if p < 0.4 else "gray25" if p < 0.75 else "gray12"


def _draw(hc, want, art, now):
    """One animation frame on the highlight canvas."""
    hc.delete("all")
    if want and now < want[2]:
        t0, boxes, until, kind = want
        t = now - t0
        for n, ((x1, y1, x2, y2), thick) in enumerate(boxes[:800]):
            if kind == "sweep" and n < 300 and t < ANIM + 0.4:
                p = min(1.0, max(0.0, (t - min(n * 0.004, 0.4)) / ANIM))  # each box a little after the one before
                if p > 0:
                    hc.create_rectangle(x1, y1, x1 + (x2 - x1) * p, y2, fill=PURPLE, outline="", stipple=_shade(p * 0.5))
            elif kind == "click" and t < ANIM * 1.5:
                p = t / (ANIM * 1.5)
                g = round(6 * (1 - p))  # the box pulses out as it fades
                for s in _stripes(x1 - g, y1 - g, x2 + g, y2 + g, 5):
                    hc.create_line(*s, fill=PURPLE, width=2)
                r = 12 + 48 * p
                cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                hc.create_oval(cx - r, cy - r, cx + r, cy + r, outline=PURPLE, width=max(1, round(4 * (1 - p))))
            elif kind == "keys" and thick and t < ANIM * 3:
                for b in _frame_band(x1, y1, x2, y2):
                    for s in _stripes(*b, 7):
                        hc.create_line(*s, fill=PURPLE, width=2)
            elif kind == "focus" and thick and t < ANIM * 2:
                hc.create_rectangle(x1, y1, x2, y2, fill=PURPLE, outline="", stipple=_shade(t / (ANIM * 2)))
            hc.create_rectangle(x1, y1, x2, y2, outline=PURPLE, width=3 if thick else 1)
    if art and now < art[3]:
        t0, (x1, y1, x2, y2), rows, _ = art
        ch, cols = (y2 - y1) / len(rows), max(len(r) for r in rows)
        size = max(4, int(min(ch / 1.17, (x2 - x1) / cols / 0.55)))  # Consolas: 0.55 as wide as its size, rows 1.17 apart
        hc.create_rectangle(x1, y1, x2, y2, fill="#0e0e10", outline=PURPLE, width=2, stipple="gray50")
        total = sum(len(r) for r in rows)
        shown = int(total * min(1.0, (now - t0) / ART_TYPE))
        for n, row in enumerate(rows):
            if shown <= 0:
                break
            hc.create_text(x1, y1 + n * ch, text=row[:shown], anchor="nw", fill="#e9d5ff", font=("Consolas", -size))
            shown -= len(row)


def _rect(c):
    r = _alive(lambda: c.BoundingRectangle)
    return (r.left, r.top, r.right, r.bottom) if r and r.width() and r.height() else None


def _dot(x, y, r=12):
    return (x - r, y - r, x + r, y + r)


def _flash_focus(uia):
    """Outline what has the keyboard now (the focused control, else its window)."""
    with contextlib.suppress(Exception):
        box = _rect(uia.GetFocusedControl())
        if not box:
            r = wintypes.RECT()
            user32.GetWindowRect(_root(user32.GetForegroundWindow()), ctypes.byref(r))
            box = (r.left, r.top, r.right, r.bottom)
        _flash([(box, True)], kind="keys")


def _title_of(uia, hwnd):
    return next((w.Name for w in _windows(uia) if _root(w.NativeWindowHandle) == hwnd), "")


def _gone_note(hwnd, title, what):
    """After a click or key: if the window it went to no longer exists, say so plainly."""
    if hwnd:
        _until(lambda: not user32.IsWindow(hwnd), 0.5, hwnd, EV_DESTROY, EV_DESTROY)
    if hwnd and not user32.IsWindow(hwnd):
        return f' The window "{title or "it was in"}" CLOSED after this {what}.'
    return ""


def _title_now(uia):
    hwnd = _root(user32.GetForegroundWindow())
    return next((w.Name for w in _windows(uia) if _root(w.NativeWindowHandle) == hwnd), "")


def _focus_now(uia):
    """What has the keyboard now: its window's title and the focused control, with its text when it has some."""
    with contextlib.suppress(Exception):
        hwnd = _root(user32.GetForegroundWindow())
        title = next((w.Name for w in _windows(uia) if _root(w.NativeWindowHandle) == hwnd), "") or "(untitled window)"
        c = uia.GetFocusedControl()
        s = f'"{title}", in {_describe(uia, c)}' if c else f'"{title}"'
        return s
    return "(unknown)"


FIELD_KINDS = ("EditControl", "ComboBoxControl", "DocumentControl")


def _arm_field(uia, x, y, label):
    """A click (by element= or x= y=) on a field, or on something inside one: the next keys must land there."""
    c = _alive(lambda: uia.ControlFromPoint(x, y))
    if c and _alive(lambda: c.ControlTypeName, "") not in FIELD_KINDS:
        c = _alive(lambda: c.GetParentControl())  # text inside a field: the field
    if not c or _alive(lambda: c.ControlTypeName, "") not in FIELD_KINDS:
        _blind["field"] = None
        return
    _blind["field"] = (x, y, label, _alive(lambda: tuple(c.GetRuntimeId())))  # the control itself; the point if it has no id


def _check_target(uia, a):
    """type/key: with window=, wait (up to 5 s) for that window to have the keyboard, else fail naming what has it.
    Without window= right after a focus-moving key, refuse: the keys would go wherever focus landed."""
    if a.get("window"):
        def there():
            hwnd = _root(user32.GetForegroundWindow())
            return any(a["window"].lower() in w.Name.lower() and _root(w.NativeWindowHandle) == hwnd for w in _windows(uia))
        if not _until(there, 5, None, EV_FOREGROUND, EV_FOREGROUND):
            raise RuntimeError(f'nothing was sent: "{a["window"]}" does not have the keyboard; {_focus_now(uia)} has it')
        if a.get("element"):
            x, y, label, _ = _where(uia, a)
            uia.Click(x, y, waitTime=0.2)  # into that field first
            _blind["click"] = (x, y, _root_at(x, y))
            _arm_field(uia, x, y, label)
        _blind["key"] = ""
    elif _blind["key"]:
        key, _blind["key"] = _blind["key"], ""
        raise RuntimeError(f'nothing was sent: after "{key}" the keyboard may have moved (a dialog, another window). '
                           f'Now {_focus_now(uia)} has it. Look first (ocr), or give window="..." on this step.')
    if field := _blind.get("field"):  # the last click (or element=) aimed at a field: the keys must land in it
        x, y, label, rid = (*field, None)[:4]
        now = _alive(lambda: uia.GetFocusedControl())
        same = rid and _alive(lambda: tuple(now.GetRuntimeId())) == rid  # the same field, even if it grew or shrank
        r = _alive(lambda: now.BoundingRectangle)
        if not same and not (not rid and r and r.left <= x <= r.right and r.top <= y <= r.bottom):
            _blind["field"] = None
            raise RuntimeError(f'nothing was sent: you clicked {label}, but the keyboard is in {_focus_now(uia)}. '
                               'Click the field again (or double-click it), then check where the keyboard is.')


def _find_window(uia, title):
    if not title:
        raise RuntimeError('give window="part of its title" (action="windows" lists them)')
    wins, t = _windows(uia), title.lower()
    for match in (lambda n: n == t, lambda n: n.startswith(t), lambda n: t in n):  # exact first: "Fountainhead" must
        for w in wins:                                                              # not pick "*Fountainhead - Notepad"
            if match(w.Name.lower()):
                return w
    words = set(re.findall(r"\w+", title.lower()))
    near = sorted(_windows(uia), key=lambda w: -len(words & set(re.findall(r"\w+", w.Name.lower()))))[:3]
    near = [w.Name for w in near if words & set(re.findall(r"\w+", w.Name.lower()))]
    raise RuntimeError(f'no window with "{title}" in its title' + (". Closest: " + "; ".join(f'"{n}"' for n in near)
                       + ". Use part of one of these exactly" if near else "") + ' (action="windows" lists them all)')


def _launch(uia, name, wait=25):
    """Start the Start-menu app whose name contains name; its window, or None if no app matches or none opens."""
    import subprocess
    q = name.replace("'", "''")
    app = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"$a = Get-StartApps; $m = @($a | Where-Object Name -eq '{q}') + @($a | Where-Object Name -like '{q}*') + "
                          f"@($a | Where-Object Name -like '*{q}*'); $m | Select-Object -First 1 | ForEach-Object {{ $_.Name + '|' + $_.AppID }}"],
                         capture_output=True, text=True, timeout=30, creationflags=0x08000000).stdout.strip()
    if "|" not in app:
        return None
    title, aid = app.split("|", 1)
    subprocess.Popen(["explorer.exe", "shell:AppsFolder\\" + aid])
    found = []

    def opened():
        for t in (name, title):
            with contextlib.suppress(RuntimeError):
                found.append(_find_window(uia, t))
                return True
        return False
    _until(opened, wait, None, EV_CREATE, EV_NAME)  # on each window made, shown or renamed
    return found[0] if found else None


def _describe(uia, c):
    s = f'{c.ControlTypeName.removesuffix("Control")} "{c.Name}"'
    try:
        p = c.GetPattern(uia.PatternId.ValuePattern)
        val = p.Value if p else ""
    except Exception:
        val = ""
    if val and val != c.Name:
        s += f' = "{val[:400]}{"..." if len(val) > 400 else ""}"'
    r = c.BoundingRectangle
    if r.width() and r.height():
        s += f" @({r.xcenter()},{r.ycenter()})"
    return s


def _controls(uia, w):
    """(control, depth) in reading order. A live page can drop controls mid-walk: keep what was read."""
    out = []
    try:
        for c, depth in uia.WalkControl(w, includeTop=False, maxDepth=40):
            out.append((c, depth))
            if len(out) >= MAX:
                break
    except Exception:
        pass
    return out


def _alive(f, default=None):
    """A control's property, or default if the control is gone (pages change while they're read)."""
    try:
        return f()
    except Exception:
        return default


def _root(hwnd):
    return user32.GetAncestor(hwnd, 2)  # GA_ROOT


TASK = {"text": "", "seen": set()}  # the task's own words, and the windows already given the "make it new" note
CREATE_RE = re.compile(r"\b(?:create|make|new|blank|start an?)\b", re.I)
NEW_NOTE = ("[Note: the task asks you to make something new. If this window shows an existing document, sheet or "
            "file, don't work in it: create a new one (File > New, ctrl+n, or the app's new/blank button) and work there.]")


def set_task(text):
    if text != TASK["text"]:
        TASK.update(text=text or "", seen=set(), hold_hint=False, look_hint=False)


def _new_note(hwnd):
    """Once per window per task: a task that makes something new is reminded not to reuse what is open."""
    if not CREATE_RE.search(TASK["text"]) or hwnd in TASK["seen"]:
        return ""
    TASK["seen"].add(hwnd)
    return NEW_NOTE


def _first_look(uia, w):
    """Focus on an app not looked at lately: its items too (OCR mode), outlined, so the AI and the user see what it found."""
    if time.time() - LOOKED.get(_root(w.NativeWindowHandle), 0) < LOOK_FRESH:
        _flash([(_rect(w), True)], kind="focus")
        return ""
    with contextlib.suppress(Exception):
        return "\n\n" + _ocr_mode(uia, {"window": w.Name})
    _flash([(_rect(w), True)], kind="focus")
    return ""


def _alt_tap(hwnd):
    """An injected Alt tap lifts Windows' foreground lock for a background process."""
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


def _borrow_input(hwnd):
    """Share input state with the foreground thread, which may hand focus over."""
    fg = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    me = ctypes.windll.kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(me, fg, True)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.AttachThreadInput(me, fg, False)


def _minimize_restore(hwnd):
    """Restoring a minimized window activates it, foreground lock or not."""
    user32.ShowWindow(hwnd, 6)
    user32.ShowWindow(hwnd, 9)


def _focus(w):
    """Bring a window to the front, and make sure it got there: Windows can refuse a background program, and a
    mouse click would then land on whatever window really is in front."""
    hwnd = w.NativeWindowHandle
    w.SetActive(waitTime=0.3)
    for way in (_alt_tap, _borrow_input, _minimize_restore):  # Jitter's escalation past the foreground lock
        if _root(user32.GetForegroundWindow()) == _root(hwnd):
            break
        way(hwnd)
        _until(lambda: _root(user32.GetForegroundWindow()) == _root(hwnd), 0.5, None, EV_FOREGROUND, EV_FOREGROUND)
    if _root(user32.GetForegroundWindow()) != _root(hwnd):
        raise RuntimeError(f'Windows kept "{w.Name}" from coming to the front, so nothing was clicked or typed '
                           "(it would have gone to another window). Ask the user to click that window once, then retry.")


# ---- OCR (Windows' own engine, no AI): text the accessibility tree doesn't have ----

def _grab(hwnd):
    """The window as a picture (also when other windows cover it), and its top-left on screen."""
    from PIL import Image, ImageGrab
    if not hwnd:  # the whole screen, whatever is in front
        return ImageGrab.grab(), 0, 0
    gdi = gdi32
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        raise RuntimeError("that window has no size (minimized?): focus it first")
    hdc = user32.GetWindowDC(hwnd)
    mdc, bmp = gdi.CreateCompatibleDC(hdc), gdi.CreateCompatibleBitmap(hdc, w, h)
    old = None
    try:
        old = gdi.SelectObject(mdc, bmp)
        user32.PrintWindow(hwnd, mdc, 2)  # PW_RENDERFULLCONTENT: works for GPU-drawn windows like Chrome
        info = (ctypes.c_int32 * 10)(40, w, -h, 1 | 32 << 16)  # BITMAPINFOHEADER: top-down, 32 bits per pixel
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi.GetDIBits(mdc, bmp, 0, h, buf, info, 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX"), r.left, r.top
    finally:  # 3.1.8: a bitmap still selected into its DC can't be deleted: put the old one back first (leaked every capture)
        if old:
            gdi.SelectObject(mdc, old)
        gdi.DeleteObject(bmp)
        gdi.DeleteDC(mdc)
        user32.ReleaseDC(hwnd, hdc)


ASCII_BUDGET = 31500  # characters one ascii result may use: the agent sets it from the page size (page_chars)
# One character per color, most readable first. No space or backtick (the art sits in a ``` fence), no quotes, and
# none of the look-alikes l 1 I | O 0 Q.
ART_CHARS = (".:-=+*oxX#%@abcdefghijkmnpqrstuvwyzABCDEFGHJKLMNPRSTUVWYZ23456789~^<>/?!$&()[]{};_"
             "αβγδεζθλξπσφψωΓΔΘΛΞΠΣΦΨΩ")  # 11-19: Greek for more colors; none like a Latin letter
COLORS_HEAD = "Colors of the last ascii (main colors first, then their lighter and darker shades; share of the area):"
NEAR = 28  # colors closer than this (RGB distance, 0-441) are one color: no character is spent on a second white
_art = {"colors": None}  # the last ascii: its characters' colors (ascii_colors), and where it was (zoom c1..r2)
RAMP = ".,:;-=+*#%@"  # mono: lightest to darkest
PART_BREAK = "\x00PART\x00"  # 11-19: an ascii result goes as 3 messages (art, colors, what next): say() splits here


def colors_listing(colors):
    """The second message: one line per character and its color."""
    return COLORS_HEAD + "\n" + "\n".join(f"{c} {hx} {share:.0%}" for c, hx, share in colors)


def _near(a, b, near=None):
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5 < (near or NEAR)


def _family(rgb):
    """A color's hue family: one of 12 hues, or for grays black, gray or white."""
    import colorsys
    h, s, v = colorsys.rgb_to_hsv(*(x / 255 for x in rgb))
    if s < 0.2 or v < 0.15:
        lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        return "black" if lum < 70 else "white" if lum > 185 else "gray"
    return int((h * 360 + 15) // 30) % 12


def palette(found, n, near=None):
    """At most n colors from found [(count, (r, g, b))], as an inverted pyramid: first one main color per hue
    family (the most common), biggest family first; then, while n allows, each family's next-nearest shade
    (lighter or darker, outward from its main), round by round. Near-identical colors are merged first. So few hues
    get many fine shades each, and many hues get their main colors first with coarser shades.
    11-19 (the user's rule): the merge distance shrinks until there are n colors, so every character is used and
    each color covers a smaller area."""
    for d in ((near,) if near else (NEAR, 20, 14, 10, 7, 5, 3, 1)):  # near=: the AI set the sensitivity itself
        merged = _merge(found, d)
        if len(merged) >= n:
            break
    fams = {}
    for cnt, rgb in merged:  # still most common first, so each family's first is its main color
        fams.setdefault(_family(rgb), []).append((cnt, tuple(round(x) for x in rgb)))
    lum = lambda c: 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
    ranked = []
    for members in fams.values():
        main = members[0][1]
        total = sum(c for c, _ in members)
        for rank, (cnt, rgb) in enumerate([members[0]] + sorted(members[1:], key=lambda m: abs(lum(m[1]) - lum(main)))):
            ranked.append((rank, -total, -cnt, rgb))
    return [rgb for *_, rgb in sorted(ranked)[:n]]


def _merge(found, near):
    """found's colors with those closer than near merged, most common first: [[count, [r, g, b]]]."""
    merged = []  # [count, [r, g, b]], most common first
    for cnt, rgb in sorted(found, reverse=True):
        for m in merged:
            if _near(m[1], rgb, near):
                m[1] = [(a * m[0] + b * cnt) / (m[0] + cnt) for a, b in zip(m[1], rgb)]
                m[0] += cnt
                break
        else:
            merged.append([cnt, list(rgb)])
    again = True
    while again:  # a merge moves a color: merge any pair that ended up near
        again = False
        for i, a in enumerate(merged):
            for b in merged[i + 1:]:
                if _near(a[1], b[1], near):
                    a[1] = [(x * a[0] + y * b[0]) / (a[0] + b[0]) for x, y in zip(a[1], b[1])]
                    a[0] += b[0]
                    merged.remove(b)
                    again = True
                    break
            if again:
                break
    return merged


def text_art(img, budget, colors=None, near=None, mono=False):
    """The picture as rows of characters, one per color, the grid sized to fit the budget. How many colors: as many
    as the characters, the picture's distinct colors and the colors listing (also within budget) allow.
    colors= caps how many, near= fixes the merge distance, mono= brightness only (RAMP, no colors).
    Returns (rows, [(char, "#rrggbb", share)] main colors first, cell width px, cell height px)."""
    from PIL import Image
    w, h = img.size
    room = max(200, budget - 400)  # the lines around the art
    cols = int((2 * room * w / h) ** 0.5)  # a character is about twice as tall as it is wide
    cols = max(8, min(cols, 277, w))  # 11-19: 3x the characters of the old 160 (2x, then 1.5x)
    rows = max(1, min(h, int(cols * h / w / 2)))
    while (cols + 1) * rows > room and cols > 8:
        cols -= 1
        rows = max(1, min(h, int(cols * h / w / 2)))
    small = img.convert("RGB").resize((cols, rows), Image.BOX)
    if mono:
        g = list(small.convert("L").getdata())
        art = ["".join(RAMP[(255 - v) * len(RAMP) // 256] for v in g[r * cols:(r + 1) * cols]) for r in range(rows)]
        return art, [], w / cols, h / rows
    fit = max(2, (budget - len(COLORS_HEAD) - 1) // len("x #rrggbb 100%\n"))  # lines the colors listing has room for
    cand = small.quantize(colors=min(256, 2 * len(ART_CHARS)), method=Image.Quantize.MEDIANCUT)
    cpal = cand.getpalette()
    found = [(n, tuple(cpal[3 * i:3 * i + 3])) for n, i in cand.getcolors(256)]
    pal = palette(found, min(len(ART_CHARS), fit, colors or len(ART_CHARS)), near)
    p = Image.new("P", (1, 1))
    p.putpalette([v for k in range(256) for v in pal[k % len(pal)]])  # repeated, so no stray black entries
    px = [i % len(pal) for i in small.quantize(palette=p, dither=Image.Dither.NONE).getdata()]
    counts = {}
    for i in px:
        counts[i] = counts.get(i, 0) + 1
    used = [i for i in range(len(pal)) if i in counts]  # a shade no cell came nearest to gets no character
    char = {i: ART_CHARS[n] for n, i in enumerate(used)}
    art = ["".join(char[px[r * cols + c]] for c in range(cols)) for r in range(rows)]
    colors = [(char[i], "#%02x%02x%02x" % pal[i], counts[i] / len(px)) for i in used]
    return art, colors, w / cols, h / rows


def _region(uia, a, path=None):
    """(picture, box): x1 y1 x2 y2 (screen), window=, or both (a part of that window), else the whole screen; or an
    image file (path), all of it or x1..y2 of it in its own pixels. box is where the picture is (screen or file pixels)."""
    from PIL import Image, ImageGrab
    box = [a.get(k) for k in ("x1", "y1", "x2", "y2")]
    if any(v is not None for v in box):
        try:
            box = [int(float(v)) for v in box]
        except (TypeError, ValueError):
            raise RuntimeError("give all four of x1 y1 x2 y2 (pixels), or none")
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            raise RuntimeError("the region must be at least 4x4 pixels (x2 > x1, y2 > y1)")
    else:
        box = None
    if path is not None:
        try:
            img = Image.open(path)
            img.load()
        except Exception as e:
            raise RuntimeError(f"couldn't open that as a picture ({type(e).__name__}: {e})")
        img = img.convert("RGB")
        if box:
            box = [max(0, box[0]), max(0, box[1]), min(img.width, box[2]), min(img.height, box[3])]
            if box[2] - box[0] < 4 or box[3] - box[1] < 4:
                raise RuntimeError(f"that region is outside the picture, which is {img.width}x{img.height}")
            img = img.crop(tuple(box))
        else:
            box = [0, 0, img.width, img.height]
        return img, box
    if a.get("window"):
        win = _find_window(uia, a["window"])
        if user32.IsIconic(win.NativeWindowHandle):
            raise RuntimeError("that window is minimized: focus it first")
        img, left, top = _grab(win.NativeWindowHandle)
        if box:
            img = img.crop((box[0] - left, box[1] - top, box[2] - left, box[3] - top))
        else:
            box = [left, top, left + img.width, top + img.height]
    elif box:
        img = ImageGrab.grab(bbox=tuple(box))
    else:
        img = ImageGrab.grab()
        box = [0, 0, img.width, img.height]
    return img, box


def _knob(a, key, lo, hi):
    v = a.get(key)
    if v in (None, ""):
        return None
    try:
        v = int(float(v))
    except (TypeError, ValueError):
        raise RuntimeError(f"{key}= is a number from {lo} to {hi}")
    if not lo <= v <= hi:
        raise RuntimeError(f"{key}= is a number from {lo} to {hi}, not {v}")
    return v


def _zoom(a, path):
    """c1 r1 c2 r2: a part of the last ascii by its own columns and rows, as x1..y2 of the same screen or file."""
    cr = [a.get(k) for k in ("c1", "r1", "c2", "r2")]
    if all(v is None for v in cr):
        return a, path
    last = _art.get("where")
    if not last:
        raise RuntimeError("no text art to zoom into yet: make one with the ascii mode first")
    try:
        c1, r1, c2, r2 = (int(float(v)) for v in cr)
    except (TypeError, ValueError):
        raise RuntimeError("give all four of c1 r1 c2 r2 (columns and rows of the last ascii, from 0), or none")
    box, cw, ch, cols, rows, lpath, window = last
    if not (0 <= c1 <= c2 < cols and 0 <= r1 <= r2 < rows):
        raise RuntimeError(f"the last ascii has columns 0-{cols - 1} and rows 0-{rows - 1}")
    zoomed = {**a, "x1": box[0] + cw * c1, "y1": box[1] + ch * r1, "x2": box[0] + cw * (c2 + 1),
              "y2": box[1] + ch * (r2 + 1), "window": window}
    if zoomed["x2"] - zoomed["x1"] < 4 or zoomed["y2"] - zoomed["y1"] < 4:  # tiny: grow it to the 4x4 minimum
        zoomed["x2"], zoomed["y2"] = max(zoomed["x2"], zoomed["x1"] + 4), max(zoomed["y2"], zoomed["y1"] + 4)
    return zoomed, lpath if path is None else path


TOOLS_NOTE = ("Part 3 of 3: what next. Answer from this art, or look closer first (each is a new ascii look, sent "
              "again in 3 parts):\n"
              "1. Zoom: c1= r1= c2= r2= picks columns and rows of the art above (from 0) and redraws just that part, "
              "all characters spent on it. (x1 y1 x2 y2 still pick by pixels.)\n"
              "2. Resolution: chars=N sets how many characters the art may use (now {chars}). More is finer; if the "
              "chat refuses a message that long, you get the error back and can ask for fewer.\n"
              "3. Colors: colors=N caps how many colors (1-{maxc}, now {ncol}); near=N (1-100) is how close two colors "
              "must be to share a character (smaller = more shades, finer color regions; unset = picked to fill every "
              "character); mono=true draws brightness only ({ramp}, lightest to darkest), no colors.")


def _ascii(uia, a, colors_cmd='desktop action="ascii_colors"', path=None, budget=None, parts=True):
    """A region as text art (see _region). parts: the 3-message form (art, colors, what next), split at PART_BREAK."""
    a, path = _zoom(a, path)
    chars = _knob(a, "chars", 200, 40000)
    ncol, near = _knob(a, "colors", 1, len(ART_CHARS)), _knob(a, "near", 1, 100)
    mono = str(a.get("mono", "")).lower() in ("1", "true", "yes", "on")
    img, box = _region(uia, a, path)
    budget = chars or budget or ASCII_BUDGET
    art, colors, cw, ch = text_art(img, budget, ncol, near, mono)
    _art["colors"] = colors
    _art["where"] = (box, cw, ch, len(art[0]), len(art), path, a.get("window"))
    if path is None:
        _flash([(tuple(box), True)], secs=ART_TYPE + ART_HOLD)
        _show_art(box, art)
    where = "in the picture" if path is not None else "on screen"
    head = (f"Text art of ({box[0]},{box[1]})-({box[2]},{box[3]}) {where}, {box[2] - box[0]}x{box[3] - box[1]} pixels, as "
            f"{len(art[0])}x{len(art)} characters: each character is "
            + ("one brightness" if mono else "one color")
            + f" over about {cw:.0f}x{ch:.0f} pixels, so column c, row r (from 0) is near x={box[0]}+{cw:.1f}*c, "
            f"y={box[1]}+{ch:.1f}*r.")
    if not parts:
        return (head + " A smaller region shows more detail.\n```\n" + "\n".join(art) + "\n```\n"
                + (f"This grid is coarse ({len(art)} rows, about {cw:.0f}x{ch:.0f} pixels per character): before you "
                   "answer, zoom in on what you're looking for with a smaller x1 y1 x2 y2 around it.\n"
                   if len(art) < 10 or max(cw, ch) > 8 else "")
                + ("" if mono else f"To see which color each character is, send {colors_cmd}."))
    listing = (f"Monochrome: no colors. Each character is a brightness, {RAMP[0]} lightest to {RAMP[-1]} darkest: {RAMP}"
               if mono else colors_listing(colors))
    note = TOOLS_NOTE.format(chars=budget, maxc=len(ART_CHARS), ncol=len(colors) if not mono else "mono", ramp=RAMP)
    if len(art) < 10 or max(cw, ch) > 8:
        note += (f"\nThis grid is coarse ({len(art)} rows, about {cw:.0f}x{ch:.0f} pixels per character): before you "
                 "answer, zoom in on what you're looking for.")
    return (f"Part 1 of 3: the art. {head}\n```\n" + "\n".join(art) + "\n```" + PART_BREAK
            + "Part 2 of 3: " + listing + PART_BREAK + note)


def _ocr_region(uia, a, path=None):
    """Only the text found in the region, each piece with its box; nothing else."""
    img, box = _region(uia, a, path)
    s = 1 if min(img.size) >= 100 else min(4, -(-100 // max(1, min(img.size))))  # small regions read better enlarged
    big = img.resize((img.width * s, img.height * s)) if s > 1 else img
    found = [(t, tuple(round(v) for v in (box[0] + b[0] / s, box[1] + b[1] / s, box[0] + b[2] / s, box[1] + b[3] / s)))
             for t, b in _ocr_boxes(big)]
    if path is None:
        _flash([(tuple(box), True)] + [(b, False) for _, b in found], kind="sweep")
    where = "in the picture" if path is not None else "on screen"
    head = f"Text in ({box[0]},{box[1]})-({box[2]},{box[3]}) {where}, by OCR; [x1,y1,x2,y2] = where each piece is:"
    if not found:
        return head + "\n(no text found: for shapes, colors or icons use the ascii mode)"
    return head + "\n" + "\n".join(f"{t}  [{b[0]},{b[1]},{b[2]},{b[3]}]" for t, b in found)


def _colors():
    if not _art["colors"]:
        raise RuntimeError("no text art yet: make one with the ascii mode first")
    return colors_listing(_art["colors"])


def picture(args, path=None):
    """The picture tool: read a screen region or an image file as text art (mode=ascii), its colors (mode=colors),
    or the text in it (mode=ocr). Only looks."""
    mode = (args.get("mode") or "ascii").lower()
    if mode not in ("ascii", "ocr", "colors", "combined"):
        raise RuntimeError('mode is "ocr", "ascii", "combined" or "colors"')
    if mode == "colors":
        return _colors()
    look = {"ascii": lambda uia: _ascii(uia, args, 'picture mode="colors"', path),
            "ocr": lambda uia: _ocr_region(uia, args, path),
            "combined": lambda uia: _combined(uia, args, path, 'picture mode="colors"')}[mode]
    if path is None and mode == "ascii" and args.get("c1") is not None and _art.get("where"):
        path = _art["where"][5]  # zooming into the last art: the same file, if it was one
    if path is not None:
        return look(None)
    import uiautomation as uia
    show_border()
    with uia.UIAutomationInitializerInThread():
        return look(uia)


def picture_image(args, path=None):
    """With pictures on (the chat isn't text-only): the region itself as a picture, no OCR or text art.
    Returns (text, picture file). For combined, the area that holds all its regions."""
    a = dict(args)
    if (a.get("mode") or "").lower() == "combined":
        regions = _parse_regions(a.get("regions"))
        a.update(x1=min(b[0] for b, _ in regions), y1=min(b[1] for b, _ in regions),
                 x2=max(b[2] for b, _ in regions), y2=max(b[3] for b, _ in regions))
    if path is not None:
        img, box = _region(None, a, path)
    else:
        import uiautomation as uia
        show_border()
        with uia.UIAutomationInitializerInThread():
            img, box = _region(uia, a)
    where = "the picture" if path is not None else "the screen"
    return (f"Picture of ({box[0]},{box[1]})-({box[2]},{box[3]}) on {where} (attached), {img.width}x{img.height}: a point "
            f"(px,py) in it is x={box[0]}+px, y={box[1]}+py, as long as it wasn't scaled down."), _save(img)


def _parse_regions(text):
    """regions="x1,y1,x2,y2:ocr; x1,y1,x2,y2:ascii" -> [((x1, y1, x2, y2), mode)], with clear errors."""
    out = []
    for n, part in enumerate([p.strip() for p in str(text or "").split(";") if p.strip()], 1):
        box, _, mode = part.rpartition(":")
        mode = mode.strip().lower()
        if mode not in ("ocr", "ascii"):
            raise RuntimeError(f'region {n} ("{part}") must end in :ocr or :ascii')
        try:
            b = tuple(int(float(v)) for v in box.split(","))
        except ValueError:
            b = ()
        if len(b) != 4:
            raise RuntimeError(f'region {n} ("{part}") needs four numbers, x1,y1,x2,y2, before :{mode}')
        if b[2] - b[0] < 4 or b[3] - b[1] < 4:
            raise RuntimeError(f"region {n} ({','.join(map(str, b))}) must be at least 4x4 pixels, with x2 > x1 and y2 > y1")
        out.append((b, mode))
    if not out:
        raise RuntimeError('give regions="x1,y1,x2,y2:ocr; x1,y1,x2,y2:ascii" (one region per part, each read its own way)')
    return out


def _bounds(uia, a, path=None):
    """Where regions may be: the picture file, the window=, or the whole virtual screen."""
    if path is not None:
        from PIL import Image
        with Image.open(path) as im:
            return (0, 0, im.width, im.height), "the picture"
    if a.get("window"):
        w = _find_window(uia, a["window"])
        r = wintypes.RECT()
        user32.GetWindowRect(w.NativeWindowHandle, ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom), f'the window "{w.Name}"'
    m = ctypes.windll.user32.GetSystemMetrics
    return (m(76), m(77), m(76) + m(78), m(77) + m(79)), "the screen"


def _combined(uia, a, path=None, colors_cmd='desktop action="ascii_colors"'):
    """Several regions, each read its own way (ocr for text, ascii for pictures), back together in order. The ascii
    regions share one character budget, split by their areas."""
    regions = _parse_regions(a.get("regions"))
    lo, name = _bounds(uia, a, path)
    for n, (b, _) in enumerate(regions, 1):
        if b[0] < lo[0] or b[1] < lo[1] or b[2] > lo[2] or b[3] > lo[3]:
            raise RuntimeError(f"region {n} ({','.join(map(str, b))}) is outside {name}, which is "
                               f"{lo[0]},{lo[1]}-{lo[2]},{lo[3]}")
    areas = {n: (b[2] - b[0]) * (b[3] - b[1]) for n, (b, m) in enumerate(regions) if m == "ascii"}
    out = []
    for n, (b, mode) in enumerate(regions):
        sub = {**a, "x1": b[0], "y1": b[1], "x2": b[2], "y2": b[3]}
        if mode == "ocr":
            text = _ocr_region(uia, sub, path)
        else:
            text = _ascii(uia, sub, colors_cmd, path, budget=max(600, ASCII_BUDGET * areas[n] // sum(areas.values())),
                          parts=False)
        out.append(f"Region {n + 1} ({mode}) {b[0]},{b[1]}-{b[2]},{b[3]}:\n{text}")
    return "\n\n".join(out)



def _recognize(img):
    """Windows' own OCR over a PIL image."""
    import asyncio
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    async def recognize():
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("Windows has no OCR language installed (Settings > Language)")
        writer = DataWriter()
        writer.write_bytes(img.convert("RGBA").tobytes("raw", "BGRA"))
        bmp = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8, img.width, img.height)
        return await engine.recognize_async(bmp)
    return asyncio.run(recognize())  # a worker thread: no event loop running here


def ocr_file(path):
    """An image file's text, one OCR line per line; "" when there's none."""
    from PIL import Image
    with Image.open(path) as img:
        img.seek(0)
        frame = img.convert("RGB")
    if max(frame.size) > 4000:  # Windows OCR refuses images past its size limit
        frame.thumbnail((4000, 4000))
    return "\n".join(line.text for line in _recognize(frame).lines).strip()


def _ocr(hwnd):
    """([(text, x, y)], picture): the window's text by OCR, x,y each piece's center on screen. Words on one line
    split at a wide gap, so two buttons side by side stay two."""
    img, left, top = _grab(hwnd)
    result = _recognize(img)
    items = []
    for line in result.lines:
        chunks = []
        for word in line.words:
            r = word.bounding_rect
            last = chunks[-1][-1][1] if chunks else None
            if last is None or r.x - (last.x + last.width) > 1.5 * max(r.height, last.height):
                chunks.append([])
            chunks[-1].append((word.text, r))
        for chunk in chunks:
            a, b = chunk[0][1], chunk[-1][1]
            items.append((" ".join(t for t, _ in chunk), round(left + (a.x + b.x + b.width) / 2),
                          round(top + a.y + max(a.height, b.height) / 2)))
    return items, img


def _junk(t):
    """An OCR fragment that's mostly symbols (picture noise), not words."""
    letters = sum(c.isalnum() for c in t)
    return letters < 3 or letters < 0.6 * len(t.replace(" ", ""))


def _messy(found):
    """OCR output too poor to work from: nothing found, or mostly fragments and symbols."""
    return not found or sum(_junk(t) for t, _, _ in found) > 0.4 * len(found)


def _ocr_find(name, items):
    """The one OCR'd piece of text `name` means: exact, then whole word, then substring."""
    low, word = name.lower(), re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I)
    for test in (lambda t: t.lower() == low, word.search, lambda t: low in t.lower()):
        hits = [i for i in items if test(i[0])]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise RuntimeError(f"{len(hits)} pieces of text match {name!r}: "
                               + "; ".join(f"{t[:30]!r} @({x},{y})" for t, x, y in hits[:6]) + ". Click one by x= y=.")
    return None


def _save(img):
    """A picture of the screen, as a file to attach (made smaller: big screens are heavy)."""
    img.thumbnail((1600, 1600))
    path = os.path.join(tempfile.gettempdir(), f"fountainhead-screen-{int(time.time() * 1000)}.png")
    img.save(path)
    return path


FRAME_NAMES = {"close", "minimize", "maximize", "restore", "minimise", "maximise"}


def _frame(c, win_rect):
    """A window's own Close / Minimize / Maximize / Restore button (its title bar), in any app."""
    if (_alive(lambda: c.Name, "") or "").strip().lower() not in FRAME_NAMES:
        return False
    if _alive(lambda: c.GetParentControl().ControlTypeName, "") == "TitleBarControl":
        return True
    r = _alive(lambda: c.BoundingRectangle)
    return bool(r and win_rect and r.top - win_rect.top <= 2 * max(r.height(), 20) and win_rect.right - r.right <= 4 * max(r.width(), 40))


def _pick(cands, want, win_rect):
    """The one control element= means: exact name before starts-with before contains. Title-bar buttons never count
    (click can't close a window: action="close_window" does, after asking). Two equally good matches in different
    places are refused, with where they are, instead of guessing."""
    frames = [c for c in cands if _frame(c, win_rect)]
    cands = [c for c in cands if c not in frames]
    if not cands:
        raise RuntimeError(f'nothing was clicked: "{want}" is only the window\'s own title-bar button. Closing, '
                           'minimizing or maximizing a window goes through action="close_window" (it asks the user first).')
    name = lambda c: (_alive(lambda: c.Name, "") or "").strip().lower()
    rank = lambda c: 0 if name(c) == want else 1 if name(c).startswith(want) else 2
    best = min(map(rank, cands))
    top, spots = [c for c in cands if rank(c) == best], {}
    box = lambda c: (c.BoundingRectangle.left, c.BoundingRectangle.top, c.BoundingRectangle.right, c.BoundingRectangle.bottom)
    inside = lambda a, b: b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3] and a != b
    top = [c for c in top if not any(o is not c and inside(box(c), box(o)) for o in top)]  # its own inner text: click the outer one
    for c in top:  # the same spot twice (a list item wrapping a same-named link) is one place
        r = c.BoundingRectangle
        spots.setdefault((r.xcenter() // 6, r.ycenter() // 6), c)
    if len(spots) > 1:
        where = "; ".join(f'{c.ControlTypeName.removesuffix("Control")} "{c.Name}" @({c.BoundingRectangle.xcenter()},'
                          f'{c.BoundingRectangle.ycenter()})' for c in list(spots.values())[:6])
        raise RuntimeError(f'nothing was clicked: {len(spots)} controls match "{want}" equally ({where}'
                           f'{"; ..." if len(spots) > 6 else ""}). Click one by x= y=, or give a longer element= name.')
    return next(iter(spots.values()))


def _where(uia, a, p=""):
    """(x, y, label, matches) of what the AI pointed at: element= (an accessibility name, else OCR text) with
    window=, or x= and y=. p is "to_" for a drag's second point."""
    cands = []
    if a.get(p + "element"):
        w = _find_window(uia, a.get("window"))
        _focus(w)
        want = a[p + "element"].lower()
        cands = [c for c, _ in _controls(uia, w) if _alive(lambda: want in (c.Name or "").lower()
                 and c.BoundingRectangle.width() and c.BoundingRectangle.height())]
        if cands:
            hit = _pick(cands, want, _alive(lambda: w.BoundingRectangle))
            return hit.BoundingRectangle.xcenter(), hit.BoundingRectangle.ycenter(), _describe(uia, hit), [hit]
        hit = _ocr_find(a[p + "element"], _ocr(w.NativeWindowHandle)[0])  # a game, canvas, custom-drawn app
        if not hit:
            raise RuntimeError(f'nothing named or showing "{a[p + "element"]}" in that window (action="read" lists it all)')
        return hit[1], hit[2], f'text "{hit[0]}" (found by OCR) @({hit[1]},{hit[2]})', cands
    if a.get(p + "x") is not None and a.get(p + "y") is not None:
        if a.get("window"):
            _focus(_find_window(uia, a["window"]))
        return int(a[p + "x"]), int(a[p + "y"]), f"({a[p + 'x']},{a[p + 'y']})", cands
    raise RuntimeError(f'give {p}element="its name or its text" (with window=) or {p}x= and {p}y=')


# ---- OCR mode (Jitter's, 11-11): everything on screen as text, each item with its box ----

ITEM_TAGS = {"ButtonControl": "button", "SplitButtonControl": "button", "HyperlinkControl": "link", "EditControl": "field",
             "CheckBoxControl": "checkbox", "RadioButtonControl": "radio", "TabItemControl": "tab",
             "MenuItemControl": "menu item", "SliderControl": "slider", "ComboBoxControl": "combobox",
             "SpinnerControl": "spinner", "ListItemControl": "list item", "TreeItemControl": "tree item"}
SCREENSHOT_GATE = (
    'Screenshot mode costs a message and a picture upload. Does this step need image analysis, or will OCR mode do? '
    'OCR mode (desktop action="ocr") gives every piece of text and every button, link, field, checkbox, tab and '
    'slider with its box: enough to read, click, type, use sliders and check results. A: use action="ocr". '
    'B: only for image analysis, send the same call again with confirm="B".')


def _premium(a):
    return str(a.get("confirm", "")).strip().upper() == "B"


def _ocr_boxes(img, left=0, top=0):
    """[(text, (x1, y1, x2, y2))] on screen. Words on one line split at a wide gap, so two buttons stay two."""
    items = []
    for line in _recognize(img).lines:
        chunks = []
        for word in line.words:
            r = word.bounding_rect
            last = chunks[-1][-1][1] if chunks else None
            if last is None or r.x - (last.x + last.width) > 1.5 * max(r.height, last.height):
                chunks.append([])
            chunks[-1].append((word.text, r))
        for chunk in chunks:
            rs = [r for _, r in chunk]
            items.append((" ".join(t for t, _ in chunk), (round(left + min(r.x for r in rs)), round(top + min(r.y for r in rs)),
                          round(left + max(r.x + r.width for r in rs)), round(top + max(r.y + r.height for r in rs)))))
    return items


def _root_at(x, y):
    return _root(user32.WindowFromPoint(wintypes.POINT(x, y)))


def _mine(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == os.getpid()  # the border, the badge and the outlines


def _items(uia, w, visible_only):
    """[(tag, label, box)]: the window's buttons, links, fields, checkboxes, tabs, sliders... from accessibility."""
    hwnd, out = w.NativeWindowHandle, []
    for c, _ in _controls(uia, w):
        tag = ITEM_TAGS.get(_alive(lambda: c.ControlTypeName, ""))
        r = _alive(lambda: c.BoundingRectangle)
        if not tag or not r or not r.width() or not r.height() or _alive(lambda: c.IsOffscreen, False):
            continue
        box = (r.left, r.top, r.right, r.bottom)
        if visible_only and _root_at((box[0] + box[2]) // 2, (box[1] + box[3]) // 2) != _root(hwnd):
            continue
        label = " ".join((_alive(lambda: c.Name) or "").split())[:120] or "(no name)"
        state = None
        if tag in ("checkbox", "radio"):
            if tag == "checkbox":
                state = {0: "off", 1: "on", 2: "mixed"}.get(_alive(lambda: c.GetTogglePattern().ToggleState))
            else:
                state = {True: "selected", False: "not selected"}.get(_alive(lambda: bool(c.GetSelectionItemPattern().IsSelected)))
            label += f" ({state})" if state else ""
        elif tag in ("field", "combobox", "slider", "spinner"):
            state = _alive(lambda: c.GetValuePattern().Value) if tag != "slider" else _alive(lambda: c.GetRangeValuePattern().Value)
            label += f" = {str(state)[:200]!r}" if state not in (None, "") else ""
        out.append((tag, label, box))
    return out


def _fmt(b):
    return f"[{b[0]},{b[1]},{b[2]},{b[3]}]"


LITTLE_TEXT = ('This window shows little text (a game, video, drawing or map?): see it with picture mode="ascii" (zoom '
               'with x1 y1 x2 y2), or mode="combined" for text plus pictures. To act in such a window: key with hold= for actions that last, action="look" dx= dy= to turn the view, click with hold= to hold a button.')
LOOK_HINT = (' If this app turns or pans its view with the mouse (games, 3D views), use action="look" dx= dy= (relative '
             "mouse movement); move, click and drag don't turn such views.")


def _look_hint(uia, before, win):
    """Once a task, in a window with no text field that didn't change after a move, click or drag: point to look."""
    if before is None or TASK.get("look_hint") or not _bare(uia) or _changed(before, _snap(win)):
        return ""
    TASK["look_hint"] = True
    return LOOK_HINT


def _little_text(items, texts, width, height):
    """A large window where OCR and accessibility found almost no text: it is mostly pictures."""
    real = [t for t, _ in texts if not _junk(t)] + [label for _, label, _ in items]
    return width * height >= 200 * 150 and (len(real) < 3 or sum(len(t) for t in real) < 30)


def _size(hwnd):
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.right - r.left, r.bottom - r.top


def _section(title, items, texts, note=""):
    """One window's part: its controls, then the text that isn't already a control's label."""
    lines = [f"== {title}{note}"] + [f"[{tag}] {label}  {_fmt(b)}" for tag, label, b in items]
    covered = [(label.lower(), b) for _, label, b in items]
    for t, b in texts:
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        if _junk(t) or any(cb[0] <= cx <= cb[2] and cb[1] <= cy <= cb[3] and re.sub(r"^\W*\w?\W+", "", t).lower() in lbl
                           for lbl, cb in covered):
            continue
        lines.append(f"{t}  {_fmt(b)}")
    return lines


def _ocr_mode(uia, a):
    """window="" : what's visible on screen now; a title: that window, even buried; "*": every window."""
    out = ['OCR mode. Boxes are [x1,y1,x2,y2] on screen: click x= y= at a box\'s middle, or element="its name".']
    shown, front, want = [], _root(user32.GetForegroundWindow()), (a.get("window") or "").strip()
    wins = [w for w in _windows(uia) if _alive(lambda: user32.IsWindowVisible(w.NativeWindowHandle)) and not _mine(w.NativeWindowHandle)]
    if not want:
        img, _, _ = _grab(None)
        by_window = {}
        for t, b in _ocr_boxes(img):
            by_window.setdefault(_root_at((b[0] + b[2]) // 2, (b[1] + b[3]) // 2), []).append((t, b))
        for w in wins:
            hwnd = _root(w.NativeWindowHandle)
            if user32.IsIconic(hwnd):
                continue
            items, texts = _items(uia, w, True), by_window.get(hwnd, [])
            if items or texts or hwnd == front:
                out += _section(w.Name, items, texts, " (in front)" if hwnd == front else "")
                if hwnd == front and (note := _new_note(hwnd)):
                    out.append(note)
                if hwnd == front and _little_text(items, texts, *_size(hwnd)):
                    out.append(LITTLE_TEXT)
                shown += [(b, True) for *_, b in items] + [(b, False) for _, b in texts]
    else:
        for w in wins if want == "*" else [_find_window(uia, want)]:
            hwnd = w.NativeWindowHandle
            if user32.IsIconic(hwnd):
                out.append(f'== {w.Name} (minimized: action="focus" brings it up)')
                continue
            img, left, top = _grab(hwnd)  # works for a window behind others
            in_front = _root(hwnd) == front
            items, texts = _items(uia, w, False), _ocr_boxes(img, left, top)
            out += _section(w.Name, items, texts, " (in front)" if in_front else ' (behind other windows: action="focus" before clicking)')
            if note := _new_note(_root(hwnd)):
                out.append(note)
            if _little_text(items, texts, *_size(hwnd)):
                out.append(LITTLE_TEXT)
            if in_front:
                shown += [(b, True) for *_, b in items] + [(b, False) for _, b in texts]
    _seen["boxes"] = (time.monotonic(), shown, time.monotonic() + 5, "outline")  # outlined in purple for 5 s
    for w in wins if not want or want == "*" else [_find_window(uia, want)]:
        LOOKED[_root(w.NativeWindowHandle)] = time.time()
    return "\n".join(out)


def _view(uia, a, pictures):
    """What's on screen now (the window= if given, else the whole screen): (text lines by OCR, picture or None)."""
    hwnd = _find_window(uia, a["window"]).NativeWindowHandle if a.get("window") else None
    if pictures:
        img, _, _ = _grab(hwnd)
        return None, img
    items, _ = _ocr(hwnd)
    return [t for t, _, _ in items if not _junk(t)], None


def _sig(lines, img):
    if img is not None:
        return hash(img.resize((96, 60)).tobytes())
    return hash("\n".join(lines))


def _wheel(uia, x, y, direction, amount):
    uia.MoveTo(x, y, waitTime=0.05)
    if direction in ("up", "down"):
        (uia.WheelUp if direction == "up" else uia.WheelDown)(wheelTimes=amount, waitTime=0.1)  # at the cursor (no x, y: 11-23 TypeError, vertical scroll never ran)
    else:  # horizontal wheel
        ctypes.windll.user32.mouse_event(0x1000, 0, 0, (120 * amount * (1 if direction == "right" else -1)) & 0xFFFFFFFF, 0)
        time.sleep(0.1)


def _scroll_point(uia, a):
    if a.get("element") or a.get("x") is not None:
        x, y, _, _ = _where(uia, a)
        return x, y
    if a.get("window"):
        w = _find_window(uia, a["window"])
        _focus(w)
        r = w.BoundingRectangle
        return r.xcenter(), r.ycenter()
    return user32.GetSystemMetrics(0) // 2, user32.GetSystemMetrics(1) // 2


def _routes_file():
    from pathlib import Path
    return Path(os.environ.get("FOUNTAINHEAD_HOME") or Path.home() / ".fountainhead") / "routes.json"


def _routes():
    import json
    try:
        return json.loads(_routes_file().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _script(uia, a, blocks_text, pictures):
    """run: one action per line, e.g.  click element="Save" window="Notepad". $1, $2 are filled from args="a|b"."""
    import shlex
    text = blocks_text
    if a.get("route"):
        routes = _routes()
        if a["route"] not in routes:
            raise RuntimeError(f'no route "{a["route"]}" (action="routes" lists them)')
        text = routes[a["route"]]["script"]
    if not text.strip():
        raise RuntimeError('give a script in a <<<CONTENT block (one action per line) or route="name"')
    for i, v in enumerate(str(a.get("args") or "").split("|"), 1):
        text = text.replace(f"${i}", v)
    out, pics = [], []
    for n, line in enumerate([l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith("#")], 1):
        try:
            parts = shlex.split(line)
            step = {"action": parts[0], **dict(kv.split("=", 1) for kv in parts[1:]), "_attr": True}
            if step["action"] in ("run", "save_route", "close_window"):
                raise RuntimeError("a script can't contain run, save_route or close_window (closing asks the user first)")
            if step["action"] not in ACTIONS:
                raise RuntimeError(f"unknown action {step['action']!r}: each line is a desktop action, e.g. "
                                   'focus window="Notepad" (focus also starts an app that isn\'t open)')
            res, p = _do(uia, step, pictures)
            out.append(f"{n}. {res.splitlines()[0] if res else ''}")
            pics += p
        except Exception as e:
            out.append(f"{n}. STOPPED at: {line}\n   {e}")
            break
    return "\n".join(out), pics[-6:]


def _do(uia, a, pictures):
    act = a["action"]
    if act == "key" and a.get("text") and not a.get("keys"):
        act = "type"  # key text="..." types a sequence; "type" itself stays as an alias for old chats and routes
    if act in LOOK or act in ("focus", "click"):
        _blind["key"] = ""
        _blind["field"] = None
    if act == "windows":
        lines, frames = [], []
        for w in _windows(uia):
            state = f' (minimized: focus window="{w.Name}" restores it)' if _alive(lambda: user32.IsIconic(w.NativeWindowHandle)) else ""
            lines.append(f"{w.Name}{state}")
            if not state and _alive(lambda: user32.IsWindowVisible(w.NativeWindowHandle)):
                frames.append((_rect(w), False))
        _flash(frames)
        return "\n".join(lines) or "(no windows)", []
    if act == "ocr":
        return _ocr_mode(uia, a), []
    if act in ("ascii", "combined") and pictures:  # pictures can be sent: the picture itself, no text art
        text, f = picture_image({**a, "mode": act})
        return text, [f]
    if act == "combined":
        return _combined(uia, a), []
    if act == "ascii":
        return _ascii(uia, a), []
    if act == "ascii_colors":
        return _colors(), []
    if act == "screenshot":
        if not _premium(a):  # screenshot mode asks first: a picture costs a message and an upload
            return SCREENSHOT_GATE, []
        if not pictures:
            raise RuntimeError('screenshots are off: this chat is text-only. See the screen in one of three modes: '
                               'action="ocr" for text, labels and buttons; action="ascii" with x1 y1 x2 y2 (or window=) for '
                               'pictures, games, video, maps, icons, charts or colors; action="combined" regions="x1,y1,x2,y2:ocr; '
                               'x1,y1,x2,y2:ascii" for a mix.')
        if not a.get("window"):
            img, left, top = _grab(None)
            return (f"Screenshot of the whole screen (attached): {img.width}x{img.height}. A point in the picture at "
                    "(px,py) is x=px, y=py, as long as the picture wasn't scaled down."), [_save(img)]
        w = _find_window(uia, a.get("window"))
        if user32.IsIconic(w.NativeWindowHandle):
            raise RuntimeError("that window is minimized: focus it first")
        img, left, top = _grab(w.NativeWindowHandle)
        return (f"Screenshot of: {w.Name} (attached). Its top-left is at ({left},{top}) on screen: a point in the "
                "picture at (px,py) is x=left+px, y=top+py, as long as the picture wasn't scaled down."), [_save(img)]
    if act == "read" and not a.get("window"):  # the whole screen, by OCR
        items, img = _ocr(None)
        _flash([(b, False) for t, b in _ocr_boxes(img) if not _junk(t)], kind="sweep")  # same outlines as ocr mode
        return "Screen (OCR; @(x,y) = where, for click x= y=):\n" + "\n".join(
            f"{t}  @({x},{y})" for t, x, y in items if not _junk(t)), []
    if act == "read":
        w = _find_window(uia, a.get("window"))
        lines = [f'Window: {w.Name}   (@(x,y) = where something is, for click x= y=)']
        ctrls = _controls(uia, w)
        boxes, names = [], []
        for c, depth in ctrls:
            if not _alive(lambda: c.Name or c.GetPattern(uia.PatternId.ValuePattern)):
                continue  # unnamed and holds no text: layout only (or already gone)
            line = _alive(lambda: _describe(uia, c))
            if line:
                lines.append("  " * min(depth, 10) + line)
                names.append((_alive(lambda: c.Name) or "").lower())
                r = _alive(lambda: c.BoundingRectangle)
                if r and r.width() and r.height():
                    boxes.append((r.left, r.top, r.right, r.bottom))
        if len(ctrls) >= MAX:
            lines.append(f"(stopped after {MAX} controls)")
        hwnd = w.NativeWindowHandle
        if user32.IsIconic(hwnd):
            lines.append("(minimized: OCR can't see it. Focus it first for the rest of its text.)")
            return "\n".join(lines), []
        try:
            found, img = _ocr(hwnd)
        except Exception as e:
            lines.append(f"(OCR unavailable: {e})")
            return "\n".join(lines), []
        # only text the accessibility tree missed: not inside a small listed control, not already named
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        small = 0.15 * (r.right - r.left) * (r.bottom - r.top)
        boxes = [b for b in boxes if (b[2] - b[0]) * (b[3] - b[1]) < small]
        named = "\n".join(names)
        extra = [(t, x, y) for t, x, y in found if not _junk(t)
                 and not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes)
                 and re.sub(r"^\W*\w?\W+", "", t).lower() not in named]
        if len(lines) < 8 and _messy(found):  # neither accessibility nor OCR could read it: say so, no picture
            lines.append('(Its text is unreadable by OCR. Try action="ocr"; only if you need image analysis, '
                         'action="screenshot" confirm="B".)')
        else:
            lines += [f"(OCR) {t}  @({x},{y})" for t, x, y in extra]
        LOOKED[_root(hwnd)] = time.time()
        if note := _new_note(_root(hwnd)):
            lines.append(note)
        if _root(hwnd) == _root(user32.GetForegroundWindow()):  # outlines on a buried window would land on another
            said = {t for t, _, _ in extra}
            _flash([(b, True) for b in boxes] + [(b, False) for t, b in _ocr_boxes(img, r.left, r.top) if t in said], kind="sweep")
        return "\n".join(lines), []
    if act == "close_window":
        w = _find_window(uia, a.get("window"))
        hwnd, title = _root(w.NativeWindowHandle), w.Name
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE: the app may still ask to save
        _until(lambda: not user32.IsWindow(hwnd), 5, hwnd, EV_DESTROY, EV_DESTROY)
        return (f'Closed "{title}".' if not user32.IsWindow(hwnd)
                else f'Asked "{title}" to close; it is still open (it may be asking to save): look at it.'), []
    if act == "focus":
        try:
            w = _find_window(uia, a.get("window"))
        except RuntimeError:  # not open: start it from the Start menu (like Jitter's F), then wait for its window
            if not a.get("window") or not (w := _launch(uia, a["window"])):
                raise
            _focus(w)
            return f"Opened and focused: {w.Name}" + _first_look(uia, w), []
        _focus(w)
        return f"Focused: {w.Name}" + _first_look(uia, w), []
    if act == "move":
        x, y, label, _ = _where(uia, a)
        _clear_badge(x, y)
        r = wintypes.RECT()
        user32.GetWindowRect(_root_at(x, y), ctypes.byref(r))
        win = (r.left, r.top, r.right, r.bottom)
        before = _snap(win) if win[2] - win[0] >= 4 and win[3] - win[1] >= 4 else None
        uia.MoveTo(x, y, waitTime=0.05)
        return f"Moved the cursor to {label}" + _look_hint(uia, before, win), []
    if act == "drag":
        x, y, label, _ = _where(uia, a)
        x2, y2, label2, _ = _where(uia, a, "to_")
        _clear_badge(x, y)
        button = "right" if a.get("button") == "right" else "left"
        r = wintypes.RECT()
        user32.GetWindowRect(_root_at(x, y), ctypes.byref(r))
        win = (r.left, r.top, r.right, r.bottom)
        before = _snap(win) if win[2] - win[0] >= 4 and win[3] - win[1] >= 4 else None
        got = []
        _until(None, 0.5, _root_at(x, y), act=lambda: got.append(_drag(x, y, x2, y2, button, hold_secs(a) or 0.15)))
        whole = got[0]
        note = "" if before is None or _changed(before, _snap(win)) else " Nothing visibly changed in that window: the drag may not have taken."
        return (f"Dragged ({button} button) from {label} to {label2}"
                + ("" if whole else ", let go early: the person used the mouse or keyboard") + "." + note + _look_hint(uia, before, win)), []
    if act == "scroll":
        x, y = _scroll_point(uia, a)
        direction, amount = (a.get("direction") or "down").lower(), int(a.get("amount") or 3)
        if direction not in ("up", "down", "left", "right"):
            raise RuntimeError("direction must be up, down, left or right")
        _clear_badge(x, y)
        _wheel(uia, x, y, direction, amount)
        return f"Scrolled {direction} {amount} at ({x},{y})", []
    if act == "scan":  # scroll through a long list or page, reading each view
        x, y = _scroll_point(uia, a)
        amount, seen, out, pics = int(a.get("amount") or 5), None, [], []
        pictures = pictures and _premium(a)  # pictures only with confirm="B"; OCR text otherwise
        for n in range(1, min(int(a.get("steps") or 6), 12) + 1):
            lines, img = _view(uia, a, pictures)
            sig = _sig(lines, img)
            if sig == seen:
                out.append(f"(the end: scrolling changed nothing after view {n - 1})")
                break
            seen = sig
            if img is not None:
                pics.append(_save(img))
                out.append(f"View {n}: picture {len(pics)} (attached)")
            else:
                out.append(f"View {n} (OCR):\n" + "\n".join(lines))
            _until(None, 0.5, _root_at(x, y), act=lambda: _wheel(uia, x, y, (a.get("direction") or "down").lower(), amount))
        return "\n\n".join(out), pics[:8]
    if act == "wait":
        secs = max(0.1, min(float(a.get("seconds") or 1), 30))
        time.sleep(secs)
        return f"Waited {secs:g} s", []
    if act == "wait_for_change":  # until the window (or screen) looks different
        limit, start = max(1, min(float(a.get("timeout") or 10), 60)), time.monotonic()
        before = _sig(*_view(uia, a, False))  # text only, never a picture
        while time.monotonic() - start < limit:
            _until(None, min(0.5, limit - (time.monotonic() - start)))  # any app's next change (pixels alone: 0.5 s)
            lines, img = _view(uia, a, False)
            if _sig(lines, img) != before:
                took = f"Changed after {time.monotonic() - start:.1f} s."
                return (took + " Picture attached.", [_save(img)]) if img is not None else (
                    took + " Now (OCR):\n" + "\n".join(lines), [])
        return f"No change in {limit:g} s", []
    if act == "human":  # the user does a login, CAPTCHA or payment; the badge says click when done
        with _badge:
            _seen["human"] = a.get("text") or a.get("reason") or "Your turn"
            if not _badge.wait_for(lambda: _seen["human"] is None, 900):  # until they press done on the badge
                _seen["human"] = None
                return "The user didn't finish within 15 minutes.", []
        return "The user says they are done.", []
    if act == "done":  # give the screen back: border and badge go away
        _seen.update(last=0.0, paused=False, human=None)
        return "Released the screen.", []
    if act == "routes":
        want = (a.get("app") or "").lower()
        rows = [f"{n}: {r.get('description', '')} ({len(r['script'].splitlines())} steps)"
                for n, r in _routes().items() if want in n.lower()]
        return "\n".join(rows) or "(no saved routes)", []
    if act == "save_route":
        import json
        name, script = a.get("name") or "", a.get("text") or ""
        if not name or not script.strip():
            raise RuntimeError('give name="app/task" and the script in a <<<CONTENT block (use $1, $2 for what changes)')
        routes = _routes()
        routes[name] = {"description": a.get("description", ""), "script": script}
        _routes_file().parent.mkdir(parents=True, exist_ok=True)
        _routes_file().write_text(json.dumps(routes, indent=1), "utf-8")
        return f'Saved route {name}. Run it with: desktop action="run" route="{name}" args="a|b"', []
    if act == "run":
        return _script(uia, a, a.get("text") or "", pictures)
    clicks = int(a.get("clicks") or 1)
    if act == "click":
        x, y, label, cands = _where(uia, a)
        if not a.get("element") and time.time() - LOOKED.get(_root_at(x, y), 0) > LOOK_FRESH:
            title = next((w.Name for w in _windows(uia) if _root(w.NativeWindowHandle) == _root_at(x, y)), "that window")
            raise RuntimeError(f'nothing was clicked: ({x},{y}) is in "{title}", which you haven\'t looked at. '
                               f'Look first: action="ocr" window="{title}"')
        hit = _alive(lambda: uia.ControlFromPoint(x, y))
        win = next((w for w in _windows(uia) if _root(w.NativeWindowHandle) == _root_at(x, y)), None)
        if hit and win and _frame(hit, _alive(lambda: win.BoundingRectangle)):
            raise RuntimeError(f'nothing was clicked: ({x},{y}) is the title-bar "{hit.Name}" button of "{win.Name}". '
                               'Closing, minimizing or maximizing a window goes through action="close_window" (it asks the user first).')
        _clear_badge(x, y)
        target = _root_at(x, y)
        title = _alive(lambda: _title_of(uia, target), "")
        hold, button = hold_secs(a), "right" if a.get("button") == "right" else "left"
        r = wintypes.RECT()
        user32.GetWindowRect(target, ctypes.byref(r))
        win = (r.left, r.top, r.right, r.bottom)
        before = _snap(win) if win[2] - win[0] >= 4 and win[3] - win[1] >= 4 else None
        if hold:  # mining, a long-press: the button stays down, then is always let go
            uia.SetCursorPos(x, y)
            whole = _hold_button(button, hold)
        else:
            for _ in range(clicks):
                (uia.RightClick if button == "right" else uia.Click)(x, y, waitTime=0.05)
        _flash([(_dot(x, y), True)], kind="click")
        _blind["click"] = (x, y, target)  # where the field is, for a window with no accessible fields
        _arm_field(uia, x, y, label)
        did = (f"Held the {button} button on {label} for {hold:g} s" + ("" if whole else ", let go early: the person used "
               "the mouse or keyboard") if hold else f"Clicked {label}")
        gone = _gone_note(target, title, "click")
        return did + (gone or _look_hint(uia, before, win)), []
    if a.get("window"):
        _focus(_find_window(uia, a["window"]))
    if act == "look":  # games and 3D views capture the mouse: only relative motion turns them
        try:
            dx, dy = int(float(a.get("dx") or 0)), int(float(a.get("dy") or 0))
        except (TypeError, ValueError):
            raise RuntimeError("dx and dy are pixels, for example dx=200 dy=-50")
        if not (dx or dy) or max(abs(dx), abs(dy)) > 5000:
            raise RuntimeError("give dx= and/or dy= in pixels (up to 5000 each): right and down are positive")
        _look(dx, dy)
        return f"Moved the view by dx={dx} dy={dy} (relative mouse motion). Look (ocr or ascii) to see where it points now.", []
    if act in ("type", "key", "paste"):
        _check_target(uia, a)
    if act == "type":
        text = a.get("text") or ""
        if not text:
            raise RuntimeError('give text="..." or a <<<CONTENT block')
        flat = text.replace("\r\n", "\n").rstrip("\n")
        if "\n" in flat or "\t" in flat or "\r" in flat:
            raise RuntimeError('nothing was typed: the text has a line break or tab, and in a chat box, form or search '
                               'field those keys submit or jump fields. Use action="paste" (it inserts the text as is), '
                               'or type one line and press keys="enter" or "tab" yourself.')
        text = flat
        watch = _watch(uia)
        as_keys = watch is not None or _bare(uia)  # no text field has the keyboard: keys, so an app's keybinds fire
        def keys_in():
            for ch in text:
                chord = char_chord(ch) if as_keys else None
                if chord:
                    _press([chord])
                else:
                    uia.SendUnicodeChar(ch)  # exactly this character, whatever the keyboard layout
        _until(None, 0.5, _root(user32.GetForegroundWindow()), act=keys_in)  # until the app shows it took them
        _blind["typed"] = time.monotonic()
        _flash_focus(uia)
        how = "as key presses (no text field has the keyboard)" if as_keys else "as text"
        return (f"Typed {len(text)} characters {how}." + _watch_note(watch, "typing", text)
                + f" Keyboard now in {_focus_now(uia)}"), []
    if act == "paste":
        text = a.get("text") or ""
        if a.get("_attr"):  # text="..." on one line: paste is for data, so \t and \n mean tab and line break
            text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
        text = text.rstrip("\r\n")  # a last line break would put an empty row (or "H\n") in the grid
        if not text:
            raise RuntimeError('give the text in a <<<CONTENT block (rows on lines, cells split by tabs for a grid)')
        watch = _watch(uia)
        _paste(uia, text)  # (returns once the app has taken it)
        _flash_focus(uia)
        return f"Pasted {len(text)} characters ({text.count(chr(10)) + 1} lines)." + _watch_note(watch, "paste", text) + f" Keyboard now in {_focus_now(uia)}", []
    keys = a.get("keys") or ""
    if not keys:
        raise RuntimeError('give keys="ctrl+s" (or enter, tab, alt+f4, "ctrl+a backspace"...)')
    if PASTE_KEYS.search(keys):
        raise RuntimeError('nothing was pressed: ctrl+v would paste whatever the user has copied, which is theirs. '
                           'To paste your own text, use action="paste" with the text in a <<<CONTENT block.')
    if (gap := time.monotonic() - _blind.get("typed", 0)) < 0.8:  # right after typing: an address bar's suggestions
        time.sleep(0.8 - gap)  # can eat a too-quick Enter
    before = _alive(lambda: _title_now(uia), "")
    target = _root(user32.GetForegroundWindow())
    key_inputs(keys)  # a bad key name fails before anything is pressed
    hold = hold_secs(a)
    watch = _watch(uia)
    got = []
    _until(None, 0.5, target, act=lambda: got.append(_press(keys, hold)))  # until the app shows it took them
    whole = got[0]
    if FOCUS_KEYS.search(keys):  # Enter, Save, a tab switch: until the title changes, so the result shows it
        _blind["key"] = keys
        _until(lambda: _alive(lambda: _title_now(uia), "") != before, 3, None, EV_FOREGROUND, EV_NAME)
    _flash_focus(uia)
    gone = _gone_note(target, before, "key")
    did = (f"Held {keys} for {hold:g} s." + ("" if whole else " Let go early: the person used the mouse or keyboard.")
           if hold else f"Pressed {keys}.")
    if watch is not None and not hold and not TASK.get("hold_hint"):  # once a task: a tap is short in a game
        TASK["hold_hint"] = True
        did += HOLD_HINT
    return did + (gone or _watch_note(watch, "key")) + f" Keyboard now in {_focus_now(uia)}", []
