"""Obstacles: anything a chat site puts between Fountainhead and its prompt box or reply (11-28, the user's ask).

One protocol for every site and every stage (opening, before typing, a click the box didn't take, a dead Send, while
waiting for a reply): OBSTACLE_JS lists what is in the way, decide() picks a rule, the engine acts on it.

Rules are ordered, most specific first. Each says what to do:
  press   click the overlay's button matching `button` (never one matching DANGER)
  close   its dismiss button, else a harmless acknowledgment, else Escape
  reject  cookie banners: refuse the optional cookies
  wait    the site is busy (reconnecting, loading): look again shortly
  limit   a usage limit: the job waits for the reset (Limited)
  wall    the site wants a sign-in before it answers (Walled)
  person  only the person may answer (CAPTCHA, age, terms, payment, verification): never clicked, handed over
  fail    the chat can't go on as it is (gone, too long): said plainly
An overlay no rule names gets the generic close; anything still in the way after that is handed to the person, and
every unknown one is written to obstacles.jsonl with its text and buttons, so it can become a rule.
"""
import re

I = re.I
# buttons that only make an overlay go away
DISMISS = re.compile(r"^(close|dismiss|no,? thanks?|not now|maybe later|later|remind me later|skip( for now)?|not interested"
                     r"|stay (logged|signed) out|continue (as (a )?guest|without (an )?account|logged out|signed out|in (the )?browser"
                     r"|on web|with free( plan)?)|use (it )?without (an )?account|keep (using )?(the )?free( plan)?|stay on free"
                     r"|hide|cancel|×|✕|✖|x|i'?ll do (it|this) later|no)$", I)
# buttons that acknowledge a notice (pressed only when nothing in the overlay is dangerous to agree to)
ACK = re.compile(r"^(got it|ok(ay)?|okay,? let'?s go|let'?s go|continue|next|start( chatting)?|done|understood|sounds good"
                 r"|great|thanks|close and continue|try it|start)$", I)
# never pressed by any rule: money, accounts, consent, data, installs
DANGER = re.compile(r"delete|remove|erase|buy|purchase|subscribe|upgrade|pay\b|checkout|agree|accept|allow|confirm|verify"
                    r"|sign ?(in|up)|log ?(in|out)|create (an )?account|continue with (google|apple|microsoft|phone|email)"
                    r"|share|report|submit|archive|clear|reset|turn on|enable|install|download|get (the )?app|open (the )?app"
                    r"|try (plus|pro|go|business)|get (plus|pro|go|business)|start (free )?trial|claim|redeem|add (a )?(card|payment)", I)
REJECT = re.compile(r"^(reject( all)?( (non-?essential|optional))?( cookies)?|decline( all)?|refuse( all)?"
                    r"|(use |allow )?(only )?(strictly )?(necessary|essential)( cookies)?( only)?|necessary only|essential only)$", I)
PICK = re.compile(r"^(i prefer this( response)?|prefer (response|this) ?1?|response 1|this one)$", I)
RETRY = re.compile(r"^(retry|try again|reload|refresh|regenerate|reconnect)$", I)

