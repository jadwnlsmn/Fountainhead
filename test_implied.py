"""Code blocks that name a file become writes, whatever format the AI used (11-23: guest ChatGPT showed whole
files as code instead of tool blocks, and nothing was saved)."""
import tempfile
from pathlib import Path

import agent

N = set(agent.TOOLS)
cases = {
    "label": ("Here it is:\n```html index.html\n<p>hi</p>\n```", [("index.html", "<p>hi</p>\n")]),
    "line before": ("**style.css**\n\n```css\nb{}\n```\nand `app.js`:\n```javascript\nlet a=1\n```",
                    [("style.css", "b{}\n"), ("app.js", "let a=1\n")]),
    "rendered page": ("I'll create `index.html`.\n\nHTML\n\nWrap linesCopy codePreview\n\n```\n<!DOCTYPE html>\n```",
                      [("index.html", "<!DOCTYPE html>\n")]),
    "first-line comment": ("```\n// src/main.js\nrun()\n```", [("src/main.js", "// src/main.js\nrun()\n")]),
    "shell is a command": ("Run it with Node.js:\n```bash\nnode app.js\n```", []),
    "language must fit": ("Uses Node.js.\n```html\n<b>x</b>\n```", []),
    "no name": ("```python\nprint(1)\n```", []),
    "url isn't a file": ("See https://example.com/page.html\n```html\n<i>x</i>\n```", []),
}
for what, (reply, want) in cases.items():
    text, calls = agent.split_reply(reply, N)
    got = [(c[1]["path"], c[2]["CONTENT"]) for c in calls]
    assert got == want, (what, got)
# a real tool block wins: no implied writes beside it
_, calls = agent.split_reply('```tool\nls path="."\n```\n```html index.html\n<p/>\n```', N)
assert [c[0] for c in calls] == ["ls"], calls
# cut off: written, marked, and the next block with the rest is appended (a whole new copy replaces it)
_, calls = agent.split_reply("index.html\n```html\n<html>\n<body>", N)
assert calls[0][1].get("_cut") == "yes", calls
with tempfile.TemporaryDirectory() as d:
    ws, state = agent.Workspace(d), {}
    out = agent.run(ws, state, *calls[0], 12000, {})
    assert "ended inside this file" in out, out
    _, more = agent.split_reply("Rest of index.html:\n```html\n</body>\n</html>\n```", N)
    agent.run(ws, state, *more[0], 12000, {})
    assert Path(d, "index.html").read_text() == "<html>\n<body>\n</body>\n</html>\n", Path(d, "index.html").read_text()
    _, again = agent.split_reply("index.html\n```html\n<html>\n<p>new</p>\n</html>\n```", N)
    agent.run(ws, state, *again[0], 12000, {})
    assert Path(d, "index.html").read_text() == "<html>\n<p>new</p>\n</html>\n"
print("implied writes ok")
# 11-26 #722: the tool name on its own line and its arguments on the next is the same call
_, calls = agent.split_reply('```tool\ndesktop\naction="key" window="W" keys="t"\n```', N)
assert calls == [("desktop", {"action": "key", "window": "W", "keys": "t"}, {})], calls
print("name-line calls ok")
# 3.1.8: done is the site check: a page this task wrote with a JS error is sent back, a clean one passes
import fountainhead
with tempfile.TemporaryDirectory() as d:
    ws = agent.Workspace(d)
    Path(d, "ok.html").write_text("<meta name=viewport content=\"width=device-width\"><p>fine</p>")
    Path(d, "bad.html").write_text("<script>nope()</script><div style='width:3000px'>x</div>")
    st = [{"tool": "write", "args": {"path": "ok.html"}, "status": "done"}]
    assert fountainhead.site_problems(ws, st) == "", fountainhead.site_problems(ws, st)
    got = fountainhead.site_problems(ws, st + [{"tool": "write", "args": {"path": "bad.html"}, "status": "done"}])
    assert "nope" in got and "sideways" in got and "390x844" in got, got
print("site check ok")
# 3.1.8: a plain block under "app.py printed:" is output, not app.py's new contents
with tempfile.TemporaryDirectory() as d:
    ws, state = agent.Workspace(d), {}
    Path(d, "app.py").write_text("print('Hello')\n")
    _, calls = agent.split_reply("I ran python app.py and it printed:\n```\nHello\n```", N)
    out = agent.run(ws, state, *calls[0], 12000, {}) if calls else "no call"
    assert Path(d, "app.py").read_text() == "print('Hello')\n", out
print("output block kept ok")
# 3.1.8: a read that failed is not cached as read
with tempfile.TemporaryDirectory() as d:
    ws, state = agent.Workspace(d), {}
    Path(d, "a.txt").write_text("one line\n")
    for _ in range(2):
        try:
            agent.run(ws, state, "read", {"path": "a.txt", "lines": "50-60"}, {}, 12000, {})
            raise AssertionError("no error")
        except agent.ToolError as e:
            assert "only" in str(e), e
print("failed read not cached ok")
# 3.1.8: a command can't change files outside the workspace through a relative path either
_r = [Path(tempfile.mkdtemp(), "ws").resolve()]
assert agent.outside_changes(r"Set-Content ..\..\x.txt hi", _r) and not agent.outside_changes(r"Set-Content sub\..\x.txt hi", _r)
print("relative escape ok")
