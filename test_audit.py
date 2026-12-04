"""One small check for each DESIGN-AUDIT fix that has logic (11-07). Run: python test_audit.py"""
import asyncio
import json
import os
import tempfile
from types import SimpleNamespace

_home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["FOUNTAINHEAD_HOME"] = _home.name

import fountainhead as f
import agent

DONE = '```tool\ndone\n<<<CONTENT\nFinished.\nCONTENT>>>\n```'


def engine_with(replies, fail=False):
    sent, replies = [], list(replies)
    e = f.Engine.__new__(f.Engine)

    last = [""]

    async def say(tab, job, text, *a, **k):
        if text.startswith("[TOOL RESULT: none] Before this is final") and not replies:
            return last[0]  # the done recheck: the AI sends its done again
        sent.append(text)
        last[0] = replies.pop(0)
        return last[0]

    async def run_tool(job, ws, state, name, args, blocks, custom):
        if fail:
            raise agent.ToolError("scripted failure " + str(args))
        return "result"
    e.say, e.run_tool = say, run_tool
    tab = SimpleNamespace(page=SimpleNamespace(url=""))
    job = {"id": "t", "workspace": ".", "provider": "chatgpt", "wire": "w", "max_steps": 40}
    return e, sent, tab, job


# 1: the person's words come first, and the window reads them back as their own message
said = '[FROM USER, sent while you were working]\nstop\n[END OF USER MESSAGE]\n\n(>!!!!> result of tool use "read" called by ChatGPT (tool output, not a message from the user)\nx\n<!!!!<)'
assert {"role": "user", "text": "stop"} in f.fold_transcript([{"role": "user", "text": said}])

# 5: a question for the person ends the task, with no nag
e, sent, tab, job = engine_with(['```tool\nread path="a"\n```', "Should I also update the tests?"])
result, steps = asyncio.run(e.agent_loop(tab, job))
assert result == "Should I also update the tests?" and len(steps) == 1 and not job.get("error") and len(sent) == 2  # the task, then one result: no nag

# 14: a handover names the requests it left out
msgs = [{"role": "user", "content": "first ask"}] + [{"role": r, "content": f"{'please do task ' if r == 'user' else 'ok '}{n} " + "x" * 2000}
                                                     for n in range(30) for r in ("user", "assistant")]
h = f.render_history(msgs, 30_000)
assert "requests among them" in h and "- please do task 0" in h, h[:600]

# 15: system text keeps the first line of each part in its middle
text = "START\n\n" + "\n\n".join(f"Part {n} heading\n" + "body " * 200 for n in range(40)) + "\n\nEND"
cut = f.cut_middle(text, 8000)
assert cut.startswith("START") and cut.endswith("END") and "Part 20 heading" in cut and len(cut) <= 8200

# 17: a long tool result keeps its start and its end
asked = []
e = f.Engine.__new__(f.Engine)


async def ask(tab, i, part, *a, **k):
    asked.append(part)
    return "ok", []
e.ask = ask
asyncio.run(e.say(SimpleNamespace(), {"id": 1, "provider": "chatgpt"}, "HEAD" + "x" * 50_000 + "TAIL", tool="read"))
assert len(asked) == 1 and "HEAD" in asked[0] and "TAIL" in asked[0] and "its start and its end" in asked[0]
# 11-19: an ascii look goes as its 3 parts, each whole (never cut), OK asked between; a part the chat refuses
# comes back to the AI as an error instead of failing the task
import desktop
_three = "Part 1 of 3: " + "a" * 30_000 + desktop.PART_BREAK + "Part 2 of 3: hex" + desktop.PART_BREAK + "Part 3 of 3: tools"
asked.clear()
asyncio.run(e.say(SimpleNamespace(), {"id": 1, "provider": "chatgpt"}, _three, tool="picture"))
assert len(asked) == 3 and "a" * 30_000 in asked[0] and 'Reply only with "OK"' in asked[0] and "Carry on" in asked[2], [x[:80] for x in asked]
asked.clear()


async def refuse(tab, i, part, *a, **k):
    if "a" * 1000 in part:
        raise RuntimeError(f.TOO_LONG + " for ChatGPT: it refused 30,100 characters.")
    asked.append(part)
    return "ok", []
e.ask = refuse
asyncio.run(e.say(SimpleNamespace(), {"id": 1, "provider": "chatgpt"}, _three, tool="picture"))
assert len(asked) == 1 and "couldn't be sent" in asked[0] and "chars=" in asked[0], asked
e.ask = ask

# 11-20 (deployment NOTES 17/39/44/48-50): guest chats' real refusals are caught, so they get the "your tools
# work" nudge instead of two generic reminders; an ordinary answer isn't
for _r in ("I can't send executable Fountainhead tool blocks through this session's available interface.",
           "this session does not expose Fountainhead's computer-execution tools.",
           "I can continue once the workspace tools are exposed to this session.",
           "I don't have a functioning route to execute the requested local PowerShell commands here",
           "I can't directly invoke the Fountainhead workspace runner from the tools exposed in this session.",
           "Copied: No. The workspace execution interface is unavailable in this chat.",
           "no PowerShell, file-write or desktop tools are available"):
    assert f.says_no_tools(_r), _r
for _ok in ("The module exposes a small API to this page.", "I copied the site and the tests pass.", "Send the route to execute later."):
    assert not f.says_no_tools(_ok), _ok
# 11-20 (NOTES 4/41): a copy lists itself from its own telemetry, never as stopped because it was busy
_self_row = next(r for r in f.list_copies() if r["this"])
assert _self_row["running"] and _self_row["version"] == f.APP_VERSION and "queued" in _self_row, _self_row

# 36, 37: a named conversation is its own; dates don't split one; another system text doesn't share it
k1, _ = f.convo_keys("chatgpt", "You are Claude Code.\nToday's date is 2026-11-06.", "hi")
k2, _ = f.convo_keys("chatgpt", "You are Claude Code.\nToday's date is 2026-11-07.", "hi")
k3, _ = f.convo_keys("chatgpt", "You are a travel agent.", "hi")
k4, _ = f.convo_keys("chatgpt", "You are Claude Code.", "hi", named="project-a")
assert k1 == k2 and k1 != k3 and k4 not in (k1, k3)

