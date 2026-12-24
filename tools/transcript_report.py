"""Aggregate-only busy-routing statistics over local SQLite transcripts."""
import argparse
import json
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


_FIELDS = ("user_rows", "usable", "blank", "nontext", "background", "queued")


def _read_sites(inputs):
    sites, failed, seen = {}, [], set()
    for label, filename in inputs:
        if not label.strip() or label in sites:
            raise ValueError("expected unique, nonblank site labels per snapshot")
        path = Path(filename)
        stat = path.stat()
        identity = stat.st_dev, stat.st_ino
        if identity in seen:
            raise ValueError("repeated file in one snapshot")
        seen.add(identity)
        report = json.loads(path.read_text(encoding="utf-8"))
        row = report.get("current") if isinstance(report, dict) else None
        if (not isinstance(row, dict) or type(report.get("ok")) is not bool
                or any(type(row.get(k)) is not int or row[k] < 0 for k in _FIELDS)
                or row["queued"] + row["background"] != row["usable"]
                or row["usable"] + row["blank"] + row["nontext"] != row["user_rows"]):
            raise ValueError("inconsistent saved scan")
        sites[label] = {k: row[k] for k in _FIELDS}
        if not report["ok"]:
            failed.append(label)
    return sites, sorted(failed)


def _pool(sites):
    totals = {k: sum(row[k] for row in sites.values()) for k in _FIELDS}
    totals["sites"] = len(sites)
    totals["background_percent"] = (
        round(float(Fraction(100 * totals["background"], totals["usable"])), 6)
        if totals["usable"] else None
    )
    return totals


def _standardized_queue(previous, current):
    """Compare queue rates using each site's prior usable volume as its weight."""
    weights = {k: row["usable"] for k, row in previous.items() if row["usable"]}
    count = sum(weights.values())
    unavailable = sorted(k for k in weights if k not in current or not current[k]["usable"])
    before = Fraction(100 * sum(row["queued"] for row in previous.values()), count) if count else None
    result = {"prior_usable": count, "unavailable": unavailable,
              "prior_percent": None if before is None else round(float(before), 6),
              "current_percent": None, "shift_points": None}
    if count and not unavailable:
        after = sum(Fraction(100 * n * current[k]["queued"], count * current[k]["usable"])
                    for k, n in weights.items())
        result.update(current_percent=round(float(after), 6), shift_points=round(float(after - before), 6))
    return result


def _matched_queue(previous, current):
    """Use each snapshot's own volumes over the same set of usable sites."""
    shared = previous.keys() & current.keys()
    labels = sorted(k for k in shared if previous[k]["usable"] and current[k]["usable"])
    result = {"included": labels, "excluded": sorted((previous.keys() | current.keys()) - set(labels))}
    rates = []
    for period, snapshot in (("prior", previous), ("current", current)):
        usable = sum(snapshot[k]["usable"] for k in labels)
        queued = sum(snapshot[k]["queued"] for k in labels)
        if usable:
            rates.append(Fraction(100 * queued, usable))
        result[period] = {"usable": usable, "queued": queued,
                          "percent": round(float(rates[-1]), 6) if usable else None}
    result.update(shift_points=None, rate_effect_points=None, mix_effect_points=None, direction_reversed=None)
    if labels:
        # Change site rates first, then change shares of matched traffic.
        fixed = sum(Fraction(100 * previous[k]["usable"] * current[k]["queued"],
                             result["prior"]["usable"] * current[k]["usable"]) for k in labels)
        observed = rates[1] - rates[0]
        rate_effect = fixed - rates[0]
        result.update(shift_points=round(float(observed), 6),
                      rate_effect_points=round(float(rate_effect), 6),
                      mix_effect_points=round(float(rates[1] - fixed), 6),
                      direction_reversed=observed * rate_effect < 0)
    return result


