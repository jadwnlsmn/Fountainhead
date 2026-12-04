"""Replies from the site's network data, not the drawn page (fork stage 1).

An init script wraps window.fetch and XMLHttpRequest and copies each possible chat stream into Python as it arrives
(context.expose_binding "__fhNet"). One decoder per site reads it line by line into the reply text and a done flag:
the site's own end marker, else the stream closing. The page is only used for state.
Formats, read live 2026-11-23 (FORK-LOG.md):
- ChatGPT guest build ("unauth-mweb"): NDJSON {"version":2,"type":...}; "content" events carry the whole reply so far
  as markdown or dil.fallbackMarkdown; {"type":"end"} closes the turn. The signed-in SSE delta format is also read.
- Gemini: a BrowserChannel GET long-poll (processSession) of [[n,["<base64 protobuf>"]]] frames; the candidate holds
  its id ("rc_...") at field 1, the text so far at 2.1 and a status at 9.1 (2 = finished). The channel stays open
  across turns, so the end is that status, not the stream closing.
- Grok: NDJSON {"result": {"response": {"token": ...}}} lines."""
import base64
import contextlib
import json
import re
import time

# every response whose URL could be a chat stream (any method: Gemini's reply comes on a GET long-poll)
NET_JS = r"""(() => {
  if (window.__fhNetOn) return; window.__fhNetOn = 1;
  const send = m => { try { window.__fhNet(m); } catch (e) {} };
  let n = 0;
  const WANT = /conversation|processSession|StreamGenerate|app-chat|grok\.com\/(rest|api)\//i;
  const of = window.fetch;
  window.fetch = async function (input, init) {
    const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    const url = String((input && input.url) || input);
    const res = await of.apply(this, arguments);
    if (!WANT.test(url)) return res;
    const id = 'f' + (++n) + '-' + Date.now();
    try {
      const r = res.clone().body.getReader(), d = new TextDecoder();
      send({id, url, start: 1, type: res.headers.get('content-type') || '', status: res.status});
      (async () => {
        try { for (;;) { const {done, value} = await r.read(); if (done) break; send({id, chunk: d.decode(value, {stream: true})}); } }
        catch (e) { send({id, error: String(e)}); }
        send({id, end: 1});
      })();
    } catch (e) {}
    return res;
  };
  const XO = XMLHttpRequest.prototype.open, XS = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) { this.__fh = {m: String(m).toUpperCase(), u: String(u)}; return XO.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function () {
    const x = this, i = x.__fh;
    if (i && WANT.test(i.u)) {
      const id = 'x' + (++n) + '-' + Date.now(); let at = 0, started = 0;
      const push = () => {
        if (!started && x.readyState >= 2) { started = 1; send({id, url: i.u, start: 1, type: x.getResponseHeader('content-type') || '', status: x.status}); }
        if (started && x.readyState >= 3 && (x.responseType === '' || x.responseType === 'text')) {
          const t = x.responseText; if (t.length > at) { send({id, chunk: t.slice(at)}); at = t.length; }
        }
      };
      x.addEventListener('readystatechange', push); x.addEventListener('progress', push);
      x.addEventListener('loadend', () => { push(); if (started) send({id, end: 1}); });
    }
    return XS.apply(this, arguments);
  };
})();"""

# which response is the chat stream, per site
STREAM_URL = {
    "chatgpt": re.compile(r"/conversation(?:/updates)?(?:\?|$)"),
    "gemini": re.compile(r"/processSession\?(?=.*TYPE=xmlhttp)|StreamGenerate"),
    "grok": re.compile(r"/rest/app-chat/conversations/(?:new|[\w-]+/responses)"),
}


def _json(line):
    line = line.strip()
    if line.startswith("data:"):
        line = line[5:].strip()
    if not line.startswith("{"):
        return None
    try:
        v = json.loads(line)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


CODE = re.compile(r"(```[\s\S]*?(?:```|$)|`[^`\n]+`)")  # fenced blocks (to the end if unclosed) and inline code