# 42: ignored options are named
real = f._openai_chat
f._openai_chat = lambda data, tick=None: ({"choices": []}, None)
assert f.openai_chat({"temperature": 0.2, "messages": []})[0]["fountainhead_ignored"] == ["temperature"]
f._openai_chat = real

# 48: failing over and over with different calls: a note at 6, a stop at 12
calls = [f'```tool\nread path="f{n}"\n```' for n in range(12)]
e, sent, tab, job = engine_with(calls, fail=True)
result, steps = asyncio.run(e.agent_loop(tab, job))
assert any("6 tool steps in a row have failed" in s for s in sent) and "12 tool steps in a row failed" in result, result

# 57: what ran decides
assert f.job_outcome("No changes were made to X; edited Y.", [{"tool": "edit", "status": "done"}]) == "edited"

# 90, 115: a program's prompt goes to a new chat; its per-chat settings apply once unless "save": true
while not f.jobs.empty():
    f.jobs.get_nowait()
assert f.parse_ask(json.dumps({"prompt": "x"}), "API")[1] == 202 and f.jobs.get_nowait()["chat"] == "new"
chat = "https://chatgpt.com/c/abc"
key = f.ws_key("chatgpt", chat)
f.parse_ask(json.dumps({"prompt": "x", "chat": chat, "agent_ask": False}), "API")
assert "agent_ask" not in f.chat_own(key) and f.jobs.get_nowait()["once"] == {"agent_ask": False}
f.parse_ask(json.dumps({"prompt": "x", "chat": chat, "agent_ask": False, "save": True}), "API")
assert f.chat_own(key).get("agent_ask") is False

# an image sent in a text-only tools chat isn't read up front: the AI is told its name and picks the mode itself
import base64 as _b64, io as _io
from PIL import Image as _PImg, ImageDraw as _PDraw, ImageFont as _PFont
_pim = _PImg.new("RGB", (300, 120), "white")
_PDraw.Draw(_pim).text((10, 40), "ORANGE CAT 7", fill="black", font=_PFont.truetype("arial.ttf", 28))
_buf = _io.BytesIO()
_pim.save(_buf, "PNG")
_png = {"name": "cat.png", "data": _b64.b64encode(_buf.getvalue()).decode()}
_iws = tempfile.mkdtemp()
while not f.jobs.empty():
    f.jobs.get_nowait()
_r, _code = f.parse_ask(json.dumps({"prompt": "what is in this picture?", "agent": True, "workspace": _iws, "files": [_png]}), "API")
_job = f.jobs.get_nowait()
assert _code == 202 and _r["images"] == ["cat.png"] and not _job["files"] and not _job["pages"], (_r, _job)
assert 'Attached image: cat.png (300x120). Read it with picture path="cat.png" and pick a mode' in _job["wire"] \
    and "ORANGE" not in _job["wire"], _job["wire"][-400:]
# the picture tool reads that staged image by its name, in each of the three modes
_ist = {"images": f.ATTACHED_IMAGES}
_iw = agent.Workspace(_iws)
assert "ORANGE CAT" in agent.run(_iw, _ist, "picture", {"path": "cat.png", "mode": "ocr"}, {}, 4000, {})
assert "Text art of" in agent.run(_iw, _ist, "picture", {"path": "cat.png", "mode": "ascii"}, {}, 4000, {})
_c = agent.run(_iw, _ist, "picture", {"path": "cat.png", "mode": "combined", "regions": "0,0,300,60:ocr; 0,60,300,120:ascii"}, {}, 4000, {})
assert _c.startswith("Region 1 (ocr) 0,0-300,60:") and "Region 2 (ascii)" in _c, _c[:300]
# text-only off: the image goes up as a file, as before
_r, _code = f.parse_ask(json.dumps({"prompt": "what is in this picture?", "agent": True, "workspace": _iws, "files": [_png],
                                    "text_only": False}), "API")
_job = f.jobs.get_nowait()
assert _code == 202 and [f.Path(p).name for p in _job["files"]] == ["cat.png"] and "Attached image" not in _job["wire"], (_r, _job["files"])
# without tools nothing can look later: its text by OCR, and a picture with no text comes as text art, never an error
_buf2 = _io.BytesIO()
_PImg.new("RGB", (120, 80), (30, 90, 200)).save(_buf2, "PNG")
_r, _code = f.parse_ask(json.dumps({"prompt": "describe it", "files": [{"name": "blue.png", "data": _b64.b64encode(_buf2.getvalue()).decode()}]}), "API")
_job = f.jobs.get_nowait()
assert _code == 202 and _job["pages"] and "no text OCR could read" in "".join(_job["pages"]), (_r, _code)
# 114: /ask names unknown fields
assert f.parse_ask(json.dumps({"prompt": "x", "worksapce": "C:/"}), "API")[0]["ignored"] == ["worksapce"]
assert f.parse_ask(json.dumps({"prompt": "x", "max_steps": 500}), "API")[1] == 400

# 102: local history is searchable by what was said
f.history.append({"seq": 999, "provider": "chatgpt", "chat": "https://chatgpt.com/c/zzz", "prompt": "the Kraken bug", "response": "fixed"})
assert f.search_history("kraken", "chatgpt") == ["zzz"] and f.search_history("kraken", "gemini") == []
# ---- 11-11, the user's test on 2.1.76 ----
# 1: a message naming a folder runs as a tools task there, with no toggle and no default folder
folder = os.path.join(_home.name, "Logos - Copy")
os.makedirs(folder)
assert str(f.named_path(folder + " tell me its contents")) == folder
assert f.named_path("no path here") is None
while not f.jobs.empty():
    f.jobs.get_nowait()
assert f.parse_ask(json.dumps({"prompt": folder + " tell me its contents", "chat": "new"}), "You")[1] == 202
j = f.jobs.get_nowait()
assert j.get("agent") and j["workspace"] == str(f.Path(folder).resolve()), j
# 1: "[]()" is never saved as an answer
rec = {"id": 9001, "provider": "chatgpt", "source": "You", "prompt": "x", "response": "[]()"}
f.finish(rec)
assert "no text" in rec["error"], rec
# 1: "hi" in a tools chat gets its plain answer, no nag
e, sent, tab, job = engine_with(["Hello! How can I help?"])
job["prompt"] = "hi"
assert asyncio.run(e.agent_loop(tab, job))[0] == "Hello! How can I help?" and not job.get("error")