def _site_coverage(sites, minimum, labels=None):
    threshold = Fraction(minimum)
    result = {"minimum_percent": minimum, "usable_percent": {}, "below": [], "unavailable": []}
    for key in sorted(sites if labels is None else labels):
        row = sites.get(key)
        if row is None or not row["user_rows"]:
            result["usable_percent"][key] = None
            result["unavailable"].append(key)
            continue
        share = Fraction(100 * row["usable"], row["user_rows"])
        result["usable_percent"][key] = round(float(share), 6)
        if share < threshold:
            result["below"].append(key)
    return result


def _queue_change(previous, current):
    """Split the change in queued counts at prior volume, then at current rate."""
    rows = {}
    rate_total = volume_total = Fraction(0)
    unmatched = 0
    for label in sorted(previous.keys() | current.keys()):
        old, new = previous.get(label), current.get(label)
        delta = (new["queued"] if new else 0) - (old["queued"] if old else 0)
        if not old or not new or not old["usable"] or not new["usable"]:
            status = "added" if not old else "removed" if not new else "no-rate"
            rows[label] = {"status": status, "queued_change": delta,
                           "rate_effect": None, "volume_effect": None}
            unmatched += delta
            continue
        at_prior_volume = Fraction(new["queued"] * old["usable"], new["usable"])
        rate = at_prior_volume - old["queued"]
        volume = new["queued"] - at_prior_volume
        rate_total += rate
        volume_total += volume
        rows[label] = {"status": "paired", "queued_change": delta,
                       "rate_effect": round(float(rate), 6), "volume_effect": round(float(volume), 6)}
    return {"sites": rows, "queued_change": sum(row["queued_change"] for row in rows.values()),
            "rate_effect": round(float(rate_total), 6), "volume_effect": round(float(volume_total), 6),
            "unpaired_change": unmatched}


def _queue_ceiling(row, limit):
    """Bound queued share when every excluded user row has unknown disposition."""
    result = {"limit_percent": limit, "lower_percent": None, "upper_percent": None, "decision": "unknown",
              "background_needed_to_meet": None, "queued_needed_to_exceed": None}
    if row["user_rows"]:
        excluded = row["user_rows"] - row["usable"]
        low = Fraction(100 * row["queued"], row["user_rows"])
        high = Fraction(100 * (row["queued"] + excluded), row["user_rows"])
        bound = Fraction(limit)
        decision = "met" if high <= bound else "exceeded" if low > bound else "indeterminate"
        # Each newly classified row tightens exactly one end of the interval.
        allowed = bound * row["user_rows"] // 100
        background = max(0, row["queued"] + excluded - allowed)
        queued = max(0, allowed + 1 - row["queued"])
        result.update(lower_percent=round(float(low), 6), upper_percent=round(float(high), 6),
                      decision=decision,
                      background_needed_to_meet=background if background <= excluded else None,
                      queued_needed_to_exceed=queued if queued <= excluded else None)
    return result


def _queue_increase(previous, current, limit):
    """Bound the pooled change when excluded rows in either snapshot could have queued."""
    result = dict(limit_points=limit, lower_points=None, upper_points=None, decision="unknown")
    if not previous["user_rows"] or not current["user_rows"]:
        return result

    def bounds(row):
        n = row["user_rows"]
        return Fraction(100 * row["queued"], n), Fraction(100 * (n - row["background"]), n)

    prior_low, prior_high = bounds(previous)
    current_low, current_high = bounds(current)
    lower, upper = current_low - prior_high, current_high - prior_low
    cap = Fraction(limit)
    result.update(lower_points=round(float(lower), 6), upper_points=round(float(upper), 6),
                  decision="met" if upper <= cap else "exceeded" if lower > cap else "indeterminate")
    return result


