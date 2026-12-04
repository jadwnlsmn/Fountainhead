"""The AI's test bench: try what it made where the user can't see it and isn't disturbed.

page: a web page (a workspace file is served over http, like a real site) in a hidden Chromium, at desktop or phone
size; steps click, fill, press and run JavaScript; the result is what the page shows, its JavaScript errors, failed
loads and a sideways scroll. app: a Windows program started on a hidden desktop of its own (the user's screen, mouse
and keyboard are never touched); steps click buttons and type into fields through Windows' accessibility interface
and read the windows' text. Console programs need neither: the powershell tool runs them and shows their output."""
import contextlib
import ctypes
import os
import functools
import http.server
import json
import re
import shlex
import subprocess
import threading
import time
from ctypes import wintypes

SIZES = {"desktop": (1280, 800), "phone": (390, 844), "tablet": (820, 1180)}
TEXT_MAX = 6000  # characters of page or window text in a result


class BenchError(Exception):
    pass


def _size(s):
    s = (s or "desktop").lower()
    if s in SIZES:
        return SIZES[s]
    m = re.fullmatch(r"(\d{3,4})x(\d{3,4})", s)
    if not m:
        raise BenchError(f'size must be desktop, phone, tablet or WIDTHxHEIGHT, not "{s}"')
    return int(m[1]), int(m[2])


def _steps(text):
    out = []
    for line in (text or "").splitlines():
        if line.strip():
            try:
                words = shlex.split(line.strip(), posix=True)
            except ValueError as e:
                raise BenchError(f"step {line.strip()!r}: {e}")
            out.append((words[0].lower(), words[1:], line.strip()[len(line.strip().split()[0]):].strip()))
    return out


def _clip(t):
    t = re.sub(r"\n{3,}", "\n\n", (t or "").strip())
    return t if len(t) <= TEXT_MAX else t[:TEXT_MAX] + f"\n... ({len(t) - TEXT_MAX:,} more characters)"


