"""Every JavaScript snippet fountainhead.py runs inside the sites (POLL_JS, FORM_JS, ...) must at least parse: one
stray line break in a string broke reply reading for every provider and no other test noticed."""
import os
import subprocess
import tempfile

os.environ["FOUNTAINHEAD_HOME"] = tempfile.mkdtemp()
import fountainhead as f  # noqa: E402


def parses(code):
    path = os.path.join(tempfile.mkdtemp(), "snippet.js")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(code)
    r = subprocess.run(["node", "--check", path], capture_output=True, text=True)
    return not r.returncode, (r.stderr.strip().splitlines() or ["?"])


names = [n for n in dir(f) if n.endswith(("_JS", "_FN")) and isinstance(getattr(f, n), str)]
assert names, "no *_JS snippets found"
bad = []
for n in names:
    js = getattr(f, n)
    # a whole snippet (an arrow function), or a piece spliced into others (MD_JS, QUICK_FN)
    ok, err = parses("(" + js + ");\n")
    if not ok:
        ok, err = parses("(() => {\n" + js + "\n});\n")
    if not ok:
        bad.append(f"{n}: " + " | ".join(line for line in err if "Error" in line or "^" in line)[:300])
assert not bad, "\n".join(bad)
print(f"js ok ({len(names)} snippets)")


# ---- the page scripts on a real page: this project's tests have passed on scripts that never ran in a browser ----
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(f.Path.home() / ".fountainhead" / "browsers")  # the real one: a test home has none
try:
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    browser = pw.chromium.launch(channel="chromium", headless=True)
except Exception as e:  # no browser on this machine: the parse check above still ran
    print(f"page scripts not run: {f.first_line(e)}")
    raise SystemExit(0)
p = f.PROVIDERS["chatgpt"]
args = [p["reply"], p["user"]]
page = browser.new_page()
PAGE = """<body><nav><a href="/c/1">Limit of messages per hour fix</a></nav>
<li data-message-role="user">quoted: you reached our limit of messages per hour</li>
<li data-message-role="assistant" data-fh-seen>an old answer about the limit of messages per hour</li>
<div contenteditable="true" role="textbox">pasted text: messages per hour, quick check to keep</div>
%s</body>"""
page.set_content(PAGE % "")  # a chat all about this notice is not this notice
assert page.evaluate(f.QUICK_JS, args) == "", page.evaluate(f.QUICK_JS, args)
assert not f.SITE_LIMIT_RE.search(page.evaluate(f.PAGE_TEXT_JS, args)), page.evaluate(f.PAGE_TEXT_JS, args)
page.set_content(PAGE % "<div><span>We're doing a quick check to keep ChatGPT reliable. Try again in 5 minutes.</span></div>")
note = page.evaluate(f.QUICK_JS, args)  # the block on job 502's screenshot
_refused = "The message you submitted was too long, please edit it and resubmit."
_block = page.content()
page.set_content(PAGE % f'<div><div>{_refused}</div><button>Retry</button></div>')  # the box on the 11-05 screenshot
_note = page.evaluate(f.QUICK_JS, args)
assert f.SITE_TOO_LONG_RE.search(_note) and not f.SITE_LIMIT_RE.search(_note), _note
page.set_content(PAGE % f'<li data-message-role="user">{_refused}</li>')  # a chat quoting it isn't refused
assert page.evaluate(f.QUICK_JS, args) == "", "a message that quotes the refusal"
page.set_content(_block)
assert f.SITE_LIMIT_RE.search(note) and f.cooldown_from(note) == 300, note
assert f.SITE_LIMIT_RE.search(page.evaluate(f.PAGE_TEXT_JS, args))
page.set_content(PAGE % '<li data-message-role="assistant">You\'ve reached our limit of messages per hour.</li>')
assert f.SITE_LIMIT_RE.search(page.evaluate(f.PAGE_TEXT_JS, args)), "a notice in the new reply's place"  # a short new one counts
long_reply = "the limit of messages per hour is what this long answer is about. " * 10
page.set_content(PAGE % f'<li data-message-role="assistant">{long_reply}</li>')
assert not f.SITE_LIMIT_RE.search(page.evaluate(f.PAGE_TEXT_JS, args))  # an answer that quotes it isn't one


def raw_with(mapping, current):
    page.goto("about:blank")
    page.evaluate("""([mapping, current]) => {
      window.fetch = async u => ({ok: true, status: 200, json: async () => u.includes('session') ? {accessToken: 't'} : {mapping, current_node: current}});
    }""", [mapping, current])
    script = f.RAW_JS.replace("(location.pathname.match(/\\/c\\/([\\w-]+)/) || [])[1]", "'abc'")
    assert script != f.RAW_JS
    return page.evaluate(script)


def msg(role, text, parent, ctype="text", **meta):
    return {"message": {"author": {"role": role}, "content": {"content_type": ctype, "parts": [text]}, "metadata": meta}, "parent": parent}


chat = {"r": {"message": None, "parent": None}, "u": msg("user", "hello", "r"), "a0": msg("assistant", "older answer", "u"),
        "u2": msg("user", "next", "a0"), "a1": msg("assistant", "The relay exposes it.", "u2"),
        "t": msg("assistant", "thinking", "a1", ctype="thoughts"), "a2": msg("assistant", '```tool\nls path="."\n```', "t"),
        "a3": msg("assistant", "", "a2")}
got = raw_with(chat, "a3")  # narration in its own message, the block in the next, an empty one last: the log's three failures
assert got["text"] == 'The relay exposes it.\n\n```tool\nls path="."\n```' and not got["reason"], got
got = raw_with(chat, "u2")  # not saved yet: says so, never the answer before
assert got["text"] is None and "no current text answer" in got["reason"], got
# a dialog whose only choices are close (or sign in) is closed; one that asks something is not
_poll = [p["reply"], 0, p["busy"], p["user"]]
page.set_content('<body><div role="dialog"><p>Sign in to save chats</p><button>Sign in</button><button aria-label="Close"></button></div></body>')
_st = page.evaluate(f.POLL_JS, _poll)
assert _st["dismissable"] and page.locator("[data-fh-close]").count() == 1, _st
page.set_content('<body><div role="dialog"><p>Are you 18 or older?</p><button>Yes</button><button>No</button><button>Close</button></div></body>')
assert not page.evaluate(f.POLL_JS, _poll)["dismissable"]
page.set_content("<body><div><div>This response couldn't load</div><button>Retry</button></div></body>")
assert "couldn't load" in page.evaluate(f.POLL_JS, _poll)["failure"]
# 11-23: the dialog that took the prompt box's click is named; none open gives ""
page.set_content('<body><div role="dialog"><p>Log in or   sign up</p></div><textarea></textarea></body>')
assert page.evaluate(f.COVER_JS) == "Log in or sign up", page.evaluate(f.COVER_JS)
page.set_content('<body><textarea></textarea></body>')
assert page.evaluate(f.COVER_JS) == ""
browser.close()
pw.stop()
print("page scripts ok on a real page")
