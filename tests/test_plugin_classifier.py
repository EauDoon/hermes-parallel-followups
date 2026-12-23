#!/usr/bin/env python3
"""Measure plugin/classifier.py on the labelled follow-ups.

All messages are synthetic and written by this repository's author. Sets
legacy, a, b and c shaped the rules. Set d was written after the rules were
final and must stay out of tuning, so it is the honest estimate.
"""
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
from classifier import classify  # noqa: E402

# set -> (most dependent messages that may run in parallel, fewest independent
# ones that must). A change that raises the first number needs a good reason.
BOUNDS = {"legacy": (0, 30), "a": (0, 15), "b": (0, 46), "c": (3, 27), "d": (8, 23)}


def main():
    rows = [json.loads(line) for line in
            (ROOT / "tests/data/followups.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {row["set"] for row in rows} == set(BOUNDS)
    for name, (most_wrong, fewest_right) in BOUNDS.items():
        label = {kind: [classify(row["text"]).independent for row in rows
                        if (row["set"], row["label"]) == (name, kind)] for kind in ("dependent", "independent")}
        wrong, right = sum(label["dependent"]), sum(label["independent"])
        print("%-6s wrongly parallel %2d of %2d, parallel %2d of %2d" % (
            name, wrong, len(label["dependent"]), right, len(label["independent"])))
        assert wrong <= most_wrong and right >= fewest_right, name

    # Input that must never raise and never run in parallel.
    for text in (None, 7, "", "   ", "?", "...", "\u200bwhat is the capital of France today",
                 "what is the capi\u0301tal of France toda\u0336y", "что такое квантовый компьютер и как он работает",
                 "/stop", "a" * 100000,
                 "can you compare Postgres with MySQL and create a document",
                 "explain how DNS caching works, then add notes to Notion",
                 "what is docker prune and kill stale containers",
                 "compare AWS and GCP then migrate Postgres to GCP", "do a git push to origin main",
                 "do deploy to production servers tonight", "have Maria check invoice totals",
                 "do not use bullet formatting anywhere", "do use British English spelling throughout",
                 "when writing conclusions mention competitor pricing", "tell me once Atlas deployment finishes",
                 "have a look at competitor pricing pages", "What does the API return for missing users?",
                 "why did the CI job fail on Windows", "what did the Q3 report say about churn",
                 "what does the Atlas Report say about churn"):
        assert not classify(text).independent, ascii(text)
    # Typographic quotes and a gateway timestamp do not change the answer.
    assert classify("what\u2019s the difference between tcp and udp").independent
    assert classify("[Fri 2026-12-18 09:00:00 +08] how do vaccines train the immune system").independent

    # Hermes runs the check on its event loop, so no message may stall it.
    import time
    for unit in ("very ", "the a ", "a-", ".", "? ", "the ", "and ", " ", "'", "\n", "to be ", "[", "1 "):
        for text in ("why x " + unit * (900 // len(unit)) + "x", "why x " + unit * 100000 + "x"):
            start = time.perf_counter()
            classify(text)
            assert time.perf_counter() - start < 0.25, ascii(unit)

    run = subprocess.run([sys.executable, str(ROOT / "plugin/classifier.py"),
                          "how do vaccines train the immune system", "make it shorter"],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    assert [line.split()[0] for line in run.stdout.splitlines()] == ["PARALLEL", "QUEUE"], run.stdout
    print("PLUGIN_CLASSIFIER_OK")


if __name__ == "__main__":
    main()