@contextlib.contextmanager
def _served(folder):
    """The folder over http on a free local port, for this call only (fetch, modules and the like work as on a site)."""
    quiet = type("Q", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(quiet, directory=str(folder)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}/"
    finally:
        srv.shutdown()
        srv.server_close()


def _target(page, what):
    """A selector (#id, .class, [attr], tag.class, css=...) as is; otherwise the field's label, the button or link
    with that name, or the first element showing that text."""
    if re.match(r"^(css=|xpath=|[#.\[])|^[a-z]+[#.\[]", what):
        return page.locator(what.removeprefix("css=")).first
    for loc in (page.get_by_label(what), page.get_by_role("button", name=what), page.get_by_role("link", name=what),
                page.get_by_placeholder(what), page.get_by_text(what)):
        if loc.count():
            return loc.first
    raise BenchError(f'nothing on the page is labelled, named or shows "{what}"')


def page(ws_path, args, blocks, shots_dir=None):
    """Returns (text, [picture files])."""
    from playwright.sync_api import sync_playwright
    url = (args.get("url") or "").strip()
    if not url:
        raise BenchError('give url="index.html" (a workspace file) or url="http://..."')
    w, h = _size(args.get("size"))
    errors, failed, log = [], [], []
    with contextlib.ExitStack() as stack:
        if not re.match(r"^[a-z]+://", url):  # a workspace file: served from its folder
            f = ws_path(url.split("#")[0].split("?")[0])
            base = stack.enter_context(_served(f.parent))
            url = base + f.name + url[len(url.split("#")[0].split("?")[0]):]
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(channel="chromium", headless=True)
        stack.callback(browser.close)
        pg = browser.new_page(viewport={"width": w, "height": h}, is_mobile=w < 600, has_touch=w < 600)
        pg.on("pageerror", lambda e: errors.append(f"JavaScript error: {e}"))
        pg.on("console", lambda m: m.type == "error" and not m.text.startswith("Failed to load resource")
              and errors.append(f"console.error: {m.text}"))  # (a failed load is listed with its address below)
        pg.on("requestfailed", lambda r: failed.append(f"{r.url} ({r.failure})"))
        pg.on("response", lambda r: r.status >= 400 and not r.url.endswith("/favicon.ico")  # (the browser asks for it on its own)
              and failed.append(f"{r.url} (HTTP {r.status})"))
        pg.on("dialog", lambda d: (log.append(f"  a {d.type} dialog said: {d.message}"), d.accept()))
        try:
            pg.goto(url, timeout=30_000)
        except Exception as e:
            raise BenchError(f"couldn't open {url}: {str(e).splitlines()[0]}")
        for n, (verb, words, raw) in enumerate(_steps(blocks.get("CONTENT") or args.get("steps")), 1):
            said = f"{n}. {verb} {' '.join(words)}"
            try:
                if verb == "click":
                    _target(pg, " ".join(words)).click(timeout=5_000)
                elif verb == "fill":
                    _target(pg, words[0]).fill(" ".join(words[1:]), timeout=5_000)
                elif verb == "select":
                    _target(pg, words[0]).select_option(label=" ".join(words[1:]), timeout=5_000)
                elif verb == "check":
                    _target(pg, " ".join(words)).check(timeout=5_000)
                elif verb == "press":
                    pg.keyboard.press(" ".join(words))
                elif verb == "goto":
                    pg.goto(" ".join(words) if "://" in " ".join(words) else url.rsplit("/", 1)[0] + "/" + " ".join(words), timeout=30_000)
                elif verb == "wait":  # until this text shows (a page's own change, not a timer)
                    pg.get_by_text(" ".join(words)).first.wait_for(timeout=10_000)
                elif verb == "size":
                    pg.set_viewport_size(dict(zip(("width", "height"), _size(" ".join(words)))))
                elif verb == "js":
                    said = f"{n}. js {raw} -> " + json.dumps(pg.evaluate(raw), default=str, ensure_ascii=False)[:1500]  # as written: quotes kept
                elif verb == "look":
                    said += ":\n" + _clip(pg.inner_text("body"))
                else:
                    raise ValueError("steps are click, fill, select, check, press, goto, wait, size, js and look")
                with contextlib.suppress(Exception):  # a click that navigates: its page loaded
                    pg.wait_for_load_state("load", timeout=10_000)
                log.append(said)
            except Exception as e:  # this step only: the rest still run, and the AI sees which failed
                log.append(f"{said} FAILED: {str(e).splitlines()[0]}")
        vw = pg.viewport_size or {"width": w, "height": h}
        wide = pg.evaluate("document.documentElement.scrollWidth")
        pics = []
        if shots_dir and str(args.get("shot", "")).lower() in ("yes", "true", "1"):
            shots_dir.mkdir(parents=True, exist_ok=True)
            pics.append(str(shots_dir / f"page-{int(time.time() * 1000)}.png"))
            pg.screenshot(path=pics[-1], full_page=True)
        out = [f'Page "{pg.title()}" at {pg.url} ({vw["width"]}x{vw["height"]})']
        out += ["Steps:\n" + "\n".join(log)] if log else []
        out.append("Problems:\n" + "\n".join(f"- {p}" for p in dict.fromkeys(errors + [f"failed to load {f}" for f in failed]))
                   if errors or failed else "No JavaScript errors and no failed loads.")
        if wide > vw["width"] + 1:
            out.append(f"Scrolls sideways: the page is {wide}px wide in a {vw['width']}px window.")
        out.append("Shows now:\n" + _clip(pg.inner_text("body")))
        return "\n\n".join(out), pics


# --- app: a hidden desktop -------------------------------------------------------------------------------------------
class _SI(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("x", wintypes.DWORD), ("y", wintypes.DWORD), ("w", wintypes.DWORD),
                ("h", wintypes.DWORD), ("cx", wintypes.DWORD), ("cy", wintypes.DWORD), ("fill", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("show", wintypes.WORD), ("r2", wintypes.WORD), ("r3", ctypes.c_void_p),
                ("i", wintypes.HANDLE), ("o", wintypes.HANDLE), ("e", wintypes.HANDLE)]


class _PI(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


DESK = "FountainheadBench"


def _start_hidden(command, cwd):
    """Start command on the bench desktop (made on first use; nobody sees or uses it). Its process id and handle."""
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    u.CreateDesktopW.restype = ctypes.c_void_p
    if not u.CreateDesktopW(DESK, None, None, 0, 0x10000000, None):  # GENERIC_ALL; an existing one is opened
        raise BenchError(f"Windows wouldn't make a hidden desktop (error {k.GetLastError()})")
    si, pi = _SI(), _PI()
    si.cb, si.lpDesktop = ctypes.sizeof(_SI), DESK
    if not k.CreateProcessW(None, ctypes.create_unicode_buffer(command), None, None, False, 0x10 | 0x4, None, str(cwd),
                            ctypes.byref(si), ctypes.byref(pi)):  # own console, suspended until it is in its job
        raise BenchError(f"couldn't start {command!r} (Windows error {k.GetLastError()})")
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = k.CreateJobObjectW(None, None)  # 3.1.8: it and everything it starts, even after the launcher exits: one stop
    if job:
        k.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(pi.hProcess))
    k.ResumeThread(ctypes.c_void_p(pi.hThread))
    k.CloseHandle(ctypes.c_void_p(pi.hThread))
    JOBS[pi.pid] = job
    return pi.pid, pi.hProcess


JOBS = {}  # pid -> its job handle


def _stop_job(pid):
    if job := JOBS.pop(pid, None):
        k = ctypes.WinDLL("kernel32")
        k.TerminateJobObject(ctypes.c_void_p(job), 1)
        k.CloseHandle(ctypes.c_void_p(job))



def _desktop_pids(u, hdesk):
    """Process ids of every window on the hidden desktop (never this process)."""
    pids = set()
    if not hdesk:
        return pids
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value and p.value != os.getpid():
            pids.add(p.value)
        return True
    u.EnumDesktopWindows(ctypes.c_void_p(hdesk), proto(each), 0)
    return pids

def _family(pid):
    """pid and every process it started (an app's launcher often hands over to a child)."""
    with contextlib.suppress(Exception):
        out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | ForEach-Object "
                              "{ \"$($_.ProcessId) $($_.ParentProcessId)\" }"], capture_output=True, text=True,
                             timeout=30, creationflags=0x08000000).stdout.split()
        kids, fam = {}, {pid}
        for a, b in zip(out[::2], out[1::2]):
            kids.setdefault(int(b), []).append(int(a))
        todo = [pid]
        while todo:
            for c in kids.get(todo.pop(), []):
                if c not in fam:
                    fam.add(c)
                    todo.append(c)
        return fam
    return {pid}