RULES = [  # (name, what the overlay says, action, the button for "press")
    # only the person: never clicked
    ("captcha", r"verify (that )?you are (a )?human|are you a robot|i'?m not a robot|security check|checking your browser"
                r"|complete the (security )?challenge|captcha|cloudflare|press and hold|unusual traffic", "person", None),
    ("age", r"verify your age|confirm your age|date of birth|birthday|how old are you|age verification|enter your age"
            r"|\bselfie\b|\bpersona\b|\byoti\b", "person", None),
    ("terms", r"(updated|changed|new) (our )?(terms|privacy policy|usage polic)|review (our|the) (updated )?terms"
              r"|agree to (the|our) (updated )?(terms|policies)", "person", None),
    ("payment", r"payment (method|details|failed)|card (number|declined)|billing|subscription (ended|expired|failed)", "person", None),
    ("verify account", r"verify your (email|phone|account|identity)|enter the code|verification code|we sent (a|you a) code"
                       r"|two-factor|2fa|one-time (pass)?code", "person", None),
    ("permission", r"wants to (use|access|know)|(microphone|camera|location|notification)s? (access|permission)", "close", None),
    # the site's own limits and walls
    ("limit", r"limit of messages|messages per hour|before limit is gone|quick check to keep|(reached|hit|exceeded) [^.]{0,40}limit"
              r"|too many (requests|messages)|usage cap|try again (later|in \d)|come back (later|after|at)"
              r"|unusual activity|suspicious activity|temporarily (blocked|restricted|unavailable)", "limit", None),
    ("chat paused", r"chat paused until|limit for chats that|start a new text-only chat", "limit", None),
    ("sign-in wall", r"sign up to continue|(log|sign) in to continue|create an account to continue|sign up for free to continue"
                     r"|log in to (keep|continue) chatting|sign in to (keep|continue) (chatting|using)", "wall", None),
    ("session expired", r"session (has )?expired|signed out (of|from) (this|your) (session|account)|please (log|sign) in again", "wall", None),
    # the chat can't go on as it is
    ("chat gone", r"conversation not found|(chat|conversation) (was )?(deleted|not available|unavailable)|unable to load (this )?"
                  r"(conversation|chat)|this (chat|conversation) (doesn'?t|does not) exist|(page|content) not found", "fail", None),
    ("chat full", r"(maximum|max) (conversation|chat|context) length|(conversation|chat) is too long|reached the (maximum|max) length"
                  r"|start a new (chat|conversation) to continue", "fail", None),
    # answers asked of the reply itself
    ("compare replies", r"which (response|reply) do you prefer|you'?re giving feedback on a new version|comparing (two )?responses"
                        r"|prefer (this|response)", "press", PICK),
    # the site is busy: look again shortly
    ("busy", r"^\W*(reconnecting|connecting|loading|please wait|hang tight|one moment|just a (moment|sec))\W*$"
             r"|you'?re offline|no internet|connection (lost|interrupted)|trying to reconnect", "wait", None),
    ("error", r"something went wrong|an error occurred|error (in|generating|loading)|network error|failed to (load|send|fetch)"
              r"|could(n'?t| not) (load|connect|send)", "press", RETRY),
    # nothing is asked: closed. Upsells, nags, tours, news, surveys, app promos, banners
    ("cookies", r"cookie", "reject", REJECT),
    ("sign-up nag", r"log in or sign up|sign up or log in|welcome back|get smarter responses|create a free account|thanks for trying"
                    r"|keep (the )?(conversation|chat) going|save your chat|you'?ll get (smarter|better)|log in to get|sign up to get"
                    r"|stay logged out", "close", None),
    ("upsell", r"upgrade|try (chatgpt )?(plus|pro|go|business)|free trial|(plus|pro|go) plan|unlock|get more (with|from)"
               r"|you'?ve been (using|enjoying)|limited time|special offer|\$\d", "close", None),
    ("app promo", r"(download|get|install|try) (the )?(chatgpt )?(desktop |mobile )?app|chatgpt for (windows|mac|ios|android)"
                  r"|open in (the )?app|scan (the )?qr|continue in (the )?browser", "close", None),
    ("news", r"what'?s new|new feature|introducing|now available|meet (the )?new|we'?ve (updated|improved|added)|release notes"
             r"|tips? (for|to) (get|getting) started|here'?s how|take a (quick )?tour|getting started|welcome to chatgpt", "close", None),
    ("personalize", r"personaliz|customi[sz]e chatgpt|what should chatgpt call you|tell us about yourself|set up your profile"
                    r"|choose (a|your) (voice|theme|personality)|how would you like", "close", None),
    ("memory", r"memory (updated|is full|full)|manage memor|chatgpt (will )?remember|saved memor", "close", None),
    ("feedback", r"how (was|is) (this|your) (response|experience|conversation)|rate (this|your)|is this conversation helpful"
                 r"|(quick |short )?survey|help us improve|give feedback|share (your )?feedback", "close", None),
    ("voice", r"voice (mode|conversation|chat)|tap to (speak|talk)|start (speaking|talking)|listening", "close", None),
    ("shortcuts", r"keyboard shortcuts", "close", None),
]
RULES = [(n, re.compile(t, I), a, b) for n, t, a, b in RULES]