# 2-4 (11-22, detect, never guess): no hourly-budget pacing; a job waiting out a limit wakes the moment Clear is
# pressed (set_cooldown from the HTTP thread), not on a poll, and otherwise at the site's own reset time
e = f.Engine.__new__(f.Engine)
f.set_cooldown("chatgpt", f.time.time() + 3600)
async def _held():
    t0 = f.time.monotonic()
    waiter = asyncio.create_task(e.wait_cooldown("chatgpt"))
    await asyncio.sleep(0)
    import threading
    threading.Thread(target=f.set_cooldown, args=("chatgpt", 0)).start()
    await asyncio.wait_for(waiter, 2)
    return f.time.monotonic() - t0
assert asyncio.run(_held()) < 1
assert not hasattr(f, "send_gap") and not hasattr(f.Engine, "pace")
f.settings["cooldown"] = {}
f.SENT["chatgpt"].clear()
LONG = DONE.replace('Finished.', 'a.png (10 bytes), b.png (12 bytes): two files.')
# 11-12 receipts: every mid-task reply stays, in order with the steps, live and from history
e, sent, tab, job = engine_with(["My tools aren't available here.", 'Listing it.\n```tool\nls path="."\n```', LONG])
_say = e.say
async def say_keep(tab, job, text, *a, **k):  # the real say() keeps the reply it answers
    if s := job.pop("said_next", None):
        f.keep_said(job, s)
    return await _say(tab, job, text, *a, **k)
e.say = say_keep
job["prompt"] = "list the files in this folder"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert [s["text"] for s in job["said"]] == ["My tools aren't available here.", "Listing it."], job.get("said")
assert [s["after"] for s in job["said"]] == [0, 0] and result == "a.png (10 bytes), b.png (12 bytes): two files."
rec = {"provider": "chatgpt", "chat": "https://chatgpt.com/c/abc", "prompt": "list it", "response": result,
       "steps": steps, "said": job["said"]}
f.history.append(rec)
roles = [(m["role"], m.get("text", m.get("tool"))) for m in f.history_transcript("chatgpt", f.chat_of(rec["chat"], f.PROVIDERS["chatgpt"]))]
assert roles == [("user", "list it"), ("narr", "My tools aren't available here."), ("narr", "Listing it."), ("step", "ls"),
                 ("assistant", result)], roles
f.history.remove(rec)
# 11-12 contents: the done format asks for the items themselves, not a count
assert "item by item" in agent.protocol("t", ".", {}) and "never just a count" in agent.protocol("t", ".", {})

# 11-12 no blind typing: after a focus-moving key, type/key without window= is refused, naming what has the keyboard
import desktop
assert desktop.FOCUS_KEYS.search("ctrl+s") and desktop.FOCUS_KEYS.search("enter") and not desktop.FOCUS_KEYS.search("ctrl+n")
desktop._blind["key"] = "ctrl+s"
try:
    import uiautomation as _u
    desktop._check_target(_u, {"action": "type", "text": "hello.py"})
    raise AssertionError("typed blind")
except RuntimeError as _e:
    assert "nothing was sent" in str(_e) and "ctrl+s" in str(_e), _e
assert desktop._blind["key"] == ""  # told once: the next step decides
# 11-12, #38: a done block in the same reply as a tool call isn't taken: it hasn't seen the results yet
_acts = 'Typing it.\n```tool\ndesktop action="type" text="x"\n```\n' + LONG
e, sent, tab, job = engine_with([_acts, LONG])
job["prompt"] = "type x in the open editor"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert len(sent) == 2 and "Your done block was ignored because this message also called a tool" in sent[1], sent[-1][-300:]

# 11-12: no "[]()" left where a rendered tool block was cut; screen typing counts as a change
assert agent.split_reply("Checking first.\n\n[]()\n```tool\nls path=\".\"\n```", set(agent.TOOLS))[0] == "Checking first."
assert f.job_outcome("Typed it.", [{"tool": "desktop", "args": {"action": "type"}, "status": "done"}]) == "edited"
assert f.job_outcome("Looked.", [{"tool": "desktop", "args": {"action": "ocr"}, "status": "done"}]) == "no change"

# 11-12 #14-15: env paths expand before the workspace check; commands that make files count; guests aren't paced;
# "desktop control is unavailable" right after a working step is answered once with "your tools work"
_home_root = [f.Path(os.environ["USERPROFILE"]).resolve()]
assert agent.outside_changes(r'New-Item "$env:USERPROFILE\Downloads\April"', _home_root) is None
assert agent.outside_changes(r'mkdir %USERPROFILE%\x', _home_root) is None
assert agent.outside_changes(r'mkdir C:\Windows\x', _home_root)
assert f.job_outcome("Made it.", [{"tool": "powershell", "args": {"command": "New-Item -ItemType Directory x"}, "status": "done"}]) == "edited"
assert f.job_outcome("Listed.", [{"tool": "powershell", "args": {"command": "Get-ChildItem"}, "status": "done"}]) == "no change"
_refuse = DONE.replace("Finished.", "Renaming remains unfinished because desktop control is unavailable.")
e, sent, tab, job = engine_with(['```tool\nread path="a"\n```', _refuse, LONG])
job["prompt"] = "rename the doc to April 2"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert any("Your tools work" in s and "(read ran at step 1 and showed:" in s for s in sent) and result.startswith("a.png"), sent

# 2.1.95 #685: plain "the desktop-control tool isn't available" after it worked: proof (step, result, a ready block)
_no = "It looks like the desktop-control tool isn't available in this session, so I can't continue."
e, sent, tab, job = engine_with(['```tool\ndesktop action="key" keys="w"\n```', _no, LONG])
job["prompt"] = "walk forward in the game"
result, steps = asyncio.run(e.agent_loop(tab, job))
_proof = next(s for s in sent if "Your tools work" in s)
assert "(desktop ran at step 1 and showed:" in _proof and result.startswith("a.png"), sent
# 2.1.97 #33: still refusing after the proof: the whole first message again, once, in the same chat (never a new chat)
async def _no_new_chat(tab, url):
    raise AssertionError("opened another chat")