def fleet_report(current, prior, *, standardize_queue=False, queue_ceiling=None,
                 site_queue_ceiling=None, explain_queue_change=False, rename_sites=(),
                 max_site_increase=None, matched_queue=False, min_site_coverage=None,
                 min_paired_coverage=None, min_site_usable=None, max_queue_increase=None):
    sites, failed = _read_sites(current)
    errors = {"current": failed} if failed else {}
    report = {"current": _pool(sites), "sites": sites, "failed_reports": errors}
    if explain_queue_change and not prior:
        raise ValueError("queue change requires a prior snapshot")
    if (rename_sites or matched_queue or max_site_increase is not None or min_paired_coverage is not None) and not prior:
        raise ValueError("site comparisons require a prior snapshot")
    if prior:
        previous, failed = _read_sites(prior)
        if rename_sites:
            moves = {}
            destinations = set()
            for old, new in rename_sites:
                if (old not in previous or old in sites or new not in sites or new in previous
                        or old in moves or new in destinations):
                    raise ValueError("each rename must pair a distinct removed site with a distinct new site")
                moves[old] = new
                destinations.add(new)
            report["renamed_sites"] = moves
            previous = {moves.get(label, label): row for label, row in previous.items()}
            failed = sorted(moves.get(label, label) for label in failed)
        if failed:
            errors["prior"] = failed
        if explain_queue_change:
            report["queue_change"] = _queue_change(previous, sites)
        changes = {}
        shift = {}
        exceeded = []
        limit = Fraction(max_site_increase) if max_site_increase is not None else None
        for label in sorted(sites.keys() & previous.keys()):
            a, b = previous[label], sites[label]
            changes[label] = b["queued"] - a["queued"]
            shift[label] = None
            if a["usable"] and b["usable"]:
                delta = Fraction(b["queued"], b["usable"]) - Fraction(a["queued"], a["usable"])
                shift[label] = round(float(100 * delta), 6)
                if limit is not None and 100 * delta > limit:
                    exceeded.append(label)
        report.update(prior=_pool(previous), prior_sites=previous, queue_changes=changes,
                      queue_shift_points=shift, increased=[k for k in changes if changes[k] > 0],
                      added=sorted(sites.keys() - previous.keys()),
                      removed=sorted(previous.keys() - sites.keys()))
    report["ok"] = not errors
    if min_site_usable is not None:
        if type(min_site_usable) is not int or min_site_usable < 1:
            raise ValueError("a positive number of usable messages is required")
        snapshots = {"current": sites}
        if prior:
            snapshots["prior"] = previous
        deficits = {
            side: {key: min_site_usable - row["usable"] for key, row in rows.items()
                   if row["usable"] < min_site_usable}
            for side, rows in snapshots.items()
        }
        report.update(min_site_usable=min_site_usable, sample_shortfalls=deficits)
        report["ok"] = report["ok"] and not any(deficits.values())
    if max_queue_increase is not None:
        if not prior:
            raise ValueError("queue increase requires a prior snapshot")
        increase = _queue_increase(report["prior"], report["current"], max_queue_increase)
        report["queue_increase"] = increase
        report["ok"] = report["ok"] and increase["decision"] == "met"
    if matched_queue:
        paired = _matched_queue(previous, sites)
        report["matched_queue"] = paired
        report["ok"] = report["ok"] and bool(paired["included"])
    if min_site_coverage is not None:
        coverage = _site_coverage(sites, min_site_coverage)
        report["site_coverage"] = coverage
        report["ok"] = report["ok"] and not coverage["below"] and not coverage["unavailable"]
    if min_paired_coverage is not None:
        # Use the union after renames so missing and empty sides are visible.
        labels = previous.keys() | sites.keys()
        paired = {"prior": _site_coverage(previous, min_paired_coverage, labels),
                  "current": _site_coverage(sites, min_paired_coverage, labels)}
        report["paired_coverage"] = paired
        report["ok"] = report["ok"] and all(not side["below"] and not side["unavailable"]
                                             for side in paired.values())
    if max_site_increase is not None:
        unavailable = sorted(k for k in previous.keys() | sites.keys() if shift.get(k) is None)
        report["site_increase"] = {"limit_points": max_site_increase, "exceeded": exceeded,
                                   "unavailable": unavailable}
        report["ok"] = report["ok"] and not exceeded and not unavailable
    if standardize_queue:
        if not prior:
            raise ValueError("standardization requires a prior snapshot")
        comparison = _standardized_queue(previous, sites)
        report["standardized_queue"] = comparison
        report["ok"] = report["ok"] and comparison["current_percent"] is not None
    if queue_ceiling is not None:
        bounds = _queue_ceiling(report["current"], queue_ceiling)
        report["queue_ceiling"] = bounds
        report["ok"] = report["ok"] and bounds["decision"] == "met"
    if site_queue_ceiling is not None:
        by_site = {key: _queue_ceiling(row, site_queue_ceiling) for key, row in sites.items()}
        report["site_queue_ceilings"] = by_site
        report["ok"] = report["ok"] and all(row["decision"] == "met" for row in by_site.values())
    return report


