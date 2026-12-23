#!/usr/bin/env python3
"""Copy the plugin's classifier rules into docs/index.html.

The page runs the same rules in the browser. Run this after a change to
plugin/classifier.py. tests/test_page.py fails while the two differ.

    python3 tools/build_page.py           # write
    python3 tools/build_page.py --check   # exit 1 when the page is out of date
"""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "index.html"
SLOT = re.compile(r'(<script type="application/json" id="rules">).*?(</script>)', re.S)


def rules():
    sys.path.insert(0, str(ROOT / "plugin"))
    import classifier as c
    return {
        "rules": [[reason, pattern.pattern] for reason, pattern in c._RULES],
        "openers": sorted(c.QUESTION_OPENERS), "stop": sorted(c.STOP_WORDS), "pointers": sorted(c.POINTERS),
        "min_chars": c.MIN_CHARS, "max_chars": c.MAX_CHARS, "min_words": c.MIN_CONTENT_WORDS,
        "contraction": c._WH_CONTRACTION.pattern, "timestamp": c._TIMESTAMP.pattern,
        "proper": c._PROPER_NAME.pattern, "idiom": c._TIME_IDIOM.pattern,
        "sentence": c._SENTENCE_BREAK.pattern, "word": c._WORD.pattern,
    }


def build(page):
    data = json.dumps(rules(), separators=(",", ":")).replace("<", "\\u003c")
    result, count = SLOT.subn(lambda match: match[1] + data + match[2], page)
    if count != 1:
        raise SystemExit("docs/index.html must hold exactly one rules block")
    return result


if __name__ == "__main__":
    current = PAGE.read_text(encoding="utf-8")
    wanted = build(current)
    if "--check" in sys.argv[1:]:
        print("PAGE_CURRENT" if wanted == current else "PAGE_OUT_OF_DATE: run python3 tools/build_page.py")
        sys.exit(wanted != current)
    with open(PAGE, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(wanted)
    print("wrote docs/index.html")
