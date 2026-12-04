"""Agent tools self-check, no browser needed: python test_agent.py"""
import json
import tempfile
from pathlib import Path

import agent

ws = agent.Workspace(tempfile.mkdtemp())
state, names = {"todo": ""}, set(agent.TOOLS)


def run(name, args=None, blocks=None, custom=None):
    return agent.run(ws, state, name, args or {}, blocks or {}, 12000, custom or {})


def fails(why, *a, **k):
    try:
        run(*a, **k)
    except agent.ToolError as e:
        assert why in str(e), e
    else:
        raise AssertionError(f"should fail: {a}")


# parsing replies
assert agent.parse_call('Sure.\n```tool\nread path="a.txt" page=2\n```', names) == ("read", {"path": "a.txt", "page": "2"}, {})
assert agent.parse_call('read path="C:\\x\\y.txt"', names)[1] == {"path": "C:\\x\\y.txt"}  # fence dropped by the chat
call = agent.parse_call('```\nedit path="b.py"\n<<<OLD\nx = 1\nOLD>>>\n<<<NEW\nx = 2\nNEW>>>\n```', names)
assert call == ("edit", {"path": "b.py"}, {"OLD": "x = 1", "NEW": "x = 2"}), call
assert agent.parse_call("Read the docs first, then decide.", names) is None  # a final answer, not a call
# quotes inside command="...": kept exactly, not dropped or a parse failure
assert agent.parse_call('```tool\nbash command="npx concurrently "vite" "electron ." " timeout=30\n```', names) == (
    "powershell", {"command": 'npx concurrently "vite" "electron ." ', "timeout": "30"}, {})
assert agent.parse_call('bash command="echo "hi""', names)[1] == {"command": 'echo "hi"'}
assert agent.parse_call("The task is done. Here is the summary.", names) is None

# Malformed final-answer wrappers must still parse as a clean done call.
for _reply, _answer in (
    ("done\nAnswer without opener\nCONTENT>>>", "Answer without opener"),
    ("done <<<CONTENT\nSame-line opener answer\nCONTENT>>>", "Same-line opener answer"),
    ("```tool\ndone\n<<<CONTENT\nNo closing fence answer\nCONTENT>>>", "No closing fence answer"),
    ("~~~tool\ndone\n<<<CONTENT\nTilde fence answer\nCONTENT>>>\n~~~", "Tilde fence answer"),
):
    _call = agent.parse_call(_reply, names)
    assert _call == ("done", {}, {"CONTENT": _answer}), (_reply, _call)

assert agent.clean_answer("<<<CONTENT\nClean answer\nCONTENT>>>\n```") == "Clean answer"

# files
assert run("write", {"path": "sub/a.txt"}, {"CONTENT": "one\ntwo"}).startswith("Wrote sub")
assert run("append", {"path": "sub/a.txt"}, {"CONTENT": "three"}).startswith("Appended")
assert run("read", {"path": "sub/a.txt"}) == "    1\tone\n    2\ttwo\n    3\tthree"
(ws.root / "crlf.txt").write_bytes(b"alpha\r\nbeta\r\n")
run("edit", {"path": "crlf.txt"}, {"OLD": "beta", "NEW": "gamma"})
assert (ws.root / "crlf.txt").read_bytes() == b"alpha\r\ngamma\r\n"  # Windows line endings kept
assert run("edit", {"path": "crlf.txt"}, {"OLD": "beta", "NEW": "gamma"}) .startswith("Nothing changed: OLD isn't in crlf.txt, but NEW already is, once")
fails("isn't in the file", "edit", {"path": "crlf.txt"}, {"OLD": "zeta", "NEW": "x"})
(ws.root / "dup.txt").write_text("x\nx\n")
fails("appears 2 times", "edit", {"path": "dup.txt"}, {"OLD": "x", "NEW": "y"})
fails("outside the workspace", "read", {"path": "../../etc.txt"})
fails("outside the workspace", "write", {"path": "C:/Windows/evil.txt"}, {"CONTENT": "x"})
big = "\n".join(f"line {i} " + "y" * 60 for i in range(600))
(ws.root / "big.log").write_text(big)
first = agent.run(ws, state, "read", {"path": "big.log"}, {}, 5000, {})
assert first.startswith("[File page 1 of ") and 'To read on: read path="big.log" page=2' in first
last = agent.run(ws, state, "read", {"path": "big.log", "page": first.split(" of ")[1].split("]")[0]}, {}, 5000, {})
assert last.rstrip().endswith(": the last one.]"), last[-80:]  # so it carries on instead of waiting for more

# finding things
assert "sub/" in run("ls") and "crlf.txt" in run("ls")
assert run("glob", {"pattern": "**/*.txt"}).replace("\\", "/").splitlines() == ["crlf.txt", "dup.txt", "sub/a.txt"]
assert run("grep", {"pattern": "gam+a"}) == "crlf.txt:2: gamma"
fails("bad pattern", "grep", {"pattern": "("})

# commands and custom tools
assert run("bash", {"command": "Write-Output hello"}).splitlines() == ["Exit code 0", "hello"]
assert run("make_tool", {"name": "shout", "description": "say it loud"}, {"CONTENT": "Write-Output {words}.ToUpper()"}) == "shout"
fails("not an existing tool", "make_tool", {"name": "read"}, {"CONTENT": "x"})
custom = {"shout": {"description": "say it loud", "command": "Write-Output ({words}).ToUpper()"}}
assert run("shout", {"words": "it's ok; Remove-Item x"}, custom=custom).splitlines() == ["Exit code 0", "IT'S OK; REMOVE-ITEM X"]
fails("needs: words", "shout", {}, custom=custom)
assert "shout" in agent.protocol("t", ws.root, custom) and 'shout words="..."' in agent.protocol("t", ws.root, custom)

# notebooks and to-dos
(ws.root / "n.ipynb").write_text(json.dumps({"cells": [{"cell_type": "code", "source": ["1"], "metadata": {}}]}))
run("notebook_edit", {"path": "n.ipynb", "cell": "0"}, {"CONTENT": "print(2)"})
run("notebook_edit", {"path": "n.ipynb", "cell": "-1"}, {"CONTENT": "print(3)"})
assert [c["source"] for c in json.loads((ws.root / "n.ipynb").read_text())["cells"]] == [["print(2)"], ["print(3)"]]
assert run("todo", blocks={"CONTENT": "- [ ] a\n- [x] b"}) == "To-do list saved (2 items)." and state["todo"].endswith("b")
print("ok")

# desktop tool: key names -> the codes it sends (the actions themselves need a real desktop)
import ctypes
import desktop
# keys go by scan code (games drop keys without one), extended keys flagged, modifiers held round the key
_S, _E, _U = desktop.SCANCODE, desktop.EXTENDEDKEY, desktop.KEYUP
assert ctypes.sizeof(desktop.INPUT) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
assert desktop.key_inputs("ctrl+a") == [[(0x11, 0x1D, _S), (0x41, 0x1E, _S), (0x41, 0x1E, _S | _U), (0x11, 0x1D, _S | _U)]]
assert desktop.key_inputs("home") == [[(0x24, 0x47, _S | _E), (0x24, 0x47, _S | _E | _U)]]
assert desktop.key_inputs("shift+end") == [[(0x10, 0x2A, _S), (0x23, 0x4F, _S | _E), (0x23, 0x4F, _S | _E | _U), (0x10, 0x2A, _S | _U)]]
assert [c[0][:2] for c in desktop.key_inputs("left right up down")] == [(0x25, 0x4B), (0x27, 0x4D), (0x26, 0x48), (0x28, 0x50)]
assert all(c[0][2] == _S | _E for c in desktop.key_inputs("left right up down delete pageup"))
assert desktop.key_inputs("alt+f4")[0][1][:2] == (0x73, 0x3E) and desktop.key_inputs("enter")[0][0] == (0x0D, 0x1C, _S)
assert len(desktop.key_inputs("ctrl+a backspace")) == 2 and all(f & _S for c in desktop.key_inputs("ctrl+a backspace") for _, s, f in c if s)
# holds: every key of the chord down, a wait, then up in reverse; "w+shift" holds both; always let go
assert desktop.key_inputs("w+shift") == [[(0x57, 0x11, _S), (0x10, 0x2A, _S), (0x10, 0x2A, _S | _U), (0x57, 0x11, _S | _U)]]
_ev, _sk, _sm, _sh, _st = [], desktop._key_event, desktop._mouse_event, desktop._hold, desktop.time.sleep
desktop._key_event = lambda *e: (_ev.append(("key",) + e), True)[1]
desktop._mouse_event = lambda f, dx=0, dy=0: (_ev.append(("mouse", f, dx, dy)), True)[1]
desktop._hold = lambda secs: (_ev.append(("hold", secs)), True)[1]
desktop.time.sleep = lambda s: None
try:
    assert desktop._press("w+shift", hold=2) is True
    assert _ev == [("key", 0x57, 0x11, _S), ("key", 0x10, 0x2A, _S), ("hold", 2), ("key", 0x10, 0x2A, _S | _U), ("key", 0x57, 0x11, _S | _U)], _ev
    _ev.clear()  # Windows refuses the second key down: both are let go anyway, and it says so
    desktop._key_event = lambda *e: (_ev.append(("key",) + e), not (e[0] == 0x10 and not e[2] & _U))[1]
    try:
        desktop._press("w+shift", hold=2)
        raise AssertionError("a blocked key passed")
    except RuntimeError as _e:
        assert "blocked" in str(_e) and ("key", 0x57, 0x11, _S | _U) in _ev and ("key", 0x10, 0x2A, _S | _U) in _ev and not any(e[0] == "hold" for e in _ev), _ev
    _ev.clear()  # a mouse button held, then let go even when the hold itself fails
    desktop._hold = lambda secs: (_ for _ in ()).throw(KeyboardInterrupt())
    try:
        desktop._hold_button("left", 1)
    except KeyboardInterrupt:
        pass
    assert _ev == [("mouse", 0x2, 0, 0), ("mouse", 0x4, 0, 0)], _ev
    _ev.clear()  # relative motion in steps of at most 20 px, adding up exactly
    desktop._look(95, -30)
    assert all(e[1] == desktop.MOUSE_MOVE and abs(e[2]) <= 20 and abs(e[3]) <= 20 for e in _ev) and len(_ev) == 5 \
        and sum(e[2] for e in _ev) == 95 and sum(e[3] for e in _ev) == -30, _ev
    # drag: press at the start, a pause for the grab, steps of at most 20 px ending on the target, a pause, let go
    _smv = desktop._move_to
    desktop._move_to = lambda x, y: (_ev.append(("to", x, y)), True)[1]
    desktop._hold = lambda secs: (_ev.append(("hold", secs)), True)[1]
    try:
        _ev.clear()
        assert desktop._drag(100, 100, 165, 60) is True
        _to = [e[1:] for e in _ev if e[0] == "to"]
        assert _ev[0] == ("to", 100, 100) and _ev[1] == ("mouse", 0x2, 0, 0) and _ev[2] == ("hold", 0.15) \
            and _ev[-2] == ("hold", 0.1) and _ev[-1] == ("mouse", 0x4, 0, 0) and _to[-1] == (165, 60) \
            and all(max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= 20 for a, b in zip(_to, _to[1:])), _ev
        _ev.clear()  # the right button, and a longer grab
        desktop._drag(10, 10, 30, 10, "right", 0.5)
        assert _ev[1] == ("mouse", 0x8, 0, 0) and ("hold", 0.5) in _ev and _ev[-1] == ("mouse", 0x10, 0, 0), _ev
        _ev.clear()  # a failure mid-drag still lets go
        desktop._move_to = lambda x, y: (_ev.append(("to", x, y)), (_ for _ in ()).throw(OSError("gone")) if x > 10 else True)[1]
        try:
            desktop._drag(10, 10, 80, 10)
        except OSError:
            pass
        assert _ev[-1] == ("mouse", 0x4, 0, 0), _ev
        _ev.clear()  # the person moves the mouse during the grab: it lets go at once, without moving
        desktop._move_to, desktop._hold = (lambda x, y: (_ev.append(("to", x, y)), True)[1]), (lambda secs: False)
        assert desktop._drag(10, 10, 80, 10) is False and _ev == [("to", 10, 10), ("mouse", 0x2, 0, 0), ("mouse", 0x4, 0, 0)], _ev
    finally:
        desktop._move_to = _smv