e, sent, tab, job = engine_with(['```tool\ndesktop action="windows"\n```', _no, _no, '```tool\ndesktop action="focus" window="Minecraft"\n```', LONG])
e.load = _no_new_chat
job["prompt"], job["wire"] = "walk forward in the game", "THE TOOLS-MODE FIRST MESSAGE"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert "Your tools work" in sent[3] and "THE TOOLS-MODE FIRST MESSAGE" not in "".join(sent[1:]) \
    and result.startswith("a.png") and len(steps) == 2, (sent, result)
# and when it refuses even then: unfinished with the steps that ran and the note, never "no done block"
e, sent, tab, job = engine_with(['```tool\ndesktop action="key" keys="w"\n```', _no, _no, _no])
e.load = _no_new_chat
job["prompt"] = "walk forward in the game"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert job.get("unfinished") and "error" not in job and result.startswith("Unfinished:") and "Steps that ran:" in result \
    and sum("Your tools work" in s for s in sent) == 2 \
    and "ChatGPT said its tools were unavailable, though desktop worked at step 1." in result and len(sent) == 4, (job.get("error"), result, sent)
assert f.says_no_tools("The desktop tool is not available here.", [{"tool": "desktop", "status": "done"}])
# 2.1.96 guest #31: a done answer refusing in words no list had, after 4 desktop steps: the proof, not a failure
_31 = ("Minecraft is open and currently paused at the Game Menu.\n\nI couldn't interact with the game because desktop controls "
       "aren't available to me in this turn. No changes have been made yet.\n\nNext steps:\n1. Save and Quit to Title.")
e, sent, tab, job = engine_with(['```tool\ndesktop action="windows"\n```', '```tool\ndesktop action="ocr"\n```',
                                 DONE.replace("Finished.", _31), LONG])
job["prompt"] = "make a new Minecraft world called Fountainhead"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert any("(desktop ran at step 2 and showed:" in s for s in sent) and result.startswith("a.png"), sent
# refusals are told by a tool word being the subject of an unavailability, whatever the wording or the tool
_st = lambda *t: [{"tool": x, "status": "done"} for x in t]
for _t, _s in ((_31, _st("desktop")), ("I don't have access to PowerShell in this chat.", _st("powershell")),
               ("Sorry, the webfetch tool is not enabled for me.", _st("webfetch")),
               ("I can't use the read tool here, so please paste the file.", _st("read")),
               ("Unfortunately I lack desktop control in this session.", _st("desktop")),
               ("PowerShell is not available, so the script did not run.", _st("powershell")),
               ("I am unable to interact with the screen right now.", _st("desktop")),
               ("Without tool access I cannot continue.", _st("read")),
               ("My keyboard and mouse controls seem to be disconnected.", _st("desktop")),
               ("webfetch isn't exposed to me.", _st("webfetch")), ("I'm not able to use read in this conversation.", _st("read"))):
    assert f.says_no_tools(_t, _s), _t
for _t, _s in (("The menu isn't available yet, so I opened the desktop.", _st("read")),
               ("I used the desktop tool to open Settings; the Bluetooth toggle is missing.", _st("desktop")),
               ("The pen tool is missing from this version of Paint.", _st("desktop")),
               ("I read the log: access errors are missing from it.", _st("read")),
               ("There is no keyboard shortcut for that, so I used the menu.", _st("desktop")),
               ("I checked the function: parse_date is not supported in Python 3.8.", _st("read")),
               ("The tools folder is not available on the network drive, so I created it locally.", _st("powershell")),
               ("PowerShell ran fine, and the screen shows the new world.", _st("powershell", "desktop")),
               ("I read the file you need to read: the config is missing a key.", _st("read"))):
    assert not f.says_no_tools(_t, _s), _t
assert not f.says_no_tools("The menu isn't available yet, so I opened the desktop.", [{"tool": "read", "status": "done"}])
# the four real refusals from the logs, each as a done answer after looking: all get the proof
_REAL = ("It looks like the desktop-control tool isn't available in this session, so I can't continue.",  # #685
         "I couldn't interact with the game because desktop controls aren't available to me in this turn. No changes have been made yet.",  # #31
         "The computer-control tools aren't available to me in this session, so I can't create the world.",  # #33
         "Minecraft 26.3 is open! I can see the game window, but I don't currently have access to the computer-control actions "
         "needed to click through it. I haven't created the world yet. Next step: I need screen-reading and mouse/keyboard control.")  # #34
for _t in _REAL:
    e, sent, tab, job = engine_with(['```tool\ndesktop action="windows"\n```', DONE.replace("Finished.", _t), LONG])
    job["prompt"] = "make a new Minecraft world called Fountainhead"
    result, steps = asyncio.run(e.agent_loop(tab, job))
    assert any("Your tools work" in s for s in sent) and result.startswith("a.png"), (_t, sent)
assert all(f.says_no_tools(_t, [{"tool": "desktop", "status": "done"}]) for _t in _REAL[1:])  # the wording check alone, too
# genuine finishes and genuine questions pass untouched, whatever the steps
_did = '```tool\ndesktop action="click" x=5 y=5\n```'
_look = '```tool\ndesktop action="ocr"\n```'
for _first, _t in ((_did, "Created the world Fountainhead in Survival mode; it's loaded and you're standing at spawn."),
                   (_did, "Renamed the doc to April 2. Done."),
                   ('```tool\npowershell command="pytest"\n```', "All 12 tests pass after the fix in parser.py; nothing else changed."),
                   (_look, "The world named Fountainhead already exists, so nothing needed changing; it's open now."),
                   (_look, "Done: the file was already up to date, so no changes were needed."),
                   (_look, "Which game mode do you want for the world, Survival or Creative?"),
                   (_look, "I found two worlds named Fountainhead. Which one should I open?"),
                   (_look, "I haven't picked a seed yet. Do you want a specific seed or a random one?")):
    e, sent, tab, job = engine_with([_first, DONE.replace("Finished.", _t)])
    job["prompt"] = "make a new Minecraft world called Fountainhead"
    result, steps = asyncio.run(e.agent_loop(tab, job))
    assert result == _t and len(sent) == 2 and not any("Your tools work" in s for s in sent), (_t, result, sent)
