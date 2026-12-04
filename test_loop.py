import re
import asyncio
import logging
import os
import tempfile
from types import SimpleNamespace

_home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["FOUNTAINHEAD_HOME"] = _home.name

import fountainhead
import agent


RECHECK = "[TOOL RESULT: none] Before this is final"


class Fake:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        self.rechecks, self.last = [], ""

    async def say(self, tab, job, text, *args, **kwargs):
        if text.startswith(RECHECK) and not self.replies:  # the done recheck: the AI sends its done again
            self.rechecks.append(text)
            return self.last
        self.sent.append(text)
        if not self.replies:
            raise AssertionError("unexpected extra say() call")
        self.last = self.replies.pop(0)
        return self.last


def setup(replies):
    fake = Fake(replies)
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.say = fake.say

    async def run_tool(job, ws, state, name, args, blocks, custom):
        if args.get("script") == "failing" or args.get("command") == "failing":
            raise agent.ToolError("scripted failure")
        return "fixed result"

    engine.run_tool = run_tool
    tab = SimpleNamespace(page=SimpleNamespace(url=""))
    job = {
        "id": "test",
        "workspace": ".",
        "provider": "chatgpt",
        "wire": "test",
        "max_steps": len(replies) + 2,
    }
    return engine, fake, tab, job


DONE = '```tool\ndone\n<<<CONTENT\nFinished.\nCONTENT>>>\n```'


def test_plain_reply_nudged_twice_then_accepted():  # item 25: then it's an error, with the text kept
    engine, fake, tab, job = setup(["The answer is 42."] * 3)
    job["prompt"] = "Fix the bug in main.py."  # work: a plain reply isn't a finish ("hi" would be, 11-11)
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "The answer is 42." and steps == [] and "no done block" in job["error"]
    assert len([s for s in fake.sent if "no tool block" in s]) == 2


def test_done_block_ends_the_task():
    read_call = '```tool\nread path="README.md"\n```'
    engine, fake, tab, job = setup([read_call, "I'll now read pages 11-15.", DONE])
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and len(steps) == 1, (result, fake.sent)


def test_done_fence_ends_the_task():
    engine, fake, tab, job = setup(["`" * 3 + "done id=\"x\"\nAll fixed.\n" + "`" * 3])
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert result == "All fixed.", result


def test_analysis_gets_the_one_note():
    """11-23: no special prompt for each failure wording: a reply that ran nothing gets the one factual note."""
    analysis = "It seems like I can't do more advanced data analysis right now."
    engine, fake, tab, job = setup([analysis, DONE, DONE])
    job["prompt"] = "fix the bug in app.py"
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    nudges = [s for s in fake.sent if "That message had no tool block, so nothing ran." in s]
    assert len(nudges) == 1 and result == "Finished.", fake.sent



def test_repeated_failing_call_stops_at_five():
    fence = "`" * 3
    failing_call = fence + 'tool\nbash command="failing"\n' + fence
    engine, fake, tab, job = setup([failing_call] * 5)
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert any("This exact call has failed 3 times" in s for s in fake.sent), (
        f"third-failure warning missing; sent={fake.sent!r}"
    )
    assert "failed 5 times" in result, f"result={result!r}, sent={fake.sent!r}"


def test_malformed_tool_call_reasked_at_most_twice():
    fence = "`" * 3
    malformed = fence + 'tool\nedit path="test_loop.py"\n' + fence
    engine, fake, tab, job = setup([malformed] * 3 + [DONE])
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    retries = [s for s in fake.sent if "I couldn't read that tool block" in s]
    assert len(retries) <= 2, (
        f"malformed-call retries={len(retries)}, result={result!r}, sent={fake.sent!r}"
    )
    assert result == "Finished."


def test_handing_tools_back_is_told_tools_work():
    refusal = "I couldn't access notes.txt; please run ls through the workspace tools so I can read it."
    engine, fake, tab, job = setup([refusal, DONE])
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert any("Your tools work" in s for s in fake.sent) and result == "Finished.", (fake.sent, result)



def test_edit_claim_with_a_curly_apostrophe():
    assert fountainhead.CLAIM_EDIT_RE.search("I’ve edited the file")
    with open(fountainhead.__file__, encoding="utf-8") as f:  # text saved in the wrong encoding broke this once
        source = f.read()
    assert "â€" not in source and "Â·" not in source


def test_unproven_claim_asked_once():
    claim = DONE.replace("Finished.", "I fixed it and all tests passed.")
    engine, fake, tab, job = setup([claim, claim])
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert len([s for s in fake.sent if "no tool did that" in s]) == 1, fake.sent
    assert result == "I fixed it and all tests passed."



def test_done_after_tool_ends_the_task():  # #38: not in the same reply: the done waits for the results
    engine, fake, tab, job = setup(['```tool\nread path="a"\n```\n\n' + DONE, DONE])
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and [s["tool"] for s in steps] == ["read"] and len(fake.sent) == 2 \
        and "Your done block was ignored because this message also called a tool" in fake.sent[1], (result, steps, fake.sent)


def test_done_after_failed_tool_is_not_taken():
    engine, fake, tab, job = setup(['```tool\nread path="a" script=failing\n```\n\n' + DONE, DONE])
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and any("Your done block was ignored because this message also called a tool" in s for s in fake.sent), fake.sent



