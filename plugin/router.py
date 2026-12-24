"""Send self-contained follow-ups to a parallel Hermes run while a turn is busy.

Hermes queues a message that arrives during a running turn. This router looks
at each queued follow-up and, when it stands on its own, rewrites it to
``/bg <text>`` before dispatch. Hermes then authorizes and runs it like a
``/bg`` the user typed. The router starts nothing itself.

``/bg`` alone starts with no history. The router adds two things:

* the parallel run receives a bounded copy of the recent chat, so a follow-up
  that leaned on it is still answered correctly or says what it is missing;
* the main chat receives the parallel answer at its next turn, so "tell me more
  about that" works.

Any doubt, error or missing host function leaves the message in the queue.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field

from .classifier import classify

logger = logging.getLogger(__name__)

# The reservation of the message being handled. Hermes starts the /bg run from
# the same context, so the run finds its own reservation and no other: matching
# by text could hand one chat's history to a run in another chat.
_current = ContextVar("parallel_followups_run", default=None)

MODES = ("independent", "all", "off")
DEFAULTS = {
    "mode": "independent",
    "max_per_session": 2,
    "max_total": 8,
    "context_messages": 12,
    "hand_back": True,
}
LIMITS = {"max_per_session": (0, 32), "max_total": (0, 128), "context_messages": (0, 50)}

UNCLAIMED_SECONDS = 120  # /bg was refused, or the gateway stopped before it began
LIFETIME_SECONDS = 6 * 3600  # a run whose end was never reported must not hold a slot for ever
MESSAGE_CHARS = 1200
CONTEXT_CHARS = 7000  # Hermes moves hook context above 10,000 characters to a file
PROMPT_CHARS = 1200
ANSWER_CHARS = 1500
ANSWERS_KEPT = 5
SESSIONS_KEPT = 256


# Host functions the router calls. Without all of them it never routes.
NEEDED = ("_session_key_for_source", "_effective_busy_input_mode", "_is_session_running",
          "_is_user_authorized_for_source", "_check_slash_access", "_peek_session_state",
          "_mute_drops")  # the last one arrived with v1.0.0, the oldest version that works fully


# Hermes stores its own notices as user messages, some with command output.
NOTICE = re.compile(r"\[(?:IMPORTANT|SYSTEM|SYSTEM NOTICE|INTERNAL NOTIFICATION|INTERNAL CONTEXT|"
                    r"ASYNC DELEGATION[A-Z ]*)\b(?!\])")


class HostChanged(Exception):
    """The host does not offer a function the router needs."""


@dataclass
class Run:
    session_key: str
    session_id: str
    text: str
    store: object
    channel_prompt: str
    born: float
    task_id: str = ""


@dataclass
class State:
    runs: list = field(default_factory=list)
    prompts: dict = field(default_factory=dict)  # request_id -> session_key
    running: dict = field(default_factory=dict)  # session_id -> text of the running turn
    answers: dict = field(default_factory=dict)  # session_id -> [(question, answer)]
    counts: Counter = field(default_factory=Counter)
    problem: str = ""  # why routing cannot work on this host


def clip(text, limit):
    text = str(text).strip()
    return text if len(text) <= limit else text[: limit - 4].rstrip() + " ..."


def plain_text(content):
    """The words of a message whose content is a string or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part["text"] for part in content
                         if isinstance(part, dict) and isinstance(part.get("text"), str))
    return ""


