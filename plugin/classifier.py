"""Decide whether a follow-up should run beside the current turn or wait.

A follow-up that needs the running turn's result, points at it, or asks Hermes
to act must wait. A wrong "wait" costs a delay, which is what Hermes does
anyway. A wrong "run now" can answer the wrong question, so every doubtful
shape waits. ``router.py`` also hands the parallel run the recent conversation,
because no word rule catches every message that leans on it.

Shape only: no model call, no network, no state. English only. Text in any
other language has no known question opener and stays in the queue.

    python3 classifier.py "what is the boiling point of water at altitude"
"""
from __future__ import annotations

import re
import sys
import unicodedata
from typing import NamedTuple

MIN_CHARS = 25
MAX_CHARS = 1000  # longer messages carry their own material and may take long to check
MIN_CONTENT_WORDS = 2


class Verdict(NamedTuple):
    independent: bool
    reason: str


QUESTION_OPENERS = frozenset(
    "what whats why how who whos when where which whose is are was were does did do can could should will would has have had "
    "tell explain compare describe define".split())

STOP_WORDS = frozenset(
    "the a an and or of to in on at for is are was were be been do does did so as by from "
    "with you your me my i we us our about not but if than then too can will would should "
    "could what why how who when where which much many more any".split())

# "there" is absent on purpose: "are there any X" is an ordinary question.
POINTERS = frozenset(
    "it its this that these those them they one ones above below he she him her his hers "
    "their theirs".split())

# "The X" points at something the reader must already know, unless the phrase
# says which X ("the capital of Peru") or everyone knows it ("the moon").
_SHARED_WORLD = (
    "same time|atmosphere|bible|body|brain|day|earth|economy|environment|equator|eu|euro|future|"
    "heart|human|immune|industrial|internet|law|milky|moon|news|night|northern|ocean|past|planet|"
    "pound|sea|sky|southern|stock|sun|uk|un|universe|us|usa|weather|web|west|world|yen|dollar|"
    "best\\s+way|\\d{4}s?")
# Things people name with "the" when they mean the work in this chat. "the
# results of the 2024 election" says which results, so a following
# preposition clears the noun; "the results" alone does not.
_WORK_NOUNS = (
    "account|agent|alarm|analysis|answer|api|app|application|appointment|approach(?:es)?|"
    "attachment|backup|bill|booking|branch|budget|bug|build|bullets?|calculation|calendar|"
    "candidates?|changes?|chapters?|chart|code|column|comments?|commit|config|correction|"
    "customers?|database|dataset|deadline|deck|deploy|deployment|design|diagram|diff|docs?|"
    "document|draft|email|error|event|feature|figures?|files?|findings?|fix|flights?|folder|"
    "form|function|gateway|goal|graph|hotel|images?|import|input|introduction|invoices?|"
    "issues?|items?|job|link|list|logs?|machine|meeting|merge|message|migration|notebook|"
    "notes|numbers?|order|output|package|page|paragraph|parser|password|payment|photos?|"
    "picks?|pipeline|plan|process|progress|project|proposal|pull request|pr|query|questions?|"
    "queue|refactor|release|remaining|repo|repository|report|request|research|reservation|"
    "response|restaurant|results?|rows?|schedule|schema|screenshots?|script|section|server|"
    "service|sheet|site|slides?|source|spec|spreadsheet|staging|status|steps?|subagents?|"
    "submission|suite|summary|table|task|team|template|tests?|thread|ticket|title|total|"
    "transcript|trip|upload|vendors?|version|video|website|workflow")
_CLEARING_PREPOSITION = r"(?!\s+(?:of|for|from|in|on|to|at|with|between|about|behind|during)\b)"