finally:
    desktop._key_event, desktop._mouse_event, desktop._hold, desktop.time.sleep = _sk, _sm, _sh, _st
# a tap lasts 80 ms (apps that poll keys each tick miss shorter ones)
_slept, _sk2, _st2 = [], desktop._key_event, desktop.time.sleep
desktop._key_event, desktop.time.sleep = (lambda *e: True), (lambda s: _slept.append(s))
try:
    desktop._press("w")
finally:
    desktop._key_event, desktop.time.sleep = _sk2, _st2
assert desktop.TAP == 0.08 and _slept == [0.01, 0.08, 0.01], _slept  # key down, the tap, key up
# key text=: real key presses where no text field has the keyboard (keybinds fire), unicode text in a real field
assert desktop.char_chord("A") == desktop.key_inputs("shift+a")[0] and desktop.char_chord(" ") == desktop.key_inputs("space")[0]
assert desktop.char_chord("中") is None  # no key makes it: typed as text instead
_typed = []
class _TypeUia:
    def SendUnicodeChar(self, ch): _typed.append(("text", ch))
    def GetFocusedControl(self): return None
_saved_k = (desktop._press, desktop._watch, desktop._bare, desktop._check_target, desktop.time.sleep, desktop._flash_focus, desktop._focus_now)
desktop._press = lambda keys, hold=0: _typed.append(("keys", keys[0][len(keys[0]) // 2 - 1][0]))
desktop._watch, desktop._check_target, desktop.time.sleep = (lambda uia: None), (lambda uia, a: None), (lambda s: None)
desktop._flash_focus, desktop._focus_now = (lambda uia: None), (lambda uia: "here")
try:
    desktop._bare = lambda uia: True
    _r = desktop._do(_TypeUia(), {"action": "key", "text": "Hi 中"}, False)[0]
    assert _typed == [("keys", 0x48), ("keys", 0x49), ("keys", 0x20), ("text", "中")] and "as key presses" in _r, (_typed, _r)
    _typed.clear()
    desktop._bare = lambda uia: False
    _r = desktop._do(_TypeUia(), {"action": "type", "text": "Hi"}, False)[0]  # the old name still works
    assert _typed == [("text", "H"), ("text", "i")] and "as text" in _r, (_typed, _r)
finally:
    (desktop._press, desktop._watch, desktop._bare, desktop._check_target, desktop.time.sleep, desktop._flash_focus, desktop._focus_now) = _saved_k
assert "|type|" not in agent.TOOLS["desktop"][0] and 'text=\\"' not in agent.TOOLS["desktop"][1] and "text=" in agent.TOOLS["desktop"][1]
assert desktop.hold_secs({"hold": "2.5"}) == 2.5 and desktop.hold_secs({}) == 0 and "look" in desktop.ACTIONS and "look" not in desktop.LOOK
for _h in ("11", "-1", "x"):
    try:
        desktop.hold_secs({"hold": _h})
        raise AssertionError(_h)
    except RuntimeError:
        pass
for _bad in ("ctrl+nope", "hyper+a"):
    try:
        desktop.key_inputs(_bad)
        raise AssertionError(_bad)
    except RuntimeError:
        pass
# a bare window (a game): no visible change is reported, and what OCR reads round the click is shown
from PIL import Image as _KImg
_k1, _k2 = _KImg.new("RGB", (200, 40), "black"), _KImg.new("RGB", (200, 40), "black")
_k2.paste((255, 255, 255), (0, 0, 2, 12))  # a caret blink: not a change
assert not desktop._changed(_k1, _k2) and desktop._changed(_k1, _KImg.new("RGB", (200, 40), "white")) and desktop._changed(_k1, None)
# #40: the whole window is compared, shrunk: an overlay far from the last click counts; a caret blink doesn't; a static
# window does get the note
_w1 = _KImg.new("RGB", (1920, 1080), (90, 140, 60))
_w2 = _w1.copy()
_w2.paste((20, 20, 20), (0, 0, 520, 600))  # F3's debug text over the left side, nowhere near a click
_w3 = _w1.copy()
_w3.paste((255, 255, 255), (900, 500, 902, 530))  # a caret
assert desktop._changed(_w1, _w2) and not desktop._changed(_w1, _w3) and not desktop._changed(_w1, _w1.copy())
_saved_snap2 = desktop._snap
desktop._snap = lambda box: _w2
try:
    assert "didn't visibly change" not in desktop._watch_note((None, (0, 0, 1920, 1080), _w1), "key")
    desktop._snap = lambda box: _w1.copy()
    assert "didn't visibly change" in desktop._watch_note((None, (0, 0, 1920, 1080), _w1), "key")
finally:
    desktop._snap = _saved_snap2
# in a window with no text field, a short tap gets the hold= hint once a task
_saved_t = (desktop._press, desktop._watch, desktop._watch_note, desktop._check_target, desktop.time.sleep, desktop._flash_focus,
            desktop._focus_now, desktop._gone_note)
desktop._press, desktop._watch = (lambda keys, hold=0: True), (lambda uia: (None, (0, 0, 10, 10), None))
desktop._watch_note, desktop._check_target, desktop.time.sleep = (lambda *a, **k: ""), (lambda uia, a: None), (lambda s: None)
desktop._flash_focus, desktop._focus_now, desktop._gone_note = (lambda uia: None), (lambda uia: "here"), (lambda *a: "")
try:
    desktop.set_task("walk to the tree")
    _r1 = desktop._do(None, {"action": "key", "keys": "w"}, False)[0]
    _r2 = desktop._do(None, {"action": "key", "keys": "w"}, False)[0]
    _r3 = desktop._do(None, {"action": "key", "keys": "w", "hold": 2}, False)[0]
finally:
    (desktop._press, desktop._watch, desktop._watch_note, desktop._check_target, desktop.time.sleep, desktop._flash_focus,
     desktop._focus_now, desktop._gone_note) = _saved_t
    desktop.set_task("")
assert desktop.HOLD_HINT in _r1 and "press it with hold=<seconds>" in _r1 and "walk" not in _r1 and "hold=" not in _r2 and _r3.startswith("Held w for 2 s."), (_r1, _r2, _r3)
_saved_snap, _saved_ob = desktop._snap, desktop._ocr_boxes
desktop._snap, desktop._ocr_boxes = (lambda box: _k1), (lambda img: [("NewThe Great", (0, 0, 1, 1))])
try:
    _n = desktop._watch_note(((0, 0, 200, 40), (0, 0, 200, 40), _k1), "key")
    assert "didn't visibly change" in _n and 'Field reads "NewThe Great" by OCR (not certain' in _n, _n
    _n = desktop._watch_note(((0, 0, 200, 40), (0, 0, 200, 40), _k1), "typing", "The Great Adventure")
    assert "differs from what you typed" in _n and 'picture mode="ascii" x1=0 y1=0 x2=200 y2=40' in _n, _n
    desktop._ocr_boxes = lambda img: [("World Name", (0, 0, 1, 1)), ("rountainhead_", (0, 0, 1, 1))]
    _n = desktop._watch_note(((0, 0, 200, 40), (0, 0, 200, 40), _k1), "typing", "Fountainhead")
    assert 'Field now reads "rountainhead" by OCR, which matches what you typed' in _n and "differs" not in _n, _n
    assert desktop._watch_note((None, (0, 0, 200, 40), _k1)) == " The window didn't visibly change: the key may have been ignored."
    assert desktop._watch_note(None) == ""
finally:
    desktop._snap, desktop._ocr_boxes = _saved_snap, _saved_ob
assert desktop._ocr_matches("rountainhead", "Fountainhead") and desktop._ocr_matches("FOUNTAINHEAD", "fountainhead")
assert not desktop._ocr_matches("NewThe Great The Adventure World", "The Great Adventure")
assert not desktop._ocr_matches("NewThe Great", "The Great Adventure") and not desktop._ocr_matches("Fountain", "Fountainhead")
# typed into a field that wasn't empty: what was typed is in it, with other text (live: "The " at home of "Fountainhead")
assert desktop._ocr_contains("The Fountainh", "The ") and desktop._ocr_contains("NewThe Great Adventure World", "The Great Adventure")
assert not desktop._ocr_contains("NewThe Great The Adventure World", "The Great Adventure") and not desktop._ocr_contains("Fountainhead", "Fountainhead")
_saved_snap, _saved_ob = desktop._snap, desktop._ocr_boxes
desktop._snap, desktop._ocr_boxes = (lambda box: _k1), (lambda img: [("The Fountainh", (0, 0, 1, 1))])
try:
    assert "what you typed is in it, with other text too" in desktop._watch_note(((0, 0, 200, 40), (0, 0, 200, 40), _k1), "typing", "The ")
finally:
    desktop._snap, desktop._ocr_boxes = _saved_snap, _saved_ob
assert all(desktop._uncaret("Fountainhead" + c) == "Fountainhead" for c in ("_", " |", "—", " -", "▏", "_ "))
assert "desktop" in agent.TOOLS and "read" in desktop.LOOK and "click" not in desktop.LOOK
# a minimized window says how to bring it back, so a minimized app isn't read as out of reach
from types import SimpleNamespace as _WNS
_sw, _su = desktop._windows, desktop.user32
desktop._windows = lambda uia: [_WNS(Name="Minecraft 1.21.1", NativeWindowHandle=1, BoundingRectangle=None),
                                _WNS(Name="Notepad", NativeWindowHandle=2, BoundingRectangle=None)]
desktop.user32 = _WNS(IsIconic=lambda h: h == 1, IsWindowVisible=lambda h: 1)
try:
    _wl = desktop._do(None, {"action": "windows"}, False)[0]
finally:
    desktop._windows, desktop.user32 = _sw, _su
assert _wl == 'Minecraft 1.21.1 (minimized: focus window="Minecraft 1.21.1" restores it)\nNotepad', _wl
print("desktop ok")
# desktop OCR: symbol noise isn't text; a screen of mostly noise counts as unreadable
assert desktop._junk("§¤ ¦ ¶") and desktop._junk("~|") and desktop._junk("a.")
assert not desktop._junk("Save changes") and desktop._messy([]) and not desktop._messy([("File", 0, 0), ("Edit", 0, 0)])
assert "screenshot" in desktop.LOOK
# OCR mode (Jitter's, 11-11): ocr is a look action; screenshot mode asks first and needs confirm="B"
assert "ocr" in desktop.ACTIONS and "ocr" in desktop.LOOK and "ocr" in agent.TOOLS["desktop"][0]
assert desktop._do(None, {"action": "screenshot"}, True) == (desktop.SCREENSHOT_GATE, [])
assert desktop._do(None, {"action": "screenshot", "confirm": "a"}, True)[0] == desktop.SCREENSHOT_GATE
assert desktop._premium({"confirm": " b "}) and not desktop._premium({})
assert 'confirm="B"' in agent.TOOLS["desktop"][1] and "ocr: every piece of text" in agent.TOOLS["desktop"][1]
sec = desktop._section("Notepad", [("button", "Save", (10, 10, 60, 30))], [("Save", (12, 12, 50, 28)), ("Hello there", (0, 40, 90, 55))])
assert sec == ["== Notepad", "[button] Save  [10,10,60,30]", "Hello there  [0,40,90,55]"], sec  # a button's own text isn't listed twice
print("ocr mode ok")
print("ocr helpers ok")
_h = agent.run(agent.Workspace("."), {}, "help", {}, {}, 1500, {})
assert agent.parse_call("/help", set(agent.TOOLS))[0] == "help" and "read path=" in _h and "page=2" in _h, _h
import desktop
assert {"drag", "move", "scroll", "scan", "wait", "wait_for_change", "human", "routes", "save_route", "run", "done"} <= set(desktop.ACTIONS)
assert "scan" not in desktop.LOOK and "wait" in desktop.LOOK  # actions on the desktop need the user's OK, looking doesn't
for _r in ('```tool id="m7q2vd"\nbash command="ls"\n```', 'tool id="s4k8vn"\nread path="docs/X.md"'):  # ChatGPT's own label on a tool block
    assert agent.parse_call(_r, set(agent.TOOLS))[0] in ("powershell", "read") and agent.looks_like_call(_r), _r
_text, _calls = agent.split_reply('Reading both files now.\n```tool\nread path="a"\n```\nand then\n```tool id="x1"\nls path="."\n```\nDone talking.', set(agent.TOOLS))
assert [c[0] for c in _calls] == ["read", "ls"] and _text.startswith("Reading both files now.") and "Done talking." in _text, (_text, _calls)
assert agent.split_reply("Just an answer, with `code` and no tool.", set(agent.TOOLS)) == ("Just an answer, with `code` and no tool.", [])

# a ``` inside an edit's text must not end the tool block early
_t, _c = agent.split_reply('```tool\nedit path="a"\n<<<OLD\nx = "```"\nOLD>>>\n<<<NEW\ny\nNEW>>>\n```\nafter', set(agent.TOOLS))
assert _c == [("edit", {"path": "a"}, {"OLD": 'x = "```"', "NEW": "y"})] and _t == "after", (_t, _c)
print("fence ok")

# an OLD that is off only in indentation still edits, re-indented; a far-off OLD gets a hint
_src = "def f():\n    if x:\n        return 1\n    return 2\n"
assert agent._loose_replace(_src, "if x:\n    return 1", "if y:\n    return 3") == "def f():\n    if y:\n        return 3\n    return 2\n"
assert agent._loose_replace(_src, "if z:", "q") is None
assert "Closest line is 2" in agent._nearest(_src, "if  x :") and "Copy OLD" in agent._nearest(_src, "if  x :")
print("loose edit ok")

# the fountainhead tool: listed for the AI, and it says plainly when no copy answers on a port
assert "fountainhead" in agent.TOOLS
try:
    agent._fountainhead({"action": "send", "port": "51990"}, {"CONTENT": "hi"})
    raise AssertionError("sent to a port where nothing runs")
except agent.ToolError as e:
    assert "no Fountainhead answers on port 51990" in str(e), e
# it never starts a chat in the person's list: chat="new" is refused, and no chat given means that copy's current chat
try:
    agent._fountainhead({"action": "send", "chat": "new"}, {"CONTENT": "hi"})
    raise AssertionError('sent with chat="new"')
except agent.ToolError as e:
    assert "never starts chats" in str(e), e
_fh_sent, _real_http = [], agent._http
agent._http = lambda url, body=None, timeout=0: (_fh_sent.append(body), {"history": 0} if body is None else {"id": 7})[1]
try:
    agent._fountainhead({"action": "send"}, {"CONTENT": "hi"})
    agent._fountainhead({"action": "send", "chat": "https://chatgpt.com/c/abc"}, {"CONTENT": "hi"})
finally:
    agent._http = _real_http
assert [b for b in _fh_sent if b] == [{"prompt": "hi"}, {"prompt": "hi", "chat": "https://chatgpt.com/c/abc"}], _fh_sent
assert 'chat="new"' not in agent.TOOLS["fountainhead"][0] and '"new"' not in agent.TOOLS["fountainhead"][1]
print("fountainhead tool ok")
_f = "`" * 3  # marker variants the chat sites produce: spaces, lower case, either closing order
assert agent.parse_call(_f + 'tool\nedit path="a.py"\n<<< old\nx = 1\nOLD >>>\n<<<NEW\nx = 2\n>>>NEW\n' + _f,
                        set(agent.TOOLS)) == ("edit", {"path": "a.py"}, {"OLD": "x = 1", "NEW": "x = 2"})
assert agent._pages("abc", 3, 1000, "read").startswith("[End of file")
# 11-20 (deployment NOTES 11/20/40/49): "<<<CONTENT" must never reach the file: a blank line or invisible
# before the opener, a doubled opener, content="<<<CONTENT", or two writes in one fence
for _shape in ('write path="a.html"\n\n<<<CONTENT\n<p>hi</p>\nCONTENT>>>', 'write path="a.html"\n<<<CONTENT\n<<<CONTENT\n<p>hi</p>\nCONTENT>>>',
               'write path="a.html"\n\u00a0<<<CONTENT\n<p>hi</p>\nCONTENT>>>', 'write path="a.html"\n\u200b<<<CONTENT\n<p>hi</p>\nCONTENT>>>',
               'write path="a.html" content="<<<CONTENT"\n<p>hi</p>\nCONTENT>>>'):
    assert agent._parse(_shape, set(agent.TOOLS))[2] == {"CONTENT": "<p>hi</p>"}, _shape
_, _two = agent.split_reply('```tool\nwrite path="a.html"\n<<<CONTENT\n<p>hi</p>\nCONTENT>>>\nwrite path="b.css"\n<<<CONTENT\np{}\nCONTENT>>>\n```', set(agent.TOOLS))
assert [(c[1]["path"], c[2]["CONTENT"]) for c in _two] == [("a.html", "<p>hi</p>"), ("b.css", "p{}")], _two
assert "\u00a0" in agent._parse('write path="a.txt"\n<<<CONTENT\nsee \u00a0x\nCONTENT>>>', set(agent.TOOLS))[2]["CONTENT"]
print("marker variants ok")
_r = Path(r"C:\Users\jaide\Downloads\Fountainhead")  # changes outside the workspace are refused, reads are not
assert agent.outside_changes(r"Remove-Item C:\Windows\x -Recurse", [_r]) == r"C:\Windows\x"
assert agent.outside_changes(r"Get-ChildItem C:\Windows", [_r]) is None
assert agent.outside_changes(r"C:\Python\python.exe t.py > out.txt", [_r]) is None
assert agent.outside_changes(r"echo hi > C:\temp\x.txt", [_r]) == r"C:\temp\x.txt"
print("outside changes ok")

# edit markers as the AIs misuse them (log #339, #341, #342): still one clear edit, or several, or none
P = lambda body: agent._parse('edit path="m.py"\n' + body, names)[2]
assert P("<<<OLD\na = 1\n<<<NEW\na = 2\n<<<END") == {"OLD": "a = 1", "NEW": "a = 2"}
assert P("<<<OLD\na = 1\n<<<NEW\na = 2\nOLD>>>") == {"OLD": "a = 1", "NEW": "a = 2"}
assert P("<<<CONTENT\n<<<OLD\na = 1\nOLD>>>\n<<<NEW\na = 2\nNEW>>>\nCONTENT>>>") == {"OLD": "a = 1", "NEW": "a = 2"}
assert P("<<<OLD\na = 1\n<<<NEW\na = 2") == {}  # a NEW that never ends may be cut short: not guessed
two = P("<<<OLD\na = 1\n<<<NEW\na = 2\nOLD>>>\n<<<OLD\nb = 1\n<<<NEW\nb = 2\nNEW>>>")
Path(ws.root, "m.py").write_text("a = 1\nb = 1\n")
assert run("edit", {"path": "m.py"}, two).startswith("Edited m.py (2 changes).")
assert Path(ws.root, "m.py").read_text() == "a = 2\nb = 2\n"
assert "doesn't compile" in run("edit", {"path": "m.py"}, {"OLD": "b = 2", "NEW": "b = ("})
print("loose edits ok")

# write/append/powershell bodies with no <<<CONTENT markers: the body is the content
assert agent.parse_call('```tool\nwrite path="a.txt"\nhello\nworld\n```', names) == ("write", {"path": "a.txt"}, {"CONTENT": "hello\nworld"})
assert agent.parse_call('```tool\npowershell\nGet-ChildItem\n```', names) == ("powershell", {}, {"CONTENT": "Get-ChildItem"})
# undefined names after a .py write (#183's live_jobs)
assert "undefined names: live_jobs" in run("write", {"path": "u.py"}, {"CONTENT": "def f():\n    return live_jobs\n"})
assert "Warning" not in run("write", {"path": "u.py"}, {"CONTENT": "x = 1\n"})
# regex text in a -replace is not an outside path
for rx in ("\\n", "\\[([^\\]]*", "\\node_modules\\"):
    assert agent.outside_changes(f"(Get-Content ui.html -Raw) -replace '{rx}', 'x' | Set-Content ui.html", [_r]) is None, rx
print("bodies, names, regex ok")

# forms from the Claudeswap deployment (log 11-02, 11-03)
E = lambda body, first='edit path="m.py"': agent._parse(first + "\n" + body, names)[2]
want = {"OLD": "a = 1", "NEW": "a = 2"}
assert E("<<<OLD\na = 1\n<<<OLD\n<<<NEW\na = 2\nNEW>>>") == want, E("<<<OLD\na = 1\n<<<OLD\n<<<NEW\na = 2\nNEW>>>")
assert E("<<<OLD\na = 1\nOLD>>>\n<<<NEW\na = 2\n<<<NEW") == want
assert E('old="a = 1"\nnew="a = 2"') == want
assert E('old="a\\n  b \\"q\\""\nnew="c"') == {"OLD": 'a\n  b "q"', "NEW": "c"}
assert E("<<<CONTENT\na = 1\nCONTENT>>>\n<<<CONTENT\na = 2\nCONTENT>>>") == want
assert E("a = 1\nCONTENT>>>\nnew=<<<CONTENT\na = 2\nCONTENT>>>", 'edit path="m.py" old=<<<CONTENT') == want
assert agent._parse('edit path="m.py" old="a = 1" new="a = 2"', names)[1:] == ({"path": "m.py"}, want)
assert agent._parse('powershell command="<<<CONTENT"\nGet-Date\nCONTENT>>>', names)[1:] == ({}, {"CONTENT": "Get-Date"})
_, calls = agent.split_reply('Next the picker.```tool\nread path="a"\n```', names)  # the fence after a sentence
assert calls and calls[0][:2] == ("read", {"path": "a"}), calls
_, calls = agent.split_reply('text.```tool id="x1"\nread path="a"\n```', names)
assert calls and calls[0][0] == "read", calls
# 11-28 #744: one call per line in one fence: every line runs, in order (only the click ran; the keys were dropped)
_, calls = agent.split_reply('```tool\ndesktop action="click" window="M" x=1 y=2\ndesktop action="key" window="M" keys="ctrl+a"\n'
                             'desktop action="paste" window="M" text="Fountainhead"\ndesktop action="ocr" window="M"\n```', names)
assert [c[1]["action"] for c in calls] == ["click", "key", "paste", "ocr"], calls
assert calls[2][1]["text"] == "Fountainhead", calls
_, calls = agent.split_reply('```tool\ndesktop action="key" keys="t"\ndesktop action="paste"\n<<<CONTENT\n/tick rate 7\nCONTENT>>>\n'
                             'desktop action="key" keys="enter"\n```', names)
assert [c[1]["action"] for c in calls] == ["key", "paste", "key"] and calls[1][2] == {"CONTENT": "/tick rate 7"}, calls
_, calls = agent.split_reply('```tool\ndesktop action="paste"\n<<<CONTENT\nread path="x"\nCONTENT>>>\n```', names)
assert len(calls) == 1 and calls[0][2] == {"CONTENT": 'read path="x"'}, calls  # a call-like line inside a block is text
_, calls = agent.split_reply('```tool\ndesktop\nkey window="M - Singleplayer" keys="t"\n```', names)  # 11-28 #744
assert calls and calls[0][1] == {"action": "key", "window": "M - Singleplayer", "keys": "t"}, calls
_, calls = agent.split_reply('```tool\nwrite path="a.txt"\nread path="x"\n```', names)
assert len(calls) == 1 and calls[0][0] == "write", calls  # unmarked file text stays the file's
assert "edit path=" in agent.resend_hint('```tool\nedit path="a" oops\n```')
_h = agent.resend_hint("?")  # bug 2: no tool named: its form, never command="<<<CONTENT"
assert "```tool" in _h and "command=" not in _h and "<<<CONTENT" not in _h, _h
assert "<<<OLD" in agent.resend_hint('tool id="x"\nedit path="a" oops')  # the label with no fence names its tool too
_h = agent.resend_hint('```tool\npowershell command="echo "a""\n```')
assert 'command="COMMAND"' in _h and "<<<CONTENT\nthe command\nCONTENT>>>" in _h, _h
print("deployment edit forms ok")

# FIX-CHATGPT 28: a missed OLD shows the real lines, a duplicate names them
Path(ws.root, "near.txt").write_text("one\ntwo\nvalue = compute(a, b)\nfour\nfive\n")
try:
    run("edit", {"path": "near.txt"}, {"OLD": "value = compute(a,  c)", "NEW": "x"})
    raise AssertionError("should have failed")
except agent.ToolError as e:
    assert "3: value = compute(a, b)" in str(e) and "2: two" in str(e) and "Copy OLD" in str(e), e
Path(ws.root, "dupl.txt").write_text("x\ny\nx\n")
fails("lines 1, 3", "edit", {"path": "dupl.txt"}, {"OLD": "x", "NEW": "z"})
# 30: a backslash and an n stay exactly that, from the reply to the file
Path(ws.root, "esc.py").write_text("a = 1\n")
_, _c = agent.split_reply('```tool\nedit path="esc.py"\n<<<OLD\na = 1\nOLD>>>\n<<<NEW\na = "\\n\\n"\nNEW>>>\n```', names)
run("edit", _c[0][1], _c[0][2])
assert Path(ws.root, "esc.py").read_text() == 'a = "\\n\\n"\n', Path(ws.root, "esc.py").read_text()
# 31: a tool that doesn't exist is named; a custom tool isn't told it's missing
_h = agent.resend_hint('```tool\npython x\n```')
assert "no python tool" in _h and "powershell" in _h, _h
assert "no mine tool" not in agent.resend_hint('```tool\nmine "\n```', {"mine": {}})
print("edit errors, escapes, missing tool ok")


# bug 10: one stray CRLF must never rewrite a file; every line keeps its own ending
_stray = b"".join(b"line %d\n" % n for n in range(5526)).replace(b"line 2000\n", b"line 2000\r\n")
_f = Path(ws.root, "stray.txt")
_f.write_bytes(_stray)
run("edit", {"path": "stray.txt"}, {"OLD": "line 3000", "NEW": "line three thousand"})
_want = _stray.replace(b"line 3000\n", b"line three thousand\n")
assert _f.read_bytes() == _want, "one edit changed other lines"
assert _f.read_bytes().count(b"\r\n") == 1
run("edit", {"path": "stray.txt"}, {"OLD": "line 2000", "NEW": "line two thousand"})  # the changed line keeps its own ending
assert b"line two thousand\r\n" in _f.read_bytes() and _f.read_bytes().count(b"\r\n") == 1
run("append", {"path": "stray.txt"}, {"CONTENT": "added"})
assert _f.read_bytes().count(b"\r\n") == 1 and _f.read_bytes().endswith(b"\nadded")
_f.write_bytes(b"a\r\nb\r\nc\r\n")  # a CRLF file stays CRLF, new lines too
run("edit", {"path": "stray.txt"}, {"OLD": "b", "NEW": "b1\nb2\nb3"})
assert _f.read_bytes() == b"a\r\nb1\r\nb2\r\nb3\r\nc\r\n", _f.read_bytes()
run("edit", {"path": "stray.txt"}, {"OLD": "b2\nb3\n", "NEW": ""})
assert _f.read_bytes() == b"a\r\nb1\r\nc\r\n", _f.read_bytes()
_f.write_bytes(b"one\r\ntwo\nthree\r\nfour\nfive")  # mixed, no last line ending: two edits at once touch only those
run("edit", {"path": "stray.txt"}, {"EDITS": [("one", "ONE"), ("four", "FOUR")]})
assert _f.read_bytes() == b"ONE\r\ntwo\nthree\r\nFOUR\nfive", _f.read_bytes()
_f.write_bytes(b"keep\r\nold\r\n")  # write over a CRLF file: what's the same stays, the new lines follow it
run("write", {"path": "stray.txt"}, {"CONTENT": "keep\nnew\n"})
assert _f.read_bytes() == b"keep\r\nnew\r\n", _f.read_bytes()
_f.write_bytes(b"lf\nonly\n")
run("edit", {"path": "stray.txt"}, {"OLD": "only", "NEW": "still lf"})
assert _f.read_bytes() == b"lf\nstill lf\n"
_f.write_bytes(b"\xef\xbb\xbfbom\r\nfile\r\n")  # its encoding stays too
run("edit", {"path": "stray.txt"}, {"OLD": "file", "NEW": "text"})
assert _f.read_bytes() == b"\xef\xbb\xbfbom\r\ntext\r\n", _f.read_bytes()
_f.write_bytes("wide\r\nfile\r\n".encode("utf-16"))
_bom = _f.read_bytes()[:2]
run("edit", {"path": "stray.txt"}, {"OLD": "file", "NEW": "text"})
assert _f.read_bytes() == _bom + "wide\r\ntext\r\n".encode("utf-16-le" if _bom == b"\xff\xfe" else "utf-16-be"), _f.read_bytes()
_f.write_bytes("caf\xe9\n".encode("cp1252"))
run("edit", {"path": "stray.txt"}, {"OLD": "caf\xe9", "NEW": "caf\xe9 au lait"})
assert _f.read_bytes() == "caf\xe9 au lait\n".encode("cp1252"), _f.read_bytes()
run("edit", {"path": "stray.txt"}, {"OLD": "lait", "NEW": "漢字"})  # can't hold this: UTF-8, nothing lost
assert _f.read_text("utf-8") == "caf\xe9 au 漢字\n"
try:  # the edit error shows the form, with no CONTENT block in it
    run("edit", {"path": "stray.txt"}, {"CONTENT": "x"})
    raise AssertionError("should have failed")
except agent.ToolError as e:
    assert "<<<OLD" in str(e) and "<<<NEW" in str(e) and "got: CONTENT" in str(e), e
print("line endings and encodings kept")

# design audit 52: JavaScript and JSON are checked after a change, not only Python
_d = Path(tempfile.mkdtemp())
(_d / "bad.json").write_text('{"a": 1,}', "utf-8")
(_d / "ok.js").write_text("const a = 1;\n", "utf-8")
(_d / "bad.js").write_text("function a( {\n", "utf-8")
assert "isn't valid JSON" in agent._syntax_note(_d / "bad.json")
assert agent._syntax_note(_d / "ok.js") == ""
assert agent.shutil.which("node") is None or "doesn't parse now" in agent._syntax_note(_d / "bad.js")
print("js and json checked")

# design audit 21: an unchanged file read twice comes back as one line; a change or again="yes" reads it in full
run("write", {"path": "twice.txt"}, {"CONTENT": "one\ntwo\n"})
assert "two" in run("read", {"path": "twice.txt"})
assert run("read", {"path": "twice.txt"}).startswith("Unchanged since you read it")
assert "two" in run("read", {"path": "twice.txt", "again": "yes"})
run("edit", {"path": "twice.txt"}, {"OLD": "two", "NEW": "three"})
assert "three" in run("read", {"path": "twice.txt"})
print("unchanged reads are short")

# design audit 49: a task's file changes can be undone
_u = Path(tempfile.mkdtemp())
state["undo"] = str(_u / "77")
(Path(ws.root) / "keep.txt").write_text("original\n", "utf-8")
run("edit", {"path": "keep.txt"}, {"OLD": "original", "NEW": "changed"})
run("edit", {"path": "keep.txt"}, {"OLD": "changed", "NEW": "changed twice"})
run("write", {"path": "made.txt"}, {"CONTENT": "new file"})
done = agent.undo(_u / "77")
assert (Path(ws.root) / "keep.txt").read_text("utf-8") == "original\n", done
assert not (Path(ws.root) / "made.txt").exists() and len(done) == 2, done
assert agent.undo(_u / "77") == []  # once only
state.pop("undo")
print("undo ok")

# S1 (11-12): element= never guesses between equal matches, never hits a title-bar button; windows that close are named
import desktop
from types import SimpleNamespace as _NS


def _ctl(name, x, y, kind="ButtonControl", parent="PaneControl", w=40, h=30):
    r = _NS(left=x - w // 2, top=y - h // 2, right=x + w // 2, bottom=y + h // 2, width=lambda: w, height=lambda: h,
            xcenter=lambda: x, ycenter=lambda: y)
    return _NS(Name=name, ControlTypeName=kind, BoundingRectangle=r, GetParentControl=lambda: _NS(ControlTypeName=parent))


_win = _NS(left=0, top=0, right=3200, bottom=1800)
_frame_close, _tab_close, _tab_close2 = _ctl("Close", 3154, 20), _ctl("Close", 400, 20 + 60), _ctl("Close", 700, 20 + 60)
try:
    desktop._pick([_frame_close, _tab_close, _tab_close2], "close", _win)
    raise AssertionError("guessed between equal matches")
except RuntimeError as e:
    assert "2 controls match" in str(e) and "@(400," in str(e) and "@(3154," not in str(e), e
try:
    desktop._pick([_frame_close], "close", _win)
    raise AssertionError("clicked a title-bar button")
except RuntimeError as e:
    assert "close_window" in str(e), e
assert desktop._pick([_ctl("Close", 50, 50, parent="TitleBarControl"), _tab_close], "close", _win) is _tab_close
assert desktop._pick([_ctl("Save as", 300, 300), _ctl("Save", 500, 300)], "save", _win).Name == "Save"  # exact wins
_same = [_ctl("Docs", 300, 300, "ListItemControl"), _ctl("Docs", 301, 301, "HyperlinkControl")]
assert desktop._pick(_same, "docs", _win) in _same  # one place, two wrappers: not ambiguous
assert "CLOSED after this click" in desktop._gone_note(0x7FFFFFF0, "Untitled - Google Chrome", "click")
assert desktop._gone_note(0, "x", "click") == ""
assert "close_window" in desktop.ACTIONS and "close_window" not in desktop.LOOK
print("safe clicks ok")

# S2 (11-12): a control's own inner text is the same spot; keys only go into the field that was clicked; near titles
_outer, _inner = _ctl("Blank presentation", 861, 464, "ListItemControl", w=300, h=200), _ctl("Blank presentation", 832, 534, "TextControl", w=200, h=30)
assert desktop._pick([_outer, _inner], "blank presentation", _win) is _outer


class _FakeUia:
    def GetFocusedControl(self):
        return _ctl("Document", 900, 900, "DocumentControl", w=600, h=400)


desktop._blind.update(key="", field=(208, 206, 'Edit "Rename"'))
_saved, desktop._focus_now = desktop._focus_now, lambda uia: '"Slides", in Document'
try:
    desktop._check_target(_FakeUia(), {"action": "key", "keys": "ctrl+a"})
    raise AssertionError("typed into the wrong control")
except RuntimeError as e:
    assert "you clicked Edit \"Rename\"" in str(e) and "Document" in str(e), e
finally:
    desktop._focus_now = _saved
desktop._blind.update(field=(900, 900, 'Document'))
desktop._check_target(_FakeUia(), {"action": "type", "text": "x"})  # the clicked field has the keyboard: allowed
desktop._blind.update(field=None)
_saved_w = desktop._windows
desktop._windows = lambda uia: [_NS(Name="Untitled presentation - Google Slides - Google Chrome"), _NS(Name="Inbox - Outlook")]
try:
    desktop._find_window(None, "Untitled presentation - Google Slides - Chrome")
    raise AssertionError("found a window that isn't there")
except RuntimeError as e:
    assert 'Closest: "Untitled presentation - Google Slides - Google Chrome"' in str(e) and "Outlook" not in str(e), e
finally:
    desktop._windows = _saved_w
print("S2 ok")

# S2b: an x= y= click on a field arms the guard too (the Slides Rename case), and a click elsewhere doesn't
class _PointUia(_FakeUia):
    def __init__(self, kind):
        self.kind = kind

    def ControlFromPoint(self, x, y):
        return _ctl("Rename", x, y, self.kind)


desktop._arm_field(_PointUia("EditControl"), 220, 210, "(220,210)")
desktop._focus_now = lambda uia: '"Slides", in Document'
try:
    desktop._check_target(_FakeUia(), {"action": "type", "text": "April 2"})
    raise AssertionError("typed after an x,y field click lost focus")
except RuntimeError as e:
    assert "you clicked (220,210)" in str(e), e
finally:
    desktop._focus_now = _saved
desktop._arm_field(_PointUia("ButtonControl"), 220, 210, "(220,210)")
assert desktop._blind["field"] is None
print("S2b ok")

# S3: the field is remembered by the control itself: it can shrink after typing and still be the one with the keyboard
class _IdUia:
    def __init__(self, rid, x, y):
        self.c = _ctl("Rename", x, y, "EditControl", w=60, h=20)
        self.c.GetRuntimeId = lambda: [42, rid]
    def ControlFromPoint(self, x, y):
        return self.c
    def GetFocusedControl(self):
        return self.c


desktop._arm_field(_IdUia(7, 222, 206), 222, 206, "(222,206)")
desktop._check_target(_IdUia(7, 150, 206), {"action": "key", "keys": "enter"})  # shrank: the point is outside, same field
desktop._arm_field(_IdUia(7, 222, 206), 222, 206, "(222,206)")
desktop._focus_now = lambda uia: '"Slides", in Edit "Search"'
try:
    desktop._check_target(_IdUia(8, 222, 206), {"action": "key", "keys": "enter"})  # another field at the same spot
    raise AssertionError("keys went to another field")
except RuntimeError as e:
    assert "you clicked (222,206)" in str(e), e
finally:
    desktop._focus_now = _saved
print("S3 ok")

# 2.1.88 Sheets test: paste puts the user's clipboard back; a raw ctrl+v never pastes theirs; COM errors in words;
# a failed command shows its first error line; a one-line here-string with \n written out is refused
class _ClipUia:
    def __init__(self):
        self.clip, self.sent, self.fmts = "The Happiest Place on Earth", [], {13: "CF_UNICODETEXT"}
    def GetClipboardFormats(self): return self.fmts
    def GetClipboardText(self): return self.clip
    def GetClipboardBitmap(self): return None
    def SetClipboardText(self, t): self.clip = t; return True
    def SendKeys(self, k, waitTime=0): self.sent.append((k, self.clip))


_cu = _ClipUia()
_saved_press, desktop._press = desktop._press, (lambda k: _cu.SendKeys(k))  # the paste key goes by scan code too
desktop._paste(_cu, "H\t\tHe\nLi\tBe")
assert _cu.sent == [("ctrl+v","H\t\tHe\nLi\tBe")] and _cu.clip == "The Happiest Place on Earth", (_cu.sent, _cu.clip)
_cu.fmts = {15: "CF_HDROP"}
try:
    desktop._paste(_cu, "x")
    raise AssertionError("pasted over copied files")
except RuntimeError as e:
    assert "copied files" in str(e)
desktop._press = _saved_press
assert desktop.PASTE_KEYS.search("ctrl+v") and desktop.PASTE_KEYS.search("ctrl+a shift+insert") and not desktop.PASTE_KEYS.search("ctrl+c")
assert "timed out" in desktop._com_words(Exception(-2146233083, None, (None, None, None, 0, None)))
assert "paste" in desktop.ACTIONS and "paste" not in desktop.LOOK
_fail = run("powershell", {"command": "Write-Error 'boom here'; exit 3"})
assert _fail.startswith("Exit code 3: ") and "boom here" in _fail.splitlines()[0], _fail[:200]
try:
    run("powershell", {"command": r"$t = @'\nH\tHe\n'@; $t"})
    raise AssertionError("ran a one-line here-string")
except agent.ToolError as e:
    assert "<<<CONTENT" in str(e)
print("paste ok")
desktop._blind.update(key="", field=None)
try:
    desktop._do(None, {"action": "type", "text": "hello\nworld"}, False)
    raise AssertionError("typed a line break")
except RuntimeError as e:
    assert "paste" in str(e), e
print("type one line ok")

# 2.1.90: a "make a new..." task is told once per window not to reuse an open document; paste text= decodes \t \n
desktop.set_task("Create a periodic table in Google Sheets")
assert "create a new one" in desktop._new_note(111) and desktop._new_note(111) == ""
desktop.set_task("Read the sheet that is open")
assert desktop._new_note(111) == ""
_cu = _ClipUia()
desktop._blind.update(key="", field=None)
_saved_paste, _saved_flash, _saved_fn = desktop._paste, desktop._flash_focus, desktop._focus_now
_got = []
desktop._paste, desktop._flash_focus, desktop._focus_now = lambda uia, t: _got.append(t), lambda uia: None, lambda uia: "x"
try:
    desktop._do(None, {"action": "paste", "text": r"H\t\tHe\nLi\tBe\n", "_attr": True}, False)
finally:
    desktop._paste, desktop._flash_focus, desktop._focus_now = _saved_paste, _saved_flash, _saved_fn
assert _got == ["H\t\tHe\nLi\tBe"], _got
print("new doc + paste escapes ok")

# ascii: a region as text art, one character per color, sized to the budget; colors only when asked
from PIL import Image as _Img
_pic = _Img.new("RGB", (400, 200), "white")
_pic.paste((200, 0, 0), (0, 0, 200, 200))  # left half red, right half white
_art, _cols, _cw, _ch = desktop.text_art(_pic, 3000)
assert len({len(r) for r in _art}) == 1 and sum(len(r) + 1 for r in _art) <= 3000, (len(_art), len(_art[0]))
_hx = {hx: c for c, hx, _ in _cols}
assert len(_cols) <= 3 and "#ffffff" in _hx and "#c80000" in _hx, _cols  # (3: the blended edge column)
assert _art[0][0] == _hx["#c80000"] and _art[0][-1] == _hx["#ffffff"]  # red on the left, white on the right
_big, *_ = desktop.text_art(_pic, 12000)
assert len(_big[0]) > len(_art[0])  # a bigger budget, more detail
desktop._art["colors"] = None
try:
    desktop._do(None, {"action": "ascii_colors"}, False)
    raise AssertionError("ascii_colors with no ascii")
except RuntimeError as _e:
    assert "ascii" in str(_e)
_saved_grab, _saved_flash = desktop.ImageGrab if hasattr(desktop, "ImageGrab") else None, desktop._flash
import PIL.ImageGrab as _IG
_real_grab = _IG.grab
_IG.grab, desktop._flash = (lambda bbox=None, **k: _pic), (lambda *a, **k: None)
try:
    _out, _ = desktop._do(None, {"action": "ascii", "x1": 10, "y1": 10, "x2": 410, "y2": 210}, False)
    _col, _ = desktop._do(None, {"action": "ascii_colors"}, False)
finally:
    _IG.grab, desktop._flash = _real_grab, _saved_flash
_p1, _p2, _p3 = _out.split(desktop.PART_BREAK)  # 11-19: art, its colors, what next
assert _p1.startswith("Part 1 of 3") and "```\n" in _p1 and "#" not in _p1 and "#ffffff" in _p2 and "#ffffff" in _col, (_out[:300], _col)
assert _p2.startswith("Part 2 of 3") and _p3.startswith("Part 3 of 3") and all(k in _p3 for k in ("c1=", "chars=", "colors=", "near=", "mono=true"))
# the knobs: zoom by the last art's columns and rows, size, color count, merge distance, monochrome
import os
_zfile = os.path.join(tempfile.mkdtemp(), "z.png")
_pic.save(_zfile)
_cols1 = len(desktop.picture({"mode": "ascii", "chars": 3000}, _zfile).split("```")[1].strip().splitlines()[0])
_z = desktop.picture({"mode": "ascii", "c1": 0, "r1": 0, "c2": _cols1 // 2 - 1, "r2": 3}, None)  # same file, left half
assert "(0,0)-" in _z and "in the picture" in _z, _z[:200]
assert len(desktop.picture({"mode": "ascii", "chars": 800}, _zfile).split("```")[1]) < 900
assert len(desktop.picture({"mode": "ascii", "colors": 1}, _zfile).split(desktop.PART_BREAK)[1].splitlines()) == 2
_m = desktop.picture({"mode": "ascii", "mono": "true"}, _zfile).split(desktop.PART_BREAK)
assert set(_m[0].split("```")[1].strip()) <= set(desktop.RAMP + "\n") and "Monochrome" in _m[1], _m[1]
assert len(desktop.palette([(9, (250, 250, 250)), (1, (200, 200, 200))], 5, near=100)) == 1
for _kb in ({"chars": 5}, {"colors": 0}, {"near": 500}, {"c1": 0, "r1": 0, "c2": 99999, "r2": 0}, {"c1": 1}):
    try:
        desktop.picture({"mode": "ascii", **_kb}, _zfile)
        raise AssertionError(_kb)
    except RuntimeError:
        pass
print("ascii ok")

# picture: reads a screen region or an image file as text (ocr) or text art (ascii), and only looks
from PIL import ImageDraw as _Draw, ImageFont as _Font
_pws = agent.Workspace(tempfile.mkdtemp())
_im = _Img.new("RGB", (240, 120), "white")
_d = _Draw.Draw(_im)
_d.rectangle((10, 10, 110, 110), fill=(30, 90, 200))
_d.text((18, 50), "Q3 sales 42", fill="white", font=_Font.truetype("arial.ttf", 16))
_im.save(_pws.root / "chart.png")
assert "picture" in agent.TOOLS and "picture" not in agent.NEEDS_OK
_o = agent.run(_pws, {}, "picture", {"path": "chart.png", "mode": "ocr"}, {}, 1500, {})
assert "Q3 sales 42" in _o and "```" not in _o and "Text art" not in _o, _o
_a = agent.run(_pws, {}, "picture", {"path": "chart.png", "mode": "ascii"}, {}, 1500, {})
_a1, _a2, _ = _a.split(desktop.PART_BREAK)
assert "```\n" in _a1 and "Q3" not in _a and "#1e5ac8" not in _a1 and "#1e5ac8" in _a2, _a
assert "#ffffff" in agent.run(_pws, {}, "picture", {"mode": "colors"}, {}, 1500, {})
_part = agent.run(_pws, {}, "picture", {"path": "chart.png", "mode": "ascii", "x1": 0, "y1": 0, "x2": 60, "y2": 60}, {}, 1500, {})
assert "(0,0)-(60,60) in the picture" in _part, _part[:200]
for _bad, _why in (({"path": "chart.png", "mode": "x"}, "mode is"), ({"path": "chart.png", "x1": 500, "y1": 500, "x2": 600, "y2": 600}, "outside the picture"),
                   ({"path": "nope.png"}, "doesn't exist")):
    try:
        agent.run(_pws, {}, "picture", _bad, {}, 1500, {})
        raise AssertionError(_bad)
    except agent.ToolError as _e:
        assert _why in str(_e), (_bad, _e)
# combined: each region read its own way, in order and labelled; the ascii regions split one budget by area
_cimg = _Img.new("RGB", (400, 200), "white")
_Draw.Draw(_cimg).text((10, 80), "HELLO WORLD", fill="black", font=_Font.load_default(size=28))
_cimg.paste((200, 30, 30), (200, 0, 400, 200))
import os
_cp = os.path.join(tempfile.mkdtemp(), "mix.png")
_cimg.save(_cp)
_cout = desktop.picture({"mode": "combined", "regions": "0,0,200,200:ocr; 200,0,400,200:ascii"}, _cp)
assert _cout.startswith("Region 1 (ocr) 0,0-200,200:\nText in") and "\n\nRegion 2 (ascii) 200,0-400,200:\nText art" in _cout \
    and "HELLO" in _cout.split("Region 2")[0], _cout[:400]
_budgets, _real_art, _saved_budget = [], desktop.text_art, desktop.ASCII_BUDGET
desktop.text_art = lambda img, budget, *k: (_budgets.append(budget), _real_art(img, budget, *k))[1]
desktop.ASCII_BUDGET = 4000
try:
    desktop.picture({"mode": "combined", "regions": "0,0,100,200:ascii; 100,0,400,200:ascii"}, _cp)  # areas 1:3
finally:
    desktop.text_art, desktop.ASCII_BUDGET = _real_art, _saved_budget
assert _budgets == [1000, 3000], _budgets
for _rg, _why in (("0,0,500,200:ocr", "outside the picture"), ("0,0,3,3:ascii", "at least 4x4"), ("0,0,50,50:photo", ":ocr or :ascii"),
                  ("0,0,50:ocr", "four numbers"), ("", "give regions=")):
    try:
        desktop.picture({"mode": "combined", "regions": _rg}, _cp)
        raise AssertionError(_rg)
    except RuntimeError as _e:
        assert _why in str(_e), (_rg, _e)
# a big window with almost no text gets the hint; a text-rich one doesn't
assert desktop._little_text([], [("x", (0, 0, 1, 1))], 1280, 720)
assert not desktop._little_text([("button", "Save changes", None)], [("File Edit View Help", None), ("Untitled - Notepad", None)], 1280, 720)
assert not desktop._little_text([], [], 100, 80)  # a tiny window: no hint
# the docs offer a choice of mode, not OCR as "the default way to see"
_dd = agent.TOOLS["desktop"][1] + agent.TOOLS["picture"][1] + agent.protocol("t", ".", {})
assert "default way to see" not in _dd and "when pictures can't be sent" not in _dd and "a mix -> combined" in _dd
assert "combined" in desktop.ACTIONS and "combined" in desktop.LOOK and 'mode="combined"' in desktop.LITTLE_TEXT
# a chat that can take pictures gets the picture itself, not text art
_ps = {"pictures": True}
_pt = agent.run(_pws, _ps, "picture", {"mode": "ascii", "path": "chart.png"}, {}, 1500, {})
assert _pt.startswith("Picture of (0,0)-(240,120) on the picture (attached)") and "```" not in _pt and _ps.get("attach"), _pt
_ps.pop("attach")
assert agent.run(_pws, _ps, "picture", {"mode": "ocr", "path": "chart.png"}, {}, 1500, {}).startswith("Text in") and "attach" not in _ps
print("picture ok")


# write and append: every marker shape AIs send ends with only the text in the file (never <<<, >>>, CONTENT or a fence)
_F = "`" * 3
_SHAPES = {
 "normal": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT\nlet x = 1;\nCONTENT>>>\n{_F}',
 "same line open": f'{_F}tool\nwrite path="a.js" <<<CONTENT\nlet x = 1;\nCONTENT>>>\n{_F}',
 "same line both": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT let x = 1; CONTENT>>>\n{_F}',
 "close on text line": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT\nlet x = 1;CONTENT>>>\n{_F}',
 "missing close": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT\nlet x = 1;\n{_F}',
 "missing open": f'{_F}tool\nwrite path="a.js"\nlet x = 1;\nCONTENT>>>\n{_F}',
 "inner CONTENT>>>": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT\nlet s = "CONTENT>>>";\nlet x = 1;\nCONTENT>>>\n{_F}',
 "fence inside": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT\n{_F}js\nlet x = 1;\n{_F}\nCONTENT>>>\n{_F}',
 "fence around block": f'{_F}tool\nwrite path="a.js"\n{_F}\n<<<CONTENT\nlet x = 1;\nCONTENT>>>\n{_F}\n{_F}',
 "spaces": f'{_F}tool\nwrite path="a.js"\n  <<< CONTENT  \nlet x = 1;\n  CONTENT >>>  \n{_F}',
 "lowercase": f'{_F}tool\nwrite path="a.js"\n<<<content\nlet x = 1;\ncontent>>>\n{_F}',
 "content= arg": f'{_F}tool\nwrite path="a.js" content=<<<CONTENT\nlet x = 1;\nCONTENT>>>\n{_F}',
 "no fence": 'write path="a.js"\n<<<CONTENT\nlet x = 1;\nCONTENT>>>',
 "append normal": f'{_F}tool\nappend path="a.js"\n<<<CONTENT\nlet x = 1;\nCONTENT>>>\n{_F}',
 "append missing close": f'{_F}tool\nappend path="a.js"\n<<<CONTENT\nlet x = 1;\n{_F}',
 "double close": f'{_F}tool\nwrite path="a.js"\n<<<CONTENT\nlet x = 1;\nCONTENT>>>\nCONTENT>>>\n{_F}',
 "tool label": f'tool id="x"\nwrite path="a.js"\n<<<CONTENT\nlet x = 1;\nCONTENT>>>',
}
for _name, _reply in _SHAPES.items():
    _w = agent.Workspace(tempfile.mkdtemp())
    _, _calls = agent.split_reply(_reply, set(agent.TOOLS))
    assert _calls, _name
    agent.run(_w, {}, *_calls[0], 10000, {})
    _body = (_w.root / "a.js").read_text("utf-8")
    if _name == "inner CONTENT>>>":
        assert _body == 'let s = "CONTENT>>>";' + chr(10) + 'let x = 1;', (_name, _body)
    else:
        assert _body == "let x = 1;", (_name, _body)
print("write shapes ok")

# ascii: a coarse grid (under 10 rows, or over 8 px per character) says to zoom in; a fine one doesn't
desktop.ASCII_BUDGET = 1500
_IG.grab, desktop._flash = (lambda bbox=None, **k: _Img.new("RGB", (bbox[2] - bbox[0], bbox[3] - bbox[1]), "white")), (lambda *a, **k: None)
try:
    _coarse, _ = desktop._do(None, {"action": "ascii", "x1": 0, "y1": 0, "x2": 1900, "y2": 48}, False)  # a taskbar strip
    _fine, _ = desktop._do(None, {"action": "ascii", "x1": 0, "y1": 0, "x2": 120, "y2": 60}, False)
finally:
    _IG.grab, desktop._flash = _real_grab, _saved_flash
assert "zoom in" in _coarse and "zoom in" not in _fine, (_coarse[:300], _fine[:300])
print("zoom nudge ok")

assert 'action="look" dx=' in agent.protocol("t", ".", {}) and "hold=" in agent.protocol("t", ".", {})
print("protocol look ok")

# look hint: once a task, after an unchanged move in a window with no text field
_lh = (desktop._bare, desktop._snap, desktop._changed, desktop._where, desktop._clear_badge, desktop._root_at)
class _MoveUia:
    def MoveTo(self, x, y, waitTime=0): pass
desktop._where = lambda uia, a, p="": (5, 5, "(5,5)", [])
desktop._clear_badge, desktop._root_at, desktop._snap = (lambda x, y: None), (lambda x, y: desktop._root(desktop.user32.GetForegroundWindow())), (lambda box: "pic")
try:
    desktop.set_task("turn around")
    desktop._bare, desktop._changed = (lambda uia: True), (lambda a, b: False)
    _m1 = desktop._do(_MoveUia(), {"action": "move", "x": 5, "y": 5}, False)[0]
    _m2 = desktop._do(_MoveUia(), {"action": "move", "x": 5, "y": 5}, False)[0]
    desktop.set_task("another task")
    desktop._changed = lambda a, b: True
    _m3 = desktop._do(_MoveUia(), {"action": "move", "x": 5, "y": 5}, False)[0]
    desktop._bare, desktop._changed = (lambda uia: False), (lambda a, b: False)
    _m4 = desktop._do(_MoveUia(), {"action": "move", "x": 5, "y": 5}, False)[0]
finally:
    desktop._bare, desktop._snap, desktop._changed, desktop._where, desktop._clear_badge, desktop._root_at = _lh
    desktop.set_task("")
assert desktop.LOOK_HINT in _m1 and desktop.LOOK_HINT not in _m2 + _m3 + _m4, (_m1, _m2, _m3, _m4)
assert 'action="look" dx=' in desktop.LITTLE_TEXT and "hold=" in desktop.LITTLE_TEXT
print("look hint ok")
_bq = run("powershell", {"command": 'Write-Output \\"hi there\\"'})  # 11-20: \" in command= is unescaped and runs
assert "Exit code 0" in _bq and "hi there" in _bq and "\\" not in _bq, _bq
assert "hi" in run("powershell", blocks={"CONTENT": 'Write-Output "hi"'})  # the same command in a block runs
for _blk, _want in (({}, "must close with a line OLD>>>"), ({"CONTENT": "x"}, "must be named OLD and NEW")):
    try:
        run("edit", {"path": "nope.txt"}, _blk)
        raise AssertionError(_blk)
    except agent.ToolError as _e:
        assert _want in str(_e), (_blk, _e)
print("tool errors ok")
# writes are atomic: a failed write keeps the old file whole, and says nothing changed
_aw = ws.root / "atomic.txt"
run("write", {"path": "atomic.txt"}, {"CONTENT": "old text"})
_real_fsync = agent.os.fsync
def _full(fd):
    raise OSError(28, "No space left on device")
agent.os.fsync = _full
try:
    run("write", {"path": "atomic.txt"}, {"CONTENT": "new text that never fits"})
    raise AssertionError("a failed write passed")
except agent.ToolError as _e:
    assert "the disk is full" in str(_e) and "nothing was changed" in str(_e), _e
finally:
    agent.os.fsync = _real_fsync
assert _aw.read_text() == "old text" and not [p for p in ws.root.iterdir() if p.name.endswith(".tmp")]
run("edit", {"path": "atomic.txt"}, {"OLD": "old text", "NEW": "new text"})
assert _aw.read_text() == "new text"
print("atomic writes ok")

_ws_roots = [ws.root.resolve()]
assert agent.outside_changes(r"$s=[IO.File]::ReadAllText('a.py'); $s=$s.Replace('x','y\\nContinue from where you stopped'); [IO.File]::WriteAllText('a.py',$s)", _ws_roots) is None
assert agent.outside_changes(r"Set-Content -Path 'b.txt' -Value 'line1\\\nread more'", _ws_roots) is None
assert agent.outside_changes(r"Copy-Item a.txt \\server\share\a.txt", _ws_roots) == r"\\server\share\a.txt"
assert agent.outside_changes(r"Remove-Item C:\Windows\x.txt", _ws_roots)
print("path guard ok")
_er = ws.root / "region.txt"
_er.write_text("\n".join(f"row {n}" for n in range(1, 21)))
_o = run("edit", {"path": "region.txt"}, {"OLD": "row 10", "NEW": "row TEN"})
assert "Now in the file" in _o and "   10\trow TEN" in _o and "    8\trow 8" in _o and "   12\trow 12" in _o and "row 7" not in _o and "row 13" not in _o, _o
_o = run("edit", {"path": "region.txt"}, {"OLD": "row 3\nrow 4", "NEW": "row 3 row 4"})  # two lines merged: shown
assert "    3\trow 3 row 4" in _o, _o
print("edit region ok")

_lr = ws.root / "lines.txt"
_lr.write_text("\n".join(f"line {n}" for n in range(1, 301)))
_o = run("read", {"path": "lines.txt", "lines": "120-122"})
assert _o.startswith("[Lines 120-122 of 300 in lines.txt]") and "  120\tline 120" in _o and "  122\tline 122" in _o and "line 123" not in _o and "line 119" not in _o, _o
assert "  300\tline 300" in run("read", {"path": "lines.txt", "lines": "299-"}) and "    7\tline 7" in run("read", {"path": "lines.txt", "lines": "7"})
assert run("read", {"path": "lines.txt", "lines": "120-122"}).startswith("Unchanged since you read it") and "line 130" in run("read", {"path": "lines.txt", "lines": "128-130"})
for _bad, _why in (("400-410", "has only 300 lines"), ("abc", 'lines is "A-B"'), ("9-3", 'lines is "A-B"')):
    try:
        run("read", {"path": "lines.txt", "lines": _bad})
        raise AssertionError(_bad)
    except agent.ToolError as _e:
        assert _why in str(_e), (_bad, _e)
assert 'lines="A-B"' in agent.TOOLS["read"][1] and "grep" in agent.TOOLS["read"][1] and 'read lines="A-B"' in agent.protocol("t", ".", {})
print("read lines ok")


# draw: a PNG from shapes and text, written in one step; bad operations say which line and why
from PIL import Image as _DImg
run("draw", {"path": "d.png", "width": "100", "height": "80", "background": "#ffffff"}, {"CONTENT":
    "# a note\nrect 10,10,40,40 fill=#ff0000 outline=#ff0000\nellipse 60,10,90,40 fill=blue\n"
    "line 0,70,99,70 fill=#00ff00 width=3\npolygon 10,50,30,50,20,65 fill=black\ntext 50,50 size=12 color=#000000 Hi there"})
_d = _DImg.open(Path(ws.path("d.png")))
assert _d.size == (100, 80) and _d.getpixel((25, 25)) == (255, 0, 0) and _d.getpixel((75, 25)) == (0, 0, 255), _d.getpixel((25, 25))
assert _d.getpixel((50, 70)) == (0, 255, 0) and _d.getpixel((20, 55)) == (0, 0, 0) and _d.getpixel((5, 5)) == (255, 255, 255)
assert any(_d.getpixel((x, y)) != (255, 255, 255) for x in range(50, 70) for y in range(50, 64))  # the text
_out = run("draw", {"path": "d.png"}, {"CONTENT": "rect 0,0,4,4 fill=yellow"})  # edits the picture already there
_d = _DImg.open(Path(ws.path("d.png")))
assert _d.getpixel((2, 2)) == (255, 255, 0) and _d.getpixel((25, 25)) == (255, 0, 0) and "d.png" in _out and "1 rect" in _out, _out
for _blk, _why in (("circle 1,1,5,5", "unknown operation"), ("rect 1,1,5", "x1,y1,x2,y2"), ("rect 1,1,5,5 fill=nocolor", "not a color"),
                   ("rect a,b,c,d", "numbers"), ("rect 5,5,1,1", "right of"), ("polygon 1,1,2,2", "at least 3"),
                   ("text 5,5 size=10", "no text"), ("rect 1,1,5,5 big", "not understood"), ("", "no operations")):
    fails(_why, "draw", {"path": "d.png"}, {"CONTENT": _blk})
fails("line 2", "draw", {"path": "d.png"}, {"CONTENT": "rect 0,0,1,1\nrect 9,9"})
fails(".png", "draw", {"path": "d.jpg", "width": "10", "height": "10"}, {"CONTENT": "rect 0,0,1,1"})
fails("width= and height=", "draw", {"path": "new.png"}, {"CONTENT": "rect 0,0,1,1"})
fails("1 to 8000", "draw", {"path": "new.png", "width": "10"}, {"CONTENT": "rect 0,0,1,1"})
assert _d.getpixel((2, 2)) == (255, 255, 0)  # a failed call changed nothing
assert "draw" in agent.NEEDS_OK and "draw path=" in agent.protocol("t", ".", {}) and "rect" in agent.describe("draw", {"path": "d.png"}, {"CONTENT": "rect 0,0,1,1"})
print("draw ok")

# ascii palette: adaptive, an inverted pyramid of main hues then their shades, near-identical colors merged
import desktop as _dk
def _ramp(hues, w=240, h=120):
    im = _DImg.new("RGB", (w, h))
    band = w // len(hues)
    for k, (r, g, b) in enumerate(hues):
        for x in range(band):
            t = 0.25 + 0.75 * x / band  # dark to full
            for y in range(h):
                im.putpixel((k * band + x, y), (int(r * t), int(g * t), int(b * t)))
    return im
_fams = lambda cols: [_dk._family(tuple(int(hx[i:i + 2], 16) for i in (1, 3, 5))) for _, hx, _ in cols]
_a, _c, *_ = _dk.text_art(_ramp([(255, 0, 0), (0, 0, 255)]), 10500)  # few hues: several shades of each
_f = _fams(_c)
assert _f.count(0) >= 3 and _f.count(8) >= 3, _c
_many = [(255, 0, 0), (255, 128, 0), (255, 255, 0), (0, 255, 0), (0, 255, 255), (0, 0, 255), (128, 0, 255), (255, 0, 160)]
_a, _c, *_ = _dk.text_art(_ramp(_many, 480), 600)  # many hues, a small budget: the main hues come first
_f = _fams(_c)
assert len(set(_f[:8])) == 8 and len(_c) > 8, _c
for _b in (300, 600, 10500):
    _a, _c, *_ = _dk.text_art(_ramp(_many, 480), _b)
    assert len(_dk.colors_listing(_c)) <= _b and sum(len(r) + 1 for r in _a) <= _b, (_b, len(_dk.colors_listing(_c)))
    _rgb = [tuple(int(hx[i:i + 2], 16) for i in (1, 3, 5)) for _, hx, _ in _c]
    assert len(set(_rgb)) == len(_rgb), _c  # no two identical (11-19: near shades are allowed, to fill the palette)
    assert len({c for c, _, _ in _c}) == len(_c) and not set("` 'l1I|O0Q\"") & {c for c, _, _ in _c}
_w = _DImg.new("RGB", (200, 100), (250, 250, 250))
for _x, _v in enumerate((255, 252, 248, 245, 240)):  # five near-whites: with characters to spare they stay apart
    _w.paste((_v, _v, _v - 2), (_x * 40, 0, _x * 40 + 40, 50))  # (11-19, the user's rule: fill the palette)
_w.paste((0, 0, 0), (0, 50, 200, 100))
_a, _c, *_ = _dk.text_art(_w, 3000)
assert sum(int(hx[1:3], 16) > 200 for _, hx, _ in _c) >= 4, _c
assert _dk.palette([(9, (250, 250, 250)), (1, (251, 251, 251))], 1) == [(250, 250, 250)]  # no room: the main shade wins
print("ascii palette ok")