def safe(buttons, want):
    """The first button whose name fits `want` and isn't dangerous, or None."""
    return next((b for b in buttons if want.search(b["name"]) and not DANGER.search(b["name"])), None)


def decide(ob, tried=0):
    """What to do about one obstacle. ob: {"text", "buttons": [{"name", "mark"}], "gone": the prompt box is missing}.
    tried: how many times this same obstacle was already acted on (each try escalates). Returns
    (rule name, action, button or None). Actions: press, escape, wait, ignore (nothing to do here), limit, wall, person, fail."""
    text, buttons = ob.get("text") or "", ob.get("buttons") or []
    rule = next(((n, a, b) for n, t, a, b in RULES if t.search(text)), None)
    name, action, want = rule or ("unknown", "close", None)
    if ob.get("gone") and action in ("close", "press", "reject", "wait"):
        return name, "wait" if tried < 4 else "ignore", None  # no overlay to close: the box may still be loading
    if action in ("limit", "wall", "person", "fail"):
        return name, action, None
    if action == "wait":
        return name, "wait" if tried < 5 else "person", None
    if tried >= 3:  # pressed and escaped, still there: the person sees it
        return name, "person", None
    if tried == 2:
        return name, "escape", None
    if want is not None and (b := safe(buttons, want)):
        return name, "press", b
    if action == "reject" and (b := safe(buttons, DISMISS)):
        return name, "press", b
    if b := safe(buttons, DISMISS) or (None if any(DANGER.search(x["name"]) for x in buttons if not DISMISS.search(x["name"]))
                                       else safe(buttons, ACK)):
        return name, "press", b
    if tried == 0 and (icon := next((x for x in buttons if x.get("icon") and not DANGER.search(x["name"])), None)):
        return name, "press", icon  # an unlabeled top-corner button: the usual close X
    return name, "escape", None


# What is in the way, in the page: dialogs, anything drawn over the prompt box, and a prompt box that is gone.
# Each overlay's buttons are marked data-fh-ob so the engine can press one; "icon" = a button with no words in the
# overlay's top-right corner (a close X). Takes the prompt box's CSS.
OBSTACLE_JS = r"""(boxCss) => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity !== 0; };
  const name = b => ((b.innerText || '').trim() || b.getAttribute('aria-label') || b.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
  const found = [], seen = new Set();
  const add = (root, gone) => {
    if (!root || seen.has(root)) return; seen.add(root);
    const text = (root.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 600);
    if (!text && !gone) return;
    const rr = root.getBoundingClientRect(), n = found.length;
    const buttons = [...root.querySelectorAll('button, [role=button], a[href], [role=menuitem]')].filter(vis).slice(0, 40).map((b, j) => {
      b.setAttribute('data-fh-ob', n + '-' + j);
      const r = b.getBoundingClientRect(), nm = name(b);
      return {name: nm, mark: n + '-' + j,
              icon: !(b.innerText || '').trim() && r.top - rr.top < 80 && rr.right - r.right < 80};
    });
    found.push({text, buttons, gone: !!gone});
  };
  for (const d of document.querySelectorAll('[role=dialog], [role=alertdialog], dialog[open], [aria-modal=true]'))
    if (vis(d) && !d.closest('nav, aside')) add(d);
  const box = [...document.querySelectorAll(boxCss)].find(vis);
  if (box) {  // something drawn over the box's middle takes its clicks
    box.scrollIntoView({block: 'nearest'});
    const r = box.getBoundingClientRect(), hit = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height / 2, 20));
    const form = box.closest('form');  // its own placeholder, buttons and bar are not in the way
    if (hit && !box.contains(hit) && !hit.contains(box) && !(form && form.contains(hit))) {
      let top = null;
      for (let e = hit; e && e !== document.body; e = e.parentElement) {
        const p = getComputedStyle(e).position;
        if (p === 'fixed' || p === 'absolute' || p === 'sticky' || e.matches('[role=dialog], [role=alertdialog], dialog')) top = e;
      }
      if (top && !top.contains(box)) add(top);
    }
  } else {  // no prompt box: what replaced it (a wall, a limit, a closed chat) is near the bottom of the main area
    const main = document.querySelector('main') || document.body;
    const near = [...main.querySelectorAll('form, [role=alert], [role=status], div')].filter(vis)
      .filter(e => e.getBoundingClientRect().bottom > innerHeight * 0.45 && (e.innerText || '').trim().length > 8
              && (e.innerText || '').length < 600).pop();
    add(near || main, true);
  }
  return found; }"""