def main():
    parser = argparse.ArgumentParser(description="Pool disjoint saved transcript scans by site")
    parser.add_argument("--site", action="append", nargs=2, required=True, metavar=("LABEL", "REPORT"))
    parser.add_argument("--prior", action="append", nargs=2, metavar=("LABEL", "REPORT"))
    parser.add_argument("--rename-site", action="append", nargs=2, default=[], metavar=("OLD", "NEW"),
                        help="pair a removed and an added label before comparing saved reports")
    parser.add_argument("--max-site-increase", type=_limit, metavar="POINTS",
                        help="limit queue share growth at every site and require complete pairs")
    parser.add_argument("--standardize-queue", action="store_true",
                        help="compare queued share at the prior mix of usable site volumes")
    parser.add_argument("--matched-queue", action="store_true",
                        help="compare pooled queue shares for sites usable in both snapshots")
    parser.add_argument("--min-site-usable", type=int, metavar="N",
                        help="require N usable messages at each reported site in each snapshot")
    parser.add_argument("--max-queue-increase", type=_limit, metavar="POINTS",
                        help="bound pooled queue growth including excluded rows in both snapshots")
    parser.add_argument("--min-site-coverage", type=_limit, metavar="PERCENT",
                        help="require this fraction of user rows to be usable at every current site")
    parser.add_argument("--min-paired-coverage", type=_limit, metavar="PERCENT",
                        help="require this usable percentage at every site in both snapshots")
    parser.add_argument("--queue-ceiling", type=_limit, metavar="PERCENT",
                        help="require queue share within the limit even if all excluded user rows queued")
    parser.add_argument("--explain-queue-change", action="store_true",
                        help="split queued count changes into rate, volume and unpaired changes")
    parser.add_argument("--site-queue-ceiling", type=_limit, metavar="PERCENT",
                        help="require each current site to meet the queue ceiling independently")
    args = parser.parse_args()
    if args.min_site_usable is not None and args.min_site_usable < 1:
        parser.error("--min-site-usable must be positive")
    if args.max_queue_increase is not None and not args.prior:
        parser.error("--max-queue-increase requires --prior")
    if (args.rename_site or args.max_site_increase is not None) and not args.prior:
        parser.error("--rename-site and --max-site-increase require --prior")
    if args.explain_queue_change and not args.prior:
        parser.error("--explain-queue-change requires --prior")
    if args.min_paired_coverage is not None and not args.prior:
        parser.error("--min-paired-coverage requires --prior")
    if args.matched_queue and not args.prior:
        parser.error("--matched-queue requires --prior")
    if args.standardize_queue and not args.prior:
        parser.error("--standardize-queue requires --prior")
    try:
        result = fleet_report(args.site, args.prior, standardize_queue=args.standardize_queue,
                              queue_ceiling=args.queue_ceiling, site_queue_ceiling=args.site_queue_ceiling,
                              explain_queue_change=args.explain_queue_change, rename_sites=args.rename_site,
                              max_site_increase=args.max_site_increase, matched_queue=args.matched_queue,
                              min_site_coverage=args.min_site_coverage,
                              min_paired_coverage=args.min_paired_coverage, min_site_usable=args.min_site_usable,
                              max_queue_increase=args.max_queue_increase)
    except (ValueError, OSError, RecursionError):
        parser.error("expected consistent scan JSON, distinct labels and files per snapshot, "
                     "and one-to-one renames from removed to added labels")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