_START = r"(?:^|[?!.;]\s+|\n)\s*"
# (reason, pattern). The first match names the reason; order is for the reader.
_RULES = tuple((reason, re.compile(pattern, re.I)) for reason, pattern in (
    ("quotes or replies to a message", r"^\s*\[replying\s+to|^\s*>"),
    ("gives an instruction", (
        # "when you finish, ..." and "do not ..." only look like questions.
        _START + r"(?:when|where)\s+(?!(?:is|are|was|were|do|does|did|will|would|can|could|should|has|have|had|to)\b)"
        # "do" and "have" open a question only when its subject follows.
        r"|" + _START + r"(?:do|have)\s+(?!(?:i|you|we|they|people|men|women|children|kids|most|some|many|"
        r"all|both|\w*[^\Ws]s)\b)"
        r"|\btell\s+me\s+(?:when|once|if|as\s+soon)\b")),
    ("points into a list", (
        r"\(\s*(?:\d+|[a-d])\s*\)|#\d"
        r"|\b(?:option|point|part|step|item|version)\s*\d"
        r"|\b(?:option|point|part|step|item|version)\s+(?:[b-d]\b|a\s*(?:[?.!,]|$))"
        r"|\b(?:option|point|part|step)\s+(?:one|two|three|four|five|six|seven|eight|nine|ten)\b"
        r"|\b\d+\s*(?:st|nd|rd|th)\b(?![\s-]+(?:wedding[\s-]+)?(?:century|centuries|millennium|"
        r"amendment|anniversary|birthday|dynasty|president)\b)"
        r"|\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|next|last|"
        r"previous|other|final)\s+(?:one|option|point|part|step|answer|reply|message|pick|"
        r"column|row|bullet|section|paragraph|chapter|approach|design|source|file|example|"
        r"question|month|week|item|commit|version)\b"
        r"|\bwhich\s+(?:one|option|version|approach|of\s+(?:the|these|those|them))\b"
        r"|\b(?:the|both)\s+(?:two|three|four|five|both|other|rest|same|former|latter)\b"
        r"|\bboth\s+\w+s\b(?!\s+and\b)")),
    ("asks Hermes to do something", (
        # Only verbs that ask for an explanation keep "can you ..." a question.
        r"\b(?:can|could|will|would)\s+you\s+(?:please\s+|kindly\s+|also\s+|just\s+)?"
        r"(?!(?:please|kindly|also|just)\b)"
        r"(?!(?:explain|tell\s+me|describe|define|compare|recommend|suggest|name|list|give\s+me)\b)\w+"
        r"|\btell\s+(?!me\b)\w+"
        r"|(?:\b(?:and|then|please|now|also)\s+|,\s*)(?:just\s+|please\s+|also\s+|then\s+)?"
        r"(?:add|apply|archive|assign|attach|back\s+up|book|build|buy|call|cancel|change|check\s+in|clean|clear|close|commit|convert|copy|create|delete|"
        r"deploy|disable|download|draft|email|enable|file|fix|generate|implement|import|"
        r"install|log|mail|make|merge|message|move|notify|open|order|pay|post|prepare|publish|"
        r"push|put|record|refactor|register|reply|reset|resize|restart|restore|run|save|schedule|"
        r"approve|ban|block|bump|decline|destroy|downgrade|drain|drop|execute|expand|export|"
        r"grant|invite|kill|launch|migrate|pause|provision|purge|reboot|refund|reject|release|reload|"
        r"resend|resume|retire|revert|revoke|roll\s+back|rotate|scale|switch|terminate|trigger|uninstall|"
        r"unblock|upgrade|wipe|send|set|share|ship|sign|sort|start|stop|store|submit|sync|tag|test|text|transfer|"
        r"translate|turn|undo|upload|write)\b"
        # After "then", anything but a second question is taken as an order.
        r"|\bthen\s+(?!(?:what|why|how|who|when|where|which|is|are|was|were|do|does|did|can|could|"
        r"should|would|will|has|have|the|it|they|a|an|there)\b)\w+"
        r"|\b(?:adjust|amend|append|bold|bolded|delete|edit|format|insert|modify|redo|refill|"
        r"reformat|remind|remove|rename|replace|rerun|retitle|retry|revise|reword|rewrite|"
        r"shorten|simplify|tweak|unbold|update)\b")),
    ("asks about Hermes or its work", (
        r"\b(?:are|were|have|had|did|do)\s+you\b(?!\s+(?:know|say|spell|pronounce)\b)"
        r"|\bdid\s+you\s+\w+|\bas\s+you\s+\w+"
        r"|\byou(?:'re|'ve|'d)\b"
        r"|\byou\s+(?:are|were|just|have|had|did|end|ended|said|mentioned|recommended|suggested|"
        r"gave|wrote|mean|meant|meaning|showed|quoted|cited|found|loaded|ran|used|made|created|"
        r"built|listed|produced|generated|computed|calculated|estimated|provided|described|"
        r"explained|proposed|drafted|shared|sent|linked|picked|chose)\b"
        r"|\byours?\b")),
    ("mentions the user's own things", (
        r"\b(?:my|mine|our|ours|we|we're|we've)\b"
        r"|\b(?:what|how|why|which|where|when|who)\s+(?:did|do|does|are|is|was|were)\s+us\b"
        r"|\b(?:did|have|had|am|was)\s+I\b"
        r"|\bI(?:'m|'ve|'d)\b"
        r"|\bI\s+(?:said|mentioned|asked|told|wrote|meant|pasted|sent|shared|gave)\b")),
    ("refers to earlier text", (
        r"\b(?:above|earlier|previous|previously|aforementioned)\b"
        r"|\b(?:what|how)\s+about\b"
        r"|\balso\b(?!\s+(?:known|called|named|referred)\b)"
        r"|\b(?:else|instead|afterwards?|anymore|same|again|another|similarly|likewise|either)\b"
        r"|\b(?:as\s+well|too)\s*[?.!]*$"
        r"|\b(?:better|worse|here|there)\s*[?.!]*$"
        r"|\bany\s+other\b"
        # A comparison with no "than" compares with something said before.
        r"|\b(?:an?|any|some)\s+(?:better|worse|cheaper|faster|shorter|longer|simpler|smaller|"
        r"bigger|larger|safer|cleaner|quicker|easier|stronger|nicer|catchier|clearer)\b(?!.*\bthan\b)")),
    ("asks about progress", (
        r"\b(?:so\s+far|yet|remaining|still|finished|pending|ongoing|blocking|left\s+to\s+do|"
        r"next\s+steps?|questions\s+left|how\s+is\s+\w+\s+\w+\s+going)\b"
        r"|\b(?:ready|done|complete|completed)\s*(?:[?.!]*$|to\b|for\b)"
        r"|\bhas\s+the\b|\bhave\s+the\b|\bright\s+now\s*[?.!]*$")),
    ("names something in this chat", (
        r"\bthe\s+(?:(?!(?:of|for|from|in|on|to|at|with|between|about|and|or|is|are|was|were)\b)[\w'-]+\s+){0,2}?"
        r"(?:" + _WORK_NOUNS + r")\b" + _CLEARING_PREPOSITION +
        r"|\bthe\s+(?!(?:" + _SHARED_WORLD + r")\b)"
        r"(?!(?:[\w'-]+\s+){1,4}(?:of|in|between|behind)\b)"
        r"|\beach\s*[?.!]*$"
        r"|\bwhich\s+\w+\s+(?:has|have|is|are|was|were)\b"
        r"|\b(?:in\s+production|staging|overnight)\b"
        r"|\bhow\s+many\s+\w+\s+(?:were|was|are\s+left)\b"
        r"|\bthe\s+(?:status|progress|deadline|goal|next|current\s+(?:status|state|progress))\b"
        r"|\bthis\s+\w+")),
))
# "what's the difference" must be scanned as "what is the difference".
_WH_CONTRACTION = re.compile(r"\b(what|where|when|who|why|how)'s\b", re.I)
_TIMESTAMP = re.compile(
    r"^\[(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})? [+-]\d{2}(?::?\d{2})?\]\s*")
