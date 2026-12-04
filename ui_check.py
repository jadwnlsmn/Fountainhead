"""Visual check of ui.html, the way a person sees it: renders the window at a full and a narrow size in every
state (chat, sign-in view, running, guide, telemetry), fails when a key part is squashed, covered or off
screen, and saves a screenshot of each state to ui_check_out/ to look at. Also flags a class name styled both
on its own and inside another element (".bar {" and "#signin .bar {"): that clash squashed the sign-in header.
Uses Fountainhead's own Chromium; no Fountainhead server needed (the API is stubbed)."""
import asyncio
import base64
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "ui_check_out"
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".fountainhead" / "browsers"))

def frame():  # a 1000x760 grey picture stands in for a live site frame
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1000, 760), (235, 235, 235)).save(buf, "JPEG")
    return buf.getvalue()


_UNUSED = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAx"
    "NDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAI"
    "AQEAAD8AKp//2Q==")
STATUS = {"state": "ready", "detail": "", "progress": None, "accounts": {"chatgpt": True, "gemini": False, "grok": True},
          "current": {}, "text_only": True, "page_chars": 12000, "workspace": "", "device": "test", "agent_ask": False,
          "agent_steps": 40, "cooldown": {}, "sent_hour": {"chatgpt": 63, "grok": 118}, "menus": {}, "broken": {"grok": "Send button not found"}}
TELEMETRY = {**STATUS, "providers": {"chatgpt": "ChatGPT", "gemini": "Gemini", "grok": "Grok"},
             "ports": {"in": 51710, "out": 51711, "ui": 51712}, "health": {}, "tabs": [], "queue": 0, "inflight": 0,
             "version": "test", "windows": 1, "reliability": {"chatgpt": {"jobs": 50, "edited": 21, "failed": 12, "step_s": 61,
             "reasons": [["edit needs OLD and NEW blocks", 9], ["No reply appeared within 60s.", 3]]}}, "paths": {"data": "C:/data", "history": "C:/data/h.jsonl", "log": "C:/data/log"}, "history": 0, "log": []}
JOBS = [{"id": 7, "provider": "chatgpt", "chat": "new", "source": "API", "prompt": "Build the Dropzone acceptance test",
         "state": "running", "started": 0}]


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/":
            return self.send((HERE / "ui.html").read_bytes(), "text/html; charset=utf-8")
        if p == "/logo.png":
            return self.send((HERE / "logo.png").read_bytes(), "image/png")
        if p.startswith("/vendor/") and (HERE / p.lstrip("/")).is_file():  # the bundled KaTeX and marked
            ctype = {".js": "application/javascript", ".css": "text/css", ".woff2": "font/woff2"}.get(Path(p).suffix, "application/octet-stream")
            return self.send((HERE / p.lstrip("/")).read_bytes(), ctype)
        if p == "/api/events":  # one status, then the stream stays open
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(f"event: status\ndata: {json.dumps(STATUS)}\n\n".encode())
            self.wfile.flush()
            threading.Event().wait(60)
            return
        if p == "/api/screen":
            return self.send(frame(), "image/jpeg")
        return self.send({"/api/telemetry": TELEMETRY, "/api/jobs": JOBS, "/api/prompts": [], "/api/chats": {},
                          "/api/models": {}, "/api/tools": {}, "/api/alltools": [{"name": "read", "what": "Read a file."}, {"name": "powershell", "what": "Run a command."}], "/api/target": {"name": "", "running": 2, "this": "", "conflict": False},
                          "/api/copies": [{"name": "", "slot": 0, "ports": {"in": 51710}, "running": True, "this": True, "state": "ready", "accounts": ["ChatGPT"]},
                                          {"name": "Work", "slot": 1, "ports": {"in": 51720}, "running": False, "this": False}]}.get(p, {}))

    def do_POST(self):
        p = self.path.split("?")[0]
        if p == "/api/personalize":
            length = int(self.headers.get("Content-Length", 0))
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self.send({"error": "Invalid request body"})
            if body.get("provider") != "chatgpt":
                return self.send({"error": "Unsupported provider"})
            return self.send({"ok": True})
        self.send({"ok": True})