def test_each_part_gets_its_own_timeout():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    sent, early = [], []

    async def slow(tab, i, prompt, files=(), agent=None, manual=False):
        await asyncio.sleep(0.3)
        sent.append(agent)
        early.append(i in fountainhead.EARLY_PARTS)
        return "reply", []

    engine._ask = slow
    old = fountainhead.TIMEOUT
    fountainhead.TIMEOUT = 0.5 - 300  # each part may take 0.5 s; three parts take 0.9 s together
    try:
        tab = SimpleNamespace(prov="chatgpt")
        reply = asyncio.run(engine.ask(tab, 1, "word " * (3 * fountainhead.SEND_LIMIT["chatgpt"] // 5)))
    finally:
        fountainhead.TIMEOUT = old
    assert reply == ("reply", []) and len(sent) >= 3 and sent[0] is None and set(sent[1:]) == {"tool"}, sent
    # only the last part may tell a stream that the reply has started
    assert early == [True] * (len(sent) - 1) + [False] and 1 not in fountainhead.EARLY_PARTS, early



def test_failures_count_in_a_row_and_broken_end_is_an_error():
    bad, read = '```tool\nnot a tool at all\n```', '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([bad, bad, read, bad, bad, read, DONE])  # 2 resends, a good call, 2 more
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and len(steps) == 2, (result, steps, fake.sent)
    engine, fake, tab, job = setup(["Fountainhead rejected the tool blocks."] * 3)
    job["prompt"] = "Fix the bug in main.py."  # work: a plain reply isn't a finish
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert "stopped without finishing" in job["error"], (result, job)


def test_budget_counts_steps_that_ran():
    bad, read = '```tool\nread path="a" script=failing\n```', '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([bad, bad, read, read, DONE, DONE])
    job["max_steps"] = 2
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert sum(s["status"] == "done" for s in steps) == 2 and len(steps) == 4, steps


def test_site_limit_wording():
    assert fountainhead.SITE_LIMIT_RE.search("You've reached our limit of messages per hour. Please try again later.")
    assert fountainhead.SITE_LIMIT_RE.search("23 hours 1 minutes before limit is gone")
    assert not fountainhead.SITE_LIMIT_RE.search("Error in message stream")
    assert fountainhead.cooldown_from("23 hours 1 minutes before limit is gone") == 82860
    assert fountainhead.cooldown_from("You've reached our limit of messages per hour. Please try again later.") == 900
    assert not fountainhead.LIMIT_RE.search("You've reached our limit of messages per hour.")


def test_limit_pause_keeps_steps_and_the_message():
    read = '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([read])
    calls = {"n": 0}
    real = fake.say

    async def say(tab_, job_, text, *a, **k):  # the second message hits the limit, the way say() would leave it
        calls["n"] += 1
        if calls["n"] == 2:
            job_["resume"] = (text, k.get("tool"), k.get("user_note", ""))
            raise fountainhead.Limited("limit of messages")
        return await real(tab_, job_, text, *a, **k)

    engine.say = say
    try:
        asyncio.run(engine.agent_loop(tab, job))
        raise AssertionError("should have paused")
    except fountainhead.Limited:
        pass
    assert len(job["steps"]) == 1 and job["resume"][0] == "fixed result", job
    fake.replies = [DONE]
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and len(steps) == 1 and "resume" not in job and fake.sent[-1] == "fixed result", (result, steps, fake.sent)


def test_wait_cooldown_ends_on_clear():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    fountainhead.settings["cooldown"]["grok"] = fountainhead.time.time() + 0.3
    t0 = fountainhead.time.time()
    asyncio.run(engine.wait_cooldown("grok"))
    assert 0.25 < fountainhead.time.time() - t0 < 6
    fountainhead.settings["cooldown"].clear()


def test_rendered_note_and_badge():
    write = '```tool\nwrite path="a"\n<<<CONTENT\nx\nCONTENT>>>\n```'
    engine, fake, tab, job = setup([write, DONE.replace("Finished.", '<badge color="warning">Incomplete</badge>')])
    fountainhead.Engine.rendered.add("test")
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    fountainhead.Engine.rendered.discard("test")
    assert any("rendered text" in s for s in fake.sent) and result == "Incomplete", (result, fake.sent)


def test_two_fallbacks_log_twice():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    seen = []
    old, fountainhead.log = fountainhead.log, lambda m, level="info": seen.append(m)

    async def boom(*a):
        raise RuntimeError("nope")

    page = SimpleNamespace(evaluate=boom)
    real_sleep = asyncio.sleep

    async def nap(_):
        await real_sleep(0)

    asyncio.sleep = nap
    try:
        asyncio.run(engine.raw_reply(page, "```tool\nls\n```", 7))
        asyncio.run(engine.raw_reply(page, "```tool\nls\n```", 7))
    finally:
        fountainhead.log, asyncio.sleep = old, real_sleep
        fountainhead.Engine.rendered.discard(7)
    assert sum("raw answer unavailable" in m for m in seen) == 2, seen


def test_read_note_every_20():  # different files: the same call over and over now stops at REPEAT_STOP
    engine, fake, tab, job = setup([f'```tool\nread path="a{n}"\n```' for n in range(21)] + [DONE])
    asyncio.run(engine.agent_loop(tab, job))
    noted = [n for n, s in enumerate(fake.sent) if "reads in a row" in s]
    assert noted == [20], noted  # sent[0] is the task, sent[20] the 20th result


def _repo():
    import subprocess
    import tempfile
    from pathlib import Path
    d = Path(tempfile.mkdtemp())
    git = lambda *a: subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *a], capture_output=True, check=True)
    git("init")
    git("config", "core.autocrlf", "false")
    (d / "f.txt").write_bytes(b"line\n" * 300)
    git("add", ".")
    git("commit", "-m", "one")
    return d, git


def test_limits_count_in_a_row():
    engine, fake, tab, job = setup(["fine"])
    for _ in range(4):
        assert engine.limit_try(job)
    asyncio.run(fountainhead.Engine.say(_answering(), tab, job, "hello"))  # answered: that limit is over
    for _ in range(4):
        assert engine.limit_try(job)
    job = {}
    assert [engine.limit_try(job) for _ in range(fountainhead.LIMIT_TRIES)] == [True] * (fountainhead.LIMIT_TRIES - 1) + [False]


def _answering():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)

    async def ask(tab, i, part, files=(), agent=None, manual=False):
        return "reply", []

    engine.ask = ask
    return engine


def test_held_job_is_told_why():
    seen = []
    old, fountainhead.emit = fountainhead.emit, lambda kind, data: seen.append((kind, data))
    fountainhead.settings["cooldown"]["grok"] = fountainhead.time.time() + 600
    try:
        fountainhead.Engine.say_held({"id": 9}, "grok")
    finally:
        fountainhead.emit = old
        fountainhead.settings["cooldown"].clear()
    assert seen[0][0] == "partial" and seen[0][1]["id"] == 9 and "is rate limited. Resuming at" in seen[0][1]["text"], seen


def test_raw_with_fence_id_is_used():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    raw, shown = '```tool id="q4m8nx"\nread path="a"\n```', '```\nread path="a"\n```'
    seen = []
    old, fountainhead.log = fountainhead.log, lambda m, level="info": seen.append(m)

    async def evaluate(_):
        return {"text": raw, "reason": ""}

    try:
        got = asyncio.run(engine.raw_reply(SimpleNamespace(evaluate=evaluate), shown, 8))
    finally:
        fountainhead.log = old
    assert got == raw and not seen and 8 not in engine.rendered, (got, seen)
    fountainhead.log = lambda m, level="info": seen.append(m)
    try:  # as the page also shows it: labelled, and with its caption
        for other in ('```tool\nread path="a"\n```', 'Code snippet\n\n```\nread path="a"\n```'):
            assert asyncio.run(engine.raw_reply(SimpleNamespace(evaluate=evaluate), other, 8)) == raw and not seen, (other, seen)
    finally:
        fountainhead.log = old


def test_hang_logs_its_stage_and_says_never_sent():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    seen = []
    old, oldt, fountainhead.log = fountainhead.log, fountainhead.TIMEOUT, lambda m, level="info": seen.append(m)
    fountainhead.TIMEOUT = 0.2 - 300

    def stuck_at(stage):
        async def ask(tab, *a):
            tab.stage = stage
            await asyncio.sleep(60)
        return ask

    async def shot(path):
        return None

    tab = SimpleNamespace(prov="chatgpt", page=SimpleNamespace(url="u", screenshot=shot))
    try:
        engine._ask = stuck_at("send gate")
        try:
            asyncio.run(engine.ask(tab, 1, "x"))
            raise AssertionError("should have failed")
        except fountainhead.Hung:
            pass
        engine._ask = stuck_at("waiting for reply")
        try:
            asyncio.run(engine.ask(tab, 1, "x"))
            raise AssertionError("should have failed")
        except fountainhead.Hung:
            raise AssertionError("it was sent: not a hang to run again")
        except RuntimeError:
            pass
    finally:
        fountainhead.log, fountainhead.TIMEOUT = old, oldt
    assert any("stuck at: send gate" in m for m in seen), seen


def test_refusal_stays_in_its_chat():
    """One chat per task (the user's rule): a refusal is answered in the same chat, never by opening another one."""
    refusal = "I'm unable to execute the computer tool blocks from this session."

    async def no_new_chat(*a, **k):
        raise AssertionError("a new chat was opened during the job")
    # no step ran: the factual note, then the plain ask for named code blocks (11-26), then the note again
    for replies, note in (([refusal] * 4, "said its tools were unavailable and didn't try one"),
                          (['```tool\nread path="a"\n```'] + [refusal] * 3, "said its tools were unavailable, though read worked at step 1")):
        engine, fake, tab, job = setup(replies)
        engine.load = engine.take = no_new_chat
        job["chat"] = tab.page.url = "https://chatgpt.com/c/abc"
        result, _ = asyncio.run(engine.agent_loop(tab, job))
        assert job.get("unfinished") and "error" not in job and note in result and job["chat"] == "https://chatgpt.com/c/abc", (job, result)
        assert sum("Your tools work" in s for s in fake.sent) == 2 and not fake.replies, fake.sent


