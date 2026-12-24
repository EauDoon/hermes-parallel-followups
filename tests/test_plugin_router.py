#!/usr/bin/env python3
"""Check plugin/router.py against stand-ins for the gateway. tests/e2e_plugin.py uses the real one."""
import contextvars
import importlib.util
import logging
from pathlib import Path
import sys
import types
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
logging.disable(logging.CRITICAL)

spec = importlib.util.spec_from_file_location(
    "parallel_followups", ROOT / "plugin/__init__.py", submodule_search_locations=[str(ROOT / "plugin")])
plugin = importlib.util.module_from_spec(spec)
sys.modules["parallel_followups"] = plugin
spec.loader.exec_module(plugin)
router_module = sys.modules["parallel_followups.router"]

estop = types.ModuleType("agent.estop")
estop.paused_reply = lambda: None
sys.modules["agent"] = types.ModuleType("agent")
sys.modules["agent.estop"] = estop
approval = types.ModuleType("approval")
approval.clarify_gateway = SimpleNamespace(has_pending=lambda key: False)
approval.slash_confirm = SimpleNamespace(get_pending=lambda key: None)
sys.modules["approval"] = approval

QUESTION = "how do vaccines train the immune system"
OTHER = "why is the sky blue during the day"
REWRITE = {"action": "rewrite", "text": "/bg " + QUESTION}


class Gateway:
    def __init__(self, **answers):
        self.mode, self.running, self.access, self.muted, self.allowed = "queue", True, None, False, True
        self._draining = False
        self.update_prompt = False
        self.__dict__.update(answers)

    def _session_key_for_source(self, source):
        return "key:" + source.chat

    def _effective_busy_input_mode(self, source):
        return self.mode

    def _is_session_running(self, key):
        return self.running

    def _peek_session_state(self, key):
        return SimpleNamespace(persistent=SimpleNamespace(update_prompt_pending=self.update_prompt))

    def _is_user_authorized_for_source(self, source):
        return self.allowed

    def _check_slash_access(self, source, name):
        assert name == "bg"
        return self.access

    def _mute_drops(self, event):
        return self.muted


class Store:
    def __init__(self, history=()):
        self.history = list(history)

    def peek_session_id(self, key):
        return key.replace("key:", "sid:")

    def load_transcript(self, session_id):
        if self.history[:1] == ["broken"]:
            raise OSError("unreadable")
        return self.history


def event(text=QUESTION, chat="one", busy=True, thread=None, bot=False, **more):
    fields = dict(text=text, _busy_observed=busy, internal=False, message_type=SimpleNamespace(value="text"),
                  media_urls=[], reply_to_text=None, reply_to_message_id=None,
                  raw_message=None, source=SimpleNamespace(chat=chat, thread_id=thread, is_bot=bot))
    fields.update(more)
    return SimpleNamespace(**fields)


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def make(**settings):
    clock = Clock()
    return router_module.Router(lambda name, default: settings.get(name, default), clock), clock


def reason(router):
    return router.state.counts.most_common(1)[0][0] if router.state.counts else None


def start(router, task="bg_1"):
    """The /bg run of the message this context handled last."""
    return router.before_model(session_id=task, task_id=task, user_message="Hermes may reword this")


def test_only_busy_plain_text():
    for changes, gateway, expected in (
            ({}, {}, "parallel"),
            ({"busy": False}, {"running": False}, None),
            ({"busy": None}, {}, "parallel"),  # the running turn came from the queue
            ({"internal": True}, {}, None),
            ({"text": "/status"}, {}, None),
            ({"text": "  "}, {}, None),
            ({"bot": True}, {}, "sent by a bot"),
            ({"media_urls": ["a.png"]}, {}, "has an attachment"),
            ({"message_type": SimpleNamespace(value="voice")}, {}, "has an attachment"),
            ({"reply_to_text": "hello"}, {}, "replies to a message"),
            ({"reply_to_message_id": "9"}, {}, "replies to a message"),
            ({"reply_to_message_id": "9", "thread": "t1"}, {}, "replies to a message"),
            ({"reply_to_message_id": "t1", "thread": "t1"}, {}, "parallel"),  # a Slack thread
            ({"reply_to_message_id": "9", "thread": "t1", "raw_message": {
                "m.relates_to": {"is_falling_back": True}}}, {}, "parallel"),  # a Matrix thread
            ({"channel_context": "[Ana] prices went up"}, {}, "carries channel messages"),
            ({"channel_prompt": "x" * 2000}, {}, "chat has a long channel prompt"),
            ({"text": "make it shorter"}, {}, "not a plain question"),
            ({}, {"allowed": False}, "sender is not authorized"),
            ({}, {"mode": "interrupt"}, "chat is not in queue mode"),
            ({}, {"running": False}, "no turn is running"),
            ({}, {"access": "denied"}, "sender may not use /bg"),
            ({}, {"muted": True}, "chat is muted"),
            ({}, {"update_prompt": True}, "Hermes is waiting for an answer"),
            ({}, {"_draining": True}, "gateway is stopping")):
        router, _ = make()
        result = router.on_message(event(**changes), Gateway(**gateway), Store())
        assert result == (REWRITE if expected == "parallel" else None), (changes, gateway, result)
        assert reason(router) == expected, (changes, gateway, reason(router))
        assert len(router.state.runs) == (expected == "parallel")