# key parts per state: each must be visible, at least 12px tall, inside the window and not covered
STATES = {
    "chat": ("showView('chat')", ["header h1", "#input", "aside .pcard", "nav button[data-view='guide']",
                                   "nav button[data-view='running']"]),
    "math": ("showView('chat'); newChat(); addMsg('assistant', ['Inline $a^2+b^2=c^2$', '$$'+String.fromCharCode(92)+'int_0^1 x'+String.fromCharCode(92)+',dx = '+String.fromCharCode(92)+'tfrac12$$', 'Also '+String.fromCharCode(92)+'(x_1'+String.fromCharCode(92)+').', 'It costs $5 and $6.', '```text', '$not math$', '```'].join(String.fromCharCode(10)+String.fromCharCode(10)))",
             ["#col .msg.assistant .body"]),
    "signin": ("on_screen({provider: 'chatgpt', kind: 'signin', n: 1, w: 1000, h: 760}); signinForm({site: 'auth.openai.com', "
               "title: 'Welcome back', heads: ['Welcome back'], notes: ['Incorrect email or password.'], captcha: false, "
               "fields: [{id: 1, label: 'Email address', type: 'email'}, {id: 2, label: 'Password', type: 'password'}], "
               "buttons: [{id: 6, text: 'OpenAI'}, {id: 5, text: 'Forgot password?'}, {id: 3, text: 'Continue'}, "
               "{id: 7, text: 'Create account'}, {id: 4, text: 'Continue with Google'}, {id: 8, text: 'Continue with Apple'}]})",
               ["#signin .sbar b", "#signin [data-sact='close']", "#signinForm h3", "#signinForm input[type=email]",
                "#signinForm input[type=password]", "#signinForm .acts button.main", "#signinForm .acts button.way",
                "#signinForm .links button", "#signinForm .note.err", "#signinPeek"]),
    "running": ("on_screen({provider: 'gemini', done: true}); showView('running')", ["#runningList .jobrow", "#runningList button"]),
    "guide": ("showView('guide')", ["#guide h2, #guide b"]),
    "approval": ("showView('chat'); showPrompt({id: 1, kind: 'approval', provider: 'chatgpt', task: 7, tool: 'powershell', text: 'Remove-Item old.log'})",
                 [".prompt b", ".prompt [data-ok='1']", ".prompt [data-ok='0']", ".prompt .more-allow summary", "#input"]),
    "toolspanel": ("showView('chat'); closePanel(); $('tbTools').click()", ["#toolbar #tbTools", "#toolbar #tbFolders", "#toolbar #tbMemory", "#tbPanel .trow b", "#tbPanel [data-p='tools']"]),
    "folderspanel": ("closePanel(); $('tbFolders').click()", ["#tbPanel [data-f='pick']", "#tbPanel [data-f='add']"]),
    "memory": ("closePanel(); active = 'x1'; renderToolbar(); $('tbMemory').click()", ["#memDialog h3", "#memText", "#memDialog [data-mem='save']"]),
    "dialog": ("void ask('Sign out of ChatGPT?', 'Fountainhead forgets this login.', 'Sign out', true)",
               ["#fhDialog h3", "#fhDialog p", "#fhDialog [data-dlg='yes']", "#fhDialog [data-dlg='no']"]),
    "telemetry": ("showView('tel')", ["#tel .card", "#tel .rel b", "#copyList .copy-row b", "#copyStart", "[data-copyopen]"]),
    "personalize": ("showView('tel'); personalizeChatGPTBusy = false; personalizeChatGPTMessage = 'Done: ChatGPT now knows the setup.'; refreshTel()",
                    ["#personalizeCard h3", "#personalizeChatGPT", "#personalizeStatus"]),
}
CHECK_JS = r"""sels => sels.map(sel => {
  const e = [...document.querySelectorAll(sel)].find(x => x.getClientRects().length);
  if (!e) return `${sel}: not shown`;
  const r0 = e.getBoundingClientRect();
  if (r0.left < 0 || r0.right > innerWidth + 1) return `${sel}: off screen (sideways)`;
  if (r0.top < 0 || r0.bottom > innerHeight + 1) e.scrollIntoView({block: 'nearest'});  // below the fold of a scrolling page is fine
  const r = e.getBoundingClientRect();
  if (r.height < 12) return `${sel}: squashed to ${r.height.toFixed(0)}px tall`;
  if (r.width < 8) return `${sel}: squashed to ${r.width.toFixed(0)}px wide`;
  if (r.top < 0 || r.left < 0 || r.bottom > innerHeight + 1 || r.right > innerWidth + 1) return `${sel}: off screen`;
  const box = e.parentElement && e.parentElement.getBoundingClientRect();  // must fit inside what holds it
  if (box && (r.right > box.right + 1 || r.left < box.left - 1 || r.bottom > box.bottom + 1)) return `${sel}: sticks out of its container`;
  const x = Math.min(innerWidth - 1, r.left + Math.min(r.width / 2, 20)), y = r.top + r.height / 2;
  const hit = document.elementFromPoint(x, y);
  if (hit && hit !== e && !e.contains(hit) && !hit.contains(e)) return `${sel}: covered by <${hit.tagName.toLowerCase()} class="${hit.className}">`;
  return '';
}).filter(Boolean)"""