def _pattern(c, name):
    """The control's UI Automation pattern of that name (InvokePattern, ValuePattern...), or None."""
    import uiautomation as uia
    with contextlib.suppress(Exception):
        return c.GetPattern(getattr(uia.PatternId, name))
    return None


def _tree(c, depth=0, out=None, limit=400):
    out = [] if out is None else out
    if len(out) >= limit or depth > 12:
        return out
    with contextlib.suppress(Exception):
        name, kind = c.Name, c.ControlTypeName.removesuffix("Control")
        val = ""
        with contextlib.suppress(Exception):
            val = _pattern(c, "ValuePattern").Value
        if name or val or kind in ("Edit", "Button", "CheckBox", "ComboBox", "Window"):
            out.append("  " * min(depth, 6) + f'{kind} "{name}"' + (f" = {val[:200]!r}" if val else "")
                       + (" (off)" if not c.IsEnabled else ""))
        for ch in c.GetChildren():
            _tree(ch, depth + 1, out, limit)
    return out


def app(ws, args, blocks):
    """The program starts here; the steps run on a thread of their own, since SetThreadDesktop only works for a
    thread with no windows or COM objects yet (importing uiautomation makes some: it's imported here first)."""
    import uiautomation  # noqa: F401
    command = (args.get("command") or "").strip()
    if not command:
        raise BenchError('give command="notepad.exe" or command="python app.py" (run in the workspace)')
    (pid, proc), got = _start_hidden(command, ws), {}

    def go():
        try:
            got["out"] = _app(ws, args, blocks, command, pid, proc)
        except Exception as e:
            got["err"] = e
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(600)  # 3.1.8: a step blocked on a dialog nobody can see (UIA Invoke waits for it) ends here
    if t.is_alive():
        _stop_job(pid)  # closing the app releases the blocked call
        t.join(15)
        raise BenchError(f"{command!r} stopped answering for 10 minutes (a dialog on its hidden desktop?), so it was closed")
    if "err" in got:
        raise got["err"] if isinstance(got["err"], BenchError) else BenchError(f"{type(got['err']).__name__}: {got['err']}")
    return got["out"]