def test_paused_and_changed_hosts():
    router, _ = make()
    estop.paused_reply = lambda: "paused"
    assert router.on_message(event(), Gateway(), Store()) is None and reason(router) == "Hermes is paused"
    estop.paused_reply = lambda: None
    for host in (None, SimpleNamespace(), object()):
        router, _ = make()
        assert router.on_message(event(), host, Store()) is None
        assert "cannot run here" in router.command()
    older = Gateway()  # Hermes v0.23 has everything but this
    older._mute_drops = None
    router, _ = make()
    assert router.on_message(event(), older, Store()) is None and "cannot run here" in router.command()

    class Broken(Gateway):
        def _is_session_running(self, key):
            raise RuntimeError("boom")
    router, _ = make()
    assert router.on_message(event(), Broken(), Store()) is None and reason(router) == "error"


def test_modes_and_bad_settings():
    assert make(mode="off")[0].on_message(event(), Gateway(), Store()) is None
    assert make(mode=False)[0].on_message(event(), Gateway(), Store()) is None  # YAML "off"
    assert make(mode="all")[0].on_message(event("make it shorter"), Gateway(), Store())["text"] == "/bg make it shorter"
    for bad in ({"mode": "on"}, {"mode": []}, {"max_per_session": -1}, {"max_per_session": True},
                {"max_total": "8"}, {"max_total": 129}, {"context_messages": 1.5}, {"hand_back": "yes"}):
        router, _ = make(**bad)
        assert router.on_message(event(), Gateway(), Store()) is None, bad
        assert "off" in router.command(), bad

    def unreadable(name, default):
        raise OSError
    assert router_module.Router(unreadable).on_message(event(), Gateway(), Store()) is None


def test_slots():
    router, clock = make(max_per_session=1, max_total=2)
    gateway, store = Gateway(), Store()
    assert router.on_message(event(), gateway, store)
    assert router.on_message(event(OTHER), gateway, store) is None  # one for each chat
    assert router.on_message(event(chat="two"), gateway, store)
    assert router.on_message(event(chat="three"), gateway, store) is None  # two in total
    clock.now = router_module.UNCLAIMED_SECONDS + 1  # /bg never started
    assert router.on_message(event(chat="three"), gateway, store)
    assert start(router)
    clock.now += router_module.UNCLAIMED_SECONDS + 1  # a started run keeps its slot
    assert router.on_message(event(chat="three"), gateway, store) is None
    router.on_turn_end(session_id="bg_1", task_id="bg_1")
    assert router.on_message(event(chat="three"), gateway, store)
    # A slow start and a long run still count and still hand back their answer.
    router, clock = make(max_per_session=1)
    router.on_message(event(), gateway, store)
    clock.now = router_module.UNCLAIMED_SECONDS + 1
    router.command()
    assert not router.state.runs and "context" in start(router) and len(router.state.runs) == 1
    clock.now += 2 * router_module.LIFETIME_SECONDS
    router.command()
    router.after_model(task_id="bg_1", assistant_response="late answer")
    assert router.state.answers["sid:one"]
    assert make(max_per_session=0)[0].on_message(event(), gateway, store) is None