PRESS_JS = r"""(mark) => { const b = document.querySelector(`[data-fh-ob="${mark}"]`); if (!b) return false; b.click(); return true; }"""


if __name__ == "__main__":
    def ob(text, *names, gone=False):
        return {"text": text, "buttons": [{"name": n, "mark": str(k), "icon": n == ""} for k, n in enumerate(names)], "gone": gone}
    # #743: guest ChatGPT's sign-up nag over the prompt box is closed, never signed into
    assert decide(ob("Log in or sign up You'll get smarter responses and can upload files", "Continue with Google",
                     "Log in", "Sign up for free", "Stay logged out"))[1:] == ("press", {"name": "Stay logged out", "mark": "3", "icon": False})
    assert decide(ob("Log in or sign up", "Continue with Google", "Log in", ""))[1:] == ("press", {"name": "", "mark": "2", "icon": True})
    assert decide(ob("We use cookies", "Accept all", "Reject non-essential", "Manage"))[2]["name"] == "Reject non-essential"
    assert decide(ob("We use cookies", "Accept all"))[1] == "escape"  # never accepts for the person
    for t in ("Verify you are human", "Please confirm your age: date of birth", "We've updated our Terms of Use", "Enter the code we sent"):
        assert decide(ob(t, "Continue", "Close"))[1] == "person", t
    assert decide(ob("You've reached our limit of messages per hour."))[1] == "limit"
    assert decide(ob("Sign in to continue", "Sign in", "New chat", gone=True))[1] == "wall"
    assert decide(ob("Conversation not found"))[1] == "fail"
    assert decide(ob("Something went wrong. Try again", "Try again"))[2]["name"] == "Try again"
    assert decide(ob("Which response do you prefer?", "I prefer this response", "I prefer this response"))[2]["mark"] == "0"
    assert decide(ob("Try ChatGPT Plus free for a month", "Upgrade to Plus", "Not now"))[2]["name"] == "Not now"
    assert decide(ob("Introducing a new feature", "Got it"))[2]["name"] == "Got it"
    assert decide(ob("A brand new thing nobody has seen", "Delete everything", "Continue"))[1] == "escape"  # danger nearby: no ack
    assert decide(ob("A brand new thing nobody has seen", "Okay"))[2]["name"] == "Okay"
    assert decide(ob("Reconnecting..."))[1] == "wait" and decide(ob("Reconnecting..."), 9)[1] == "person"
    assert [decide(ob("Some nag", "Not now"), n)[1] for n in range(4)] == ["press", "press", "escape", "person"]
    assert decide(ob("", gone=True))[1] == "wait" and decide(ob("", gone=True), 4)[1] == "ignore"
    print("obstacles ok")