def _app(ws, args, blocks, command, pid, proc):
    u = ctypes.WinDLL("user32")
    u.OpenDesktopW.restype = ctypes.c_void_p
    hdesk = u.OpenDesktopW(DESK, 0, False, 0x10000000)
    try:
        if not hdesk or not u.SetThreadDesktop(ctypes.c_void_p(hdesk)):
            raise BenchError("couldn't attach to the hidden desktop")
        import uiautomation as uia
        import desktop
        log = []
        with uia.UIAutomationInitializerInThread():
            uia.SetGlobalSearchTimeout(1)

            fam = {pid}

            def wins():  # the program's windows (its family looked up again only when none shows)
                found = [w for w in uia.GetRootControl().GetChildren() if w.ProcessId in fam]
                if not found:
                    fam.update(_family(pid))
                    found = [w for w in uia.GetRootControl().GetChildren() if w.ProcessId in fam]
                if not found:  # 3.1.8: a Store app (Notepad via start) is started by a Windows service, not by it:
                    found = [w for w in uia.GetRootControl().GetChildren()  # the hidden desktop is this run's alone
                             if w.ProcessId != os.getpid() and w.ClassName not in ("", "IME", "MSCTFIME UI")]
                return found
            k = ctypes.WinDLL("kernel32")
            def ended():  # 3.1.8: everything it started is gone, not just the launcher (it may hand over to a child)
                if job := JOBS.get(pid):
                    info = (ctypes.c_uint64 * 6)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: ActiveProcesses at [5] (low half)
                    if k.QueryInformationJobObject(ctypes.c_void_p(job), 1, info, ctypes.sizeof(info), None):
                        return (info[5] & 0xFFFFFFFF) == 0
                return k.WaitForSingleObject(ctypes.c_void_p(proc), 0) == 0
            desktop._until(lambda: bool(wins()), float(args.get("timeout") or 20), None, desktop.EV_CREATE, desktop.EV_NAME)
            if not wins() and ended():
                code = wintypes.DWORD()
                k.GetExitCodeProcess(ctypes.c_void_p(proc), ctypes.byref(code))
                raise BenchError(f"{command!r} ended (exit code {code.value}) without showing a window: run it with "
                                 "the powershell tool to see its output")
            if not wins():
                raise BenchError(f"{command!r} showed no window within {args.get('timeout') or 20} s (a console "
                                 "program? use the powershell tool for those)")

            def find(name):
                for w in wins():
                    c = w.Control(searchDepth=12, Name=name)
                    if c.Exists(0):
                        return c
                    c = w.Control(searchDepth=12, AutomationId=name)
                    if c.Exists(0):
                        return c
                raise BenchError(f'no control named "{name}" (read lists them)')
            for n, (verb, words, raw) in enumerate(_steps(blocks.get("CONTENT") or args.get("steps")), 1):
                said = f"{n}. {verb} {' '.join(words)}"
                try:
                    if verb == "click":
                        c = find(" ".join(words))
                        for pat, do in (("InvokePattern", "Invoke"), ("TogglePattern", "Toggle"),
                                        ("SelectionItemPattern", "Select"), ("ExpandCollapsePattern", "Expand"),
                                        ("LegacyIAccessiblePattern", "DoDefaultAction")):
                            if p := _pattern(c, pat):
                                getattr(p, do)()
                                break
                        else:
                            raise BenchError("it can't be clicked (no button-like action)")
                    elif verb == "type":
                        if not (p := _pattern(find(words[0]), "ValuePattern")):
                            raise BenchError("it isn't a field that takes text")
                        p.SetValue(" ".join(words[1:]))
                    elif verb == "wait":  # until a control with this name exists (Windows reports the change)
                        if not desktop._until(lambda: any(w.Control(searchDepth=12, Name=" ".join(words)).Exists(0)
                                                          for w in wins()), 10):
                            raise BenchError(f'"{" ".join(words)}" never appeared')
                    elif verb == "read":
                        said += ":\n" + "\n".join(l for w in wins() for l in _tree(w))
                    else:
                        raise BenchError("app steps are click, type, wait and read (keys and the mouse can't reach "
                                         "a hidden desktop)")
                    desktop._until(None, 0.5, None)  # the app's own reaction
                    log.append(said)
                except BenchError as e:
                    if "app steps are" in str(e):
                        raise
                    log.append(f"{said} FAILED: {e}")
                except Exception as e:
                    log.append(f"{said} FAILED: {type(e).__name__}: {e}")
            shown = [l for w in wins() for l in _tree(w)]
            alive = bool(wins())
    finally:
        _stop_job(pid)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=0x08000000)
        for other in _desktop_pids(u, hdesk):  # 3.1.8: anything still showing a window here was started by this run
            subprocess.run(["taskkill", "/F", "/PID", str(other)], capture_output=True, creationflags=0x08000000)
        u.CloseDesktop(ctypes.c_void_p(hdesk))
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(proc))
    out = [f"Ran {command!r} on a hidden desktop (now closed)."]
    out += ["Steps:\n" + "\n".join(log)] if log else []
    out.append(("Its windows at the end:\n" + _clip("\n".join(shown))) if alive else "It had no window left at the end (it closed or crashed).")
    return "\n\n".join(out)