def unescape_md(md):
    """Markdown's backslash escapes undone outside code, as the page shows them: "\\:" -> ":", "\\\\" -> "\\".
    Code (tool blocks, commands, paths in backticks) keeps every backslash."""
    parts = CODE.split(md)
    return "".join(p if i % 2 else re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", p) for i, p in enumerate(parts))


def chatgpt(st, line):
    ev = _json(line)
    if not ev:
        return
    if ev.get("type") == "end":
        st["done"] = True
    elif ev.get("type") == "content":  # guest build: the whole reply so far, per message
        md = ev.get("markdown") or (ev.get("dil") or {}).get("fallbackMarkdown") or ""
        if md:
            mid = ev.get("messageId", "")
            st["msgs"][mid] = st["msgs"].get(mid, "") + md if ev.get("mode") == "append" and ev.get("markdown") else md
            # 11-27: only the newest message is the answer (earlier ones are its activity lines: "Worked for a couple of
            # seconds"), and this markdown is converted back from the drawn reply, so its punctuation comes escaped
            st["text"] = unescape_md(list(st["msgs"].values())[-1]).strip()
    else:  # signed-in SSE: a message snapshot, or JSON-patch deltas on parts/0
        v = ev.get("v")
        msg = ev.get("message") or (v.get("message") if isinstance(v, dict) else None)
        if isinstance(msg, dict) and (msg.get("author") or {}).get("role") == "assistant":
            parts = (msg.get("content") or {}).get("parts") or []
            st["text"] = "".join(p for p in parts if isinstance(p, str))
            return
        ops = v if ev.get("o") == "patch" else [ev] if "v" in ev else []
        for op in ops if isinstance(ops, list) else []:
            if isinstance(op, dict) and isinstance(op.get("v"), str) and op.get("p", "/message/content/parts/0") == "/message/content/parts/0":
                st["text"] = op["v"] if op.get("o") == "replace" else st["text"] + op["v"]


def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 128:
            return r, i


def _fields(b):
    """One protobuf message's fields as (number, value): int for varints, bytes for length-delimited."""
    i, out = 0, []
    while i < len(b):
        k, i = _varint(b, i)
        f, t = k >> 3, k & 7
        if f == 0:
            raise ValueError("field 0")
        if t == 0:
            v, i = _varint(b, i)
        elif t == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
            if i > len(b):
                raise ValueError("short")
        elif t in (1, 5):
            v, i = None, i + (8 if t == 1 else 4)
        else:
            raise ValueError(f"wire type {t}")
        out.append((f, v))
    return out


def _candidate(b, depth=0):
    """(text, status) of the first message holding a "rc_" id at field 1, searched depth-first; None if none."""
    try:
        fs = _fields(b)
    except (ValueError, IndexError):
        return None
    d = dict(fs)
    if isinstance(d.get(1), bytes) and d[1].startswith(b"rc_") and isinstance(d.get(2), bytes):
        with contextlib.suppress(ValueError, IndexError):  # not decodable: not the candidate after all
            text = dict(_fields(d[2])).get(1, b"").decode("utf-8")
            status = dict(_fields(d[9])).get(1) if isinstance(d.get(9), bytes) else None
            return text, status, d[1].decode("ascii", "replace")
    if depth < 12:
        for _, v in fs:
            if isinstance(v, bytes) and len(v) > 2 and (c := _candidate(v, depth + 1)):
                return c
    return None


def gemini(st, line):
    st["marked"] = True  # the channel has its own end marker and stays open across turns: its closing means nothing
    for m in re.finditer(r'\[\[\d+,\["([A-Za-z0-9+/_=-]{8,})"\]\]\]', line):
        with contextlib.suppress(ValueError):
            c = _candidate(base64.b64decode(m.group(1) + "=="))
            if c:
                st["text"], st["done"], st["cand"] = c[0], c[1] == 2, c[2]  # cand: this reply's own id


def grok(st, line):
    ev = _json(line)
    r = ((ev or {}).get("result") or {})
    r = r.get("response", r)
    if not isinstance(r, dict):
        return
    if (r.get("modelResponse") or {}).get("message"):
        st["text"], st["final"] = r["modelResponse"]["message"], True
    elif isinstance(r.get("token"), str) and not r.get("isThinking") and not st.get("final"):
        st["text"] += r["token"]


DECODE = {"chatgpt": chatgpt, "gemini": gemini, "grok": grok}


class Streams:
    """The chat streams one page receives (Python's side of the __fhNet binding), decoded as they arrive."""

    def __init__(self, prov, log=print):
        self.prov, self.log, self.s, self.changed = prov, log, {}, None

    def on(self, _source, m):
        s = self.s.get(m["id"])
        if s is None:
            if not m.get("start") or not STREAM_URL[self.prov].search(m.get("url", "")):
                return
            s = self.s[m["id"]] = {"url": m["url"], "buf": "", "text": "", "done": False, "closed": False, "msgs": {},
                                   "status": m.get("status"), "n": 0, "t": time.monotonic()}
        s["buf"] += m.get("chunk", "")
        *lines, s["buf"] = s["buf"].split("\n")
        if m.get("end"):
            lines, s["buf"], s["closed"] = lines + [s["buf"]], "", True
        for line in lines:
            if line:
                was = s["text"], s["done"]
                DECODE[self.prov](s, line)
                s["n"] += (s["text"], s["done"]) != was  # updates, not lines: a keep-alive isn't news
        if m.get("error"):
            self.log(f"{self.prov} stream {m['id']} broke: {m['error']}")
        if self.changed:
            self.changed()

    def mark(self):
        """Where every stream is now: the reply to the next message is what arrives after this."""
        for k in [k for k, s in self.s.items() if s["closed"]][:-20]:  # 3.1.8: old finished streams, not kept forever
            del self.s[k]
        return {**{k: s["n"] for k, s in self.s.items()}, "__t": time.monotonic(),
                "__c": {k: s.get("cand") for k, s in self.s.items()}}

    def reply(self, seen):
        """{"text", "done", ...} of the newest chat stream with lines since mark(), or None if none has.
        done: the site's end marker, or, for a stream without one, its closing."""
        # only a stream that began after mark(): an older one (another job's reply in this tab, a chat history the
        # page reloads) can still grow, and was read as this message's reply (11-26: another chat's answer)
        # (Gemini's channel stays open across turns: its later replies are read from the page. Accepting the old
        # channel by reply id was tried in 3.1.8 and matched the wrong text, so it stays out.)
        new = [s for k, s in self.s.items() if s["n"] > seen.get(k, 0) and s["t"] >= seen.get("__t", 0)
               and (s["text"] or s["closed"])]
        if not new:
            return None
        s = new[-1]
        return {"text": s["text"], "done": s["done"] or (s["closed"] and not s.get("marked")), "url": s["url"],
                "status": s["status"],
                # Gemini only (its decoder sets cand): this reply's own id was never seen before the send
                "fresh": bool(s.get("cand")) and s["cand"] not in (seen.get("__c") or {}).values()}