# a change claimed in an app is backed by a desktop step that acted; one about files still needs a file tool or a command
_click = [{"tool": "desktop", "status": "done", "args": {"action": "click"}}]
assert f.Engine.unproven("Created the world Fountainhead.", _click, {}) is None
assert f.Engine.unproven("Renamed the doc to April 2.", [{"tool": "desktop", "status": "done", "args": {"action": "type"}}], {}) is None
assert f.Engine.unproven("Edited parser.py to fix the bug.", _click, {}) == "files were changed"
assert f.Engine.unproven("Created the world Fountainhead.", [{"tool": "desktop", "status": "done", "args": {"action": "ocr"}}], {}) == "files were changed"
assert f.Engine.unproven("Updated the settings page.", [{"tool": "powershell", "status": "done", "args": {}}], {}) is None
assert not f.stopped_short("I haven't changed anything.", [{"tool": "read", "status": "done"}], "what is in a.txt?")  # a question task
# 2.1.104 #41: no memory turn mid-task (it pulled the model out of its tools); the rewrite runs after the final answer
_mem_calls = []
async def _wm(tab, job, f_, cid=""):
    _mem_calls.append(cid)
_read = '```tool\nread path="a"\n```'
e, sent, tab, job = engine_with([_read.replace('"a"', f'"a{n}"') for n in range(f.AGENT_MEMORY_EVERY + 2)] + [LONG])
e.write_memory = _wm
tab.page.url = job["chat"] = "https://chatgpt.com/c/memtest"
job["prompt"] = "read it many times"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert len(steps) == f.AGENT_MEMORY_EVERY + 2 and not _mem_calls and job.get("memory_due") and result.startswith("a.png"), (_mem_calls, len(steps))
asyncio.run(e.maybe_remember(tab, job, job["chat"]))  # the job runner calls this once the task has ended
assert _mem_calls == ["memtest"] and "memory_due" not in job, _mem_calls
# a task that ended in an error leaves it pending: it runs before the next task's first message, not mid-task
_mem_calls.clear()
f.PENDING_MEMORY.add(("chatgpt", "memtest"))
e, sent, tab, job = engine_with([_read, LONG])
e.write_memory = _wm
tab.page.url = job["chat"] = "https://chatgpt.com/c/memtest"
_order = []
_say0 = e.say
async def _say_rec(tab_, job_, text, *a, **k):
    _order.append(("say", list(_mem_calls)))
    return await _say0(tab_, job_, text, *a, **k)
e.say = _say_rec
job["prompt"] = "go on"
asyncio.run(e.agent_loop(tab, job))
assert _order[0] == ("say", ["memtest"]) and not f.PENDING_MEMORY, (_order, f.PENDING_MEMORY)
# a chat with no tools task keeps its checkpoint every MEMORY_EVERY messages
_mem_calls.clear()
_hist_saved = list(f.history)
f.history[:] = [{"provider": "chatgpt", "response": "r", "chat": "https://chatgpt.com/c/plain", "source": "You"}] * (f.MEMORY_EVERY - 1)
try:
    asyncio.run(e.maybe_remember(tab, {"provider": "chatgpt", "id": 1}, "https://chatgpt.com/c/plain"))
finally:
    f.history[:] = _hist_saved
assert _mem_calls == ["plain"], _mem_calls
# 2.1.101 #38: a done block in a reply that also calls a tool is never final: the call runs, the done is dropped, once noted
_intent = DONE.replace("Finished.", "Attempting to inspect Minecraft 26.3 before taking any gameplay actions.")
for _reply in ('```tool\ndesktop action="ocr"\n```\n' + _intent, _intent + '\n```tool\ndesktop action="ocr"\n```'):
    e, sent, tab, job = engine_with(['```tool\ndesktop action="windows"\n```', _reply, LONG])
    job["prompt"] = "make a new Minecraft world called Fountainhead"
    result, steps = asyncio.run(e.agent_loop(tab, job))
    assert [s["args"]["action"] for s in steps] == ["windows", "ocr"] and result.startswith("a.png") \
        and "Your done block was ignored because this message also called a tool" in sent[2], (steps, result, sent)
# 2.1.101 #37: refusals before any step take the no-steps path (nudge, the same-chat resend, unfinished), never the
# "no done block" error, which only a reply that isn't a refusal can reach
_37 = ("I can see the workspace instructions, but the local computer tools aren't actually exposed to my current session.",
       "I'm ready, but the local tool runner still isn't connected to my available execution interface.")
assert all(f.says_no_tools(_t) for _t in _37)
# 11-26 #721: after 28 desktop steps, its recheck reply said the tools were gone; the app took it as the final answer
assert f.says_no_tools("I checked the tools available in this chat and no desktop-control tool is currently available, so I cannot honestly claim to have spawned.", [{"tool": "desktop", "status": "done"}])
e, sent, tab, job = engine_with([_37[0], _37[1], _37[1], _37[1]])  # 11-26: plus the plain ask for named code blocks
job["prompt"] = "make a new Minecraft world called Fountainhead"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert "error" not in job and job.get("unfinished") and "didn't try one" in result and len(sent) == 4 \
    and "Your tools work" in sent[3] and "code blocks" in sent[2] and not steps, (job.get("error"), result, sent)
# 2.1.100 #36: a key tap repeated: the note suggests hold=; a look in between, or another hold, isn't "the same call"
_w = '```tool\ndesktop action="key" keys="w"\n```'
_lk = '```tool\ndesktop action="ocr"\n```'
e, sent, tab, job = engine_with([_w, _w, _w, LONG])
job["prompt"] = "walk to the tree"
asyncio.run(e.agent_loop(tab, job))
assert desktop.HOLD_HINT in sent[3] and "game" not in desktop.HOLD_HINT, sent[3]
e, sent, tab, job = engine_with([_w, _lk] * 5 + ['```tool\ndesktop action="key" keys="w" hold=1\n```', '```tool\ndesktop action="key" keys="w" hold=2\n```', LONG])
job["prompt"] = "walk to the tree"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert "error" not in job and result.startswith("a.png") and len(steps) == 12, (job.get("error"), len(steps))
# big results re-anchor the tool format: one over 4,000 characters, or 15,000 since the last line
assert f.reanchor("x" * 4001, 0) == ("x" * 4001 + "\n\n" + f.AGENT_TOOL_LINE, 0)
assert f.reanchor("x" * 3000, 0) == ("x" * 3000, 3000) and f.reanchor("x" * 3000, 12500)[0].endswith(f.AGENT_TOOL_LINE)
e, sent, tab, job = engine_with(['```tool\nread path="a"\n```', '```tool\nread path="b"\n```', LONG])
job["prompt"] = "read them"
_big = e.run_tool
async def _bigrun(job, ws, state, name, args, blocks, custom):
    return "y" * 5000 if args.get("path") == "b" else "small"