def test_no_path_opens_a_new_chat_mid_job():
    """Static check: nothing that runs inside a job loads a new chat, takes a "new" tab or sets chat="new"."""
    import inspect
    E = fountainhead.Engine
    for name in ("agent_loop", "run_tool", "say", "ask", "_ask", "unproven", "not_begun", "final_text", "unfinished"):
        src = inspect.getsource(getattr(E, name))
        for bad in ('take("new"', "take('new'", 'chat="new"', '"chat": "new"', '["chat"] = "new"', 'self.load(tab, PROVIDERS', '["url"])'):
            assert bad not in src, (name, bad)
    assert not hasattr(E, "subtask") and not hasattr(E, "fresh_retry") and "task" not in agent.TOOLS


def test_raw_that_differs_says_why():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    seen = []
    old, fountainhead.log = fountainhead.log, lambda m, level="info": seen.append(m)
    real_sleep = asyncio.sleep
    naps = []

    async def nap(s):
        naps.append(s)
        await real_sleep(0)

    async def evaluate(_):
        return {"text": "the previous answer, nothing like this one", "reason": ""}

    asyncio.sleep = nap
    try:
        got = asyncio.run(engine.raw_reply(SimpleNamespace(evaluate=evaluate), "```tool read this other file now please", 11))
    finally:
        fountainhead.log, asyncio.sleep = old, real_sleep
        fountainhead.Engine.rendered.discard(11)
    assert got == "```tool read this other file now please" and naps == [], (got, naps)  # 11-22: no timed back-off
    assert "raw differs (ratio" in seen[0] and "raw starts: 'the previous answer" in seen[0], seen


def test_limit_page_is_saved():
    shots = []

    async def shot(path):
        shots.append(path)

    tab = SimpleNamespace(prov="chatgpt", page=SimpleNamespace(screenshot=shot))
    asyncio.run(fountainhead.Engine.save_failure(tab))
    assert shots and shots[0].endswith("failure-chatgpt.png"), shots

    async def frozen(path):
        await asyncio.sleep(60)

    tab.page.screenshot = frozen
    real = asyncio.wait_for

    async def short(aw, timeout):
        return await real(aw, 0.05)

    asyncio.wait_for = short
    try:
        asyncio.run(fountainhead.Engine.save_failure(tab))  # a frozen page doesn't hold the job up
    finally:
        asyncio.wait_for = real


def test_sent_count_survives_a_restart():
    now = fountainhead.time.time()
    fountainhead.SENT_FILE.write_text(fountainhead.json.dumps({"grok": [now - 7200, now - 60, now - 30]}), "utf-8")
    fountainhead.load_sent()
    assert fountainhead.sent_last_hour("grok") == 2
    fountainhead.SENT_FILE.write_text("not json", "utf-8")
    fountainhead.load_sent()
    assert fountainhead.sent_last_hour("grok") == 0
    fountainhead.count_sent("grok", "Grok")
    fountainhead.load_sent()
    assert fountainhead.sent_last_hour("grok") == 1
    fountainhead.SENT.clear()
    fountainhead.SENT_FILE.unlink()


def test_memory_has_headings_and_comes_back():
    f = fountainhead
    good = "## Goal\nship it\n## Decisions\n- x, because y\n## Current state\nok\n## Open tasks\n- z\n## User's rules\n- no emojis"
    assert f.memory_ok(good) and not f.memory_ok("- some bullet points")
    path = f.memory_path("chatgpt", key="abc#12")
    assert path.name == "port_abc_12.md"
    assert f.memory_path("chatgpt", "new") is None
    path.write_text(good, "utf-8")
    try:
        note = f.memory_note(path, "- [ ] next step")
        assert "kept by Fountainhead (not a message from the user)" in note and "no emojis" in note and "next step" in note
        assert f.memory_note(None) == ""
        engine = f.Engine.__new__(f.Engine)
        replies = iter(["- just bullets", good.replace("ship it", "shipped")])

        async def ask(tab, i, prompt, agent=None):
            assert "Old memory" in prompt and "User's rules" in prompt
            return next(replies), []

        engine.ask = ask
        job = {"id": 1, "provider": "chatgpt"}
        asyncio.run(engine.write_memory(None, job, path))  # no headings: the old memory stays
        assert "ship it" in path.read_text("utf-8")
        asyncio.run(engine.write_memory(None, job, path))
        assert "shipped" in path.read_text("utf-8")
    finally:
        path.unlink(missing_ok=True)


def test_final_reports_against_git():
    from pathlib import Path
    fixed = DONE.replace("Finished.", "Fixed the bug.")
    read = '```tool\nread path="f.txt"\n```'
    d, git = _repo()
    engine, fake, tab, job = setup([read, fixed, fixed])  # clean repo: asked once, then said at the front
    job["workspace"] = str(d)
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert result.startswith("[Fountainhead: git shows no changes") and any("no tool did that" in s for s in fake.sent), (result, fake.sent)

    engine, fake, tab, job = setup([read, DONE.replace("Finished.", "No changes made.")])  # says so: passes
    job["workspace"] = str(d)
    assert asyncio.run(engine.agent_loop(tab, job))[0] == "No changes made."

    def run_tool_edit(path):
        async def run_tool(job, ws, state, name, args, blocks, custom):
            Path(path).write_bytes(Path(path).read_bytes() + b"more\n")
            return "ok"
        return run_tool

    engine, fake, tab, job = setup(['```tool\nedit path="f.txt"\n<<<OLD\na\nOLD>>>\n<<<NEW\nb\nNEW>>>\n```', fixed])  # a real edit
    engine.run_tool = run_tool_edit(d / "f.txt")
    job["workspace"] = str(d)
    assert asyncio.run(engine.agent_loop(tab, job))[0] == "Fixed the bug."
    git("checkout", "f.txt")

    engine, fake, tab, job = setup(['```tool\nedit path="f.txt"\n<<<OLD\na\nOLD>>>\n<<<NEW\nb\nNEW>>>\n```', fixed])  # committed during the job
    async def commits(job, ws, state, name, args, blocks, custom):
        (d / "f.txt").write_bytes((d / "f.txt").read_bytes() + b"c\n")
        git("commit", "-am", "two")
        return "ok"
    engine.run_tool = commits
    job["workspace"] = str(d)
    assert asyncio.run(engine.agent_loop(tab, job))[0] == "Fixed the bug."

    engine, fake, tab, job = setup([DONE.replace("Finished.", "Reviewed the code."), read, DONE.replace("Finished.", "Reviewed the code.")])  # 0 steps
    job["workspace"] = str(d)
    asyncio.run(engine.agent_loop(tab, job))
    assert any("the code was reviewed" in s for s in fake.sent), fake.sent

    (d / "f.txt").write_bytes((d / "f.txt").read_bytes().replace(b"\n", b"\r\n"))  # line endings flipped: told once
    edit = '```tool\nedit path="f.txt"\n<<<OLD\na\nOLD>>>\n<<<NEW\nb\nNEW>>>\n```'
    engine, fake, tab, job = setup([edit, fixed, fixed])
    job["workspace"] = str(d)
    asyncio.run(engine.agent_loop(tab, job))
    assert sum("line endings" in s for s in fake.sent) == 1, fake.sent


def test_unreadable_blocks_count_in_a_row_and_end_in_an_error():  # bug 1
    bad, read = '```tool\nnot a tool at all\n```', '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([bad, bad, read, bad, bad, read, bad, bad, bad])  # 2 and 2 are fine, then 3 in a row
    job["max_steps"] = 20
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert len(steps) == 2 and "couldn't read" in job["error"] and "3 in a row" in job["error"], (result, job)
    assert result == bad and sum("couldn't read that tool block" in s for s in fake.sent) == 6, fake.sent


