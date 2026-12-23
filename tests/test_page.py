#!/usr/bin/env python3
"""docs/index.html must run the plugin's current rules and load nothing from elsewhere."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
from classifier import classify  # noqa: E402

RUNNER = """
const fs = require("fs"), page = fs.readFileSync(process.argv[2], "utf8");
const part = id => page.match(new RegExp(`<script[^>]*id="${id}"[^>]*>([\\\\s\\\\S]*?)</script>`))[1];
const classify = eval(part("classifier") + ";makeClassifier")(JSON.parse(part("rules")));
const texts = JSON.parse(fs.readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(texts.map(t => { const v = classify(t); return [v.independent, v.reason]; })));
"""
EXTRA = [
    "", "  ", "?", "make it shorter", "What\u2019s the difference between TCP and UDP?", "When did the Berlin Wall come down?",
    "what is the capi\u0301tal of France today", "what is \u200bthe capital of France", "[replying to: x] what is a closure in js",
    "[Fri 2026-12-18 09:00:00 +08] how do vaccines train the immune system", "how do I say caf\u00e9 in Japanese politely",
    "why are fewer people driving these days in Europe", "what is a closure?\nhow does it work", "which is better, option b or c", "why " + "x" * 1000,
]


def main():
    page = (ROOT / "docs/index.html").read_text(encoding="utf-8")
    subprocess.run([sys.executable, str(ROOT / "tools/build_page.py"), "--check"], check=True, timeout=30)
    assert not re.search(r'<(?:script|img|link|iframe)[^>]+(?:src|href)=', page), "the page must load nothing"
    assert not re.search("[\u2013\u2014]", page), "use plain punctuation"

    rows = [json.loads(line) for line in
            (ROOT / "tests/data/followups.jsonl").read_text(encoding="utf-8").splitlines()]
    # The numbers on the page are the ones the test set gives today.
    fresh = [(row["label"], classify(row["text"]).independent) for row in rows if row["set"] == "d"]
    wrong, waited = fresh.count(("dependent", True)), fresh.count(("independent", False))
    totals = [sum(label == kind for label, _ in fresh) for kind in ("dependent", "independent")]
    assert '["d0", %d, %d], ["d1", %d, %d]' % (totals[0], wrong, totals[1], waited) in page
    assert "%d ran in parallel by mistake" % wrong in page and "%d waited although" % waited in page

    node = shutil.which("node")
    if node is None:
        print("PAGE_OK (browser port not compared: node not found)")
        return
    texts = [row["text"] for row in rows] + EXTRA
    result = subprocess.run([node, "-e", RUNNER, "-", str(ROOT / "docs/index.html")], input=json.dumps(texts),
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
    for text, found in zip(texts, json.loads(result.stdout), strict=True):
        assert found == list(classify(text)), (text, found, classify(text))
    print("PAGE_OK (%d messages, same answer in the browser port)" % len(texts))


if __name__ == "__main__":
    main()