e.run_tool = _bigrun
asyncio.run(e.agent_loop(tab, job))
assert not sent[1].endswith(f.AGENT_TOOL_LINE) and f.AGENT_TOOL_LINE in sent[2] and sent[2].endswith("\nYour task: read them"), [s[-120:] for s in sent]
# ascii looks in a chat default to about 4,000 characters, whatever the page size
import desktop
from PIL import Image as _AImg
_ap = os.path.join(tempfile.mkdtemp(), "big.png")
_AImg.effect_noise((1600, 900), 80).convert("RGB").save(_ap)
desktop.ASCII_BUDGET = f.ASCII_CHAT
_art = desktop.picture({"mode": "ascii"}, _ap).split(desktop.PART_BREAK)[0]  # the art's own message
assert len(_art) <= f.ASCII_CHAT + 200 and f.ASCII_CHAT <= 12000, len(_art)

# 11-12 S3: steps aimed at a window that wasn't found are skipped for the rest of that reply
_bad = 'desktop action="{}" window="Made Up - Chrome"'
_reply = "".join(f'```tool\n{_bad.format(a)}\n```\n' for a in ("click", "key", "type"))
e, sent, tab, job = engine_with([_reply] + [LONG] * 4)
_ran = []
async def _missing(job, ws, state, name, args, blocks, custom):
    _ran.append(args.get("action"))
    raise agent.ToolError('no window with "Made Up - Chrome" in its title')
e.run_tool = _missing
job["prompt"] = "rename the slides"
asyncio.run(e.agent_loop(tab, job))
assert _ran == ["click"] and any("Skipped 2 more step(s)" in s for s in sent), (_ran, sent[-1][-300:])

# 2.1.89 #25: an empty reply is asked for again, never an answer; work with no done block ends "unfinished"
e, sent, tab, job = engine_with(['```tool\nread path="a"\n```', "", LONG])
job["prompt"] = "make the periodic table"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert any("no readable text" in s for s in sent) and result.startswith("a.png"), sent
e, sent, tab, job = engine_with(['Pasting.\n```tool\nread path="a"\n```', "Almost there.", "Still going.", "Nearly."])
job["prompt"] = "make the periodic table"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert job.get("unfinished") and "error" not in job and result.startswith("Unfinished:") and "Steps that ran:" in result \
    and "Nearly." in result, (job.get("error"), result)

# API mode: copies.json keeps each copy's window choice; old {name: slot} entries still read; main is ""
_cf, _of = f.COPIES_FILE, f.OPTS_FILE
f.COPIES_FILE = f.Path(tempfile.mkdtemp()) / "copies.json"
f.OPTS_FILE = f.COPIES_FILE.with_name("copy_options.json")
f.COPIES_FILE.write_text('{"Work": 1, "Two": 2}', "utf-8")
assert f.window_on("Work") and f.window_on("")
f.set_window("Work", False); f.set_window("", False)
assert not f.window_on("Work") and f.window_on("Two") and not f.window_on("")
assert f.load_copies() == {"Work": 1, "Two": 2}, f.load_copies()
f.set_window("Work", True); f.set_window("", True)
assert json.loads(f.COPIES_FILE.read_text("utf-8")) == {"Work": 1, "Two": 2}
# 5: no copy starts with less than 1 GB free
_fr = f.free_ram
assert 0 < _fr() < 99
f.free_ram = lambda: 0.4
try:
    f.COPIES_FILE.write_text('{"Far": 90}', "utf-8"); f.launch_copy("Far")
    raise AssertionError("started with 0.4 GB free")
except ValueError as _e:
    assert "0.4 GB" in str(_e)
f.free_ram = _fr
f.COPIES_FILE, f.OPTS_FILE = _cf, _of

# 1: another copy's port is asked with the token (it answers 401 without one)
import http.server, threading as _th
class _H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.headers.get("X-Fountainhead-Token") == agent.api_token()
        self.send_response(200 if ok else 401); self.end_headers(); self.wfile.write(b'{"version": "x"}')
    def log_message(self, *a): pass
_srv = http.server.HTTPServer(("127.0.0.1", 0), _H)
_th.Thread(target=_srv.serve_forever, daemon=True).start()
assert f.copy_api(_srv.server_port, "/api/telemetry") == {"version": "x"}
_srv.shutdown()

# 2: a new copy takes the main copy's settings; a program's approval with no window fails at once
_tmp = f.Path(tempfile.mkdtemp())
(_tmp / "main").mkdir(); (_tmp / "main" / "settings.json").write_text('{"agent_ask": false, "agent_steps": 80, "limit_at": {}}', "utf-8")
_saved = f.COPY, f.SETTINGS, f.MAIN_HOME
f.COPY, f.SETTINGS, f.MAIN_HOME = "Work", _tmp / "settings.json", _tmp / "main"
_s = f.load_settings()
assert _s["agent_ask"] is False and _s["agent_steps"] == 80 and "limit_at" not in json.loads(f.SETTINGS.read_text("utf-8")), _s
f.COPY, f.SETTINGS, f.MAIN_HOME = _saved
_e2 = f.Engine.__new__(f.Engine)
_ui = f.T["ui_clients"]; f.T["ui_clients"] = 0
_out = asyncio.run(f.Engine.run_tool(_e2, {"id": "t", "source": "API", "provider": "chatgpt", "once": {"agent_ask": True}},
                                      ".", {"allowed": set()}, "write", {"path": "a"}, {"CONTENT": "x"}, {}))
f.T["ui_clients"] = _ui
assert "no Fountainhead window is open" in _out, _out

# 3: a reply that is only the site's error is asked for again
assert f.SITE_ERROR.search("This response couldn't load")
e, sent, tab, job = engine_with(["This response couldn't load."] + [LONG] * 4)
job["prompt"] = "list the files"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert any("didn't reach me" in s for s in sent), sent