def test_unreadable_block_beside_good_ones():
    bad = '```tool\nedit path="a" oops\n```'
    read = '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([read + "\n\n" + bad, DONE])  # the good one runs, and the model hears about the other
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert [s["tool"] for s in steps] == ["read"] and "couldn't be read" in fake.sent[1] and "<<<OLD" in fake.sent[1], fake.sent
    engine, fake, tab, job = setup([bad + "\n\n" + DONE, read, DONE])  # a done block beside a lost edit isn't the finish
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert "couldn't read that tool block" in fake.sent[1] and "<<<OLD" in fake.sent[1] and len(steps) == 1, fake.sent
    engine, fake, tab, job = setup([read + "\n\n" + bad + "\n\n" + DONE, DONE])  # nor when another block ran first
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert len(steps) == 1 and "couldn't be read" in fake.sent[1] and result == "Finished.", (result, fake.sent)


def test_loop_guard():  # the same call with the same result
    read = '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([read] * 5)
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert "repeated the same read call 5 times" in job["error"] and result.startswith("Error:") and len(steps) == 5, (result, job)
    assert sum("3 times and got the same result" in s for s in fake.sent) == 1, fake.sent
    # a real change in between: the same read can rightly give the same answer again
    edit = '```tool\nedit path="a"\n<<<OLD\nx\nOLD>>>\n<<<NEW\ny\nNEW>>>\n```'
    engine, fake, tab, job = setup([read, read, edit] * 3 + [DONE])
    job["max_steps"] = 30
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and "error" not in job, (result, job)
    # the same call with a new result each time is not a loop
    engine, fake, tab, job = setup([read] * 7 + [DONE])
    job["max_steps"] = 30
    count = iter(range(100))

    async def changing(job, ws, state, name, args, blocks, custom):
        return f"result {next(count)}"

    engine.run_tool = changing
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and len(steps) == 7 and "error" not in job, (result, job)
    # waiting is meant to repeat
    wait = '```tool\ndesktop action="wait" seconds=5\n```'
    engine, fake, tab, job = setup([wait] * 7 + [DONE])
    job["max_steps"] = 30
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result == "Finished." and len(steps) == 7, (result, job)
    # the failing call's own stop is an error too, not a finish
    fail = '```tool\nbash command="failing"\n```'
    engine, fake, tab, job = setup([fail] * 5)
    asyncio.run(engine.agent_loop(tab, job))
    assert "failed 5 times" in job["error"], job


def test_budget_is_exact():  # bug 6: asked for 2, ran 2; the summary comes in the reply to the last result
    three = "\n\n".join(f'```tool\nread path="a{n}"\n```' for n in range(3))
    engine, fake, tab, job = setup([three, DONE])
    job["max_steps"] = 2
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert len(steps) == 2 and result.startswith("(Stopped after 2 tool steps.)") and result.endswith("Finished."), (result, steps)
    assert "other 1 block(s) in your reply did not run" in fake.sent[1] and len(fake.sent) == 2 and job["stopped"], fake.sent
    bad, read = '```tool\nread path="a" script=failing\n```', '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([bad, read, "I'm not done yet.", DONE])  # no done block to the last result: asked once more
    job["max_steps"] = 1
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert result.startswith("(Stopped after 1 tool steps, plus 1 rejected.)") and "used up" in fake.sent[-1], (result, fake.sent)


def test_nothing_done_is_not_a_finish():  # bug 11
    task = "Add a dark mode toggle to the settings page and test it."
    gave_up = DONE.replace("Finished.", "I could not begin the inspection because the workspace tool did not return a directory listing. Please resend the tool result.")
    engine, fake, tab, job = setup([gave_up, gave_up])  # job 508: asked once, with its task, then an error
    job["prompt"] = task
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    assert "You haven't done the task" in fake.sent[1] and task in fake.sent[1] and "without doing the task" in job["error"], (result, fake.sent, job)
    read = '```tool\nread path="a"\n```'
    engine, fake, tab, job = setup([gave_up, read, DONE.replace("Finished.", "Read it and added the toggle to the settings page.")])  # it gets going
    job["prompt"] = task
    asyncio.run(engine.agent_loop(tab, job))
    assert "error" not in job, job
    waiting = DONE.replace("Finished.", "Workspace inspection complete. Awaiting the specific change or investigation request.")
    engine, fake, tab, job = setup([read, waiting, waiting])  # job 500: steps, but it never started on the task
    job["prompt"] = task
    asyncio.run(engine.agent_loop(tab, job))
    assert task in fake.sent[2] and "without doing the task" in job["error"], (fake.sent, job)
    # no false alarms: a plain question needs no tools and costs no extra message
    for question in ("What does this project do?", "explain what a mutex is"):
        engine, fake, tab, job = setup([DONE.replace("Finished.", "A short and true answer.")])
        job["prompt"] = question
        result, _ = asyncio.run(engine.agent_loop(tab, job))
        assert result == "A short and true answer." and "error" not in job and len(fake.sent) == 1, (result, fake.sent)
    # asked, it says this one needed no tools: taken, no error
    poem = DONE.replace("Finished.", "Roses are red, and this one needed no tools at all.")
    engine, fake, tab, job = setup([poem, poem])
    job["prompt"] = "Write me a poem about roses."
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert result.startswith("Roses") and "error" not in job and len(fake.sent) == 2, (result, job)
    # a bare "Done." after real work: asked for a report once, then taken
    engine, fake, tab, job = setup([read, DONE.replace("Finished.", "Done."), DONE.replace("Finished.", "Done.")])
    job["prompt"] = task
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert "too short" in fake.sent[2] and result == "Done." and "error" not in job, (result, fake.sent, job)
    # real edits with a polite last line are finished work
    edit = '```tool\nedit path="a"\n<<<OLD\nx\nOLD>>>\n<<<NEW\ny\nNEW>>>\n```'
    engine, fake, tab, job = setup([edit, DONE.replace("Finished.", "Added the toggle and checked it. Let me know what you think.")])
    job["prompt"] = task
    result, _ = asyncio.run(engine.agent_loop(tab, job))
    assert len(fake.sent) == 2 and "error" not in job, (fake.sent, job)


def test_quick_check_is_a_limit():  # bug 3: the text on the failure screenshot of job 502
    note = "We're doing a quick check to keep ChatGPT reliable. Try again in 5 minutes."
    assert fountainhead.SITE_LIMIT_RE.search(note) and fountainhead.cooldown_from(note) == 300
    assert fountainhead.cooldown_from("ChatGPT's Send button is there but won't respond, probably its usage limit.") == 900


def test_every_failure_looks_for_the_limit_notice():  # bugs 5, 9: "No reply appeared" on a page saying limit
    engine = fountainhead.Engine.__new__(fountainhead.Engine)

    async def boom(*a):
        raise RuntimeError("No reply appeared within 60s.")

    async def says(js, args):
        return "Some text You've reached our limit of messages per hour. Upgrade to Plus"

    async def quiet(js, args):
        return "New chat"

    engine._ask = boom
    tab = SimpleNamespace(prov="chatgpt", page=SimpleNamespace(evaluate=says, url="u"))
    try:
        asyncio.run(engine.ask(tab, 1, "x"))
        raise AssertionError("should be a limit")
    except fountainhead.Limited as e:
        assert "limit of messages per hour" in str(e)
    tab.page.evaluate = quiet
    try:
        asyncio.run(engine.ask(tab, 1, "x"))
        raise AssertionError("should fail")
    except fountainhead.Limited:
        raise AssertionError("no notice, no limit")
    except RuntimeError as e:
        assert "No reply" in str(e)


def test_page_scripts_skip_the_chat_list_and_the_prompt_box():  # a chat named "Limit of messages" mustn't look like a limit
    for js in (fountainhead.QUICK_FN, fountainhead.PAGE_TEXT_JS):
        assert "nav, aside, a," in js and 'contenteditable="true"' in js, js


