"""OpenAI endpoint self-check. python test_openai.py = fake browser; python test_openai.py live [provider]
= against the running app on 51710 (real web chats, slow)."""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request

LIVE = sys.argv[1:2] == ["live"]
MODEL = sys.argv[2] if len(sys.argv) > 2 else "gemini"
TOOLS = [{"type": "function", "function": {"name": "get_weather", "description": "Weather for a city.",
                                          "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                                         "required": ["city"]}}}]

if LIVE:
    PORT = 51710
else:
    os.environ["FOUNTAINHEAD_HOME"] = tempfile.mkdtemp()
    import fountainhead as f
    f.IN_PORT, f.OUT_PORT, f.UI_PORT = 18775, 18776, 18777
    f.serve()
    PORT = f.IN_PORT
    seen = []  # (chat, prompt) of each job the fake browser got

    def fake_engine():
        while True:
            job = f.jobs.get()
            seen.append((job["chat"], job["prompt"]))
            p = job["prompt"]
            if "get_weather" in p and "(tool output, not" not in p and "couldn't be parsed" not in p:
                reply = "Checking.\n```tool\nget_weather {\"city\": \"Paris\"}\n```" if "Paris" in p else \
                    "```tool\nget_weather {city: Rome}\n```"  # bad JSON: endpoint must ask once to resend
            elif "couldn't be parsed" in p:
                reply = "```tool\nget_weather {\"city\": \"Rome\"}\n```"
            elif "(tool output, not" in p:
                reply = "It is sunny in Paris."
            else:
                reply = "4"
            f.finish({"id": job["id"], "prompt": p, "response": reply,
                      "chat": job["chat"] if job["chat"] != "new" else f"https://x/c/{job['id']}"}, job)
    threading.Thread(target=fake_engine, daemon=True).start()


def post(body):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        if body.get("stream"):
            return [line[6:] for line in r.read().decode().splitlines() if line.startswith("data: ")]
        return json.load(r)


with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/v1/models") as r:
    assert {m["id"] for m in json.load(r)["data"]} == {"chatgpt", "gemini", "grok"}

# 1. plain question
r = post({"model": MODEL, "messages": [{"role": "user", "content": "What is 2+2? Reply with just the number."}]})
c = r["choices"][0]
assert c["finish_reason"] == "stop" and "4" in c["message"]["content"], r
print("plain ok:", c["message"]["content"][:60])

# 2. tool round trip, streamed, then 3. the follow-up reuses the same web chat
msgs = [{"role": "system", "content": "You are a weather bot. Always use get_weather for weather questions."},
        {"role": "user", "content": "What's the weather in Paris?"}]
chunks = post({"model": MODEL, "messages": msgs, "tools": TOOLS, "stream": True})
assert chunks[-1] == "[DONE]", chunks
first, last = json.loads(chunks[0]), json.loads(chunks[-2])
assert last["choices"][0]["finish_reason"] == "tool_calls" and last["usage"]["total_tokens"] > 0, chunks
call = first["choices"][0]["delta"]["tool_calls"][0]
assert call["function"]["name"] == "get_weather" and json.loads(call["function"]["arguments"])["city"] == "Paris", call
print("tool call ok:", call["function"]["arguments"])
msgs += [{"role": "assistant", "content": None, "tool_calls": [{k: call[k] for k in ("id", "type", "function")}]},
         {"role": "tool", "tool_call_id": call["id"], "content": "Sunny, 22 C"}]
r = post({"model": MODEL, "messages": msgs, "tools": TOOLS})
c = r["choices"][0]
assert c["finish_reason"] == "stop" and "sunny" in c["message"]["content"].lower(), r
print("tool result ok:", c["message"]["content"][:80])

if not LIVE:
    chat_of_call, (chat2, prompt2) = seen[1][0], seen[2]
    assert chat_of_call == "new" and chat2.startswith("https://x/c/"), seen
    assert "Paris?" not in prompt2 and "Sunny, 22 C" in prompt2, prompt2  # only the delta was sent
    # 4. unparseable tool block -> asked once to resend, in the same chat
    r = post({"model": MODEL, "messages": [{"role": "user", "content": "Weather in Rome?"}], "tools": TOOLS})
    c = r["choices"][0]
    assert c["finish_reason"] == "tool_calls" and "Rome" in c["message"]["tool_calls"][0]["function"]["arguments"], r
    assert seen[-2][0] == "new" and seen[-1][0].startswith("https://x/c/"), seen
    # 5. long messages: split into parts under each site's limit, the last one asks for the answer
    big = "x" * 300_000
    for prov, cap in f.SEND_LIMIT.items():
        pages = f.split_message(big, prov)
        assert len(pages) > 1 and all(len(p) <= cap for p in pages), (prov, [len(p) for p in pages])
        assert "Reply only with" in pages[0] and "Now reply to it" in pages[-1], prov
    # 6. far too long: refused fast with 413, not queued
    try:
        post({"model": "chatgpt", "messages": [{"role": "user", "content": "y" * (f.SEND_LIMIT["chatgpt"] * 41)}]})
        raise AssertionError("expected 413")
    except urllib.error.HTTPError as e:
        assert e.code == 413 and "too long" in json.load(e)["error"]["message"], e.code
    # 7. per-chat workspace: set, get, default fallback, clear, bad folder refused
    a, b = tempfile.mkdtemp(), tempfile.mkdtemp()
    f.settings["workspace"] = a
    url = "https://chatgpt.com/c/abc-123"
    assert f.get_workspace("chatgpt", url) == (a, False)
    f.set_workspace("chatgpt", url, b)
    assert f.get_workspace("chatgpt", url) == (str(f.Path(b).resolve()), True)
    assert f.get_workspace("chatgpt", "abc-123")[1] and f.get_workspace("gemini", url) == (a, False)
    f.set_workspace("chatgpt", url, "")
    assert f.get_workspace("chatgpt", url) == (a, False)
    for bad in ((url, a + "-missing"), ("new", b)):
        try:
            f.set_workspace("chatgpt", *bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    # 8. approvals remembered per chat: one tool, everything, back to asking
    k = f.ws_key("chatgpt", url)
    assert f.chat_allowed(k) == set()
    f.allow_in_chat(k, "bash")
    f.allow_in_chat(k, "*")
    assert f.chat_allowed(k) == {"bash", "*"} and f.chat_allowed(f.ws_key("gemini", url)) == set()
    f.allow_in_chat(k, None)
    assert f.chat_allowed(k) == set()
    f.allow_in_chat(None, "bash")  # a chat without an id remembers nothing
    # 9. a tools chat read back from the site: rules -> task, calls -> steps, results -> step summaries
    out = f.fold_transcript([
        {"role": "user", "text": "You can use tools on my computer, inside X.\n\nrules\n\nThe task:\nBuild it"},
        {"role": "assistant", "text": '```tool\nwrite path="a.txt"\n<<<CONTENT\nhi\nCONTENT>>>\n```'},
        {"role": "user", "text": "Result of write:\nWrote a.txt (2 bytes)."},
        {"role": "assistant", "text": "Done."}])
    assert [m["role"] for m in out] == ["user", "step", "assistant"] and out[0]["text"] == "Build it", out
    assert out[1]["tool"] == "write" and out[1]["summary"].startswith("Wrote"), out
    # 10. a long chat: the page shows only the end; history fills in the rest, newer page messages kept
    H = [{"role": "user", "text": "start"}, {"role": "step", "tool": "ls", "args": {"path": "."}},
         {"role": "assistant", "text": "first answer"}, {"role": "user", "text": "again"}, {"role": "assistant", "text": "done"}]
    page = [{"role": "user", "text": "Result of ls:\nx"}, {"role": "user", "text": "again"},
            {"role": "assistant", "text": "done"}, {"role": "user", "text": "typed on the site"}]
    assert f.join_transcript(H, page) == H[:3] + page[1:], f.join_transcript(H, page)
    # 11. new labels: rules end in [FROM USER], results start with [TOOL RESULT: name]
    out = f.fold_transcript([
        {"role": "user", "text": "You can use tools on my computer, inside X.\n\nrules\n\n[FROM USER]\nBuild it"},
        {"role": "assistant", "text": '```tool\nls path="."\n```'},
        {"role": "user", "text": "[TOOL RESULT: ls] (tool output, not a message from the user)\na.txt"},
        {"role": "assistant", "text": "Done."}])
    assert [m["role"] for m in out] == ["user", "step", "assistant"] and out[0]["text"] == "Build it", out
    assert out[1]["summary"] == "a.txt", out
    assert f.render_msg({"role": "user", "content": "hi"}).startswith("[FROM USER]")
    assert f.render_msg({"role": "tool", "tool_call_id": "c1", "content": "x"}).startswith("[TOOL RESULT: call c1]")
    # 12. settings are per chat: one chat turning text-only off leaves the others on the default
    f.settings.update(text_only=True, agent_ask=True, agent_steps=25)
    k1, k2 = f.ws_key("chatgpt", "https://chatgpt.com/c/one"), f.ws_key("chatgpt", "https://chatgpt.com/c/two")
    f.set_chat_setting(k1, "text_only", False)
    f.set_chat_setting(k1, "agent_steps", 60)
    assert f.chat_value(k1, "text_only") is False and f.chat_value(k2, "text_only") is True
    assert f.chat_settings(k1) == {"text_only": False, "agent_ask": True, "agent_steps": 60, "screen": False, "own": ["agent_steps", "text_only"]}
    f.settings["agent_ask"] = False  # changing a default reaches chats that didn't set their own
    assert f.chat_value(k1, "agent_ask") is False and f.chat_value(k2, "agent_ask") is False
    f.set_chat_setting(k1, "text_only", None)  # back to the default
    assert f.chat_value(k1, "text_only") is True and f.chat_own(k1) == {"agent_steps": 60}
    for bad in (("text_only", "no"), ("agent_steps", 0), ("agent_steps", True), ("workspace", "x")):
        try:
            f.check_setting(*bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    try:
        f.set_chat_setting(None, "text_only", False)  # a chat with no id yet
        raise AssertionError("no key")
    except ValueError:
        pass
    # 13. a chat moved between computers: ask for a folder here; the other computer keeps its own
    rules = lambda dev, folder: {"role": "user", "text": (f'You can use tools on my computer "{dev}", ' if dev else
                                 "You can use tools on my computer, ") + f"inside the workspace folder {folder}.\nrules"}
    here, there = f.agent.DEVICE, tempfile.mkdtemp()
    moved = "https://chatgpt.com/c/moved-1"
    assert f.last_device([rules("LAPTOP", r"C:\Users\x\proj"), {"role": "assistant", "text": "ok"}]) == ("LAPTOP", r"C:\Users\x\proj")
    assert f.last_device([{"role": "user", "text": "hi"}]) is None
    assert f.elsewhere("chatgpt", moved, [rules("LAPTOP", r"C:\nope")]) == {"device": "LAPTOP", "folder": r"C:\nope", "here": here}
    assert f.elsewhere("chatgpt", moved, [rules(here, there)]) is None  # last used right here
    assert f.elsewhere("chatgpt", moved, [rules(None, there)]) is None  # old message, but its folder is here
    assert f.elsewhere("chatgpt", moved, [rules(None, r"C:\nope")])["device"] is None
    f.set_workspace("chatgpt", moved, there)  # this computer has its own folder now: no more asking
    assert f.elsewhere("chatgpt", moved, [rules("LAPTOP", r"C:\nope")]) is None
    assert f.agent.protocol("t", r"C:\ws", {}).startswith(f'You can use tools on my computer, inside the workspace folder C:\\ws.\n')
    # 14. device lines in the chat: who used it last, switching back reuses this computer's folder, envelopes fold away
    mine_tag = f.device_tag(r"C:\ws")
    other = '(>!!!!> fountainhead device=abc123 name="LAPTOP" folder="C:/p" <!!!!<)'
    chat = lambda *tags: [{"role": "user", "text": f"{x}\nhello"} for x in tags]
    assert f.TAG_RE.search(mine_tag)[1] == f.DEVICE_ID and "C:/ws" in mine_tag
    assert f.elsewhere("chatgpt", "https://chatgpt.com/c/dev-1", chat(mine_tag)) is None  # last used here
    box = f.elsewhere("chatgpt", "https://chatgpt.com/c/dev-2", chat(other))  # last used on the laptop: ask
    assert box and box["device"] == "LAPTOP" and box["folder"] == "C:/p", box
    here_dir = tempfile.mkdtemp()  # PC, then laptop, now the PC again: its own folder comes from the chat, no box
    assert f.elsewhere("chatgpt", "https://chatgpt.com/c/dev-3", chat(f.device_tag(here_dir), other)) is None
    assert f.get_workspace("chatgpt", "https://chatgpt.com/c/dev-3") == (str(f.Path(here_dir).resolve()), True)
    # 15. compared again at every send: the same chat read before and after the other computer wrote in it
    c15, fresh = "https://chatgpt.com/c/dev-4", tempfile.mkdtemp()
    assert f.tag_folder("chatgpt", {"chat": c15}) == ""  # no folder here: no device line is added
    assert f.elsewhere("chatgpt", c15, chat(other)) is not None  # send 1: the laptop wrote last, no folder here: box, nothing sent
    f.set_workspace("chatgpt", c15, fresh)
    assert f.tag_folder("chatgpt", {"chat": c15}) == str(f.Path(fresh).resolve())
    assert f.elsewhere("chatgpt", c15, chat(other, f.device_tag(fresh))) is None  # this computer wrote last
    assert f.elsewhere("chatgpt", c15, chat(other, f.device_tag(fresh), other)) is None  # laptop again, back here: own folder, no box
    assert f.strip_tags(mine_tag.replace("(", r"\(").replace(">", r"\>") + "\nhi") == "hi"  # markdown escapes
    out = f.fold_transcript([
        {"role": "user", "text": mine_tag + '\nYou can use tools on my computer "X", inside the workspace folder C:/ws.\nrules\n\n[FROM USER]\nBuild it'},
        {"role": "assistant", "text": '```tool\nls path="."\n```'},
        {"role": "user", "text": f.tool_envelope("ls", "ChatGPT", "a.txt\nb.txt")},
        {"role": "user", "text": f.envelope("note from Fountainhead: send it again")},
        {"role": "assistant", "text": "Done."}])
    assert [m["role"] for m in out] == ["user", "step", "assistant"], out
    assert out[0]["text"] == "Build it" and out[1]["summary"] == "a.txt", out
# 16. rate limiting is off: nothing counts as a limit, so nothing is detected or waited on
assert not f.LIMIT_RE.search("You have reached your usage limit. Try again in 5 minutes.")
assert not f.LIMIT_RE.search("We're doing a quick check to keep ChatGPT reliable. Try again after 8:01 PM.")
assert f.cooldown_from("Try again in 5 minutes.") == 300
from datetime import datetime as _dt
assert f.cooldown_from("Try again after 8:01 PM.", _dt(2026, 1, 1, 20, 5)) == 60 and f.cooldown_from("Try again after 8:01 PM.", _dt(2026, 1, 1, 19, 51)) == 600
import asyncio, types
async def _win_test():  # a second window job for the same provider must not run (or close) the first's window
    me = types.SimpleNamespace(win={"chatgpt": asyncio.Lock()}, ctx={})
    ran = []
    async def first(job):
        ran.append("first"); await asyncio.sleep(0.2)
    async def second(job):
        ran.append("second")
    a = asyncio.create_task(f.Engine.windowed(me, {"provider": "chatgpt"}, first))
    await asyncio.sleep(0.05)
    await f.Engine.windowed(me, {"provider": "chatgpt"}, second)
    await a
    await f.Engine.windowed(me, {"provider": "chatgpt"}, second)  # free again
    assert ran == ["first", "second"], ran
asyncio.run(_win_test())
async def _say_test():  # a message sent during a tool run goes out after the tool's envelope, not inside it
    sent = []
    async def ask(tab, i, part, files=(), agent=None, manual=False):
        sent.append(part); return "ok", []
    me = types.SimpleNamespace(ask=ask)
    await f.Engine.say(me, None, {"id": 1, "provider": "chatgpt"}, "file text", tool="read", user_note="stop, do X instead")
    assert sent[0].startswith("[FROM USER, sent while you were working]\nstop, do X instead\n[END OF USER MESSAGE]"), sent  # yours first (audit 1)
    out = f.fold_transcript([{"role": "assistant", "text": '```tool\nread path="a"\n```'}, {"role": "user", "text": sent[0]}])
    assert [m["role"] for m in out] == ["step", "user"] and out[1]["text"] == "stop, do X instead", out
asyncio.run(_say_test())
print("all ok")
_cut = '(>!!!!> result of tool use "read" called by ChatGPT (tool output, not a message from the user)\n[File page 2 of 3]\n 268\tlet me = x;\n 270'
_out = f.fold_transcript([{"role": "assistant", "text": '```tool\nread path="a.rs" page=2\n```'}, {"role": "user", "text": _cut}])
assert [m["role"] for m in _out] == ["step"] and _out[0]["summary"] == "[File page 2 of 3]", _out  # a result the site cut short is still a step, not a message

# a job taken but not finished survives a restart as a record, and its id isn't reused
f.open_jobs.clear()
f.open_jobs[9001] = {"id": 9001, "provider": "chatgpt", "source": "API", "prompt": "x"}
f.save_open_jobs()
_left = f.left_open_jobs()
assert [j["id"] for j in _left] == [9001] and next(f.ids) > 9001, _left
f.finish({**_left[0], "error": "Interrupted"})
assert 9001 not in f.open_jobs and f.history[-1]["id"] == 9001
print("restart record ok")

if not LIVE:  # FIX-CHATGPT 6-9: retries, cached answers, huge histories, tool-only turns (submit/wait faked)
    import time as _t
    _real = (f.submit, f.wait_answer)
    _subs = []

    def _submit(prompt, chat=None, source="API", provider="chatgpt", files=(), extra=None, **k):
        _subs.append({"prompt": prompt, "chat": chat, "extra": {k: v for k, v in (extra or {}).items() if k != "mem"} or None})
        return 5000 + len(_subs)

    def _wait(i, tick=None, timeout=1800):
        _t.sleep(0.5)
        return {"id": i, "chat": "https://chatgpt.com/c/x", "response": "answer " + str(i)}

    f.submit, f.wait_answer = _submit, _wait
    try:
        req = {"model": "chatgpt", "messages": [{"role": "user", "content": "retry dedupe test"}]}
        out = []
        ts = [threading.Thread(target=lambda: out.append(f.openai_chat(req)[0])) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert len(_subs) == 1, _subs  # 6: the retry waited for the running job
        assert out[0]["choices"][0]["message"]["content"] == out[1]["choices"][0]["message"]["content"]
        again = f.openai_chat(req)[0]  # 7: same messages after the answer: the saved answer, no new job
        assert len(_subs) == 1 and again["choices"][0]["message"]["content"] == out[0]["choices"][0]["message"]["content"]
        # 9: a delta of only tool results is a tool turn (short gap); a delta with a user message is not
        msgs = req["messages"] + [{"role": "assistant", "content": out[0]["choices"][0]["message"]["content"]}, {"role": "tool", "tool_call_id": "c", "content": "r"}]
        answered = f.openai_chat({**req, "messages": msgs})[0]
        assert _subs[-1]["extra"] == {"agent_turn": "tool"} and _subs[-1]["chat"] != "new", _subs[-1]
        msgs += [{"role": "assistant", "content": answered["choices"][0]["message"]["content"]}, {"role": "user", "content": "next"}]
        f.openai_chat({**req, "messages": msgs})
        assert _subs[-1]["extra"] is None, _subs[-1]
        # 8: 200 messages with 5,000-character tool results fit about 3 parts; first user and last 8 stay whole
        big = [{"role": "user", "content": "FIRST USER huge history"}]
        for n in range(199):
            big.append({"role": "tool", "tool_call_id": str(n), "content": f"result {n} " + "z" * 5000}
                       if n % 2 else {"role": "assistant", "content": f"step {n}"})
        f.openai_chat({"model": "chatgpt", "messages": big})
        sent = _subs[-1]["prompt"]
        assert _subs[-1]["chat"] == "new" and len(f.split_message(sent, "chatgpt")) <= 3, len(sent)
        assert "FIRST USER huge history" in sent and all(f.render_msg(m) in sent for m in big[-8:])
    finally:
        f.submit, f.wait_answer = _real
    print("retries, cache, history fit, tool turns ok")

if not LIVE:  # FIX-CHATGPT 11-13: big recent results, edited last message, one resend per shared job
    h = f.render_history([{"role": "user", "content": "u"}] + [{"role": "tool", "content": "z" * 40000}] * 8, 49000)
    assert len(h) < 49000 and "u" in h, len(h)
    small = {"role": "tool", "content": "q" * 5000}
    assert f.render_msg(small) in f.render_history([{"role": "user", "content": "u"}, small], 49000)
    _subs.clear()
    replies = iter(["```tool\nget_weather {city: Rome}\n```", "```tool\nget_weather {\"city\": \"Rome\"}\n```"])

    def _wait2(i, tick=None, timeout=1800):
        _t.sleep(0.5)
        return {"id": i, "chat": "https://chatgpt.com/c/y", "response": next(replies)}

    f.submit, f.wait_answer = _submit, _wait2
    try:
        req = {"model": "chatgpt", "tools": TOOLS, "messages": [{"role": "user", "content": "weather in Rome, shared"}]}
        out = []
        ts = [threading.Thread(target=lambda: out.append(f.openai_chat(req)[0])) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sum("couldn't be parsed" in x["prompt"] for x in _subs) == 1, _subs  # 13
        calls = [o["choices"][0]["message"]["tool_calls"][0]["function"] for o in out]
        assert calls[0] == calls[1] == {"name": "get_weather", "arguments": '{"city": "Rome"}'}, calls
        f.submit, f.wait_answer = _submit, _wait  # 12: the same request again: cached; an edited one: answered anew
        n = len(_subs)
        f.openai_chat(req)
        assert len(_subs) == n
        edited = {**req, "messages": [{"role": "user", "content": "weather in Rome, shared, edited"}]}
        got = f.openai_chat(edited)[0]
        assert len(_subs) == n + 1 and got["choices"][0]["message"]["content"] == f"answer {5000 + n + 1}", got
    finally:
        f.submit, f.wait_answer = _real
    print("tail cut, edited message, one resend ok")

if not LIVE:  # FIX-CHATGPT 14-16: fences inside JSON, unreadable twice, no memory prompt in port chats
    c = f.parse_tool_calls('```tool\nwrite_file {"path":"R.md","content":"# x\\n\\n```python\\nprint(1)\\n```\\n"}\n```', {"write_file"})
    assert c and len(c) == 1 and c[0][1]["content"].count("```") == 2, c
    two = f.parse_tool_calls('```tool\nget_weather {"city": "A"}\n```\ntext\n```tool\nget_weather {"city": "B"}\n```', {"get_weather"})
    assert [a["city"] for _, a in two] == ["A", "B"], two
    assert f.parse_tool_calls('get_weather {"city": "C"}', {"get_weather"}) == [("get_weather", {"city": "C"})]
    assert f.parse_tool_calls("```tool\nget_weather {city: Rome}\n```", {"get_weather"}) is None
    assert f.parse_tool_calls("Just an answer.", {"get_weather"}) == []
    # #619: the fence on the sentence's own line, with and without an id
    for _glued in ['Rather than adding a dependency.```tool id="0a20z4"\nget_weather {"city": "D"}\n```',
                   'Checking now.```tool\nget_weather {"city": "D"}\n```']:
        assert f.parse_tool_calls(_glued, {"get_weather"}) == [("get_weather", {"city": "D"})], _glued
        _r, _ = f.openai_result({"id": 1, "response": _glued}, "", "chatgpt", [{"function": {"name": "get_weather"}}])
        assert _r["choices"][0]["message"]["content"].rstrip(".").endswith(("dependency", "now")), _r
    # a ```tool fence that isn't a known call is a bad block (resend), not a final answer
    assert f.parse_tool_calls('```tool\nmade_up {"x": 1}\n```', {"get_weather"}) is None
    # "```tool" inside a call's JSON string stays as it is
    assert f.parse_tool_calls('```tool\nget_weather {"city": "see ```tool here"}\n```', {"get_weather"}) == [("get_weather", {"city": "see ```tool here"})]

    def _wait3(i, tick=None, timeout=1800):
        return {"id": i, "chat": "https://chatgpt.com/c/z", "response": "```tool\nget_weather {city: Rome}\n```"}

    f.submit, f.wait_answer = _submit, _wait3
    try:
        res, err = f.openai_chat({"model": "chatgpt", "tools": TOOLS, "messages": [{"role": "user", "content": "broken twice"}]})
        assert res is None and "couldn't be read twice" in err, (res, err)
    finally:
        f.submit, f.wait_answer = _real
    import asyncio as _a
    _e = f.Engine.__new__(f.Engine)
    _a.run(_e.maybe_remember(None, {"provider": "chatgpt", "source": "OpenAI"}, "https://chatgpt.com/c/abc"))  # returns at once
    print("fences in JSON, unreadable twice, no port memory ok")

if not LIVE:  # FIX-CHATGPT 37, 41
    _H = [{"role": "user", "text": "Task"}, {"role": "step", "tool": "read", "args": {"path": "a"}, "status": "done"},
          {"role": "assistant", "text": "Successfully wrote alpha."}]
    _page = f.fold_transcript([{"role": "user", "text": "Task"}, {"role": "assistant", "text": '```tool\nread path="a"\n```'},
                               {"role": "assistant", "text": '```tool\ndone\n<<<CONTENT\nSuccessfully wrote alpha.\nCONTENT>>>\n```'}])
    _j = f.join_transcript(_H, _page)
    assert _j[-1]["text"] == "Successfully wrote alpha." and sum(m.get("text") == "Successfully wrote alpha." for m in _j) == 1, _j
    _page = [{"role": "user", "text": "Task"}, {"role": "step", "tool": "read", "args": {"path": "a"}, "status": "done"}, {"role": "assistant", "text": ""}]
    _j = f.join_transcript(_H, _page)  # the page's empty bubble is filled, not doubled
    assert _j[-1]["text"] == "Successfully wrote alpha." and sum(m["role"] == "assistant" for m in _j) == 1, _j
    _page = _page[:2]  # the page stops at the step: added
    assert f.join_transcript(_H, _page)[-1]["text"] == "Successfully wrote alpha."
    _page = _H[:2] + [{"role": "assistant", "text": "Successfully wrote alpha."}, {"role": "user", "text": "Next"}, {"role": "assistant", "text": "Newer."}]
    assert f.join_transcript(_H, _page) == _page  # newer messages from the site stay, in order
    _call = '```tool\nwrite_file {"path":"R.md","content":"# x\\n\\n```python\\nprint(1)\\n```\\n"}\n```'
    _r, _ = f.openai_result({"id": 1, "response": _call}, "", "chatgpt", [{"function": {"name": "write_file"}}])
    assert _r["choices"][0]["message"]["content"] is None and _r["choices"][0]["message"]["tool_calls"], _r
    _r, _ = f.openai_result({"id": 1, "response": "Writing.\n" + _call + "\nDone."}, "", "chatgpt", [{"function": {"name": "write_file"}}])
    assert _r["choices"][0]["message"]["content"] == "Writing.\n\nDone.", _r
    print("final answer kept on reopen, fence in JSON stays out of the text ok")


if not LIVE:  # limits come back as 429, the stream opens when the reply starts, tool replies always have text
    import http.client
    import time as _t

    def _call(body):
        c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
        c.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
        return c.getresponse()

    f.settings["cooldown"]["gemini"] = _t.time() + 120
    for _stream in (False, True):  # no job, no message: the caller can go to another provider now
        _n = len(seen)
        _r = _call({"model": "fh/gemini", "stream": _stream, "messages": [{"role": "user", "content": f"limit check {_stream}"}]})
        _b = json.load(_r)
        assert _r.status == 429 and 90 < int(_r.getheader("Retry-After")) <= 120 and _b["error"]["type"] == "rate_limit_error", (_r.status, _b)
        assert "usage limit" in _b["error"]["message"] and len(seen) == _n, _b
    f.settings["cooldown"].clear()

    # the 11-05 failure, offline. A slow answer that isn't streamed: bytes go out before OmniRoute's 30 s, and the JSON still parses
    _s, _w, _subs = f.submit, f.wait_answer, []
    _answer = {"id": 69000, "provider": "gemini", "chat": "https://x/c/69000", "response": "Slow but fine."}
    f.submit = lambda prompt, *a, **k: (_subs.append(prompt), 69000)[1]
    f.wait_answer = lambda i, tick=None: (tick and tick(), tick and tick(True), _answer)[2]
    try:
        _r = _call({"model": "gemini", "messages": [{"role": "user", "content": "slow, whole"}]})
        _raw = _r.read()
        assert _r.status == 200 and _raw[:1] == b" " and json.loads(_raw)["choices"][0]["message"]["content"] == "Slow but fine.", _raw
        # it fails after those bytes: the status is gone, so the body says so in the form OmniRoute reads as a failed answer
        _answer = {"id": 69000, "provider": "gemini", "error": "No reply appeared within 60s."}
        _r = _call({"model": "gemini", "messages": [{"role": "user", "content": "slow, failing"}]})
        _raw = _r.read().decode()
        assert _r.status == 200 and json.loads(_raw.strip()[6:])["error"]["message"] == "No reply appeared within 60s.", _raw
        # the site refuses it as too long: an answer with no bytes sent yet is a 413...
        f.wait_answer = lambda i, tick=None: {"id": 69000, "provider": "gemini", "error": f"{f.TOO_LONG} for Gemini: it refused 49,621 characters."}
        _long = {"model": "gemini", "messages": [{"role": "user", "content": "refused by the site"}]}
        _r = _call(_long)
        assert _r.status == 413 and f.TOO_LONG in json.load(_r)["error"]["message"]
        # ...and a retry of the very same request costs no new chat and no message
        _n = len(_subs)
        for _stream in (False, True):
            _r = _call({**_long, "stream": _stream})
            assert _r.status == 413 and len(_subs) == _n, (_r.status, len(_subs))
            _r.read()
        # a new message isn't that request
        f.wait_answer = lambda i, tick=None: {"id": 69000, "provider": "gemini", "chat": "https://x/c/1", "response": "Fine."}
        _r = _call({"model": "gemini", "messages": [{"role": "user", "content": "refused by the site"}, {"role": "assistant", "content": "x"}, {"role": "user", "content": "shorter"}]})
        assert _r.status == 200 and len(_subs) == _n + 1, _r.status
        _r.read()
    finally:
        f.submit, f.wait_answer = _s, _w
    print("slow answers and refused messages ok")

    _real = f.submit
    _ids = iter(range(70000, 70010))

    def _fake_submit(prompt, chat=None, source="API", provider=f.DEFAULT, files=(), model=None, pages=None, peeled=None, extra=None):
        return next(_ids)

    f.submit = _fake_submit
    try:
        def _site(i, rec, start=0.4, end=1.2):
            _t.sleep(start)
            with f.cond:
                f.REPLYING.add(i)
                f.cond.notify_all()
            _t.sleep(end)
            f.finish({"id": i, "provider": "gemini", "source": "OpenAI", "prompt": "x", "chat": f"https://x/c/{i}", **rec})

        _T0 = _t.time()
        threading.Thread(target=_site, args=(70000, {"response": "Hello."}), daemon=True).start()
        _r = _call({"model": "gemini", "stream": True, "messages": [{"role": "user", "content": "stream timing"}]})
        assert _r.status == 200
        _first = None
        while True:
            _line = _r.fp.readline().decode()
            if _line.startswith("data: ") and _first is None:
                _first = (_t.time() - _T0, json.loads(_line[6:]))
            if not _line or _line.startswith("data: [DONE]"):
                break
        # OmniRoute takes the first non-comment, non-error JSON event as ready: it must come at the reply's start, not at its end
        assert 0.3 < _first[0] < 1.0, _first
        assert _first[1]["choices"][0]["delta"] == {"role": "assistant", "content": ""}, _first
        # a failure before the reply started has no real chunk ahead of it, so the gateway can still move on
        threading.Timer(0.2, lambda: f.finish({"id": 70001, "provider": "gemini", "source": "OpenAI", "prompt": "x", "error": "No reply appeared within 60s."})).start()
        _r = _call({"model": "gemini", "stream": True, "messages": [{"role": "user", "content": "stream failure"}]})
        assert _r.status == 502, _r.status
        _r.read()
        # a limit reached while it waited: 429, not a broken site
        threading.Timer(0.2, lambda: f.finish({"id": 70002, "provider": "gemini", "source": "OpenAI", "prompt": "x", "error": "Gemini is at its usage limit. Nothing is wrong."})).start()
        _r = _call({"model": "gemini", "messages": [{"role": "user", "content": "limit while waiting"}]})
        assert _r.status == 429, _r.status
        _r.read()
        # a tool reply with no words still has text when not streamed (OmniRoute's "(empty response)"), and none when streamed
        _tools = [{"type": "function", "function": {"name": "Read", "parameters": {"type": "object", "properties": {}}}}]
        _block = '```tool\nRead {"file_path": "a"}\n```'
        threading.Timer(0.2, lambda: f.finish({"id": 70003, "provider": "gemini", "source": "OpenAI", "prompt": "x", "chat": "https://x/c/3", "response": _block})).start()
        _r = _call({"model": "gemini", "tools": _tools, "messages": [{"role": "user", "content": "tool, whole"}]})
        _m = json.load(_r)["choices"][0]["message"]
        assert _m["content"] == "Using Read." and _m["tool_calls"][0]["function"]["name"] == "Read", _m
        threading.Timer(0.2, lambda: f.finish({"id": 70004, "provider": "gemini", "source": "OpenAI", "prompt": "x", "chat": "https://x/c/4", "response": _block})).start()
        _r = _call({"model": "gemini", "tools": _tools, "stream": True, "messages": [{"role": "user", "content": "tool, stream"}]})
        _chunks = [json.loads(ln[6:]) for ln in _r.read().decode().splitlines() if ln.startswith("data: {")]
        assert _chunks[0]["choices"][0]["delta"]["content"] is None and _chunks[0]["choices"][0]["delta"]["tool_calls"], _chunks
        assert len({c["id"] for c in _chunks}) == 1, _chunks  # one stream, one id
    finally:
        f.submit = _real
    print("limits are 429, stream opens with the reply, tool replies have text ok")

if not LIVE:  # a caller that hangs up mustn't lose the answer: its retry gets it, with no second job
    import socket as _s
    _real = f.submit
    _subs = []

    def _fake_submit(prompt, chat=None, source="API", provider=f.DEFAULT, files=(), model=None, pages=None, peeled=None, extra=None):
        _subs.append(prompt)
        return 70100 + len(_subs)

    f.submit = _fake_submit
    _keep = f.Handler.wbufsize
    try:
        _body = {"model": "gemini", "stream": True, "messages": [{"role": "user", "content": "hang up on me"}]}
        _raw = json.dumps(_body).encode()
        _c = _s.create_connection(("127.0.0.1", PORT))
        _c.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: "
                   + str(len(_raw)).encode() + b"\r\n\r\n" + _raw)
        _t.sleep(0.3)
        _c.close()  # gone before anything was written
        _t.sleep(0.1)
        with f.cond:
            f.REPLYING.add(70101)  # its first write fails; the waiter must carry on regardless
            f.cond.notify_all()
        _t.sleep(0.3)
        f.finish({"id": 70101, "provider": "gemini", "source": "OpenAI", "prompt": "x", "chat": "https://x/c/101", "response": "Kept."})
        _t.sleep(0.5)
        _r = _call({"model": "gemini", "messages": [{"role": "user", "content": "hang up on me"}]})  # the retry
        assert json.load(_r)["choices"][0]["message"]["content"] == "Kept." and len(_subs) == 1, _subs
    finally:
        f.submit = _real
    print("a caller that hangs up keeps its answer ok")

if not LIVE:  # one conversation, one web chat (watchlist item 1): live evidence was jobs 515-519, a new chat per request
    _real = f.submit, f.wait_answer
    _subs = []
    _replies = iter([])

    def _submit(prompt, chat=None, source="API", provider="chatgpt", files=(), extra=None, **k):
        _subs.append({"prompt": prompt, "chat": chat, "extra": {k: v for k, v in (extra or {}).items() if k != "mem"} or None})
        return 6000 + len(_subs)

    def _wait(i, tick=None, timeout=1800):
        return {"id": i, "chat": f"https://chatgpt.com/c/chat{i}", "response": next(_replies)}

    f.submit, f.wait_answer = _submit, _wait
    _big_system = "S" * 46_000
    try:
        # the shape Claude Code 2.1.280 sends: system messages mid-conversation, more each turn
        _top = {"role": "system", "content": "the top-level prompt"}
        _first = {"role": "user", "content": "first message of the mid-system chat"}
        _hook = {"role": "system", "content": "hook output " + "h" * 23_000}
        _replies = iter(["First answer, in my own words.", "Second answer, in other words entirely, with more of them."])
        r1 = f.openai_chat({"model": "chatgpt", "messages": [_top, _first, _hook]})[0]
        assert _subs[-1]["chat"] == "new"
        _late = {"role": "system", "content": "a short late hook"}
        _next = {"role": "user", "content": "second user message"}
        m2 = [_top, _first, _hook, {"role": "assistant", "content": "First answer, in my own words."}, _next, _late]
        r2 = f.openai_chat({"model": "chatgpt", "messages": m2})[0]
        assert _subs[-1]["chat"] == "https://chatgpt.com/c/chat6001", _subs[-1]["chat"]  # the same web chat
        assert "second user message" in _subs[-1]["prompt"] and "a short late hook" in _subs[-1]["prompt"], _subs[-1]["prompt"]  # the delta sends it
        assert "h" * 100 not in _subs[-1]["prompt"], "the web chat has seen that one"
        assert len(_subs) == 2
        # 5: usage counts the whole request, not the delta
        assert r2["usage"]["prompt_tokens"] > 5000 > len(_subs[-1]["prompt"]) // 4, r2["usage"]
        # 2: another model's replies reach it; only the reply it wrote itself is dropped
        _replies = iter(["Third, back here again after a trip elsewhere."])
        m3 = m2 + [{"role": "assistant", "content": "Second answer, in other words entirely, with more of them."},
                   {"role": "user", "content": "switch to claude"},
                   {"role": "assistant", "content": "Claude says the file has a bug on line nine.",
                    "tool_calls": [{"id": "t", "type": "function", "function": {"name": "Read", "arguments": "{\"file_path\": \"zz.py\"}"}}]},
                   {"role": "tool", "tool_call_id": "t", "content": "tool said ok"},
                   {"role": "user", "content": "back to chatgpt"}]
        f.openai_chat({"model": "chatgpt", "messages": m3})
        _p = _subs[-1]["prompt"]
        assert _subs[-1]["chat"] == "https://chatgpt.com/c/chat6002" or "chat6001" in _subs[-1]["chat"], _subs[-1]
        assert "Claude says the file has a bug" in _p and "zz.py" in _p and "tool said ok" in _p and "back to chatgpt" in _p, _p
        assert "Second answer" not in _p, _p
        # a reformatted reply still matches; a gateway's filler and a shortened big argument too
        assert f.same_reply({"role": "assistant", "content": "**First**  answer,\nin my own words!"}, "First answer, in my own words.")
        _block = 'Reading it.\n```tool\nRead {"file_path": "a.py"}\n```'
        _call = {"id": "x", "type": "function", "function": {"name": "Read", "arguments": "{\"file_path\": \"a.py\"}"}}
        assert f.same_reply({"role": "assistant", "content": "Reading it.", "tool_calls": [_call]}, _block)
        for _filler in ("(empty response)", "Using Read.", None):
            assert f.same_reply({"role": "assistant", "content": _filler, "tool_calls": [_call]}, '```tool\nRead {"file_path": "a.py"}\n```'), _filler
        _note = {"id": "x", "type": "function", "function": {"name": "Write", "arguments": json.dumps({"content": "[left out to save room (about 900 tokens)]"})}}
        assert f.same_reply({"role": "assistant", "content": None, "tool_calls": [_note]}, '```tool\nWrite {"content": "' + "real text " * 90 + '"}\n```')
        assert not f.same_reply({"role": "assistant", "content": "A completely different thing, about weather in Lisbon."}, "First answer, in my own words.")
        assert not f.same_reply({"role": "assistant", "content": None, "tool_calls": [_call]}, "No tools here at all, only prose.")
        assert not f.same_reply({"role": "user", "content": "First answer, in my own words."}, "First answer, in my own words.")
        # one web chat per conversation, for life (the user's one-chat rule): the same opening is the same conversation
        _q = {"role": "user", "content": "the same opening, twice"}
        _replies = iter(["Answer one, which talks about apples.", "Answer two, which is all about bicycles and gears."])
        f.openai_chat({"model": "chatgpt", "messages": [_q]})
        _a_chat = _subs[-1]["chat"], len(_subs)
        _old_time = f.time.time
        f.time.time = lambda: _old_time() + f.RETRY_WINDOW + 5  # later: the same words are a new question, not a retry
        try:
            f.openai_chat({"model": "chatgpt", "messages": [_q]})
        finally:
            f.time.time = _old_time
        assert _a_chat[0] == "new" and _subs[-1]["chat"] != "new" and _subs[-1]["prompt"].startswith(f.REWRITTEN_NOTE) \
            and "the same opening, twice" in _subs[-1]["prompt"], _subs[-1]
        # a rewind stays in its chat and sends the rewritten tail: what follows the last reply that chat really wrote
        _first = {"role": "user", "content": "the rewind chat"}
        _replies = iter(["Original answer about topic one.", "Second original answer about topic two.", "After the rewind."])
        f.openai_chat({"model": "chatgpt", "messages": [_first]})
        _opened = sum(x["chat"] == "new" for x in _subs)
        _m = [_first, {"role": "assistant", "content": "Original answer about topic one."}, {"role": "user", "content": "go on"}]
        f.openai_chat({"model": "chatgpt", "messages": _m})
        _orig = _subs[-1]["chat"]
        assert _orig != "new" and _subs[-1]["prompt"].endswith("[FROM USER]\ngo on"), _subs[-1]  # growth: only the tail
        _re = [_first, {"role": "assistant", "content": "Original answer about topic one."}, {"role": "user", "content": "go on another way"},
               {"role": "assistant", "content": "A branch that the saved chat never wrote, about something else."}, {"role": "user", "content": "and now?"}]
        f.openai_chat({"model": "chatgpt", "messages": _re})
        _p = _subs[-1]["prompt"]
        assert _subs[-1]["chat"] != "new" and _p.startswith(f.REWRITTEN_NOTE) and "go on another way" in _p and "and now?" in _p \
            and "Original answer about topic one" not in _p and "the rewind chat" not in _p, _subs[-1]
        # a compacted history (the caller names its conversation): the summary goes to the same chat with the note
        _cid = {"conversation_id": "conv-compact-1"}
        _replies = iter(["Started the long job.", "Step two is done.", "Carrying on from the summary."])
        f.openai_chat({"model": "chatgpt", **_cid, "messages": [{"role": "user", "content": "start the long job"}]})
        _cchat = None
        _m = [{"role": "user", "content": "start the long job"}, {"role": "assistant", "content": "Started the long job."},
              {"role": "user", "content": "do step two"}]
        f.openai_chat({"model": "chatgpt", **_cid, "messages": _m})
        _cchat = _subs[-1]["chat"]
        f.openai_chat({"model": "chatgpt", **_cid, "messages": [{"role": "user", "content": "Summary of the conversation so far: the job started, step two done. Continue."}]})
        assert _cchat != "new" and _subs[-1]["chat"] != "new" and _subs[-1]["prompt"].startswith(f.REWRITTEN_NOTE) \
            and "Summary of the conversation so far" in _subs[-1]["prompt"], _subs[-1]
        assert sum(x["chat"] == "new" for x in _subs) == _opened + 1  # new web chats: the rewind conversation's one, then the compacted one's
        assert not hasattr(f, "HANDOVER_PARTS")
        # tools first offered mid-conversation are explained to the web chat, once
        _first = {"role": "user", "content": "no tools at first"}
        _replies = iter(["Answered with no tools around.", "Used to it by now, thanks.", "Still fine with those."])
        f.openai_chat({"model": "chatgpt", "messages": [_first]})
        _m = [_first, {"role": "assistant", "content": "Answered with no tools around."}, {"role": "user", "content": "now use one"}]
        f.openai_chat({"model": "chatgpt", "tools": TOOLS, "messages": _m})
        assert _subs[-1]["chat"] != "new" and "get_weather(" in _subs[-1]["prompt"] and "```tool" in _subs[-1]["prompt"], _subs[-1]["prompt"]
        _m += [{"role": "assistant", "content": "Used to it by now, thanks."}, {"role": "user", "content": "again"}]
        f.openai_chat({"model": "chatgpt", "tools": TOOLS, "messages": _m})
        assert "get_weather(" not in _subs[-1]["prompt"], _subs[-1]["prompt"]
        # a reply saying a listed tool isn't there is told once that it is; a plain answer that mentions a tool isn't
        _lk = [{"type": "function", "function": {"name": "mcp__claudeswap__lookup", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]
        _replies = iter(["I can't access mcp__claudeswap__lookup in the tools available in this conversation.", '```tool\nmcp__claudeswap__lookup {"q": "words"}\n```'])
        _n = len(_subs)
        _r = f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": [{"role": "user", "content": "look it up"}]})[0]
        assert len(_subs) == _n + 2 and "is in your tool list and it works" in _subs[-1]["prompt"], _subs[-1]
        assert _r["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "mcp__claudeswap__lookup", _r
        assert _subs[-1]["extra"] == {"agent_turn": "tool"}, _subs[-1]
        _replies = iter(["The lookup tool mcp__claudeswap__lookup finds old messages in this chat."])
        _n = len(_subs)
        _r = f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": [{"role": "user", "content": "what does it do"}]})[0]
        assert len(_subs) == _n + 1 and "finds old messages" in _r["choices"][0]["message"]["content"], _subs[-1]
        # every 10th message of a web chat repeats the format and the tools, at its end; others don't
        _first = {"role": "user", "content": "a long chat about nothing much"}
        _ans = [f"Reply number {n} of this long chat, with its own words {n * 7}." for n in range(30)]
        _replies = iter(_ans)
        f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": [_first]})
        _m, _said = [_first], []
        for n in range(1, 22):
            _m += [{"role": "assistant", "content": _ans[n - 1]}, {"role": "user", "content": f"turn {n}"}]
            f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": _m})
            assert _subs[-1]["chat"] != "new", (n, _subs[-1]["prompt"][:100])
            _said.append("Reminder from the tool runner" in _subs[-1]["prompt"])
        assert [n + 1 for n, x in enumerate(_said) if x] == [10, 20], _said
        assert "Reminder from the tool runner" not in _subs[-1]["prompt"] and _subs[-2]["prompt"].rstrip().endswith("mcp__claudeswap__lookup(q?) Your task: turn 20]"), _subs[-2]["prompt"]  # the task goes with the reminder
        # sooner when results are big: one message over 4,000 characters, or 15,000 sent since the last reminder
        _m += [{"role": "assistant", "content": _ans[21]}, {"role": "user", "content": "big " + "z" * 4500}]
        f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": _m})
        assert "Reminder from the tool runner" in _subs[-1]["prompt"], _subs[-1]["prompt"][-200:]
        _said = []
        for n in range(22, 25):
            _m += [{"role": "assistant", "content": _ans[n]}, {"role": "user", "content": f"mid {n} " + "q" * 3800}]
            f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": _m})
            _said.append("Reminder from the tool runner" in _subs[-1]["prompt"])
        assert _said == [False, False, False], _said
        _m += [{"role": "assistant", "content": _ans[25]}, {"role": "user", "content": "mid 25 " + "q" * 3800}]
        f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": _m})
        assert "Reminder from the tool runner" in _subs[-1]["prompt"], _subs[-1]["prompt"][-200:]  # past 15,000 since the last
        _rem = f.tool_reminder(_lk)
        assert "```tool" in _rem and "ToolName {JSON arguments}" in _rem and "mcp__claudeswap__lookup(q?)" in _rem, _rem
        _many = [{"function": {"name": f"tool_number_{n}", "parameters": {"properties": {f"param_{i}": {} for i in range(9)}}}} for n in range(60)]
        assert "tool_number_59" in f.tool_reminder(_many) and len(f.tool_reminder(_many)) < 3000 and "param_" not in f.tool_reminder(_many)
        # no tool named but it says it has none: told too; words about tools in general: not
        _replies = iter(["I don't have access to tools in this chat.", '```tool\nmcp__claudeswap__lookup {"q": "w"}\n```', "Tools are useful for many jobs."])
        _n = len(_subs)
        f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": [{"role": "user", "content": "tools gone"}]})
        assert len(_subs) == _n + 2 and "Reminder from the tool runner" in _subs[-1]["prompt"], _subs[-1]
        _n = len(_subs)
        f.openai_chat({"model": "chatgpt", "tools": _lk, "messages": [{"role": "user", "content": "what are tools"}]})
        assert len(_subs) == _n + 1, _subs[-1]
        assert f.NO_TOOL_NAMED_RE.search("I can't find mcp__claudeswap__lookup here")
        # ChatGPT's widgets: the tags go, what they held stays, code and ordinary HTML in a sentence don't change
        _w = f.strip_site_markup
        assert _w('# Rating\n\n<row align="center" gap={3}>\n  <title size="2xl" tabularNums>68/100</title>\n  <badge color="warning">Promising</badge>\n</row>\n\nMy view.') == "# Rating\n\n68/100\nPromising\n\nMy view."
        assert _w('Upload the ZIP. <AskUserFiles kind="file" />') == "Upload the ZIP."
        assert _w('<box border radius="xl" padding={3}>\n    **ACTIVE**\n\n    <text color="secondary">Send it</text>\n  <icon name="arrow-down"/>\n</box>\nAfter.') == "**ACTIVE**\n\nSend it\nAfter."
        for _same in ["Set the <title> tag in the head.", "<title> is an HTML tag.", "Use `<box padding={3}>` here.", "```html\n<row gap={3}>\n<title>x</title>\n</row>\n```", "plain text", "a < b and <text> stays"]:
            assert _w(_same) == _same, _same
        for _same in ['    <row align="center" gap={3}>\n    </row>', "<title>My page</title>", "<row>\n<col>value</col>\n</row>", '<svg>\n<title>Logo</title>\n<text x="1" y="2">Hi</text>\n</svg>']:
            assert _w(_same) == _same, _same  # indented code and HTML written without a fence
        # the chat keeps the raw reply, the caller gets it stripped: a short reply must still match, or it loses its web chat
        for _raw in ['<badge color="success">Done</badge>', '<badge color="success">Project complete</badge>\n\nAll good.',
                     '<row align="center" gap={3}>\n  <title size="2xl" tabularNums>68/100</title>\n  <badge color="warning">Promising</badge>\n</row>',
                     'Please send the ZIP. <AskUserFiles kind="file" />', '<AskUserFiles kind="file" />']:
            assert f.same_reply({"role": "assistant", "content": _w(_raw)}, _raw), _raw
        assert not f.same_reply({"role": "assistant", "content": "A completely different reply about weather in Lisbon."}, '<badge color="success">Done</badge>')
        _c = _w('Scores:\n\n<Chart content={{"xKey":"area","series":[{"dataKey":"score","label":"Score","valueSuffix":"/10"}],"data":[{"area":"Concept","score":9}]}}/>\n\nEnd.')
        assert "| Area | Score |" in _c and "| Concept | 9/10 |" in _c and "<Chart" not in _c, _c
        assert _w("<Chart content={{not json}}/>") == "<Chart content={{not json}}/>", "a chart that can't be read stays"
        assert f.openai_result({"id": 1, "response": 'Done. <AskUserFiles kind="file" />'}, "p", "chatgpt", [])[0]["choices"][0]["message"]["content"] == "Done."
        # a system message landing before the reply moves it along by one: still the same chat, and the delta starts after it
        _saved = {"s": {"url": "u", "n": 3, "last": "The saved reply, in full words."}}
        _u, _a, _sys = {"role": "user", "content": "q"}, {"role": "assistant", "content": "The saved reply, in full words."}, {"role": "system", "content": "hook"}
        assert f.find_conversation(_saved, "s", [_u, _sys, _sys, _a, {"role": "user", "content": "next"}]) == ("s", 3)
        assert f.find_conversation(_saved, "s", [_a, _sys, _sys, {"role": "user", "content": "next"}]) == ("s", 0)
        assert f.find_conversation(_saved, "s", [_a, _u, _sys, {"role": "user", "content": "next"}]) == (None, None)  # a user message between: not moved, rewound
        # older messages merged or dropped (the 11-05 failure: saved n=103, the reply now at 101, a user message after it): same chat
        _hist = [{"role": "user", "content": "first"}] + [{"role": "assistant", "content": f"step {n} of the old work"} for n in range(99)]
        _asked = {"role": "user", "content": "what do you make of it?"}
        _reply = {"role": "assistant", "content": "The saved reply, in full words."}
        _moved = {"s": {"url": "u", "n": 103, "last": _reply["content"], "ask": f.ask_mark(_hist + [_asked, _asked])}}
        _now = _hist + [_asked, _reply, {"role": "user", "content": "next"}]
        assert _now.index(_reply) == 101 and f.find_conversation(_moved, "s", _now) == ("s", 101)
        # a note added to the question (an old image left out) doesn't lose it
        _noted = _hist + [{"role": "user", "content": [{"type": "text", "text": "[An older image was left out.]"}, {"type": "text", "text": _asked["content"]}]}, _reply, {"role": "user", "content": "next"}]
        assert f.find_conversation(_moved, "s", _noted) == ("s", 101)
        # the same words answering another question are a rewind, not this chat; nor is a chat saved before this was kept
        _other = _hist + [{"role": "user", "content": "a different question entirely"}, _reply, {"role": "user", "content": "next"}]
        assert f.find_conversation(_moved, "s", _other) == (None, None)
        assert f.find_conversation({"s": {k: v for k, v in _moved["s"].items() if k != "ask"}}, "s", _now) == (None, None)
        # 4: a big chat handed over: the conversation gets a real share, system text is what shrinks, about 3 parts at most
        _long = [{"role": "system", "content": _big_system}, {"role": "user", "content": "OPENING of the long chat"}]
        for n in range(300):
            _long.append({"role": "assistant", "content": f"said {n} " + "a" * 600} if n % 2 else {"role": "user", "content": f"asked {n} " + "b" * 600})
        _long.append({"role": "user", "content": "THE LAST QUESTION"})
        _tools = [{"type": "function", "function": {"name": "mcp__claudeswap__lookup", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]
        _replies = iter(["Handed over."])
        f.openai_chat({"model": "chatgpt", "tools": _tools, "messages": _long})
        _p = _subs[-1]["prompt"]
        assert len(f.split_message(_p, "chatgpt")) <= 3, len(_p)
        _system_left = _p.count("S" * 50) * 50
        assert _p.count("S") < 0.4 * len(_p) and sum(c in "ab" for c in _p) > 60_000, (_p.count("S"), len(_p))
        assert "OPENING of the long chat" in _p and "THE LAST QUESTION" in _p
        assert "Earlier messages left out" in _p and "call mcp__claudeswap__lookup with a few words" in _p, _p[:300]
        assert _p.endswith("mcp__claudeswap__lookup(q?)]" + f.HANDOVER_LAST) and "your tools work" in _p[-800:], _p[-800:]  # by the end of the parts, a reminder, then "same session"
        _replies = iter(["Handed over again."])
        f.openai_chat({"model": "gemini", "messages": _long})  # no such tool: no such note
        assert "Earlier messages left out" in _subs[-1]["prompt"] and "lookup" not in _subs[-1]["prompt"]
        # a small system prompt in a big chat isn't cut, and a small chat costs one message
        _h = f.render_history([{"role": "system", "content": "s" * 1000}, {"role": "user", "content": "hi"}], 50_000)
        assert "s" * 1000 in _h and "cut" not in _h
        _h = f.render_history([{"role": "system", "content": "s" * 40_000}, {"role": "user", "content": "hi"}], 50_000)
        assert "characters of system text shortened" in _h and len(_h) < 20_000 and "hi" in _h, len(_h)
    finally:
        f.submit, f.wait_answer = _real
    print("one conversation, one web chat ok")

if not LIVE:  # a short new chat is one message: job 560 said one word in 2 parts and 49.8 s, half a minute of it the gap before part 2
    _real = f.submit, f.wait_answer
    _subs = []

    def _submit(prompt, chat=None, source="API", provider="chatgpt", files=(), extra=None, **k):
        _subs.append({"prompt": prompt, "chat": chat})
        return 7000 + len(_subs)

    def _wait(i, tick=None, timeout=1800):
        return {"id": i, "chat": f"https://x/c/one{i}", "response": "alpha"}

    def _tool(name, chars):
        pad = "d" * (chars - len(f"- {name}(needed_arg: string, other_arg: string?): ") - 1)  # a line of this length
        return {"type": "function", "function": {"name": name, "description": pad, "parameters": {
            "type": "object", "properties": {"needed_arg": {"type": "string"}, "other_arg": {"type": "string"}}, "required": ["needed_arg"]}}}

    # the shape of job 560: tool list 17,266 (103 tools, 72 of them mcp__, 11,032), main 6,154, user 2,606, hook 27,155
    _names = [f"mcp__server__tool{n}" for n in range(72)] + [f"Builtin{n}" for n in range(31)]
    _shape_tools = [_tool(n, 153 if n.startswith("mcp__") else 201) for n in _names]
    _main = {"role": "system", "content": "MAINSTART " + "m" * 6134 + " MAINEND"}
    _user = {"role": "user", "content": "USERSTART " + "u" * 2586 + " say alpha"}
    _hook = {"role": "system", "content": "HOOKSTART " + "h" * 27135 + " HOOKEND"}
    _list = f.render_tools(_shape_tools)
    assert 17_500 < len(f.INTRO) + len(_list) < 18_500, len(_list)  # intro 764 + tool list 17,266
    assert sum(len(ln) + 1 for ln in _list.splitlines() if ln.startswith("- mcp__")) in range(10_900, 11_200), "the mcp lines"
    f.submit, f.wait_answer = _submit, _wait
    try:
        for _prov in f.PROVIDERS:
            _before = len(_subs)
            _r, _e = f.openai_chat({"model": _prov, "tools": _shape_tools, "messages": [_main, _user, _hook]})
            assert not _e and len(_subs) == _before + 1, _e
            _p = _subs[-1]["prompt"]
            _limit = f.SEND_LIMIT[_prov]
            assert len(_p) <= _limit - f.ONE_PART_SPARE, (_prov, len(_p))  # ask() only splits what is over the limit
            assert _main["content"] in _p and _user["content"] in _p, _prov  # the main prompt and the user's message stay whole
            assert all(n in _p for n in _names) and _p.count("needed_arg") == len(_names), _prov  # every tool, its parameters
            assert "HOOKSTART" in _p and "HOOKEND" in _p and "characters of system text shortened" in _p, _prov
            assert "Reminder from the tool runner" not in _p, _prov  # one part: the list is right there
            _hook_left = _p.index("HOOKEND") + 7 - _p.index("HOOKSTART")
            print(f"  job 560 shape, {_prov}: {len(_p):,} characters of {_limit:,}, hook text left about {_hook_left:,}")
            assert _hook_left >= f.HOOK_KEEP - 100, _prov

        # the same prompt with the whole system text small enough: nothing is cut, and it's the same text as ever
        _small = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
        _p = f.one_part_prompt(_small, _shape_tools, f.SEND_LIMIT["chatgpt"])
        assert _p == f.INTRO + f.render_tools(_shape_tools) + f.CONVERSATION + "\n\n".join(f.render_msg(m) for m in _small) + "\n\n" + f.TOOL_LINE, _p[-200:]

        # a bigger main prompt: MCP lines give way before it does, keeping every name and parameter name
        _big_main = {"role": "system", "content": "MAINSTART " + "m" * 13_000 + " MAINEND"}
        _p = f.one_part_prompt([_big_main, _user, _hook], _shape_tools, f.SEND_LIMIT["gemini"])
        assert len(_p) <= f.SEND_LIMIT["gemini"] and _big_main["content"] in _p, len(_p)
        assert all(n in _p for n in _names) and "- mcp__server__tool0(needed_arg, other_arg?)\n" in _p and "- Builtin0(needed_arg: string, other_arg: string?): d" in _p, _p[:900]
        # too big even so: the main prompt is cut, the message is still one part
        _huge_main = {"role": "system", "content": "MAINSTART " + "m" * 46_000 + " MAINEND"}
        _p = f.one_part_prompt([_huge_main, _user, _hook], _shape_tools, f.SEND_LIMIT["gemini"])
        assert len(_p) <= f.SEND_LIMIT["gemini"] and "MAINSTART" in _p and "MAINEND" in _p and _user["content"] in _p, len(_p)

        # hook output in many small messages: the short ones stay whole, the big one gives way, and the order stays
        _late = [{"role": "system", "content": f"small hook {n}"} for n in range(5)]
        _p = f.one_part_prompt([_main, _user, _hook] + _late, _shape_tools, f.SEND_LIMIT["gemini"])
        assert len(_p) <= f.SEND_LIMIT["gemini"] and all(m["content"] in _p for m in _late) and _p.index("HOOKEND") < _p.index("small hook 0"), len(_p)

        # a real handover stays one: the conversation doesn't fit one part, so it keeps its budget and its words
        _conv = [_main, {"role": "user", "content": "OPENING of a real handover"}]
        for n in range(60):
            _conv.append({"role": "assistant", "content": f"said{n} " + "a" * 600} if n % 2 else {"role": "user", "content": f"asked{n} " + "b" * 600})
        _conv += [_hook, {"role": "user", "content": "THE LAST QUESTION of the handover"}]
        for _prov in f.PROVIDERS:
            assert f.one_part_prompt(_conv, _shape_tools, f.SEND_LIMIT[_prov]) is None, _prov
            f.openai_chat({"model": _prov, "tools": _shape_tools, "messages": _conv})
            _p = _subs[-1]["prompt"]
            assert 1 < len(f.split_message(_p, _prov)) <= 3, (_prov, len(_p))
            assert all(m["content"] in _p for m in _conv if m["role"] != "system"), _prov  # every message, word for word
            assert "Reminder from the tool runner" in _p[-6000:] and _p.rstrip().endswith("]"), _prov  # in parts: the reminder stays
            print(f"  handover, {_prov}: {len(_p):,} characters in {len(f.split_message(_p, _prov))} parts, conversation whole")

        # no tools, and a chat with no system text at all, are one part as before
        assert f.one_part_prompt([{"role": "user", "content": "x"}], [], 30_000) == f.INTRO + f.CONVERSATION + "[FROM USER]\nx"
        # too big with nothing to cut: a handover, not an over-long part
        assert f.one_part_prompt([{"role": "user", "content": "x" * 40_000}], [], 30_000) is None
        assert f.one_part_prompt([{"role": "user", "content": "x" * 29_690}, _main], [], 30_000) is None  # under the floor: not worth a gutted prompt
        # the helpers keep to their room
        for _room in (0, 10, 39, 80, 100, 5000):
            assert len(f.cut_middle("z" * 20_000, _room)) <= _room, _room
        assert f.cut_middle("short", 100) == "short"
        assert f.even_cap([10, 10, 1000], 520) == 500 and f.even_cap([10, 20], 100) == 20 and f.even_cap([], 100) == 0
    finally:
        f.submit, f.wait_answer = _real
    print("a short new chat is one part, a handover keeps its conversation ok")

if not LIVE:  # live on 2.1.70: #565 lost its tools on its third turn and no nudge fired; #567's error came back as an answer
    _real = f.submit, f.wait_answer
    _subs = []
    _replies = iter([])

    def _submit(prompt, chat=None, source="API", provider="chatgpt", files=(), extra=None, **k):
        _subs.append({"prompt": prompt, "chat": chat, "extra": {k: v for k, v in (extra or {}).items() if k != "mem"} or None})
        return 8000 + len(_subs)

    def _wait(i, tick=None, timeout=1800):
        return {"id": i, "chat": f"https://x/c/five{i}", "response": next(_replies)}

    _tl = [{"type": "function", "function": {"name": "Bash", "description": "Run a command.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]
    f.submit, f.wait_answer = _submit, _wait
    try:
        # every message with a user in it carries the format, at its very end; a tool result doesn't need it
        _u = {"role": "user", "content": "five: start"}
        _replies = iter(["First answer of this little chat, about nothing.", "Second answer of this little chat, still nothing.", "Third answer, with a result in it now."])
        f.openai_chat({"model": "chatgpt", "tools": _tl, "messages": [_u]})
        assert _subs[-1]["prompt"].endswith(f.TOOL_LINE), _subs[-1]["prompt"][-200:]  # the first message too
        assert "Reminder from the tool runner" not in _subs[-1]["prompt"]  # the names are at its start, in one part
        _m = [_u, {"role": "assistant", "content": "First answer of this little chat, about nothing."},
              {"role": "user", "content": "Use your tools to run the shell command: echo tool-ok."}, {"role": "system", "content": "<total_tokens>15000000 tokens left</total_tokens>"}]
        f.openai_chat({"model": "chatgpt", "tools": _tl, "messages": _m})
        assert _subs[-1]["chat"] != "new" and _subs[-1]["prompt"].endswith(f.TOOL_LINE), _subs[-1]["prompt"]
        assert "total_tokens" not in _subs[-1]["prompt"], _subs[-1]["prompt"]  # the counter stays out, and the line still ends it
        assert "```tool on its own line" in f.TOOL_LINE and "ToolName {JSON arguments}" in f.TOOL_LINE and len(f.TOOL_LINE) < 260
        _m += [{"role": "assistant", "content": "Second answer of this little chat, still nothing."}, {"role": "tool", "tool_call_id": "c", "content": "a result"}]
        f.openai_chat({"model": "chatgpt", "tools": _tl, "messages": _m})
        assert f.TOOL_LINE not in _subs[-1]["prompt"] and _subs[-1]["extra"] == {"agent_turn": "tool"}, _subs[-1]
        # no tools on offer: no such line, anywhere
        _replies = iter(["No tools here.", "Still no tools here at all."])
        _u2 = {"role": "user", "content": "five: no tools"}
        f.openai_chat({"model": "chatgpt", "messages": [_u2]})
        assert f.TOOL_LINE not in _subs[-1]["prompt"]
        f.openai_chat({"model": "chatgpt", "messages": [_u2, {"role": "assistant", "content": "No tools here."}, {"role": "user", "content": "go on"}]})
        assert f.TOOL_LINE not in _subs[-1]["prompt"] and _subs[-1]["chat"] != "new"

        # #565's exact sentence fires the nudge, and the second reply is the answer. Why it missed: no listed name in it, and
        # only "the" was allowed between "have access to" and "tools", so "the shell tools" got past
        _sentence = "I don't have access to the shell tools listed in the pasted conversation."
        assert f.NO_TOOLS_AT_ALL_RE.search(_sentence)
        _replies = iter([_sentence, '```tool\nBash {"command": "echo tool-ok"}\n```'])
        _n = len(_subs)
        _r = f.openai_chat({"model": "chatgpt", "tools": _tl, "messages": [{"role": "user", "content": "five: run it"}]})[0]
        assert len(_subs) == _n + 2 and "Reminder from the tool runner" in _subs[-1]["prompt"] and "do what I asked" in _subs[-1]["prompt"], _subs[-1]
        assert _r["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "Bash", _r
        for _no in ("I don’t have access to the shell tools listed.", "I can't run shell commands here.", "I cannot execute code in this chat.",
                    "I don't have access to a terminal.", "I do not have access to your files.", "I'm unable to use the listed tools.",
                    "I don't have any tools.", "No tools are available.", "I have no access to those shell tools.",
                    "I don't have the other session's Windows tools in this chat",  # a handover, 11-08
                    "The tool executed, but this environment cannot access `C:\\Users\\jaide\\Downloads\\Fountainhead`."):  # its own sandbox, 11-08
            assert f.NO_TOOLS_AT_ALL_RE.search(_no), _no
        # no false alarms: answers that talk about tools or commands without saying they're out of reach
        for _ok in ("Tools are useful for many jobs.", "The shell tools are listed in the manual.", "Run the tests with this command.",
                    "You don't have to install any tools first.", "I ran the command and it printed tool-ok.", "A hammer is one of the tools you need.",
                    "You can't run scripts in that folder.", "If you cannot use the tools, ask for help.", "I don't have an opinion on which tools you pick.",
                    "It can't execute code without a runtime.", "You don't have access to the shell tools on that plan."):
            assert not f.NO_TOOLS_AT_ALL_RE.search(_ok), _ok
        _rm = f.tool_reminder([{"function": {"name": "Bash", "parameters": {"properties": {"command": {}}, "required": ["command"]}}}])
        assert "Don't use your own built-in tools" in _rm and _rm.endswith("Bash(command)]"), _rm
        assert f.NO_TOOL_NAMED_RE.search("the PC-side Bash and PowerShell tools from your previous session are not exposed here")
        assert f.NO_TOOLS_AT_ALL_RE.search("I can’t invoke Fountainhead’s local execution tools from this interface.")
        assert "same session" in f.HANDOVER_LAST and "tool block" in f.HANDOVER_LAST
        # none on offer: it's simply true, so no nudge
        _replies = iter([_sentence])
        _n = len(_subs)
        f.openai_chat({"model": "chatgpt", "messages": [{"role": "user", "content": "five: no tools here"}]})
        assert len(_subs) == _n + 1, _subs[-1]

        # #567: Gemini's error sentence is a real failure, not an answer; a long reply that mentions one is an answer
        _replies = iter(["I seem to be encountering an error. Can I try something else for you?"])
        _res, _err = f.openai_chat({"model": "gemini", "messages": [{"role": "user", "content": "five: gemini error"}]})
        assert _res is None and "encountering an error" in _err and _err.startswith("Gemini"), (_res, _err)
        _long = "If the build says it is encountering an error, read the first line of the log. " * 6
        _replies = iter([_long])
        _res, _err = f.openai_chat({"model": "gemini", "messages": [{"role": "user", "content": "five: gemini advice"}]})
        assert _res and not _err and len(_long) >= 300, _err

        # the first message says these are its own, with nothing asking it to complete a pasted transcript
        _p = f.one_part_prompt([{"role": "user", "content": "x"}], _tl, 30_000)
        assert "you are the assistant" in _p and "not a pasted document" in _p and "Your tools, which run on my computer:" in _p, _p
        assert "plain-text protocol" not in _p and "conversation below" not in _p, _p
    finally:
        f.submit, f.wait_answer = _real
    print("tools stay known on every turn, the nudge and the site error catch #565 and #567 ok")

if not LIVE:  # live on 2.1.71: a false retry replayed #565's answer (same counter line last), and #569 made up a tool's output
    _real = f.submit, f.wait_answer
    _subs = []
    _n_answers = iter(range(1000))

    def _submit(prompt, chat=None, source="API", provider="chatgpt", files=(), extra=None, **k):
        _subs.append({"prompt": prompt, "chat": chat, "extra": {k: v for k, v in (extra or {}).items() if k != "mem"} or None})
        return 9000 + len(_subs)

    def _wait(i, tick=None, timeout=1800):
        _t.sleep(0.2)
        return {"id": i, "chat": f"https://x/c/six{i}", "response": f"Answer number {next(_n_answers)} from the site."}

    _count = {"role": "system", "content": "<total_tokens>15000000 tokens left</total_tokens>"}
    f.submit, f.wait_answer = _submit, _wait
    try:
        # the same opening and length, the same counter line last, a different question: a new job, never the old answer
        _top = {"role": "system", "content": "six: the same opening"}
        _ask = lambda words: [_top, {"role": "user", "content": words}, _count]
        _n = len(_subs)
        _a = f.openai_chat({"model": "chatgpt", "messages": _ask("first question")})[0]
        _b = f.openai_chat({"model": "chatgpt", "messages": _ask("a different question")})[0]
        assert len(_subs) == _n + 2, _subs[-1]
        assert _a["choices"][0]["message"]["content"] != _b["choices"][0]["message"]["content"], (_a, _b)
        # the same in the middle of a chat, the shape that replayed #565
        _reply = _a["choices"][0]["message"]["content"]
        _mid = lambda words: _ask("first question") + [{"role": "assistant", "content": _reply}, {"role": "user", "content": words}, _count]
        _n = len(_subs)
        _c = f.openai_chat({"model": "chatgpt", "messages": _mid("turn two, one way")})[0]
        _sibling = f.openai_chat({"model": "chatgpt", "messages": _mid("turn two, another way")})[0]
        assert len(_subs) == _n + 2 and _c["choices"][0]["message"]["content"] != _sibling["choices"][0]["message"]["content"], _subs[-1]
        # a real retry is still a retry: the same body, no job and the same answer
        _n = len(_subs)
        _d = f.openai_chat({"model": "chatgpt", "messages": _ask("a different question")})[0]
        assert len(_subs) == _n and _d["choices"][0]["message"]["content"] == _b["choices"][0]["message"]["content"], _d
        # ...also when only the counter moved between the two
        _moved = {"role": "system", "content": "<total_tokens>14999000 tokens left</total_tokens>"}
        _d = f.openai_chat({"model": "chatgpt", "messages": [_top, {"role": "user", "content": "a different question"}, _moved]})[0]
        assert len(_subs) == _n and _d["choices"][0]["message"]["content"] == _b["choices"][0]["message"]["content"], _d
        assert f.last_sig([_top, _count]) == f.last_sig([_top, _moved]) != f.last_sig([_top, {"role": "user", "content": "x"}, _count])
        # two different requests at once don't share a running job (the INFLIGHT key had the same flaw)
        _n = len(_subs)
        _out = []
        _ts = [threading.Thread(target=lambda w=w: _out.append(f.openai_chat({"model": "chatgpt", "messages": [_top, {"role": "user", "content": w}, _count]}))) for w in ("together one", "together two")]
        [t.start() for t in _ts]
        [t.join() for t in _ts]
        assert len(_subs) == _n + 2 and all(r for r, e in _out), _out
        # ...while the same one twice at once still does
        _n = len(_subs)
        _out = []
        _same = {"model": "chatgpt", "messages": [_top, {"role": "user", "content": "together again"}, _count]}
        _ts = [threading.Thread(target=lambda: _out.append(f.openai_chat(_same))) for _ in range(2)]
        [t.start() for t in _ts]
        [t.join() for t in _ts]
        assert len(_subs) == _n + 1 and _out[0][0]["choices"][0]["message"]["content"] == _out[1][0]["choices"][0]["message"]["content"], _out

        # a first message: the ask is the last thing it reads apart from the format line, and the counter is gone
        _sh = [{"type": "function", "function": {"name": "Bash", "description": "Run a command.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]
        _hook = {"role": "system", "content": "HOOKSTART " + "h" * 500 + "\n\n<total_tokens>15000000 tokens left</total_tokens>\n\nToday's date is 2026-11-05."}
        _ask_it = {"role": "user", "content": "Use your tools to run the shell command: echo tool-ok"}
        _main = {"role": "system", "content": "MAINSTART be brief"}
        _p = f.one_part_prompt([_main, _ask_it, _hook, _count], _sh, 30_000)
        assert "total_tokens" not in _p and "Today's date is 2026-11-05." in _p, _p[-300:]  # the rest of that hook stays
        assert _p.index("MAINSTART") < _p.index("HOOKSTART") < _p.index("echo tool-ok"), _p[-700:]
        assert _p.endswith("[FROM USER]\n" + _ask_it["content"] + "\n\n" + f.TOOL_LINE), _p[-400:]
        assert "never write a tool's output yourself" in f.TOOL_LINE and "never write a tool's output yourself" in f.render_tools(_sh).replace('never "\n', "never ")
        # job 560's shape still fits, with the ask last on all three
        for _prov, _limit in f.SEND_LIMIT.items():
            _p = f.one_part_prompt([{"role": "system", "content": "m" * 6000}, _ask_it, {"role": "system", "content": "HOOKSTART " + "h" * 27000}, _count],
                                   [{"type": "function", "function": {"name": f"tool{n}", "description": "d" * 150, "parameters": {"type": "object", "properties": {"a": {}}}}} for n in range(100)], _limit)
            assert len(_p) <= _limit - f.ONE_PART_SPARE and _p.endswith(_ask_it["content"] + "\n\n" + f.TOOL_LINE), (_prov, len(_p))
        # tool results after the ask: that order is the conversation's own, and stays
        _flow = [_ask_it, {"role": "assistant", "content": "ok"}, {"role": "tool", "tool_call_id": "c", "content": "printed it"}, {"role": "system", "content": "a late hook"}]
        assert f.ask_last(_flow) == _flow
        assert f.ask_last([{"role": "assistant", "content": "a"}]) == [{"role": "assistant", "content": "a"}]
        # a delta: the same, and one holding only the counter still sends something
        _u = {"role": "user", "content": "six: a delta chat"}
        _subs.clear()
        _r1 = f.openai_chat({"model": "chatgpt", "tools": _sh, "messages": [_u]})[0]["choices"][0]["message"]["content"]
        _m = [_u, {"role": "assistant", "content": _r1}, {"role": "user", "content": "the ask in the delta"}, {"role": "system", "content": "a hook after it"}, _count]
        f.openai_chat({"model": "chatgpt", "tools": _sh, "messages": _m})
        _p = _subs[-1]["prompt"]
        assert _subs[-1]["chat"] != "new" and "total_tokens" not in _p and _p.index("a hook after it") < _p.index("the ask in the delta") < _p.index("You can use your tools"), _p
        assert f.without_noise([_count]) == [] and f.without_noise([{"role": "user", "content": _count["content"]}]) == [{"role": "user", "content": _count["content"]}]  # a user's words stay

        # a handover keeps what it kept: no reordering, every conversation message, and only the counter goes
        _conv = [_main, {"role": "user", "content": "OPENING of a real handover"}]
        for n in range(60):
            _conv.append({"role": "assistant", "content": f"said{n} " + "a" * 600} if n % 2 else {"role": "user", "content": f"asked{n} " + "b" * 600})
        _conv += [{"role": "user", "content": "THE LAST QUESTION"}, {"role": "system", "content": "HOOK AFTER THE LAST QUESTION"}, _count]
        _tools60 = [{"type": "function", "function": {"name": f"tool{n}", "description": "d" * 150, "parameters": {"type": "object", "properties": {"a": {}}}}} for n in range(100)]
        assert f.one_part_prompt(_conv, _tools60, f.SEND_LIMIT["gemini"]) is None
        f.openai_chat({"model": "gemini", "tools": _tools60, "messages": _conv})
        _p = _subs[-1]["prompt"]
        assert _subs[-1]["chat"] == "new" and all(m["content"] in _p for m in _conv if m["role"] != "system" or m is _main), "kept"
        assert "total_tokens" not in _p and _p.index("THE LAST QUESTION") < _p.index("HOOK AFTER THE LAST QUESTION") < _p.index("Reminder from the tool runner"), _p[-300:]
    finally:
        f.submit, f.wait_answer = _real
    print("no false retries, the ask comes last, no counter lines ok")
