"""Aggregate-only busy-routing statistics over local SQLite transcripts."""
import argparse
from contextlib import closing
from fractions import Fraction
from pathlib import Path
import re
import sqlite3


def _limit(value):
    if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,6})?", value) or Fraction(value) > 100:
        raise argparse.ArgumentTypeError("use 0 to 100 points with up to six decimal places")
    return value


def transcript_options(parser):
    parser.add_argument("--min-usable", type=int, metavar="N",
                        help="require at least N usable user messages in each scan")
    parser.add_argument("--baseline-db", metavar="PATH", help="compare background shares against a second capture")
    parser.add_argument("--max-shift-points", type=_limit, metavar="POINTS",
                        help="limit the absolute percentage-point shift before rounding")
    parser.add_argument("--report-json", action="store_true", help="emit one aggregate transcript report")


def validate_options(parser, args):
    if args.min_usable is not None and args.min_usable < 1:
        parser.error("--min-usable must be positive")
    if args.max_shift_points is not None and not args.baseline_db:
        parser.error("--max-shift-points requires --baseline-db")
    if args.db == "" or args.baseline_db == "":
        parser.error("supply a nonempty transcript path")
    if not args.db and (args.report_json or args.baseline_db or args.min_usable is not None):
        parser.error("transcript options require --db")


def scan(path, classify):
    """Count each user row once. Never retain message contents or create a missing store."""
    stats = dict(user_rows=0, usable=0, blank=0, nontext=0, background=0, queued=0)
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        for (content,) in connection.execute("select content from messages where role=?", ("user",)):
            stats["user_rows"] += 1
            if not isinstance(content, str):
                stats["nontext"] += 1
            elif not content.strip():
                stats["blank"] += 1
            else:
                stats["usable"] += 1
                stats["background" if classify(content) else "queued"] += 1
    return stats


def transcript_report(args, classify):
    current = scan(args.db, classify)
    report = {"current": current, "ok": True}
    scans = [current]
    if args.baseline_db:
        baseline = scan(args.baseline_db, classify)
        scans.append(baseline)
        report["baseline"] = baseline
        shift = None
        if current["usable"] and baseline["usable"]:
            shift = 100 * (Fraction(current["background"], current["usable"]) -
                           Fraction(baseline["background"], baseline["usable"]))
        report["shift_points"] = None if shift is None else round(float(shift), 6)
        if args.max_shift_points is not None:
            report["max_shift_points"] = args.max_shift_points
            report["within_limit"] = shift is not None and abs(shift) <= Fraction(args.max_shift_points)
            report["ok"] = report["within_limit"]
    if args.min_usable is not None:
        report["min_usable"] = args.min_usable
        report["minimum_met"] = all(row["usable"] >= args.min_usable for row in scans)
        report["ok"] = report["ok"] and report["minimum_met"]
    return report


def print_report(report):
    detailed = "baseline" in report or "min_usable" in report
    for name, title in (("current", "YOUR TRANSCRIPT"), ("baseline", "BASELINE")):
        if name not in report:
            continue
        row = report[name]
        n, ind = row["usable"], row["background"]
        denominator = n or 1
        print("\n=== %s: n=%d ===" % (title, n))
        print("  -> background (independent): %d (%.1f%%)" % (ind, 100 * ind / denominator))
        print("  -> stay queued (dependent) : %d (%.1f%%)" % (n - ind, 100 * (n - ind) / denominator))
        if detailed:
            print("  user_rows={user_rows} usable={usable} blank={blank} nontext={nontext}".format(**row))
    if "shift_points" in report:
        value = report["shift_points"]
        print("  shift_points=" + ("unknown" if value is None else str(value)))
    if "within_limit" in report:
        print("  max_shift_points={max_shift_points} within_limit={within_limit}".format(**report))
    if "minimum_met" in report:
        print("  min_usable={min_usable} minimum_met={minimum_met}".format(**report))
    print("  (counts only; no message content is printed or stored)")