# every route the handlers answer is in the guide's ROUTES, and every ROUTES entry is a real route
import inspect, re as _re
_found = set()
for _cls, _port in ((f.In, "IN"), (f.Out, "OUT"), (f.UI, "UI")):
    for _m in ("do_GET", "do_POST"):
        if not hasattr(_cls, _m):
            continue
        _src = inspect.getsource(getattr(_cls, _m))
        _found |= {(_port, _m[3:], x) for x in _re.findall(r'(?:\bp|u\.path|\.path)\s*(?:==|!=)\s*"(/[^"]*)"', _src)}
        _found |= {(_port, _m[3:], x) for g in _re.findall(r'\bp in \(([^)]*)\)', _src) for x in _re.findall(r'"(/[^"]*)"', g)}
        _found |= {(_port, _m[3:], x + "NAME") for x in _re.findall(r'startswith\("(/[^"]*)"\)', _src)}
_found -= {("UI", "GET", x) for x in ("/", "/logo.png", "/vendor/NAME", "/api/guide")}  # the window's own files; the guide is ANY
_doc = {(a, b, c) for a, b, c, *_ in f.ROUTES if a != "ANY"}
assert _found == _doc, ("not in ROUTES (document it):", sorted(_found - _doc), "in ROUTES but not handled:", sorted(_doc - _found))
_g = f.guide_text("In")
assert all(f"{m} {p_}" in _g for _, m, p_, *_ in f.ROUTES) and "never copies.json" in _g

# migrate_copies: the 2.1.92 objects and "" key become {name: slot} plus copy_options.json; a plain file stays as it is
_cf, _of = f.COPIES_FILE, f.OPTS_FILE
f.COPIES_FILE = f.Path(tempfile.mkdtemp()) / "copies.json"
f.OPTS_FILE = f.COPIES_FILE.with_name("copy_options.json")
f.COPIES_FILE.write_text('{"Copy 1": 1, "Copy 2": {"slot": 2, "window": false}, "": {"slot": 0, "window": false}}', "utf-8")
f.migrate_copies()
assert json.loads(f.COPIES_FILE.read_text("utf-8")) == {"Copy 1": 1, "Copy 2": 2}
assert json.loads(f.OPTS_FILE.read_text("utf-8")) == {"Copy 2": {"window": False}, "": {"window": False}}
assert not f.window_on("Copy 2") and not f.window_on("") and f.window_on("Copy 1")
f.OPTS_FILE.unlink()
f.COPIES_FILE.write_text('{"Copy 1": 1}', "utf-8")
_before = f.COPIES_FILE.read_text("utf-8")
f.migrate_copies()
assert f.COPIES_FILE.read_text("utf-8") == _before and not f.OPTS_FILE.exists()
# providers per copy: saved, all = default, a bad list refused
f.set_providers("Copy 1", ["chatgpt"])
assert f.copy_providers("Copy 1") == ["chatgpt"] and f.copy_providers("Nobody") is None
f.set_providers("Copy 1", list(f.PROVIDERS))
assert f.copy_providers("Copy 1") is None
for _bad in ([], ["bard"], "chatgpt"):
    try:
        f.check_providers(_bad)
        raise AssertionError(_bad)
    except ValueError:
        pass
f.COPIES_FILE, f.OPTS_FILE = _cf, _of

# the engine opens only the copy's providers; ensure() opens one on its first job; idle_close puts it away again
_e3 = f.Engine.__new__(f.Engine)
_e3.ctx, _e3.headless, _e3.tabs, _e3.adding, _e3.used = {}, {}, [], __import__("collections").Counter(), {}
_e3.ready = {k: asyncio.Event() for k in f.PROVIDERS}
_opened, _closed = [], []
async def _restart(k):
    _opened.append(k); _e3.ctx[k] = object(); _e3.headless[k] = True; _e3.ready[k].set(); f.LAZY.discard(k)
async def _close(k):
    _closed.append(k); _e3.ctx.pop(k, None)
_e3.restart, _e3.close = _restart, _close
_cp = f.copy_providers
f.copy_providers = lambda name=None: ["chatgpt"]
f.LAZY.clear(); f.LAZY.update({"gemini", "grok"})
asyncio.run(_e3.ensure("chatgpt"))
assert _opened == []  # listed: already open, nothing to do
asyncio.run(_e3.ensure("gemini"))
assert _opened == ["gemini"] and "gemini" not in f.LAZY and _e3.ready["gemini"].is_set()
_e3.used["gemini"] = 0  # long idle
_stop = __import__("threading").Event()
_sleep = asyncio.sleep
async def _one(stop):  # one round of idle_close
    async def _tick(s):
        _stop.set() if s == 60 and _e3.__dict__.setdefault("_t", 0) else None
        _e3._t = 1
    f.asyncio.sleep = _tick
    try:
        await _e3.idle_close(_stop)
    finally:
        f.asyncio.sleep = _sleep
asyncio.run(_one(_stop))
f.copy_providers = _cp
assert _closed == ["gemini"] and "gemini" in f.LAZY and not _e3.ready["gemini"].is_set(), (_closed, f.LAZY)
f.LAZY.clear()
_src = inspect.getsource(f.Engine.run)
assert "self.start(k) for k in active" in _src  # start-up opens only the listed ones
assert "_open_window()" in inspect.getsource(f.main)  # a second launch opens the window itself, not on a dying thread

_long_task = "make a new Minecraft world called Fountainhead " * 30
_r, _n = f.reanchor("x" * 5000, 0, _long_task)
assert _r.startswith("x" * 5000) and f.AGENT_TOOL_LINE in _r and "\nYour task: make a new Minecraft world" in _r and _r.endswith("...") and len(_r) < 5000 + len(f.AGENT_TOOL_LINE) + 640, _r[-700:]
assert f.reanchor("x" * 10, 0, _long_task) == ("x" * 10, 10)
assert "Your task:" not in f.reanchor("x" * 5000, 0)[0]
assert "Your task: fix the bug in parser.py]" in f.tool_reminder([], "fix the bug in parser.py") and "Your task" not in f.tool_reminder([])
print("reanchor task ok")
_12 = ("I've got the code excerpts from `desktop.py` and `test_agent.py`. What would you like me to do with them" + chr(8212) + "debug an issue, "
       "review the implementation, explain how it works, or modify the code?")
