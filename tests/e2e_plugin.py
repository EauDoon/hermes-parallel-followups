#!/usr/bin/env python3
"""Drive the installed plugin through a real Hermes gateway.

Not part of run_offline.py: it needs an installed Hermes. CI installs a pinned
release and runs it. Everything is local. The model is a small HTTP server in
this file, the chat platform is Hermes's own Discord adapter with ``send``
captured, and HERMES_HOME is a temporary directory.

    python3 tests/e2e_plugin.py            # copy the plugin from this checkout
    python3 tests/e2e_plugin.py --install  # install it with `hermes plugins install`
    python3 tests/e2e_plugin.py --host     # check the refusal under plugins.isolation: host
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="hermes-e2e-"))
os.environ.update(HERMES_HOME=str(HOME), DISCORD_ALLOWED_USERS="42", OPENAI_API_KEY="test")
SLOW = "Write the long quarterly report about otters"


class Model(BaseHTTPRequestHandler):
    """OpenAI-compatible server. A SLOW request waits until the test releases it."""
    release, release_last = threading.Event(), threading.Event()
    seen = []

    def log_message(self, *_):
        pass

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "fake", "object": "model", "context_length": 200000}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "messages" not in body:
            return self._json({})
        users = [flat(m["content"]) for m in body["messages"] if m["role"] == "user"]
        last = users[-1] if users else ""
        entry = {"last": last, "all": body["messages"], "tools": bool(body.get("tools")), "at": time.monotonic()}
        if body.get("tools"):
            Model.seen.append(entry)
        if last.startswith(SLOW):
            (Model.release_last if "after that" in last else Model.release).wait(60)
        answer = "ANSWER<%s>" % last.split("\n")[0][:60]
        if not body.get("stream"):
            return self._json({"id": "x", "object": "chat.completion", "model": "fake", "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in (({"role": "assistant", "content": answer}, None), ({}, "stop")):
            self.wfile.write(b"data: " + json.dumps({
                "id": "x", "object": "chat.completion.chunk", "model": "fake", "created": 1,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

    def _json(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def flat(content):
    return content if isinstance(content, str) else "\n".join(p.get("text", "") for p in content or [])


def prepare(port):
    if "--install" in sys.argv:
        subprocess.run([sys.executable, "-m", "hermes_cli.main", "plugins", "install",
                        "file://%s#plugin" % ROOT, "--enable"], check=True, timeout=110)
    else:
        shutil.copytree(ROOT / "plugin", HOME / "plugins" / "parallel-followups",
                        ignore=shutil.ignore_patterns("__pycache__"))
    settings = {"max_per_session": 2}
    (HOME / "config.yaml").write_text(json.dumps({  # JSON is valid YAML
        "model": {"default": "fake", "provider": "custom", "api_key": "test",
                  "base_url": "http://127.0.0.1:%d/v1" % port, "context_length": 200000},
        "display": {"busy_input_mode": "queue"},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "plugins": {"enabled": ["parallel-followups"],
                    "isolation": "host" if "--host" in sys.argv else "in_process",
                    "entries": {"parallel-followups": {"settings": settings}}},
    }), encoding="utf-8")


CHECKS = []


def check(name, ok, detail=""):
    CHECKS.append(bool(ok))
    print("%s %s%s" % ("PASS" if ok else "FAIL", name, "" if ok else "\n     " + str(detail)[:1500]), flush=True)


async def until(condition, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        await asyncio.sleep(0.05)
    return False


async def main(port):
    prepare(port)
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.platforms.event import MessageEvent
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from hermes_cli.plugins import discover_plugins
    from plugins.platforms.discord.adapter import DiscordAdapter

    discover_plugins()
    runner = GatewayRunner(GatewayConfig(group_sessions_per_user=False))
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token="x", typing_indicator=False, extra={}))
    sent = []

    async def send(chat_id, content, reply_to=None, metadata=None):
        sent.append(content)
        return SendResult(success=True, message_id="s%d" % len(sent))

    adapter.send = send
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    await initialize_session_authority(runner, profile_id="default", instance_id="e2e")
    runner._wire_adapter_handlers(adapter, busy_text_mode="queue")
    runner._busy_input_mode = "queue"
    count = iter(range(1, 1000))

    async def say(text, user="42", chat="room", wait=1.3, **more):
        event = MessageEvent(text=text, message_id="m%d" % next(count), source=adapter.build_source(
            chat_id=chat, chat_type="dm", user_id=user), **more)
        asyncio.create_task(adapter.handle_message(event))
        await asyncio.sleep(wait)  # past Hermes's 0.35 s text debounce

    def asked(text):
        return [r for r in Model.seen if r["last"].startswith(text)]

    def shown(text):
        return [s for s in sent if "ANSWER<%s" % text[:50] in s]

    # 1. An idle chat is untouched, and leaves history for later.
    await say("The launch code word is marmalade")
    check("an idle chat answers in place", await until(lambda: shown("The launch code word")), sent)
    check("an idle message is not rewritten", not any("Background" in s for s in sent), sent)

    # 2. A self-contained follow-up is answered while the first turn still runs.
    await say(SLOW)
    check("the long turn is running", await until(lambda: asked(SLOW)), Model.seen)
    question = "what is the boiling point of water at high altitude"
    dependent = "make the second paragraph shorter"
    await say(question)
    await until(lambda: shown(question), 10)  # a slow host could join the two messages
    await say(dependent)
    if "--host" in sys.argv:  # plugins.isolation: host hides the gateway from plugins
        await say("/parallel")
        check("/parallel says why it cannot run", await until(
            lambda: any("cannot run here" in s for s in sent)), sent)
        Model.release.set()
        check("every message is still answered", await until(
            lambda: shown(SLOW) and shown(question) and shown(dependent)), sent)
        return
    check("the follow-up is answered during the long turn", await until(lambda: shown(question)), sent)
    check("the long turn has not finished", not shown(SLOW))
    check("a dependent follow-up waits", not asked(dependent))
    run = (asked(question) or [{"last": "", "all": []}])[0]
    check("the parallel run can read the recent chat", "marmalade" in run["last"], run["last"])
    check("the parallel run knows the unfinished task", SLOW in run["last"], run["last"])
    check("the parallel run starts its own conversation",
          sum(m["role"] == "user" for m in run["all"]) == 1, run["all"])

    # 3. No more than two parallel runs at a time are reserved, and slots come back.
    await say("how do vaccines train the immune system")
    check("a finished run frees its slot", await until(lambda: shown("how do vaccines")), sent)

    # One person, two busy chats, the same question with a dash, sent together.
    # Hermes rewrites the dash, and each run must see its own chat only.
    await say(SLOW + " in the second chat", chat="other")
    await until(lambda: asked(SLOW + " in the second chat"))
    same = "how do sharks sleep \u2014 what keeps water moving over gills"
    await say(same, chat="other", wait=0)
    await say(same)
    await until(lambda: len(asked("how do sharks sleep")) == 2)
    pair = [r["last"] for r in asked("how do sharks sleep")]
    check("the same question in two chats gets two contexts", len(pair) == 2 and sorted(
        ("marmalade" in text, "in the second chat" in text) for text in pair) == [(False, True), (True, False)], pair)

    # 4. Someone who may not talk to Hermes gains nothing.
    before = len(Model.seen)
    await say("what is the tallest mountain in south america", user="666")
    check("an unauthorized sender starts nothing",
          len(Model.seen) == before and not asked("what is the tallest"), Model.seen[before:])

    # 5. The command reports without waiting for the turn.
    await say("/parallel")
    check("/parallel answers during the turn", await until(
        lambda: any("4 in parallel" in s for s in sent)), sent[-2:])
    await say("/parallel why make it shorter")
    check("/parallel why explains", any("Waits in the queue" in s for s in sent), sent[-1:])

    # 6. The queue still runs in order, and the main chat learns the parallel answer.
    Model.release.set()
    check("the long turn completes", await until(lambda: shown(SLOW)), sent)
    check("the queued follow-up runs next", await until(lambda: asked(dependent)), sent)
    later = (asked(dependent) or [{"last": "", "all": []}])[0]
    check("the queued follow-up kept its history", any("marmalade" in flat(m["content"]) for m in later["all"]))
    check("the main chat receives the parallel answers", question in later["last"], later["last"])
    await until(lambda: shown(dependent))
    await say("thanks a lot for the help")
    check("the hand-back happens once", await until(lambda: asked("thanks a lot"))
          and question not in asked("thanks a lot")[0]["last"], Model.seen[-1]["last"])

    # 7. The running turn itself came from the queue.
    Model.release.clear()
    await until(lambda: shown("thanks a lot"))
    await say(SLOW + " again", chat="third")
    await say(SLOW + " after that", chat="third")
    await until(lambda: asked(SLOW + " again"))
    Model.release.set()
    check("the queued turn is running", await until(lambda: asked(SLOW + " after that")))
    await say("why is the sky blue during the day", chat="third")
    check("a follow-up to a queued turn is answered now", await until(
        lambda: shown("why is the sky blue"), 8) and not shown(SLOW + " after that"), sent[-3:])
    Model.release_last.set()


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        asyncio.run(asyncio.wait_for(main(server.server_port), 170))
    except BaseException:
        import traceback
        traceback.print_exc()
        CHECKS.append(False)
    shutil.rmtree(HOME, ignore_errors=True)
    print("%d of %d checks passed" % (sum(CHECKS), len(CHECKS)), flush=True)
    os._exit(0 if CHECKS and all(CHECKS) else 1)