def test_open_question_blocks():
    router, _ = make()
    gateway = Gateway()
    router.on_prompt(request_id="r", session_key="key:one", kind="clarify")
    assert router.on_message(event(), gateway, Store()) is None
    assert router.on_message(event(chat="two"), gateway, Store())
    router.on_prompt_done(request_id="r")
    assert router.on_message(event(), gateway, Store())
    router.on_prompt(request_id="lost", session_key="key:one")
    gateway.running = False
    router.on_message(event(), gateway, Store())  # an idle chat has no open question
    assert not router.state.prompts
    gateway.running = True
    for module, name in ((approval.clarify_gateway, "has_pending"), (approval.slash_confirm, "get_pending")):
        before = getattr(module, name)
        setattr(module, name, lambda key: {"id": 1})
        assert make()[0].on_message(event(), gateway, Store()) is None, name
        setattr(module, name, before)


def test_context():
    history = [{"role": "system", "content": "SECRET SYSTEM"}, {"role": "user", "content": "my cat is called Miso"},
               {"role": "assistant", "content": [{"type": "text", "text": "Nice name"}], "tool_calls": []},
               {"role": "tool", "content": "SECRET TOOL OUTPUT"},
               {"role": "user", "content": "SECRET NOTICE", "display_kind": "internal_notification"},
               {"role": "user", "content": "[IMPORTANT: Background process p1 matched SECRET]"},
               {"role": "user", "content": "SECRET SUMMARY", "_compressed_summary": True}, {"role": "user", "content": "write the report"}]
    router, _ = make()
    router.before_model(session_id="sid:one", task_id="t", user_message="write the report")
    router.on_message(event(), Gateway(), Store(history))
    context = start(router)["context"]
    assert "User: my cat is called Miso\nAssistant: Nice name" in context
    assert "SECRET" not in context
    assert context.count("write the report") == 1  # only as the running task

    # Two chats ask the same thing at once. Each run gets its own chat, in any
    # order, once. A /bg the user typed gets nothing.
    class Named(Store):
        def load_transcript(self, session_id):
            return [{"role": "user", "content": "history of " + session_id}]
    router, _ = make()
    contexts = {chat: contextvars.copy_context() for chat in ("dm", "group")}
    for chat, context in contexts.items():
        assert context.run(router.on_message, event(chat=chat), Gateway(), Named())
    for number, chat in enumerate(("group", "dm")):
        found = contexts[chat].run(start, router, "bg_%d" % number)["context"]
        assert "history of sid:" + chat in found and found.count("history of") == 1
        assert contexts[chat].run(start, router, "bg_9") is None
    typed = contextvars.copy_context()
    assert router.on_message(event(chat="three"), Gateway(), Named())
    typed.run(router.on_message, event("/bg " + QUESTION), Gateway(), Named())
    assert typed.run(start, router, "bg_5") is None

    router, _ = make(context_messages=0)
    router.before_model(session_id="sid:one", task_id="t", user_message="write the report")
    router.on_message(event(), Gateway(), Store(history))
    context = start(router)["context"]
    assert "Miso" not in context and "write the report" not in context
    assert "You cannot see the chat" in context and "below" not in context

    router, _ = make()
    router.before_model(session_id="sid:one", task_id="t", user_message="[IMPORTANT: process p1 printed SECRET]")
    router.on_message(event(), Gateway(), Store())
    assert "SECRET" not in start(router)["context"]

    # The rules of the channel apply, also when the chat itself is hidden.
    for limit in (12, 0):
        router, _ = make(context_messages=limit)
        router.on_message(event(channel_prompt="Answer in Spanish"), Gateway(), Store(history))
        assert "Follow them:\nAnswer in Spanish" in start(router)["context"]
    # A member's name in front of a group message is not a notice.
    router, _ = make()
    router.before_model(session_id="sid:one", task_id="t", user_message="[DAVE] write the travel plan")
    router.on_message(event(), Gateway(), Store([{"role": "user", "content": "[DAVE] our budget is 5000"}]))
    context = start(router)["context"]
    assert "budget is 5000" in context and "travel plan" in context

    # Bounded, and an unreadable history is not fatal.
    long = [{"role": "user", "content": "x" * 5000 + str(n)} for n in range(60)]
    for history in (long, ["broken"], []):
        router, _ = make(context_messages=50)
        router.before_model(session_id="sid:one", task_id="t", user_message="y" * 9000)
        router.on_message(event(channel_prompt="p" * 1200), Gateway(), Store(history))
        assert 0 < len(start(router)["context"]) < 10000