# "the Berlin Wall" is a name, so it says which one.
# "the API" and "the Atlas Report" do not.
_PROPER_NAME = re.compile(
    r"\b[Tt]he\s+(?=[A-Z][a-z])(?!(?:[\w'-]+\s+){0,3}(?:" + _WORK_NOUNS + "|" + _WORK_NOUNS.title() + r")\b)")
_TIME_IDIOM = re.compile(r"\b(?:these|those)\s+days\b", re.I)
_SENTENCE_BREAK = re.compile(r"[?!.;]\s+|\n+")
_WORD = re.compile(r"[a-z0-9']+")


def _words(text):
    return [word for word in (raw.replace("'", "") for raw in _WORD.findall(text.lower())) if word]


def _hidden_characters(text):
    """Controls, format characters and loose combining marks can hide a pointer word."""
    for char in text:
        category = unicodedata.category(char)
        if category == "Cf" or (category == "Cc" and char not in "\n\r\t"):
            return True
    return any(unicodedata.category(char) in ("Mn", "Me") for char in unicodedata.normalize("NFKC", text))


def classify(text) -> Verdict:
    """Classify one follow-up. Never raises; anything unexpected is dependent."""
    if not isinstance(text, str) or not text.strip():
        return Verdict(False, "empty")
    if len(text) > MAX_CHARS:
        return Verdict(False, "too long to judge")
    if _hidden_characters(text):
        return Verdict(False, "contains hidden characters")
    body = unicodedata.normalize("NFKC", text).replace("\u2019", "'").replace("\u2018", "'").strip()
    body = _TIMESTAMP.sub("", body).strip()
    scan = _TIME_IDIOM.sub(" ", _WH_CONTRACTION.sub(r"\1 is", _PROPER_NAME.sub("", body)))

    sentences = [words for words in map(_words, _SENTENCE_BREAK.split(scan)) if words]
    if not sentences or any(words[0] not in QUESTION_OPENERS for words in sentences):
        return Verdict(False, "not a plain question")
    for reason, pattern in _RULES:
        if pattern.search(scan):
            return Verdict(False, reason)
    words = [word for sentence in sentences for word in sentence]
    if POINTERS.intersection(words):
        return Verdict(False, "uses a pointer word")
    if len(body) < MIN_CHARS or sum(
            len(word) >= 3 and word not in STOP_WORDS for word in words) < MIN_CONTENT_WORDS:
        return Verdict(False, "too short to stand alone")
    return Verdict(True, "stands on its own")