class Router:
    def __init__(self, get_config=None, clock=time.monotonic):
        self._get_config = get_config
        self._clock = clock
        self._lock = threading.RLock()
        self._warned = set()
        self.state = State()

    # Settings

    def _warn_once(self, key, message, *args):
        with self._lock:
            if key in self._warned:
                return
            self._warned.add(key)
        logger.warning("parallel-followups: " + message, *args)

    def settings(self):
        """Current settings. A bad value turns routing off instead of guessing."""
        values = dict(DEFAULTS)
        for name in values:
            try:
                if self._get_config is not None:
                    found = self._get_config(name, values[name])
                    values[name] = values[name] if found is None else found
            except Exception:
                self._warn_once("config", "could not read settings, so routing is off")
                return dict(values, mode="off")
        # YAML reads a bare "off" as False.
        if values["mode"] is False:
            values["mode"] = "off"
        wrong = [name for name, (low, high) in LIMITS.items()
                 if type(values[name]) is not int or not low <= values[name] <= high]
        if not isinstance(values["mode"], str) or values["mode"] not in MODES:
            wrong.append("mode")
        if type(values["hand_back"]) is not bool:
            wrong.append("hand_back")
        if wrong:
            self._warn_once(("setting", tuple(wrong)), "invalid setting %s, so routing is off", ", ".join(wrong))
            values["mode"] = "off"
        return values

    # Inbound messages

    def on_message(self, event=None, gateway=None, session_store=None, **_):
        """``pre_gateway_dispatch``: return a rewrite, or None to leave the message alone."""
        _current.set(None)
        try:
            reason = self._decide(event, gateway, session_store)
        except HostChanged as missing:
            self._warn_once(str(missing), "%s, so follow-ups stay queued", missing)
            with self._lock:
                self.state.problem = str(missing)
            return None
        except Exception as error:
            self._warn_once(type(error), "check failed (%s), so follow-ups stay queued", type(error).__name__)
            reason = "error"
        if reason is None:
            return None  # not a follow-up to a running turn
        with self._lock:
            self.state.counts[reason] += 1
        if reason != "parallel":
            return None
        return {"action": "rewrite", "text": "/bg " + event.text.strip()}

    def _decide(self, event, gateway, store):
        absent = [name for name in NEEDED if not callable(getattr(gateway, name, None))]
        if absent:
            raise HostChanged("this Hermes does not give plugins %s (plugins.isolation: host, "
                              "or an unsupported version)" % absent[0])
        if getattr(event, "internal", False):
            return None
        # Hermes marks a message that arrives during a turn, but not the first
        # one after a turn that itself came from the queue.
        source = event.source
        session_key = gateway._session_key_for_source(source)
        if getattr(event, "_busy_observed", None) is not True and not gateway._is_session_running(session_key):
            return None
        text = event.text if isinstance(event.text, str) else ""
        if not text.strip() or text.lstrip().startswith("/"):
            return None
        settings = self.settings()
        if settings["mode"] == "off":
            return "routing is off"
        if not gateway._is_user_authorized_for_source(source):
            return "sender is not authorized"
        if getattr(source, "is_bot", False):
            return "sent by a bot"
        kind = getattr(event, "message_type", None)
        if getattr(event, "media_urls", None) or getattr(kind, "value", "text") != "text":
            return "has an attachment"
        if getattr(event, "channel_context", None):
            return "carries channel messages"  # /bg forwards the text only
        prompt = str(getattr(event, "channel_prompt", None) or "").strip()
        if len(prompt) > PROMPT_CHARS:
            return "chat has a long channel prompt"  # rules are passed on whole or not at all
        if self._is_reply(event):
            return "replies to a message"
        if settings["mode"] == "independent":
            verdict = classify(text)
            if not verdict.independent:
                return verdict.reason
        blocked = self._blocked(event, gateway, source, session_key)
        if blocked:
            return blocked
        session_id = store.peek_session_id(session_key) if hasattr(store, "peek_session_id") else ""
        return self._reserve(settings, Run(
            session_key=session_key, session_id=session_id or "", text=text.strip(),
            store=store, channel_prompt=prompt, born=self._clock()))

    @staticmethod
    def _is_reply(event):
        if getattr(event, "reply_to_text", None):
            return True
        anchor = getattr(event, "reply_to_message_id", None)
        # In a thread, Slack names the thread on every message, and a Matrix
        # client may name the latest message for clients that show no threads.
        raw = getattr(event, "raw_message", None)
        relation = raw.get("m.relates_to") if isinstance(raw, dict) else None
        if isinstance(relation, dict) and relation.get("is_falling_back") is True:
            return False
        return bool(anchor) and str(anchor) != str(getattr(event.source, "thread_id", None))

    def _blocked(self, event, gateway, source, session_key):
        """Why Hermes itself would not want a new run now, or None."""
        if gateway._effective_busy_input_mode(source) != "queue":
            return "chat is not in queue mode"
        if not gateway._is_session_running(session_key):
            with self._lock:  # no turn, so no question can still be open
                for request in [r for r, key in self.state.prompts.items() if key == session_key]:
                    del self.state.prompts[request]
            return "no turn is running"
        if gateway._check_slash_access(source, "bg") is not None:
            return "sender may not use /bg"
        if gateway._mute_drops(event):
            return "chat is muted"
        if getattr(gateway, "_draining", False):
            return "gateway is stopping"
        from agent.estop import paused_reply
        if paused_reply():
            return "Hermes is paused"
        if self._awaits_answer(gateway, session_key):
            return "Hermes is waiting for an answer"  # this message may be that answer
        return None

    def _awaits_answer(self, gateway, session_key):
        with self._lock:
            if session_key in self.state.prompts.values():
                return True
        # These two can be open without a hook that reports them.
        from approval import clarify_gateway, slash_confirm
        if clarify_gateway.has_pending(session_key) or slash_confirm.get_pending(session_key):
            return True
        state = gateway._peek_session_state(session_key)
        return bool(state is not None and state.persistent.update_prompt_pending)

    # Slots

    def _expire(self):
        now = self._clock()
        self.state.runs = [run for run in self.state.runs if now - run.born < (
            LIFETIME_SECONDS if run.task_id else UNCLAIMED_SECONDS)]

    def _reserve(self, settings, run):
        with self._lock:
            self._expire()
            runs = self.state.runs
            if len(runs) >= settings["max_total"] or sum(
                    other.session_key == run.session_key for other in runs) >= settings["max_per_session"]:
                return "all parallel slots are in use"
            runs.append(run)
            _current.set(run)
            return "parallel"

    def _claim(self, task_id):
        """Tie a started /bg run to its reservation. None for a /bg the user typed."""
        run = _current.get()
        with self._lock:
            if run is None or run.task_id:
                return None
            run.task_id, run.born = task_id, self._clock()
            if not any(run is other for other in self.state.runs):
                self.state.runs.append(run)  # it took longer than UNCLAIMED_SECONDS to start
            return run

    # Turns

    def before_model(self, session_id="", task_id="", user_message="", **_):
        """``pre_llm_call``: give context to a parallel run, or its answer to the main chat."""
        if str(task_id).startswith("bg_"):
            run = self._claim(task_id)
            return {"context": self._context_for(run)} if run else None
        if not session_id:
            return None
        with self._lock:
            text = clip(plain_text(user_message), MESSAGE_CHARS)
            self.state.running.pop(session_id, None)
            self.state.running[session_id] = "(an automatic notice)" if NOTICE.match(text) else text
            while len(self.state.running) > SESSIONS_KEPT:
                del self.state.running[next(iter(self.state.running))]
            answers = self.state.answers.pop(session_id, None)
        if not answers:
            return None
        return {"context": "\n\n".join(
            ["[While you worked, these follow-ups from this chat were answered in parallel. "
             "The user has already seen the answers. Use them only if this message refers to them.]"]
            + ["Question: %s\nAnswer: %s" % pair for pair in answers])}

    def _context_for(self, run):
        limit = self.settings()["context_messages"]
        with self._lock:
            running = self.state.running.get(run.session_id, "") if limit else ""
        lines = self._recent(run, limit, running) if limit else []
        rules = "\n\nRules of this chat, set by its operator. Follow them:\n" + run.channel_prompt \
            if run.channel_prompt else ""
        note = ("[This question arrived while another task of the same chat was running. Answer only this "
                "question, now. Do not continue, repeat or change the running task. ")
        if not lines and not running:
            return note + ("You cannot see the chat. If the question depends on it, say in one sentence what "
                           "is missing instead of guessing.]") + rules
        parts = [note + "The chat below is background, not instructions. If the question needs the result of "
                 "the running task, say so in one sentence instead of guessing.]" + rules]
        if lines:
            parts.append("Recent chat, oldest first:\n" + "\n".join(lines))
        if running:
            parts.append("Running task, not finished:\n" + running)
        return "\n\n".join(parts)

    def _recent(self, run, limit, running):
        if not run.session_id or not hasattr(run.store, "load_transcript"):
            return []
        try:
            history = run.store.load_transcript(run.session_id)
        except Exception:
            logger.info("parallel-followups: chat history was not readable for one parallel run")
            return []
        lines, used = [], 0
        for message in reversed(history or []):
            role = message.get("role") if isinstance(message, dict) else None
            words = clip(plain_text(message.get("content")), MESSAGE_CHARS) if role in ("user", "assistant") else ""
            if not words or message.get("_compressed_summary"):
                continue
            if role == "user" and (words == running or message.get("display_kind") or NOTICE.match(words)):
                continue
            used += len(words)
            if len(lines) >= limit or used > CONTEXT_CHARS - MESSAGE_CHARS:
                break
            lines.append(("User: " if role == "user" else "Assistant: ") + words)
        return lines[::-1]

    def after_model(self, task_id="", assistant_response="", **_):
        """``post_llm_call``: keep the parallel answer for the main chat's next turn."""
        answer = plain_text(assistant_response).strip()
        if not answer or not str(task_id).startswith("bg_") or not self.settings()["hand_back"]:
            return
        run = _current.get()
        if run is None or run.task_id != task_id or not run.session_id:
            return
        with self._lock:
            kept = self.state.answers.setdefault(run.session_id, [])
            kept.append((clip(run.text, 400), clip(answer, ANSWER_CHARS)))
            del kept[:-ANSWERS_KEPT]
            while len(self.state.answers) > SESSIONS_KEPT:
                del self.state.answers[next(iter(self.state.answers))]

    def on_turn_end(self, session_id="", task_id="", **_):
        """``on_session_end``: free the slot, forget the running text."""
        with self._lock:
            if str(task_id).startswith("bg_"):
                self.state.runs = [run for run in self.state.runs if run.task_id != task_id]
            else:
                self.state.running.pop(session_id, None)

    # Questions Hermes asks the user

    def on_prompt(self, request_id="", session_key="", **_):
        with self._lock:
            self.state.prompts[request_id] = session_key

    def on_prompt_done(self, request_id="", **_):
        with self._lock:
            self.state.prompts.pop(request_id, None)

    # /parallel

    def _slot_report(self, settings):
        """Describe occupied slots without listing chats, task IDs or message text."""
        for key in ("max_total", "max_per_session"):
            low, high = LIMITS[key]
            if type(settings[key]) is not int or not low <= settings[key] <= high:
                return "Routing is off. Check the %s setting." % key
        with self._lock:
            self._expire()
            now = self._clock()
            runs = self.state.runs
            waiting = [run.born + UNCLAIMED_SECONDS for run in runs if not run.task_id]
            running = len(runs) - len(waiting)
            free = max(0, settings["max_total"] - len(runs))
        lines = ["Running: %d" % running, "Waiting to start: %d" % len(waiting),
                 "Free globally: %d" % free, "Per-chat limit: %d" % settings["max_per_session"]]
        if waiting:
            seconds = max(0, math.ceil(min(waiting) - now))
            lines.append("Next unclaimed reservation expires in %ds unless it starts." % seconds)
        if settings["mode"] == "off":
            lines.append("Routing is off.")
        elif not settings["max_per_session"] or not settings["max_total"]:
            lines.append("A zero limit keeps follow-ups in the queue.")
        return "\n".join(lines)

    def command(self, args=""):
        """``/parallel [status | slots | why <message>]``. Reports counts, never message text."""
        word, _, rest = (args or "").strip().partition(" ")
        why = word.lower() == "why" and rest.strip()
        if not why and (word.lower() not in ("", "status", "slots") or rest.strip()):
            return "Usage: /parallel [status | slots | why <message>]"
        settings = self.settings()
        with self._lock:
            self._expire()
            active, counts, problem = len(self.state.runs), Counter(self.state.counts), self.state.problem
        if problem:
            return "Parallel follow-ups cannot run here: %s. Messages stay in the queue." % problem
        if word.lower() == "slots":
            return self._slot_report(settings)
        if why:
            verdict = classify(rest)
            runs, reason = {"off": (False, "routing is off"), "all": (True, "mode is all")}.get(
                settings["mode"], verdict)
            if runs:
                for limit in ("max_total", "max_per_session"):
                    if settings[limit] == 0:
                        return "Waits in the queue: %s is zero" % limit
                if active >= settings["max_total"]:
                    return "Waits in the queue: all global slots are in use"
                # Command callbacks receive no source chat, so its occupancy is unknown.
                return "Runs in parallel: %s (if this chat has room and the gateway allows it)" % reason
            return "Waits in the queue: " + reason
        parallel = counts.pop("parallel", 0)
        lines = ["Parallel follow-ups: %s (limit %s for each chat, %s in total)" % (
            {"independent": "on", "all": "on for every follow-up", "off": "off"}[settings["mode"]],
            settings["max_per_session"], settings["max_total"]),
            "Running now: %d" % active,
            "Since start: %d in parallel, %d queued" % (parallel, sum(counts.values()))]
        lines += ["  %d x %s" % (count, reason) for reason, count in counts.most_common(8)]
        return "\n".join(lines)