def test_hand_back():
    def answered(**settings):
        router, _ = make(**settings)
        router.on_message(event(), Gateway(), Store())
        start(router)
        router.after_model(task_id="bg_1", assistant_response="They show it a harmless piece.")
        router.on_turn_end(session_id="bg_1", task_id="bg_1")
        return router
    router = answered()
    assert router.before_model(session_id="sid:two", task_id="t", user_message="hi") is None
    context = router.before_model(session_id="sid:one", task_id="t", user_message="go on")["context"]
    assert QUESTION in context and "harmless piece" in context
    assert router.before_model(session_id="sid:one", task_id="t", user_message="and now") is None
    assert answered(hand_back=False).before_model(session_id="sid:one", task_id="t", user_message="x") is None
    router, _ = make()
    router.after_model(task_id="bg_77", assistant_response="from a /bg the user typed")
    assert not router.state.answers


def test_command():
    router, _ = make()
    router.on_message(event(), Gateway(), Store())
    router.on_message(event("make it shorter"), Gateway(), Store())
    status = router.command("")
    assert "1 in parallel, 1 queued" in status and "Running now: 1" in status and QUESTION not in status
    assert router.command("why " + QUESTION).startswith("Runs in parallel")
    assert router.command("why make it shorter").startswith("Waits in the queue")
    assert make(mode="all")[0].command("why make it shorter").startswith("Runs in parallel")
    assert make(mode="off")[0].command("why " + QUESTION).startswith("Waits in the queue")
    assert router.command("nonsense").startswith("Usage") and router.command("why").startswith("Usage")


def test_capacity_explanations():
    for mode in ("all", "independent"):
        for limit in ("max_total", "max_per_session"):
            router, _ = make(mode=mode, **{limit: 0})
            assert router.on_message(event(), Gateway(), Store()) is None
            reply = router.command("why " + QUESTION)
            assert reply.startswith("Waits in the queue") and limit in reply
            assert not router.state.runs
    router, clock = make(max_total=1)
    assert router.on_message(event(), Gateway(), Store()) == REWRITE
    before = router.state.counts.copy()
    assert "all global slots" in router.command("why " + OTHER)
    assert router.state.counts == before
    clock.now = router_module.UNCLAIMED_SECONDS
    assert router.command("why " + OTHER).startswith("Runs in parallel")
    assert router.on_message(event(OTHER), Gateway(), Store())


def test_slots_distinguish_startup_from_running_work():
    router, clock = make(max_total=2)
    assert router.on_message(event(chat="first"), Gateway(), Store())
    start(router, "bg_running")
    clock.now = 10
    assert router.on_message(event(chat="second"), Gateway(), Store())
    clock.now = 40
    report = router.command("slots")
    assert "Running: 1" in report and "Waiting to start: 1" in report and "Free globally: 0" in report
    assert "90s" in report and all(value not in report for value in (QUESTION, "bg_running", "key:first"))
    clock.now = 10 + router_module.UNCLAIMED_SECONDS
    report = router.command("slots")
    assert "Running: 1" in report and "Waiting to start: 0" in report and "expires" not in report
    assert "Free globally: 1" in report
    router.on_turn_end(task_id="bg_running")
    assert "Free globally: 2" in router.command("slots")
    assert router.command("slots extra").startswith("Usage")
    for key, value in (("max_total", "two"), ("max_per_session", -1)):
        broken, _ = make(**{key: value})
        assert broken.command("slots") == "Routing is off. Check the %s setting." % key


def test_register():
    class Context:
        def __init__(self, old):
            self.old, self.hooks, self.commands = old, {}, {}

        def register_hook(self, name, callback):
            self.hooks[name] = callback

        def register_command(self, name, handler, description="", args_hint="", **more):
            if self.old and more:
                raise TypeError("unexpected keyword argument 'busy_policy'")
            self.commands[name] = handler
    manifest = (ROOT / "plugin/plugin.yaml").read_text(encoding="utf-8")
    declared = {line[4:] for line in manifest.split("provides_hooks:\n")[1].splitlines() if line.startswith("  - ")}
    for old in (True, False):
        context = Context(old)
        plugin.register(context)
        assert set(context.hooks) == declared and "parallel" in context.commands
    # The documented defaults are the real ones.
    schema = manifest.split("config_schema:\n")[1]
    for name, value in router_module.DEFAULTS.items():
        block = schema.split("  %s:\n" % name)[1]
        assert "default: %s\n" % str(value).lower().replace("'", "") in block.split("description")[0], name


if __name__ == "__main__":
    for name, check in list(globals().items()):
        if name.startswith("test_"):
            check()
            print("PASS", name)
    print("PLUGIN_ROUTER_OK")