def test_jobs_pause_on_a_429_and_mid_task_on_a_cooldown():  # bug 9
    engine = fountainhead.Engine.__new__(fountainhead.Engine)

    async def evaluate(_):
        return {"text": None, "reason": "conversation API returned HTTP 429"}

    real_sleep = asyncio.sleep

    async def nap(_):
        await real_sleep(0)

    asyncio.sleep = nap
    try:
        got = asyncio.run(engine.raw_reply(SimpleNamespace(evaluate=evaluate), "```tool\nls\n```", 21))
    finally:
        asyncio.sleep = real_sleep
        fountainhead.Engine.rendered.discard(21)
    # 11-22: a 429 on the raw read is no guessed pause; the site's own limit notice is what stops sends
    assert got.startswith("```tool") and not fountainhead.settings["cooldown"].get("chatgpt"), fountainhead.settings["cooldown"]
    # the next message of a running task waits for it, even though only ask_job checked before
    fountainhead.settings["cooldown"]["chatgpt"] = fountainhead.time.time() + 0.3
    sent = []

    async def answer(tab, i, prompt, files=(), agent=None, manual=False):
        sent.append(fountainhead.time.time())
        return "reply", []

    engine._ask = answer
    t0 = fountainhead.time.time()
    tab = SimpleNamespace(prov="chatgpt", page=SimpleNamespace(url="u"))
    asyncio.run(engine.ask(tab, 22, "x"))
    assert sent[0] - t0 >= 0.25, sent
    fountainhead.settings["cooldown"].clear()


def test_raw_reply_with_narration_in_its_own_message():  # bug 4, from the log of job 514: a good raw block thrown away
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    raw = '```tool\nedit path="main.js"\n<<<OLD\nold line of code here\nOLD>>>\n<<<NEW\nnew line of code here\nNEW>>>\n```'
    shown = ("The relay exposes the window through windowOf(model), and I've located the two capacity calculations, "
             "so this is the change, with quite a lot of narration first.\n\n" + raw.replace('edit path="main.js"', 'edit path="main.js"').replace("```tool", "```"))

    async def evaluate(_):
        return {"text": raw, "reason": ""}

    got = asyncio.run(engine.raw_reply(SimpleNamespace(evaluate=evaluate), shown, 23))
    assert got == raw and 23 not in engine.rendered, got
    assert "m.author.role === 'user'" in fountainhead.RAW_JS and "t.trim()" in fountainhead.RAW_JS  # back to the last user message, past empty ones


def test_open_failures_show_as_broken():  # bug 12
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.open_fails, engine.tabs = {}, []
    name = "Grok: opening pages"
    fountainhead.T["health"].pop(name, None)
    engine.opened("grok", "Timeout 45000ms exceeded")
    assert "grok" not in fountainhead.broken()
    engine.opened("grok", "Timeout 45000ms exceeded")
    assert "Timeout 45000ms" in fountainhead.broken()["grok"], fountainhead.broken()
    engine.opened("grok")
    assert "grok" not in fountainhead.broken() and engine.open_fails["grok"] == 0
    assert fountainhead.first_line(RuntimeError(": Timeout 30000ms exceeded.")) == "Timeout 30000ms exceeded."
    assert fountainhead.first_line(RuntimeError("")) == "RuntimeError"
    closed = []

    async def close(k):
        closed.append(k)

    engine.close = close
    engine.open_fails["grok"] = fountainhead.OPEN_FAILS_RESTART
    engine.tabs = [SimpleNamespace(prov="grok", users=1)]
    asyncio.run(engine.recover("grok"))  # another job is using it: left alone
    assert not closed
    engine.tabs = [SimpleNamespace(prov="grok", users=0)]
    asyncio.run(engine.recover("grok"))
    assert closed == ["grok"] and engine.open_fails["grok"] == 0


def test_job_that_never_starts_times_out():  # bug 12: job 493 had no steps, no error and no log line
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.running_agent, engine.cancelled, engine.current = {}, set(), {}
    engine.ready = {k: asyncio.Event() for k in fountainhead.PROVIDERS}
    engine.ready["grok"].set()
    tab = None

    async def main():
        nonlocal tab
        tab = SimpleNamespace(prov="grok", users=1, used=0, lock=asyncio.Lock(), tag="", chat=None, stage="", page=SimpleNamespace(url="u"))

        async def take(chat, k, job_id=None):
            return tab, "https://grok.com/"

        async def frozen(*a):
            await asyncio.sleep(60)

        async def nothing(*a, **k):
            return None

        engine.take, engine.prepare, engine.drop_tab, engine.save_failure, engine.sync_tabs = take, frozen, nothing, nothing, lambda: None
        engine.release, engine.recover = lambda t: None, nothing
        job = {"id": 9001, "provider": "grok", "source": "API", "prompt": "x", "chat": "new", "t": fountainhead.time.time(), "hung": True}
        tab.page.goto = nothing
        await engine.ask_job(job)

    old = fountainhead.PREP_LIMIT
    fountainhead.PREP_LIMIT = 0.05
    try:
        asyncio.run(main())
    finally:
        fountainhead.PREP_LIMIT = old
    rec = next(r for r in fountainhead.history if r["id"] == 9001)
    assert "stopped responding while opening" in rec["error"], rec


def test_limit_is_a_plain_error_when_it_cant_be_waited_for():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.running_agent, engine.cancelled, engine.current = {}, set(), {}
    engine.ready = {k: asyncio.Event() for k in fountainhead.PROVIDERS}
    engine.ready["grok"].set()

    async def main(job):
        await engine.ask_job(job)

    fountainhead.settings["cooldown"]["grok"] = fountainhead.time.time() + 80000  # a day away: no hold
    asyncio.run(main({"id": 9002, "provider": "grok", "source": "API", "prompt": "x", "chat": "new", "t": fountainhead.time.time()}))
    rec = next(r for r in fountainhead.history if r["id"] == 9002)
    assert rec["limit"] and "usage limit" in rec["error"] and "Nothing is wrong" in rec["error"], rec
    fountainhead.settings["cooldown"]["grok"] = fountainhead.time.time() + 300  # the port never holds: its caller moves on
    asyncio.run(main({"id": 9003, "provider": "grok", "source": "OpenAI", "prompt": "x", "chat": "new", "t": fountainhead.time.time()}))
    assert "usage limit" in next(r for r in fountainhead.history if r["id"] == 9003)["error"]
    # a held tools task with work done, whose limit now resets too late to wait for: unfinished with its steps, no error
    fountainhead.settings["cooldown"]["grok"] = fountainhead.time.time() + 80000
    _steps = [{"n": 1, "tool": "desktop", "args": {"action": "click"}, "status": "done", "summary": "Clicked (1,1)"}]
    asyncio.run(main({"id": 9005, "provider": "grok", "source": "You", "prompt": "make the world", "chat": "https://grok.com/c/x",
                      "t": fountainhead.time.time(), "agent": True, "steps": _steps}))
    rec = next(r for r in fountainhead.history if r["id"] == 9005)
    assert "error" not in rec and rec["outcome"] == "unfinished" and rec["response"].startswith("Unfinished:") \
        and "Grok usage limit, resets" in rec["response"] and "Clicked (1,1)" in rec["response"], rec
    fountainhead.settings["cooldown"].clear()