def class_clashes(html):
    """Class names styled on their own (".bar {") and also inside another selector ("#signin .bar {")."""
    css = "\n".join(re.findall(r"<style>(.*?)</style>", html, re.S))
    alone, nested = set(), set()
    for sel in re.findall(r"([^{}]+)\{", css):
        for part in sel.split(","):
            part = part.strip()
            if re.fullmatch(r"\.[\w-]+(?::[\w-]+)?", part):
                alone.add(part.split(":")[0][1:])
            if re.match(r"#[\w-]+\s", part):  # inside a component with its own id, like "#signin .bar"
                nested.update(re.findall(r"\s\.([\w-]+)", part))
    return sorted(alone & nested)


async def settled(page, sels):
    problems = await page.evaluate(CHECK_JS, sels)
    other_problems = [p for p in problems if not p.endswith(": not shown")]
    elapsed = 0
    while any(p.endswith(": not shown") for p in problems) and elapsed < 3000:
        await page.wait_for_timeout(250)
        elapsed += 250
        problems = await page.evaluate(CHECK_JS, sels)
    return other_problems + [p for p in problems if p.endswith(": not shown")]


async def main():
    from playwright.async_api import async_playwright
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    OUT.mkdir(exist_ok=True)
    problems = [f"class '{c}' is styled both alone and inside another element" for c in class_clashes(
        (HERE / "ui.html").read_text(encoding="utf-8"))]
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chromium")  # the full Chromium Fountainhead already has
        for w, h in ((1280, 800), (600, 800)):
            page = await browser.new_page(viewport={"width": w, "height": h})
            errors = []
            page.on("pageerror", lambda e: errors.append(f"{e} | {(e.stack or '').splitlines()[1:3]}"))
            await page.goto(url)
            await page.wait_for_timeout(800)
            for name, (setup, sels) in STATES.items():
                await page.evaluate(setup)
                await page.wait_for_timeout(300)
                if w < 720 and name == "chat":  # narrow: the chat list is a drawer, the conversation is what shows
                    sels = [s for s in sels if not s.startswith(("aside", "nav"))]
                if name == "signin" and await page.evaluate("[...document.querySelectorAll('#signinForm button')].some(b => b.textContent.trim() === 'OpenAI')"):
                    problems.append(f"{w}x{h} signin: shows the page's stray 'OpenAI' link as a button")
                leaks = await page.evaluate("[...document.querySelectorAll('[hidden]')].filter(e => e.getClientRects().length)"
                                            ".map(e => e.id || e.className || e.tagName)")
                problems += [f"{w}x{h} {name}: marked hidden but still on screen: {x}" for x in leaks]
                for msg in await settled(page, sels):
                    problems.append(f"{w}x{h} {name}: {msg}")
                if name == "math":
                    math_checks = await page.evaluate("""() => ({
                      mathCount: document.querySelectorAll('#col .msg.assistant .body code.math').length,
                      codePreserved: [...document.querySelectorAll('#col .msg.assistant .body pre code')]
                        .some(e => e.textContent.includes('$not math$')),
                      displayInsideBubble: (() => {
                        const e = document.querySelector('#col .msg.assistant .body code.math.display');
                        const b = e?.parentElement;
                        return !!e && !!b && e.getBoundingClientRect().right <= b.getBoundingClientRect().right + 1 &&
                          e.scrollWidth >= e.clientWidth;
                      })()
                    })""")
                    await page.wait_for_timeout(700)  # the bundled KaTeX loads from the app, not a CDN (105)
                    if not await page.evaluate("document.querySelectorAll('#col .msg.assistant .body .katex').length >= 3"):
                        problems.append(f"{w}x{h} math: the bundled KaTeX didn't render the math")
                    if math_checks["mathCount"] != 3:
                        problems.append(f"{w}x{h} math: expected 3 math elements, got {math_checks['mathCount']}")
                    if not math_checks["codePreserved"]:
                        problems.append(f"{w}x{h} math: fenced code was parsed as math")
                    if not math_checks["displayInsideBubble"]:
                        problems.append(f"{w}x{h} math: display math overflows its bubble or lacks internal overflow")
                await page.screenshot(path=str(OUT / f"{name}-{w}.png"))
                await page.evaluate("$('fhDialog').open && $('fhDialog').close(); $('memDialog').open && $('memDialog').close(); closePanel(); $('prompts').replaceChildren()")
            if w == 1280:  # currency must not be parsed as math; model errors must be recoverable
                checks = await page.evaluate("""async () => {
                  const currency = inline('costs $5 and $6');
                  const equation = inline('equation $x+1$');
                  models[prov] = {models: [], error: 'Model list unavailable'};
                  renderModels();
                  const error = $('modelError');
                  const errorVisible = !error.hidden && error.innerText.includes('Model list unavailable');
                  const originalFetch = window.fetch;
                  let calls = 0;
                  window.fetch = (url, ...args) => {
                    if (url === '/api/models') {
                      calls++;
                      return Promise.resolve({ok: true, json: () => Promise.resolve({
                        [prov]: {models: [], error: 'Still unavailable'}
                      })});
                    }
                    return originalFetch(url, ...args);
                  };
                  error.querySelector('button')?.click();
                  await new Promise(resolve => setTimeout(resolve, 30));
                  window.fetch = originalFetch;
                  return {
                    currencyPlain: !currency.includes('class="math'),
                    equationRecognized: equation.includes('class="math'),
                    errorVisible,
                    retryWorked: calls === 1 && !$('modelError').hidden &&
                      $('modelError').innerText.includes('Still unavailable')
                  };
                }""")
                for key, ok in checks.items():
                    if not ok:
                        problems.append(f"regression check {key} failed: {checks}")
                marked = await page.evaluate("""() => {  // 107: the bundled marked finds the blocks
                  const h = mdx('| a | b |\\n|---|---|\\n| 1 | $x$ |\\n\\n- one\\n  - nested\\n\\n<img src=x onerror=alert(1)>\\n\\n[w](https://e.org/a_(b))');
                  const d = document.createElement('div'); d.innerHTML = h;
                  return {loaded: !!window.marked?.lexer, table: !!d.querySelector('table td code.math'),
                          nested: !!d.querySelector('ul li ul li'), noRawHtml: !d.querySelector('img'),
                          paren: d.querySelector('a')?.getAttribute('href') === 'https://e.org/a_(b)'};
                }""")
                problems += [f"marked check {k} failed: {marked}" for k, ok in marked.items() if not ok]
            if w == 1280:  # behaviour, the way a person meets it
                # 11-11: a new chat starts with tools on (the user's test: name a folder, it works), whatever the last chat had
                await page.evaluate("showView('chat'); toolsOn = false; $('tools').setAttribute('aria-pressed', 'false'); newChat()")
                if not await page.evaluate("toolsOn && $('tools').getAttribute('aria-pressed') === 'true'"):
                    problems.append("a new chat doesn't start with tools on (11-11)")
                # a guest (signed-out) card offers Skip cooldown while the site's limit holds (no hourly-budget pacing since 11-22)
                await page.evaluate("status.cooldown = {...(status.cooldown || {}), gemini: Date.now() / 1000 + 600}; renderProvs()")
                await page.screenshot(path=str(OUT / 'guest-skip.png'))
                skip = await page.evaluate("[...document.querySelectorAll('[data-prov=gemini] [data-pact=clear]')].map(b => b.textContent)")
                if skip != ['Skip cooldown']:
                    problems.append(f"a waiting guest card has no Skip cooldown button: {skip}")
                await page.evaluate("delete status.cooldown.gemini; renderProvs()")
                await page.fill('#input', 'hello')
                await page.keyboard.press('Enter')
                await page.wait_for_timeout(600)
                last = await page.evaluate("(() => { const m = [...document.querySelectorAll('#col .msg.assistant')].pop();"
                                           " return m && {stop: !!m.querySelector('.stopbar'), text: m.innerText}; })()")
                await page.fill('#input', 'try again')  # a new chat whose first message failed: the next one must not hang
                await page.keyboard.press('Enter')
                await page.wait_for_timeout(600)
                if await page.evaluate("[...document.querySelectorAll('#col .msg.assistant')].some(m => m.querySelector('.stopbar'))"):
                    problems.append("after a failed first message, the next message hangs on 'Working' forever")
                if not last or last["stop"] or "Could not send" not in last["text"]:
                    problems.append(f"a message that could not be sent still looks like it is working: {last} (finding 10)")
            if w == 1280:  # a new chat you leave before the site lists it stays in the list, and comes back live
                kept = await page.evaluate("""() => { newChat(); addMsg('user', 'draft hello'); pendingNew = {prov, title: 'draft hello'};
                  switchPane('other'); const b = document.querySelector('#chats [data-draft]'); if (!b) return 'not listed';
                  b.click(); return document.querySelector('#col .msg.user')?.innerText.includes('draft hello') ? '' : 'not restored'; }""")
                if kept:
                    problems.append(f"leaving a new chat: {kept}")
                live = await page.evaluate("""() => { switchPane('c1'); addMsg('user', 'long task'); addMsg('assistant', null);
                  switchPane('c2'); active = 'c1';
                  es.dispatchEvent(new MessageEvent('transcript', {data: JSON.stringify({chat: 'c1', provider: prov,
                    messages: [{role: 'user', text: 'earlier'}, {role: 'assistant', text: 'old answer'}]})}));
                  const t = $('col').innerText; return t.includes('earlier') && t.includes('long task') && $('col').querySelector('.stopbar') ? '' : t; }""")
                if live:
                    problems.append(f"reopening a chat with a running reply lost it: {live[:200]}")
            problems += [f"{w}x{h} script error: {e}" for e in errors]
            await page.close()
        await browser.close()
    server.shutdown()
    for msg in problems:
        print("UI PROBLEM:", msg)
    print(f"screenshots in {OUT}")
    if problems:
        sys.exit(1)
    print("ui ok")


if __name__ == "__main__":
    asyncio.run(main())
