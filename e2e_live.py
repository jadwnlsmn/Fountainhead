"""Live end-to-end check of the REAL Fountainhead window, the way a person uses it, without taking the screen:
drives the installed app's own page (127.0.0.1:51712) in a hidden browser with a real ChatGPT tools task, sends
a second message while it works, and saves a screenshot plus the page's state every few seconds to e2e_out/.
Restores the default workspace afterwards. Run: python e2e_live.py   (then LOOK at every screenshot)"""
import asyncio
import json
import os
import shutil
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "e2e_out"
UI = "http://127.0.0.1:51712"
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".fountainhead" / "browsers"))

STATE_JS = r"""() => {
  const t = s => [...document.querySelectorAll(s)].map(e => e.innerText.trim()).filter(Boolean);
  const msgs = [...document.querySelectorAll('#col .msg')].map(m => ({
    role: m.classList.contains('user') ? 'user' : 'assistant', hidden: !m.getClientRects().length,  // what is on screen
    queued: !!m.querySelector('.queued-label'), streaming: m.classList.contains('streaming'),
    steps: m.querySelector('.steps summary')?.innerText || '', text: (m.querySelector('.body')?.innerText || '').slice(0, 600),
    actions: [...m.querySelectorAll('.actions button')].map(b => b.innerText)}));
  return {title: document.getElementById('title').innerText, status: document.getElementById('stText').innerText,
          msgs, dots: [...document.querySelectorAll('#chats .cdot')].map(d => d.title), running: t('#runCount')[0] || '0',
          prompts: t('#prompts .prompt b')};
}"""


def api(path, body=None):
    req = urllib.request.Request(UI + path, json.dumps(body).encode() if body is not None else None,
                                 {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


async def main():
    from playwright.async_api import async_playwright
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    ws = OUT / "workspace"
    ws.mkdir()
    (ws / "notes.txt").write_text("Dropzone v1 is done. Next: sign-in screen.\n", encoding="utf-8")
    (ws / "todo.md").write_text("- review\n- ship\n", encoding="utf-8")
    old = api("/api/telemetry").get("workspace") or ""
    api("/api/settings", {"workspace": str(ws)})
    log = []
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(channel="chromium")
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(UI + "/")
            await page.wait_for_timeout(2500)
            await page.click('.pcard[data-prov="chatgpt"]')
            await page.click('#newChat, button:has-text("New chat")')
            await page.wait_for_timeout(800)
            await page.click('#tools')  # tools on
            await page.wait_for_timeout(800)
            await page.fill('#input', "Use your tools: list the files in this folder with ls, then read notes.txt, "
                                      "then answer in one sentence what it says.")
            await page.keyboard.press("Enter")
            t0, second_sent, n = time.time(), False, 0
            while time.time() - t0 < 300:
                await page.wait_for_timeout(3000)
                st = await page.evaluate(STATE_JS)
                n += 1
                await page.screenshot(path=str(OUT / f"{n:03d}.png"))
                log.append({"t": round(time.time() - t0), **st})
                last = st["msgs"][-1] if st["msgs"] else {}
                if not second_sent and any(m["steps"] for m in st["msgs"]):  # it is working: talk to it mid-task
                    await page.fill('#input', "Also: how many files are in the folder?")
                    await page.keyboard.press("Enter")
                    second_sent = True
                if second_sent and st["status"].startswith("Ready") and last.get("role") == "assistant" \
                        and last.get("text") and not last.get("streaming") and st["running"] in ("0", ""):
                    break
            await page.click('nav button[data-view="running"]')
            await page.wait_for_timeout(1200)
            await page.screenshot(path=str(OUT / "running.png"))
            await page.click('nav button[data-view="chat"]')
            log.append({"errors": errors})
            await browser.close()
    finally:
        api("/api/settings", {"workspace": old})  # your default, back as it was
        (OUT / "log.json").write_text(json.dumps(log, indent=1), encoding="utf-8")
    states = [x for x in log if "msgs" in x]
    verdict = {
        "used tools": any(m["steps"] for x in states for m in x["msgs"]),
        "second message sent mid-task": any(len([m for m in x["msgs"] if m["role"] == "user"]) > 1 for x in states),
        "never two jobs at once": all(x["running"] in ("0", "", "1") for x in states),
        "never two replies working at once": all(sum(1 for m in x["msgs"] if m["role"] == "assistant" and not m["hidden"]
                                                     and not m["text"]) <= 1 for x in states),
        "queued label shown": any(m["queued"] for x in states for m in x["msgs"]),
        "queued label gone once answered": not any(m["queued"] for m in states[-1]["msgs"]) if states else False,
        "answered": bool(states and states[-1]["msgs"] and states[-1]["msgs"][-1]["text"]),
        "full answer (says what notes.txt says and that there are 2 files)": bool(states) and (lambda t: "sign" in t.lower()
            and ("2" in t or "two" in t.lower()))(" ".join(m["text"] for m in states[-1]["msgs"] if m["role"] == "assistant")),
        "no page errors": not log[-1].get("errors"),
    }
    for k, v in verdict.items():
        print(("PASS " if v else "FAIL ") + k)
    print(f"{len(log)} states, screenshots in {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