def test_held_guest_job_resumes_in_its_tab():
    """#43 end to end: a guest task hits its limit, is held, and resumes in its own open tab; its link is never loaded."""
    link = "https://chatgpt.com/uc/6af7aa6a-bc44-83ea-b6ce-2aa4ba031a70"  # a real guest link: chat_of() reads an id in it
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.running_agent, engine.cancelled, engine.current = {}, set(), {}
    engine.ready = {k: asyncio.Event() for k in fountainhead.PROVIDERS}
    engine.ready["chatgpt"].set()
    page = SimpleNamespace(url=link, is_closed=lambda: False)
    tab = SimpleNamespace(prov="chatgpt", chat=None, users=0, used=0, tag="", page=page, checked=link)
    engine.tabs, took, loops = [tab], [], []

    async def nothing(*a, **k):
        return None

    async def take(chat, k, job_id=None):
        if took:
            raise AssertionError("took another tab for a held guest task")
        took.append(chat)
        tab.users += 1
        return tab, None

    async def no_load(*a, **k):
        raise AssertionError("loaded a guest chat by its link")

    async def agent_loop(tab_, job):
        loops.append(1)
        if len(loops) == 1:
            job["steps"] = [{"n": 1, "tool": "desktop", "args": {"action": "click"}, "status": "done", "summary": "Clicked (1,1)"}]
            raise fountainhead.Limited("You've reached your message limit. Try again in 2 minutes.")
        return "Finished the world.", job["steps"]
    engine.ensure, engine.take, engine.load, engine._new_tab_page, engine.agent_loop = nothing, take, no_load, no_load, agent_loop
    engine.wait_cooldown = engine.save_failure = engine.maybe_remember = engine.read_transcript = nothing
    engine.recover = engine.refresh_chats = nothing
    engine.sync_tabs, engine.say_held = (lambda: None), (lambda job, k: None)
    engine.release = lambda t: setattr(t, "users", t.users - 1)
    was = fountainhead.T["accounts"].get("chatgpt")
    fountainhead.T["accounts"]["chatgpt"] = False  # a guest session
    while not fountainhead.jobs.empty():
        fountainhead.jobs.get_nowait()
    try:
        async def run(job):
            tab.lock = getattr(tab, "lock", None) or asyncio.Lock()
            await engine.ask_job(job)
        job = {"id": 9007, "provider": "chatgpt", "source": "You", "prompt": "make the world", "agent": True, "chat": link,
               "t": fountainhead.time.time()}
        asyncio.run(run(job))
        held = fountainhead.jobs.get_nowait()
        assert held["held_tab"] is tab and tab.users == 1 and "reload_page" not in held, held
        fountainhead.settings["cooldown"].clear()
        tab.lock = None  # a lock belongs to one event loop: the resume runs in a new one
        asyncio.run(run(held))
    finally:
        fountainhead.T["accounts"]["chatgpt"] = was
        fountainhead.settings["cooldown"].clear()
    rec = next(r for r in fountainhead.history if r["id"] == 9007)
    assert rec.get("response") == "Finished the world." and "error" not in rec and took == [link] and len(loops) == 2, rec
    assert tab.users == 0, tab.users


def test_lost_guest_chat_is_never_reopened_as_a_new_one():
    """A guest chat (no id) held through a limit: if its page is gone, the task ends unfinished, never in a new chat."""
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.running_agent, engine.cancelled, engine.current, engine.tabs = {}, set(), {}, []
    engine.ready = {k: asyncio.Event() for k in fountainhead.PROVIDERS}
    engine.ready["chatgpt"].set()

    async def ensure(k):
        pass

    async def no_new_chat(*a, **k):
        raise AssertionError("opened another chat for a guest task")
    engine.ensure, engine.take, engine.load = ensure, no_new_chat, no_new_chat
    gone = SimpleNamespace(page=SimpleNamespace(is_closed=lambda: True, url="about:blank"), prov="chatgpt", users=1, used=0)
    engine.release = lambda t: setattr(t, "users", t.users - 1)
    steps = [{"n": 1, "tool": "desktop", "args": {"action": "click"}, "status": "done", "summary": "Clicked (1,1)"}]
    asyncio.run(engine.ask_job({"id": 9006, "provider": "chatgpt", "source": "You", "prompt": "make the world", "agent": True,
                                "chat": "https://chatgpt.com/", "t": fountainhead.time.time(), "steps": steps, "held_tab": gone}))
    rec = next(r for r in fountainhead.history if r["id"] == 9006)
    assert "error" not in rec and rec["outcome"] == "unfinished" and "guest chat can't be reopened" in rec["response"] \
        and "Clicked (1,1)" in rec["response"] and gone.users == 0, rec


def test_stalled_reply_resets_its_tab():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    engine.running_agent, engine.cancelled, engine.current, engine.tabs = {}, set(), {}, []
    engine.ready = {k: asyncio.Event() for k in fountainhead.PROVIDERS}
    engine.ready["chatgpt"].set()
    old_page = SimpleNamespace(url="https://chatgpt.com/c/c1", closed=[])

    async def close():
        old_page.closed.append(True)

    old_page.close = close
    new_page = SimpleNamespace(url="about:blank")
    called = []

    async def new_tab_page(prov):
        called.append(prov)
        return new_page

    async def nothing(*a, **k):
        pass

    async def take(*a, **k):
        return tab, None

    async def agent_loop(tab, job):
        job["steps"] = [{"n": 1, "tool": "read", "args": {}, "status": "done", "summary": "ok"}]
        raise RuntimeError("No complete answer after 300s.")

    tab = SimpleNamespace(prov="chatgpt", chat="c1", users=0, used=0, tag="", lock=None, page=old_page)
    engine.take = take
    engine.prepare = engine.ensure = engine.save_failure = nothing
    engine.sync_tabs = lambda: None
    engine.release = lambda t: setattr(t, "users", t.users - 1)
    engine.recover = nothing
    engine.refresh_chats = nothing
    engine._new_tab_page = new_tab_page
    engine.agent_loop = agent_loop
    engine.tabs = [tab]

    job = {"id": 9008, "provider": "chatgpt", "source": "You", "prompt": "fix it", "wire": "WIRE fix it",
           "agent": True, "chat": "https://chatgpt.com/c/c1", "t": fountainhead.time.time()}

    async def main():
        tab.lock = asyncio.Lock()
        await engine.ask_job(job)

    # 11-20 (deployment NOTES 3/47): a stall mid-task is retried twice (same chat when signed in, a new chat with the
    # task and steps for a guest), then ends as unfinished
    saved_accounts = dict(fountainhead.T["accounts"])
    try:
        fountainhead.T["accounts"]["chatgpt"] = True
        asyncio.run(main())
        again = fountainhead.jobs.get_nowait()
        assert again is job and job["stalled"] == 1 and job["chat"] == "https://chatgpt.com/c/c1" \
            and "read ok" in job["resume"][0] and "The task: fix it" in job["resume"][0] and "WIRE" not in job["resume"][0], job.get("resume")
        fountainhead.T["accounts"]["chatgpt"] = False  # a guest: its chat lives only in its page, which must be kept
        job["chat"] = "https://chatgpt.com/g/guest1"
        old_page.url, old_page.is_closed = "https://chatgpt.com/g/guest1", (lambda: False)
        tab.users, tab.page, job["held_tab"] = 1, old_page, tab
        called.clear()
        asyncio.run(main())
        again = fountainhead.jobs.get_nowait()
        assert job["stalled"] == 2 and job["chat"] == "https://chatgpt.com/g/guest1" and job["held_tab"] is tab \
            and tab.page is old_page and called == [] and "The task: fix it" in job["resume"][0], (job.get("resume"), called)
        job.pop("resume")
        old_page.closed.clear()
        called.clear()
        fountainhead.T["accounts"]["chatgpt"] = True
        job.pop("held_tab", None)
        job["chat"], old_page.url = "https://chatgpt.com/c/c1", "https://chatgpt.com/c/c1"
        tab.users, tab.page, tab.chat = 0, old_page, "c1"
        asyncio.run(main())
    finally:
        fountainhead.T["accounts"].clear()
        fountainhead.T["accounts"].update(saved_accounts)
    assert fountainhead.jobs.empty()
    rec = next(r for r in fountainhead.history if r["id"] == 9008)
    assert called == ["chatgpt"] and tab.page is new_page, called
    assert tab.chat is None and old_page.closed == [True], (tab.chat, old_page.closed)
    assert rec["outcome"] == "unfinished" and "error" not in rec and "stopped answering" in rec["response"], rec


