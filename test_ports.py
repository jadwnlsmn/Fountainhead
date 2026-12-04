"""Port self-check, no browser needed: python test_ports.py"""
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request

os.environ["FOUNTAINHEAD_HOME"] = tempfile.mkdtemp()
import fountainhead as f  # noqa: E402

f.IN_PORT, f.OUT_PORT, f.UI_PORT = 18765, 18766, 18767
f.serve()


def fake_engine():  # stands in for ChatGPT: streams one partial, then echoes the prompt back
    job = f.jobs.get()
    assert job["chat"] == "new" and job["source"] == "API" and job["provider"] == "chatgpt", job
    time.sleep(0.2)
    f.emit("partial", {"id": job["id"], "text": "H", "delta": "H"})
    f.finish({"id": job["id"], "prompt": job["prompt"], "response": job["prompt"].upper(),
              "chat": "https://chatgpt.com/c/x"}, job)


def call(port, path, body=None, headers=None):
    headers = {"X-Fountainhead-Token": f.agent.api_token(), **(headers or {})}  # the control API wants the token
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", None if body is None else body.encode(), headers,
                                 method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


threading.Thread(target=fake_engine, daemon=True).start()
stream = urllib.request.urlopen(f"http://127.0.0.1:{f.OUT_PORT}/stream?since=0")
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "hi", "chat": "new"})) == (202, {"id": 1, "guide": f.GUIDE_HINT})


def next_event():  # (name or None, data) of the next SSE frame, skipping comments
    name = None
    while True:
        line = stream.readline().decode().rstrip("\n")
        if line.startswith("event: "):
            name = line[7:]
        elif line.startswith("data: "):
            return name, json.loads(line[6:])


name, d = next_event()
assert name == "partial" and d["delta"] == "H", (name, d)
name, d = next_event()
assert name is None and d["response"] == "HI", (name, d)  # answers are plain messages

code, got = call(f.OUT_PORT, "/responses?since=0")
assert code == 200 and len(got) == 1 and got[0]["seq"] == 1 and got[0]["response"] == "HI", got
assert call(f.OUT_PORT, "/responses?since=1") == (200, [])
assert call(f.OUT_PORT, "/responses?since=0&limit=0")[1] == got[:1]  # 76: pages of at most limit (1 at the least)
assert call(f.UI_PORT, "/api/settings", json.dumps({"worksapce": "C:/"}))[0] == 400  # 114: a typo is refused, not ignored
assert call(f.OUT_PORT, "/chats") == (200, [])
assert call(f.OUT_PORT, "/chats?provider=gemini") == (200, [])
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "provider": "bard"}))[0] == 400

# persistence: history survives a reload
f.history.clear()
f.load_history()
assert [r["response"] for r in f.history] == ["HI"]

# bad input and outsiders
assert call(f.IN_PORT, "/ask", "")[0] == 400
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "chat": 5}))[0] == 400
assert call(f.IN_PORT, "/ask", "x", {"Origin": "https://evil.example"})[0] == 403
assert call(f.IN_PORT, "/ask", "x", {"X-Fountainhead-Token": "wrong"})[0] == 401  # no token, no control API
assert call(f.UI_PORT, "/api/telemetry", None, {"X-Fountainhead-Token": ""})[0] == 401
assert call(f.OUT_PORT, "/responses", headers={"Host": "evil.example"})[0] == 403

# text-only mode (on by default) blocks files; off lets them through, staged to disk
files = [{"name": "a.txt", "data": "aGk="}]
assert f.settings["text_only"] is True
code, r = call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "files": files}))  # text-only: peeled, not uploaded
job = f.jobs.get()
assert code == 202 and r["pages"] == 1 and job["files"] == [] and job["pages"][0].startswith("Page 1 of 1"), (r, job)
assert "hi" in job["pages"][0] and job["pages"][0].endswith("x")
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "files": [{"name": "p.png", "data": "iVBORw0K"}]}))[0] == 415
assert call(f.UI_PORT, "/api/settings", json.dumps({"text_only": False}))[0] == 200
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "files": [{"name": "a", "data": "!!"}]}))[0] == 400
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "files": ["C:/no/such/file"]}))[0] == 400
code, r = call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "files": files}))
job = f.jobs.get()
assert code == 202 and job["id"] == r["id"] and open(job["files"][0]).read() == "hi", job
f.unstage(job["files"])
assert not os.path.exists(job["files"][0])
assert json.load(open(f.SETTINGS))["text_only"] is False  # remembered across restarts

# usage limits: how long to cool down, from the limit message
from datetime import datetime  # noqa: E402
now = datetime(2026, 1, 1, 14, 0)
assert f.cooldown_from("You've reached your limit. Try again after 5:30 PM.", now) == 3.5 * 3600
assert f.cooldown_from("limit resets at 9:15 am", now) == (19 * 60 + 15) * 60  # tomorrow morning
assert f.cooldown_from("You've hit the rate limit. Try again in 20 minutes.", now) == 1200
assert f.cooldown_from("Too many requests", now) == 900  # a site's limit that names no time: 15 minutes, a retry is free
assert f.cooldown_from("You've hit your limit. Please try again later.", now) == 900
assert f.cooldown_from("Something else entirely", now) == 3600
assert not f.LIMIT_RE.search("You've reached our limit of messages per hour")  # rate limiting is off: nothing counts as a limit
assert not f.LIMIT_RE.search("Here are the speed limits in Manila")
assert call(f.UI_PORT, "/api/cooldown", json.dumps({"provider": "gemini"}))[0] == 200
assert "gemini" not in call(f.UI_PORT, "/api/telemetry")[1]["cooldown"]

# models and pictures
f.models["gemini"] = {"current": "Gemini Auto", "models": [{"name": "Auto", "note": ""}, {"name": "3.1 Pro", "note": ""}]}
assert call(f.OUT_PORT, "/models?provider=gemini")[1]["models"][1]["name"] == "3.1 Pro"
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "provider": "gemini", "model": "4 Zeta"}))[0] == 400
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "provider": "chatgpt", "model": "GPT-9"}))[0] == 400
assert call(f.IN_PORT, "/ask", json.dumps({"prompt": "x", "provider": "gemini", "model": "3.1 pro"}))[0] == 202
assert f.jobs.get()["model"] == "3.1 Pro"  # matched to the site's spelling
(f.IMAGES / "9-1.png").write_bytes(b"\x89PNG fake")
with urllib.request.urlopen(f"http://127.0.0.1:{f.OUT_PORT}/images/9-1.png") as r:
    assert r.headers["Content-Type"] == "image/png" and r.read() == b"\x89PNG fake"
assert call(f.OUT_PORT, "/images/..%2Fsettings.json")[0] == 404

# UI page and telemetry
with urllib.request.urlopen(f"http://127.0.0.1:{f.UI_PORT}/") as r:
    assert b"<title>Fountainhead</title>" in r.read()
    cookie = r.headers["Set-Cookie"].split(";")[0]
assert call(f.UI_PORT, "/api/telemetry", None, {"X-Fountainhead-Token": "", "Cookie": cookie})[0] == 200  # the window's way in
code, t = call(f.UI_PORT, "/api/telemetry")
assert code == 200 and t["answered"] == 1 and t["received"] == 4 and t["latency_avg"] is not None, t
f.SHUTTING.set()
try:
    code, r = call(f.UI_PORT, "/api/telemetry")
    assert code == 503 and r["error"] == "Fountainhead is restarting", (code, r)
finally:
    f.SHUTTING.clear()
assert call(f.UI_PORT, "/api/telemetry")[0] == 200
print("restarting 503 ok")
print("ok")