def evaluate(argv):
    """Score labelled examples offline. Reports refer to input lines, never message text."""
    import argparse
    import json

    parser = argparse.ArgumentParser(description=evaluate.__doc__)
    parser.add_argument("--evaluate", required=True, metavar="JSONL", help="labelled messages or - for stdin")
    parser.add_argument("--set", dest="subset", help="only count this labelled set")
    parser.add_argument("--max-wrong-parallel", type=int, metavar="N")
    parser.add_argument("--max-missed-parallel", type=int, metavar="N")
    args = parser.parse_args(argv)
    caps = {"wrong_parallel": args.max_wrong_parallel, "missed_parallel": args.max_missed_parallel}
    if any(value is not None and value < 0 for value in caps.values()):
        parser.error("limits must be nonnegative")
    if args.subset is not None and not args.subset.strip():
        parser.error("provide a set name")

    def counts():
        return dict(rows=0, dependent=0, independent=0, wrong_parallel=0, missed_parallel=0)

    totals, sets, mistakes = counts(), {}, []
    try:
        # A pipe follows the locale unless told otherwise, which is not UTF-8 on
        # most Windows computers. Editors there also add a byte order mark.
        source = sys.stdin.fileno() if args.evaluate == "-" else args.evaluate
        with open(source, encoding="utf-8-sig", closefd=args.evaluate != "-") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    parser.error("invalid JSON on line %d" % number)
                if not isinstance(row, dict) or row.get("label") not in ("dependent", "independent"):
                    parser.error("expected a dependent or independent label on line %d" % number)
                name, text = row.get("set"), row.get("text")
                if not all(isinstance(value, str) and value.strip() for value in (name, text)):
                    parser.error("expected a set name and message text on line %d" % number)
                if args.subset is not None and name != args.subset:
                    continue
                label = row["label"]
                verdict = classify(text)
                wrong = verdict.independent != (label == "independent")
                error = "wrong_parallel" if verdict.independent else "missed_parallel"
                if wrong:
                    mistakes.append(dict(line=number, error=error, reason=verdict.reason))
                for stats in (totals, sets.setdefault(name, counts())):
                    stats["rows"] += 1
                    stats[label] += 1
                    if wrong:
                        stats[error] += 1
    except (OSError, UnicodeError):
        parser.error("cannot read the labelled messages as UTF-8")
    if not totals["rows"]:
        parser.error("no labelled messages selected")
    failures = []
    for error, label in (("wrong_parallel", "dependent"), ("missed_parallel", "independent")):
        if caps[error] is not None:
            if not totals[label]:
                parser.error("no %s examples for the requested limit" % label)
            if totals[error] > caps[error]:
                failures.append(error)
    print(json.dumps(dict(totals=totals, sets=sets, mistakes=mistakes, limits=caps,
                          exceeded=failures, ok=not failures), indent=2))
    return int(bool(failures))


def main(argv=None):
    texts = list(sys.argv[1:] if argv is None else argv)
    if texts and texts[0] == "--evaluate":
        return evaluate(texts)
    if not texts:
        print('usage: classifier.py "message" ["message" ...]', file=sys.stderr)
        return 2
    for text in texts:
        verdict = classify(text)
        print("%-8s %-34s %s" % ("PARALLEL" if verdict.independent else "QUEUE", verdict.reason, ascii(text)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