def test_page_that_wont_open_is_tried_again():
    """#35: a page-open timeout after a cooldown: tried again, the last time in a fresh page, before the job fails."""
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    fails, pages = {"left": 2}, []

    class Page:
        def __init__(self):
            pages.append(self)
            self.closed = False
            self.url = fountainhead.PROVIDERS["chatgpt"]["url"]
        async def goto(self, url, **k):
            pass
        def locator(self, sel):
            return self
        def get_by_role(self, *a, **k):
            return self
        def or_(self, other):
            return self
        @property
        def first(self):
            return self
        async def wait_for(self, timeout=0):
            if fails["left"]:
                fails["left"] -= 1
                raise TimeoutError("Timeout 30000ms exceeded.")
        async def wait_for_timeout(self, ms):
            pass
        async def close(self):
            self.closed = True

    async def new_page(k):
        return Page()

    async def nothing(*a):
        pass
    engine._new_tab_page, engine.save_failure, engine.opened = new_page, nothing, lambda *a: None
    tab = SimpleNamespace(page=Page(), prov="chatgpt")
    asyncio.run(engine.load(tab, fountainhead.PROVIDERS["chatgpt"]["url"]))  # two timeouts, then it opens
    assert len(pages) == 2 and pages[0].closed and tab.page is pages[1], pages
    fails["left"] = 3
    try:
        asyncio.run(engine.load(tab, fountainhead.PROVIDERS["chatgpt"]["url"]))
        raise AssertionError("opened a page that never loads")
    except RuntimeError as e:
        assert "page didn't open" in str(e)


def test_error_with_text_is_not_counted_as_answered():
    a, e = fountainhead.T["answered"], fountainhead.T["errors"]
    fountainhead.finish({"id": 9004, "provider": "grok", "source": "API", "prompt": "x", "response": "text", "error": "broke"})
    assert (fountainhead.T["answered"], fountainhead.T["errors"]) == (a, e + 1)


def test_site_code_label_stays_out():  # bug 13
    assert fountainhead.CODE_LABEL_RE.sub("", "The command printed:\n\nPlain text\n\n```\nbridge-test\n```") == "The command printed:\n\n```\nbridge-test\n```"
    keep = "Save it as Plain text\n\nand then run it."
    assert fountainhead.CODE_LABEL_RE.sub("", keep) == keep


def test_paused_chat_stays_and_text_mode_is_said():  # 11-19: a paused chat isn't a limit; widgets are forbidden outright
    f = fountainhead
    banner = ("Chat paused until usage resets at 1:45 PM You've reached the limit for chats that include data analysis. "
              "Start a new text-only chat or upgrade to continue now.")
    assert f.CHAT_PAUSED_RE.search(banner) and not f.CHAT_PAUSED_RE.search("I paused the chat to think.")
    on, off = f.memory_note(None, text_only=True), f.memory_note(None, text_only=False)
    assert "Text-only mode: ON" in on and "no data analysis" in on and "Text-only mode: OFF" in off
    assert "NEVER use your own built-in tools" in agent.protocol("t", "C:/w", {})
    # 11-20 (the one-chat rule): a paused chat waits for its reset in the same chat; nothing moves a task to a new chat
    assert not hasattr(f.Engine, "move_to_new_chat")
    src = open(f.__file__, encoding="utf-8").read()
    assert not re.search(r'job\["chat"\]\s*=\s*"new"', src)


def test_done_is_rechecked_against_task_and_memory():  # 11-19: #705 said done before testing; the recheck sends it back
    LS = '```tool\nls path="."\n```'
    # 1st DONE: too short, nudged; 2nd: recheck; then it works more (LS), so its next DONE is rechecked again
    engine, fake, tab, job = setup([LS, DONE, LS, DONE, LS, DONE, DONE])
    sent = []
    async def say(tab, job, text, *a, **k):
        sent.append(text)
        return fake.replies.pop(0)
    engine.say = say
    job["prompt"] = "make a site and test it"
    job["max_steps"] = 9
    result, steps = asyncio.run(engine.agent_loop(tab, job))
    rechecks = [t for t in sent if t.startswith(RECHECK)]
    assert len(rechecks) == 2 and "make a site and test it" in rechecks[0], sent
    assert len(steps) == 3 and result.startswith("Finished."), (steps, result)


def test_new_chat_behind_busy_tabs_says_why_and_starts_on_release():  # 11-22: #710/#711 sat queued, silent, behind a paced task
    engine = fountainhead.Engine()
    tabs = [fountainhead.Tab(SimpleNamespace(url="https://chatgpt.com/"), "chatgpt") for _ in range(fountainhead.settings["max_tabs"])]
    for t in tabs:
        t.users = 1
    engine.tabs = tabs
    fountainhead.live_jobs[9100] = {"id": 9100, "state": "queued", "started": None}

    async def main():
        waiting = asyncio.create_task(engine.take("new", "chatgpt", 9100))
        await asyncio.sleep(0)
        assert not waiting.done()
        assert "free ChatGPT tab" in fountainhead.live_jobs[9100]["waiting"], fountainhead.live_jobs[9100]
        engine.release(tabs[1])  # another chat's task is still pacing on tabs 0 and 2
        tab, url = await asyncio.wait_for(waiting, 1)
        assert tab is tabs[1] and url and "waiting" not in fountainhead.live_jobs[9100]

    asyncio.run(main())


def test_no_reads_note_after_a_change():
    """11-23: the "N reads in a row" note fired with N=0 after every non-read step ((0 - 1) // 20 is -1)."""
    fence = "`" * 3
    engine, fake, tab, job = setup([fence + 'tool\nbash command="echo hi"\n' + fence, DONE])
    asyncio.run(engine.agent_loop(tab, job))
    assert not any("reads in a row" in s for s in fake.sent), fake.sent


