"""net.Streams: a reply is the stream that is new since mark(); Gemini's channel stays open across turns (3.1.8)."""
import json
import net


def stream(**kw):
    return {"url": "x", "buf": "", "text": "", "done": False, "closed": False, "msgs": {}, "status": 200, "n": 0, "t": 0, **kw}


g = net.Streams("gemini", log=lambda *a: None)
g.s[1] = stream(text="first", done=True, n=3, cand="rc_a", marked=True)
seen = g.mark()
assert g.reply(seen) is None
g.s[1].update(text="second", cand="rc_b", n=5)
assert g.reply(seen) is None  # the open channel's later replies come from the page (3.1.8 tried otherwise: wrong text)
# 11-28 (#753, read live): each Gemini reply comes on a new stream with a new reply id: "fresh", so it beats a stale page
g.s[2] = stream(text="Spinach", done=True, n=3, cand="rc_c", marked=True, t=seen["__t"] + 1)
assert g.reply(seen)["fresh"] is True and g.reply(seen)["text"] == "Spinach"
g.s[2]["cand"] = "rc_a"  # an id seen before the send: an old reply, never trusted over the page
assert g.reply(seen)["fresh"] is False
c = net.Streams("chatgpt", log=lambda *a: None)
c.s[2] = stream(text="hi", n=1, t=c.mark()["__t"] + 1)
assert c.reply({"__t": 0})["fresh"] is False  # no reply ids on ChatGPT: unchanged
c = net.Streams("chatgpt", log=lambda *a: None)
c.s[1] = stream(text="old", n=3)
seen = c.mark()
c.s[1]["n"] = 4
assert c.reply(seen) is None  # another chat's older stream growing is not this reply
# 11-27 (#731): the guest markdown escapes punctuation outside code; code keeps every backslash
u = net.unescape_md
assert u(r"**The plan\:** back\! `New World`\. ok") == "**The plan:** back! `New World`. ok"
assert u(r"a real \\: stays") == r"a real \: stays"
assert u(r"C:\Users\jaide") == r"C:\Users\jaide"
fence = '```tool\npowershell command="$d=\\"$env:APPDATA\\.x\\"; echo \\!"\n```'
assert u(r"see\: " + fence) == "see: " + fence
assert u(r"`$env:APPDATA\.sklauncher`") == r"`$env:APPDATA\.sklauncher`"
st = {"msgs": {}, "text": ""}
for mid, md in (("a", "Worked for a couple of seconds"), ("b", r"AYO\! it runs")):
    net.chatgpt(st, json.dumps({"type": "content", "messageId": mid, "markdown": md}))
assert st["text"] == "AYO! it runs", st["text"]  # activity lines are not the answer
print("net ok")