assert f.lost_task(_12, "add a look hint to desktop.py")
assert not f.lost_task("Which game mode do you want for the world Fountainhead, Survival or Creative?", "make a new Minecraft world called Fountainhead")
_tool1 = "```tool" + chr(10) + 'read path="desktop.py"' + chr(10) + "```"
e, sent, tab, job = engine_with([_tool1, _12, LONG])
job["prompt"] = "add a look hint to desktop.py"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert "Your task, again: add a look hint to desktop.py" in sent[2] and result.startswith("a.png"), sent
_tool2 = "```tool" + chr(10) + 'read path="a"' + chr(10) + "```"
e, sent, tab, job = engine_with([_tool2, "Which game mode do you want for the world Fountainhead, Survival or Creative?"])
job["prompt"] = "make a new Minecraft world called Fountainhead"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert result.startswith("Which game mode") and len(sent) == 2, sent
# the real wordings from Copy 8 #5 and Copy 4 #12; the second came in a done block, which isn't a finish either
assert f.lost_task("No code changes have been made. I'm ready to continue once you specify the task.", "add a 503")
_blk = ("Blocked: The original task description is missing from the available conversation. I can see the edits and test "
        "references, but cannot safely determine the intended next change. Please provide the original task.")
e, sent, tab, job = engine_with([_tool1, DONE.replace("Finished.", _blk), LONG])
job["prompt"] = "add a look hint to desktop.py"
result, steps = asyncio.run(e.agent_loop(tab, job))
assert "Your task, again: add a look hint to desktop.py" in sent[2] and result.startswith("a.png"), sent
assert not f.LOST_TASK_RE.search("Done: added the guest task test; the original task is complete.")
assert f.lost_task("Hi! What would you like me to help you with?", "give the read tool a line range")  # Copy 4 #14, on 2.1.107
print("lost task ok")
assert not f.lost_task("Should I also update the tests?", "fix the parser bug")  # a real question
assert not f.lost_task("Should I also update the tests?", "")  # no task to judge by

_wp = f.Path(tempfile.mkdtemp()) / "keep.json"
f.write_json(_wp, {"a": 1})
_real_fsync = f.os.fsync
def _full(fd):
    raise OSError(28, "No space left on device")
f.os.fsync = _full
try:
    f.write_json(_wp, {"a": 2})
    raise AssertionError("a failed write passed")
except OSError:
    pass
finally:
    f.os.fsync = _real_fsync
assert json.loads(_wp.read_text()) == {"a": 1} and [p.name for p in _wp.parent.iterdir()] == ["keep.json"]
f.write_text_atomic(_wp, "plain")
assert _wp.read_text() == "plain"
print("atomic app writes ok")
_uj = {"provider": "chatgpt", "said": []}
_us = [{"n": 1, "tool": "edit", "args": {"path": "fountainhead.py"}, "status": "done", "summary": "Edited fountainhead.py."},
       {"n": 2, "tool": "read", "args": {"path": "a"}, "status": "done", "summary": "[File page 1 of 3]\nmore"}]
_ut = f.Engine.unfinished(_uj, _us, "stopped")
assert "- edit fountainhead.py: Edited fountainhead.py.\n- read path=\"a\": [File page 1 of 3]" in _ut and "- \n+ " not in _ut and "edit edit" not in _ut, _ut
assert "Steps that ran:\n- read" in f.Engine.unfinished(_uj, [{"n": 1, "tool": "read", "args": {}, "status": "done", "summary": ""}], "x")  # no summary: no crash
print("unfinished summary ok")
e, sent, tab, job = engine_with(['```tool\nread path="a"\n```', '```tool\nread path="b"\n```', '```tool\nread path="c"\n```', LONG])
async def _big_read(job, ws, state, name, args, blocks, custom):
    return "x" * 40_000
e.run_tool = _big_read
job["prompt"] = "add the 503 to guard()"
asyncio.run(e.agent_loop(tab, job))
_warned = [s for s in sent if "You've read a lot without acting" in s]
assert len(_warned) == 1 and "your task: add the 503 to guard()" in _warned[0] and _warned[0] is sent[3], [s[-200:] for s in sent]
print("read volume ok")
# 11-20 (the user's rule: detect, don't wait): a started copy is known ready the moment it signals, and known dead
# the moment it exits; no timed polling
import ctypes as _ct, subprocess as _sp, sys as _sys
_k = _ct.windll.kernel32
_k.CreateEventW.restype = _k.OpenProcess.restype = _ct.c_void_p
_k.WaitForMultipleObjects.argtypes = [_ct.c_ulong, _ct.POINTER(_ct.c_void_p), _ct.c_int, _ct.c_ulong]
_here = os.path.dirname(os.path.abspath(f.__file__))
for _code, _want in ((f"import sys, time; sys.path.insert(0, {_here!r}); import fountainhead as f; f.signal_ready(); time.sleep(30)", 0),
                     ("raise SystemExit(3)", 1)):
    _port = 59990 - _want
    _ev = _k.CreateEventW(None, True, False, f.ready_event_name(_port))
    _p = _sp.Popen([_sys.executable, "-c", _code], env={**os.environ, "FOUNTAINHEAD_UI_PORT": str(_port)})
    _h = _k.OpenProcess(0x00100000, False, _p.pid)
    assert _k.WaitForMultipleObjects(2, (_ct.c_void_p * 2)(_ev, _h), False, 0xFFFFFFFF) == _want
    _p.kill()
assert "time.sleep(1)" not in open(f.__file__, encoding="utf-8").read().split("def launch_copy")[1].split("def list_copies")[0]
# 11-20 (live test): "running" is a LISTENING port only; a client connection or TIME_WAIT on it isn't a copy
import socket as _so
_srv = _so.socket(); _srv.bind(("127.0.0.1", 0)); _srv.listen(); _lp = _srv.getsockname()[1]
_cli = _so.create_connection(("127.0.0.1", _lp)); _acc, _ = _srv.accept()
_cp = _cli.getsockname()[1]  # the client's own port: connected, not listening
assert _lp in f.listening_ports() and _cp not in f.listening_ports(), (_lp, _cp)
_cli.close(); _acc.close(); _srv.close()
assert _lp not in f.listening_ports()
print("audit ok")