if __name__ == "__main__":
    test_no_reads_note_after_a_change()
    test_new_chat_behind_busy_tabs_says_why_and_starts_on_release()
    test_plain_reply_nudged_twice_then_accepted()
    test_done_block_ends_the_task()
    test_done_fence_ends_the_task()
    test_handing_tools_back_is_told_tools_work()
    test_analysis_gets_the_one_note()
    test_repeated_failing_call_stops_at_five()
    test_malformed_tool_call_reasked_at_most_twice()
    for handler in logging.root.handlers:
        handler.close()
    print("loop ok")
    test_unproven_claim_asked_once()
    test_done_after_tool_ends_the_task()
    test_done_after_failed_tool_is_not_taken()
    test_each_part_gets_its_own_timeout()
    test_failures_count_in_a_row_and_broken_end_is_an_error()
    test_budget_counts_steps_that_ran()
    test_site_limit_wording()
    test_limit_pause_keeps_steps_and_the_message()
    test_wait_cooldown_ends_on_clear()
    test_rendered_note_and_badge()
    test_two_fallbacks_log_twice()
    test_read_note_every_20()
    test_limits_count_in_a_row()
    test_held_job_is_told_why()
    test_raw_with_fence_id_is_used()
    test_hang_logs_its_stage_and_says_never_sent()
    test_refusal_stays_in_its_chat()
    test_no_path_opens_a_new_chat_mid_job()
    test_raw_that_differs_says_why()
    test_limit_page_is_saved()
    test_sent_count_survives_a_restart()
    test_memory_has_headings_and_comes_back()
    test_final_reports_against_git()
    test_unreadable_blocks_count_in_a_row_and_end_in_an_error()
    test_unreadable_block_beside_good_ones()
    test_loop_guard()
    test_budget_is_exact()
    test_nothing_done_is_not_a_finish()
    test_quick_check_is_a_limit()
    test_every_failure_looks_for_the_limit_notice()
    test_page_scripts_skip_the_chat_list_and_the_prompt_box()
    test_jobs_pause_on_a_429_and_mid_task_on_a_cooldown()
    test_raw_reply_with_narration_in_its_own_message()
    test_open_failures_show_as_broken()
    test_job_that_never_starts_times_out()
    test_limit_is_a_plain_error_when_it_cant_be_waited_for()
    test_page_that_wont_open_is_tried_again()
    test_held_guest_job_resumes_in_its_tab()
    test_lost_guest_chat_is_never_reopened_as_a_new_one()
    test_stalled_reply_resets_its_tab()
    test_error_with_text_is_not_counted_as_answered()
    test_site_code_label_stays_out()
    test_edit_claim_with_a_curly_apostrophe()
    test_paused_chat_stays_and_text_mode_is_said()
    test_done_is_rechecked_against_task_and_memory()
    # 11-27: the AI's own "tools aren't exposed" memory line, re-sent at the recheck, ended every Minecraft run
    assert fountainhead.scrub_memory("## Current state\n- Desktop controls are not currently exposed as callable "
                                     "tools in this chat.\n- World created.") == "## Current state\n- World created."
    # 11-27 (#731): the page draws activity lines above the answer; the stream's answer is still this reply
    assert fountainhead.in_page("AYO, Minecraft 26.3 is actually running!", "Worked for a couple of seconds\n"
                                "1. Interacted with Plugin Management\nAYO, Minecraft 26.3 is actually running!")
    assert not fountainhead.in_page("Another chat's answer entirely", "Worked for a couple of seconds\nAYO")
    # 11-27 (#739): argtypes on the shared ctypes.windll.user32 broke uiautomation's calls; Fountainhead keeps its own copies
    for f in ("fountainhead.py", "desktop.py"):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), f), encoding="utf-8").read()
        assert not re.search(r"=\s*ctypes\.windll\.user32\s*$|windll\.user32\.\w+\.(argtypes|restype)", src, re.M), f
    # 11-27 (the user's ask): screen animations draw every kind at every moment without errors
    import desktop, time as _t
    assert all(0 <= v <= 20 for seg in desktop._stripes(0, 0, 20, 20, 8) for v in seg) and desktop._stripes(0, 0, 20, 20, 8)

    class Canvas:  # counts what one frame draws
        n = 0
        def delete(self, *a): self.n = 0
        def __getattr__(self, k): return lambda *a, **kw: setattr(self, "n", self.n + 1)
    now = _t.monotonic()
    for kind in ("sweep", "click", "keys", "focus", "outline"):
        for dt in (0.0, 0.3, 0.7, 2.0):
            c = Canvas()
            desktop._draw(c, (now - dt, [((10, 10, 200, 60), True), ((20, 20, 80, 40), False)], now + 5, kind), None, now)
            assert c.n >= 2, (kind, dt)
    c = Canvas()
    desktop._draw(c, None, (now - 0.8, (0, 0, 400, 300), ["#" * 80] * 30, now + 3), now)
    assert 3 < c.n < 30, c.n  # half the art typed in: about half its rows
    # 11-28 (the user's ask): a guest profile is deleted whole, so its next browser starts with no cookies
    with tempfile.TemporaryDirectory() as d:
        prof = fountainhead.Path(d) / "chatgpt"
        (prof / "Default" / "Network").mkdir(parents=True)
        (prof / "Default" / "Network" / "Cookies").write_text("x")
        (prof / fountainhead.GUEST_MARK).touch()
        assert fountainhead.wipe_profile(prof) and not prof.exists() and not list(fountainhead.Path(d).iterdir())
        assert fountainhead.wipe_profile(prof)  # nothing there: nothing to do
    assert issubclass(fountainhead.Walled, RuntimeError)
    import runpy  # 11-28: the obstacle rules' own checks
    runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "obstacles.py"), run_name="__main__")
    # 11-28 (#742): the user agent claims the installed Chrome, not Playwright's (guest ChatGPT walled Chrome/156)
    v = fountainhead.installed_chrome()
    assert v is None or 100 < v < 1000, v
    # 11-28: a message sent mid-task shows where it reached the task (after its 2 steps), not above the whole task
    url = "https://chatgpt.com/c/6af7aa6a-bc44-83ea-b6ce-2aa4ba031a71"
    cid = fountainhead.chat_of(url, fountainhead.PROVIDERS["chatgpt"])
    step = {"tool": "desktop", "args": {}, "summary": "ok"}
    saved = list(fountainhead.history)
    fountainhead.history[:] = [  # the joined message finishes first, as it really does
        {"id": 9101, "provider": "chatgpt", "chat": url, "prompt": "see the taskbar?", "response": "Passed.", "into": 9100, "after": 2},
        {"id": 9100, "provider": "chatgpt", "chat": url, "prompt": "play", "response": "Made the world.", "steps": [step] * 3}]
    try:
        got = [(m["role"], m.get("text", "")) for m in fountainhead.history_transcript("chatgpt", cid)]
    finally:
        fountainhead.history[:] = saved
    assert [r for r, _ in got] == ["user", "step", "step", "user", "step", "assistant"], got
    assert got[3] == ("user", "see the taskbar?") and "Passed." not in str(got), got
    print("fixes ok")


def test_guest_link_only_reaches_its_open_tab():
    engine = fountainhead.Engine.__new__(fountainhead.Engine)
    link = "https://chatgpt.com/uc/6af7aa6a-bc44-83ea-b6ce-2aa4ba031a70"
    held = SimpleNamespace(prov="chatgpt", chat=None, users=0, page=SimpleNamespace(url=link))
    other = SimpleNamespace(prov="chatgpt", chat=None, users=0, page=SimpleNamespace(url="https://chatgpt.com/"))
    engine.tabs, engine.current = [other, held], {}
    tab, url = asyncio.run(engine.take(link, "chatgpt"))
    assert tab is held and url is None and held.users == 1
    engine.tabs = [other]
    try:
        asyncio.run(engine.take(link, "chatgpt"))
        raise AssertionError("opened a guest link with no tab holding it")
    except RuntimeError as e:
        assert "guest chat" in str(e) and other.users == 0, e

# 12-03 (#1028-#1031): a frozen page fails its message in seconds (Frozen), instead of waiting out 10 minutes
fountainhead.FREEZE_POLL, fountainhead.FREEZE_PROBE = 0.05, 0.05


class FrozenPage:
    url = "https://chatgpt.com/uc/x"

    def __init__(self, frozen):
        self.frozen = frozen

    async def evaluate(self, js, *a):
        if self.frozen:
            await asyncio.sleep(3600)
        return 1


async def _ask_case(frozen):
    engine = fountainhead.Engine.__new__(fountainhead.Engine)

    async def slow_ask(tab, i, prompt, files, agent, manual):  # a reply still coming: the page itself still runs
        tab.stage = "waiting for reply"
        await asyncio.sleep(0.4)
        return "the reply", []
    engine._ask = slow_ask
    tab = SimpleNamespace(page=FrozenPage(frozen), prov="chatgpt", stage="")
    fountainhead.settings["cooldown"].pop("chatgpt", None)
    return await engine.ask(tab, 1, "hi")


assert asyncio.run(_ask_case(False)) == ("the reply", [])  # slow but alive: never called frozen
try:
    asyncio.run(_ask_case(True))
    raise AssertionError("a frozen page wasn't noticed")
except fountainhead.Frozen as e:
    assert "waiting for reply" in str(e), e
print("frozen page ok")
