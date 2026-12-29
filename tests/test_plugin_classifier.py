#!/usr/bin/env python3
"""Measure plugin/classifier.py on the labelled follow-ups.

All messages are synthetic and written by this repository's author. Sets
legacy, a, b and c shaped the rules. Set d was written after the rules were
final and must stay out of tuning, so it is the honest estimate.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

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
    # Exercise the public evaluator independently of the frozen score bounds.
    def score(rows, *options):
        return subprocess.run([sys.executable, str(ROOT / "plugin/classifier.py"), "--evaluate", "-", *options],
                              input="".join(json.dumps(row) + "\n" for row in rows),
                              capture_output=True, text=True, encoding="utf-8", timeout=30)

    sample = [{"set": "x", "label": "independent", "text": "How do noise cancelling headphones work?"},
              {"set": "y", "label": "dependent", "text": "What makes a rainbow form after rain?"},
              {"set": "y", "label": "independent", "text": "Make it shorter"}]
    result = score(sample, "--max-wrong-parallel", "0", "--max-missed-parallel", "1")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["totals"] == dict(rows=3, dependent=1, independent=2, wrong_parallel=1, missed_parallel=1)
    assert report["exceeded"] == ["wrong_parallel"] and not report["ok"]
    assert [row["line"] for row in report["mistakes"]] == [2, 3]
    assert all(row["text"] not in result.stdout for row in sample)
    assert score(sample, "--max-wrong-parallel", "1").returncode == 0
    assert score(sample, "--max-missed-parallel", "0").returncode == 1
    assert score(sample, "--set", "x", "--max-missed-parallel", "0").returncode == 0
    assert score(sample, "--set", "x", "--max-wrong-parallel", "0").returncode == 2
    assert score(sample, "--set", "unknown").returncode == 2
    for invalid in ([], sample + [None], [{"text": "omitted label"}]):
        result = score(invalid)
        assert result.returncode == 2 and not result.stdout
    # A saved file may start with a byte order mark and end with an empty line,
    # and a pipe is UTF-8 whatever the locale says. Line numbers stay those of the input.
    rows = [dict(sample[0], set="caf\u00e9"), sample[2]]
    data = b"\xef\xbb\xbf" + "\n\n".join(
        json.dumps(row, ensure_ascii=False) for row in rows).encode("utf-8") + b"\n\n"
    with tempfile.TemporaryDirectory() as directory:
        saved = Path(directory) / "rows.jsonl"
        saved.write_bytes(data)
        for source, piped in ((str(saved), b""), ("-", data)):
            result = subprocess.run([sys.executable, str(ROOT / "plugin/classifier.py"), "--evaluate", source],
                                    input=piped, capture_output=True, timeout=30,
                                    env=dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0"))
            assert result.returncode == 0, result.stderr
            report = json.loads(result.stdout)
            assert list(report["sets"]) == ["caf\u00e9", "y"], report["sets"]
            assert [row["line"] for row in report["mistakes"]] == [3]
    print("PLUGIN_CLASSIFIER_OK")


if __name__ == "__main__":
    main()
