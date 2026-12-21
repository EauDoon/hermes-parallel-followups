#!/usr/bin/env python3
"""Compare selected local Hermes checkouts. Never installs patches or contacts gateways."""
import argparse
import collections
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import sys

from inspect_gateway import TARGETS, inspect_target

FORMAT = "hermes.fleet-preflight/v1"
PROFILES = {"base": {"debounce": "UNPATCHED", "router": "UNPATCHED"},
            "fifo": {"debounce": "CURRENT", "router": "UNPATCHED"},
            "parallel": {"debounce": "CURRENT", "router": "CURRENT"}}
STATES = {"CURRENT", "PREVIOUS", "UNPATCHED", "MALFORMED", "UNRECOGNIZED", "EDITED"}
SLOTS = ("backup_slots", "upgrade_slots", "reverse_slots")


def summarize(report):
    fields = dict(line.split(": ", 1) for line in report["details"] if ": " in line)
    state = report["result"].removeprefix("STATUS ")
    ok = report["exit_code"] == 0 and report["result"].startswith("STATUS ") and state in STATES
    digest = fields.get("target_sha256", "")
    slots = {}
    for family in SLOTS:
        value = fields.get(family, "")
        if re.fullmatch(r"[0-8]/8", value):
            slots[family] = 8 - int(value[0])
    source = fields.get("source", "")
    verdict = ("matched" if source.startswith("matches pinned revision ") else
               "different" if source.startswith("differs from pinned revision ") else "unknown")
    complete = ok and bool(re.fullmatch("[a-f0-9]{64}", digest)) and len(slots) == 3
    return {"state": state if complete else "UNAVAILABLE", "source": verdict if complete else "unknown",
            "sha256": digest if complete else None, "free_slots": slots if complete else {}}


def inspect_sites(sites, selected, timeout, jobs):
    """Inspect each offline target once. Report order is independent of completion order."""
    requests = [(label, target) for label in sorted(sites) for target in selected]

    def inspect(request):
        label, target = request
        return (label, target[0]), summarize(inspect_target(sites[label], *target, timeout=timeout))

    if jobs == 1:
        return dict(map(inspect, requests))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return dict(pool.map(inspect, requests))


def jsonl_report(data):
    lines = data.splitlines()
    # A complete export contains one line per target and a final summary.
    if not 2 <= len(lines) <= 49:
        raise ValueError("incomplete fleet JSONL report")
    targets = []
    for line in lines[:-1]:
        record = json.loads(line)
        if not isinstance(record, dict) or record.get("format") != FORMAT or set(record) != {"format", "target"}:
            raise ValueError("invalid fleet JSONL target record")
        targets.append(record["target"])
    footer = json.loads(lines[-1])
    if not isinstance(footer, dict) or footer.get("format") != FORMAT or set(footer) != {"format", "summary"}:
        raise ValueError("missing fleet JSONL summary")
    return {"format": FORMAT, "targets": targets, "summary": footer["summary"]}


def check_target_count(summary, count):
    if not isinstance(summary, dict) or type(summary.get("targets")) is not int or summary["targets"] != count:
        raise ValueError("fleet target count does not match summary")


def read_baseline(path):
    with path.open("rb") as stream:
        data = stream.read(262145)
    if len(data) > 262144:
        raise ValueError("baseline too large")
    try:
        report = json.loads(data)
    except json.JSONDecodeError:
        report = jsonl_report(data)
    if not isinstance(report, dict) or report.get("format") != FORMAT or not isinstance(report.get("targets"), list):
        raise ValueError("not a fleet report")
    targets = report["targets"]
    if "summary" in report:
        check_target_count(report["summary"], len(targets))
    rows = {}
    for row in targets:
        if not isinstance(row, dict) or not isinstance(row.get("label"), str) or row.get("patch") not in ("debounce", "router"):
            raise ValueError("invalid baseline target")
        key = row["label"], row["patch"]
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", key[0]) or key in rows or len(rows) >= 48:
            raise ValueError("invalid or repeated baseline target")
        if (row.get("state") not in STATES | {"UNAVAILABLE"} or row.get("source") not in {"matched","different","unknown"}
                or not isinstance(row.get("free_slots"), dict)
                or (row["state"] != "UNAVAILABLE" and not re.fullmatch(r"[a-f0-9]{64}", row.get("sha256") or ""))):
            raise ValueError("invalid baseline fields")
        if row["state"] == "UNAVAILABLE":
            if "sha256" not in row or row["sha256"] is not None or row["free_slots"]:
                raise ValueError("invalid unavailable target")
        elif set(row["free_slots"]) != set(SLOTS) or not all(type(v) is int and 0 <= v <= 8 for v in row["free_slots"].values()):
            raise ValueError("invalid baseline slots")
        rows[key] = row
    return rows, report.get("summary")


def saved_requirements(rows, summary):
    """Recover declared checks only. The current inspection supplies every verdict."""
    if summary is None:
        raise ValueError("a complete report with a summary is required")
    profiles = {}
    if any("expected_profile" in row or "expected_state" in row for row in rows.values()):
        for (label, patch), row in rows.items():
            profile = row.get("expected_profile")
            if (not isinstance(profile, str) or profile not in PROFILES
                    or row.get("expected_state") != PROFILES[profile][patch]):
                raise ValueError(f"missing or inconsistent profile for {label}/{patch}")
            if profiles.setdefault(label, profile) != profile:
                raise ValueError(f"conflicting profiles for {label}")
    pinned, minimum = False, 0
    if "inspection_requirements" in summary:
        limits = summary["inspection_requirements"]
        if not isinstance(limits, dict) or set(limits) != {"require_pinned", "min_free_slots"}:
            raise ValueError("incomplete inspection requirements")
        pinned, minimum = limits["require_pinned"], limits["min_free_slots"]
        if type(pinned) is not bool or type(minimum) is not int or minimum not in range(9):
            raise ValueError("invalid pin or free slot requirement")
    if not (profiles or pinned or minimum):
        raise ValueError("the baseline records no inspection requirements")
    return profiles, pinned, minimum


def combine_requirements(parts):
    """Keep site profiles and require one representable fleet-wide policy."""
    profiles = {}
    policy = None
    for rows, summary in parts:
        local, pinned, minimum = saved_requirements(rows, summary)
        current = (bool(local), pinned, minimum)
        if policy is not None and current != policy:
            raise ValueError("reports disagree on profile coverage, source pin or minimum free slots")
        if any(profiles.get(label, profile) != profile for label, profile in local.items()):
            raise ValueError("patch reports disagree on the profile for a shared label")
        profiles.update(local)
        policy = current
    return profiles, pinned, minimum


def requirement_changes(baseline, current):
    """Compare saved policies separately from observations checked under the baseline."""
    old, old_pin, old_min = baseline
    new, new_pin, new_min = current
    changes = {}
    if old_pin != new_pin:
        changes["require_pinned"] = {"before": old_pin, "after": new_pin}
    if old_min != new_min:
        changes["min_free_slots"] = {"before": old_min, "after": new_min}
    profiles = {label: {"before": old.get(label), "after": new.get(label)}
                for label in sorted(old.keys() | new.keys()) if old.get(label) != new.get(label)}
    if profiles:
        changes["profiles"] = profiles
    return changes


def profile_fit(rows):
    """Show patch differences for each profile, retaining all ties."""
    pairs = {}
    for row in rows:
        pairs.setdefault(row["label"], {})[row["patch"]] = row["state"]
    result = {}
    for label, states in pairs.items():
        if "UNAVAILABLE" in states.values():
            result[label] = None
            continue
        differences = {name: [patch for patch, state in profile.items() if states[patch] != state]
                       for name, profile in PROFILES.items()}
        minimum = min(map(len, differences.values()))
        result[label] = {"differences": differences,
                         "closest": [name for name, diff in differences.items() if len(diff) == minimum]}
    return result


def map_labels(baseline, sites, specs):
    """Only pair an absent old label with a genuinely new one."""
    previous = {label for label, _ in baseline}
    mapping = {}
    for spec in specs:
        old, _, new = spec.partition("=")
        if (old not in previous or old in sites or new not in sites or new in previous
                or old in mapping or new in mapping.values()):
            raise ValueError("each --rename-site must pair one removed label with one added label")
        mapping[old] = new
    remapped = {(mapping.get(label, label), patch): row for (label, patch), row in baseline.items()}
    return remapped, dict(sorted(mapping.items()))


def inspection_reasons(row, patch, profile, pinned, minimum):
    """Recompute persistent failures from observations, excluding comparison-only drift."""
    reasons = []
    if row["state"] == "UNAVAILABLE":
        reasons.append("inspection-unavailable")
    if profile and row["state"] != PROFILES[profile][patch]:
        reasons.append("profile-mismatch")
    if pinned and row["source"] != "matched":
        reasons.append("source-not-pinned")
    if any(n < minimum for n in row["free_slots"].values()):
        reasons.append("recovery-capacity")
    return reasons


def inspection_change(prior, reasons, patch, profile, pinned, minimum):
    """Apply today's inspection rules on both sides before adding any drift gate."""
    if prior is None:
        return None
    before = inspection_reasons(prior, patch, profile, pinned, minimum)
    if before:
        status = "still-blocked" if reasons else "cleared"
    else:
        status = "newly-blocked" if reasons else "still-clear"
    return {"status": status, "introduced": [r for r in reasons if r not in before],
            "resolved": [r for r in before if r not in reasons]}


def checkpoint_history(baseline, paths, current, profiles, default, pinned, minimum, *, failures=None):
    """Use the active inspection rules for every ordered observation."""
    def reasons(key, row):
        label, patch = key
        return inspection_reasons(row, patch, profiles.get(label, default), pinned, minimum)

    events, changes, gaps = [], [], []
    previous = None
    series = [baseline]
    for path in paths:
        rows, footer = read_baseline(path)
        if not footer or footer.get("omitted_targets") or rows.keys() != baseline.keys():
            raise ValueError("expected the complete baseline targets at each checkpoint")
        series.append(rows)
    series.append(current)
    for step, snapshot in enumerate(series):
        for key in sorted(baseline):
            row = snapshot[key]
            ident = dict(step=step, label=key[0], patch=key[1])
            if row["state"] == "UNAVAILABLE":
                gaps.append(ident)
            new = reasons(key, row)
            if failures is not None and new:
                failures.append(dict(ident, reasons=new))
            if previous is None:
                continue
            prior = previous[key]
            old = reasons(key, prior)
            if old != new:
                events.append(dict(ident, introduced=[r for r in new if r not in old],
                                   resolved=[r for r in old if r not in new]))
            if row["sha256"] and prior["sha256"] and row["sha256"] != prior["sha256"]:
                original = baseline[key]["sha256"]
                changes.append(dict(ident, returned_to_baseline=None if not original else original == row["sha256"]))
        previous = snapshot
    return dict(steps=len(series), inspection_events=events, digest_events=changes, gaps=gaps)


def capacity_plan(rows, minimum):
    """Keep deficits local to each target. Missing inspections have no numeric estimate."""
    totals = dict.fromkeys(SLOTS, 0)
    unknown = 0
    for row in rows:
        if not row["free_slots"]:
            unknown += 1
            row["slot_shortfall"] = None
            continue
        shortfall = {k: max(0, minimum - row["free_slots"][k]) for k in SLOTS}
        row["slot_shortfall"] = shortfall
        for family, count in shortfall.items():
            totals[family] += count
    return {"known_shortfall": totals, "unknown_targets": unknown,
            "total_shortfall": None if unknown else sum(totals.values())}


def recovery_order(rows):
    """Rank capacity-only repairs by the local slots needed to clear both patches."""
    groups = collections.defaultdict(list)
    for row in rows:
        groups[row["label"]].append(row)
    ranked = []
    for label, pair in groups.items():
        reasons = {reason for row in pair for reason in row["reasons"]}
        if reasons == {"recovery-capacity"}:
            slots = sum(sum(row["slot_shortfall"].values()) for row in pair)
            ranked.append({"label": label, "slots": slots})
    return sorted(ranked, key=lambda item: (item["slots"], item["label"]))


def site_summary(rows, pinned, minimum):
    """Group paired inspections under one set of requirements, excluding drift."""
    by_site = collections.defaultdict(list)
    for row in rows:
        by_site[row["label"]].append(row)
    result = {"clear": [], "blocked": [], "unknown": []}
    for label, pair in sorted(by_site.items()):
        if any(row["state"] == "UNAVAILABLE" for row in pair):
            status = "unknown"
        elif any(inspection_reasons(row, row["patch"], row.get("expected_profile"), pinned, minimum)
                 for row in pair):
            status = "blocked"
        else:
            status = "clear"
        result[status].append(label)
    return result


def reserve_sensitivity(rows, pinned):
    """Keep non-capacity checks fixed and leave the active report untouched."""
    options = []
    for minimum in range(9):
        sites = site_summary(rows, pinned, minimum)
        plan = capacity_plan([dict(row) for row in rows], minimum)
        options.append({"minimum": minimum, "clear": sites["clear"],
                        "total_shortfall": plan["total_shortfall"]})
    return options


def planning_columns(row):
    if "slot_shortfall" in row:
        slots = row["slot_shortfall"]
        yield "shortfall=" + ("unknown" if slots is None else ",".join(f"{k}:{v}" for k, v in slots.items()))
    if "inspection_change" in row:
        change = row["inspection_change"]
        yield "inspection=" + (change["status"] if change else "no-prior")
        if change:
            for key in ("introduced", "resolved"):
                if change[key]:
                    yield key + "=" + ",".join(change[key])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("checkouts", nargs="*", metavar="LABEL=PATH")
    p.add_argument("--require-continuity", action="store_true",
                   help="require every recorded inspection to clear the active checks, including checkpoints")
    p.add_argument("--checkpoint", type=Path, action="append", default=[],
                   help="include an ordered saved capture between the baseline and current report (up to four)")
    p.add_argument("--current-report", type=Path, action="append",
                   help="read a saved JSON or JSONL inspection; repeat for disjoint sites")
    p.add_argument("--check-requirements", action="store_true",
                   help="fail on changed requirements in saved reports while applying the baseline checks")
    p.add_argument("--profile-fit", action="store_true",
                   help="show the nearest profiles by patch state without changing the active checks")
    p.add_argument("--extract-patch", action="store_true",
                   help="assemble one selected patch from complete two-patch reports")
    p.add_argument("--retire-site", action="append", default=[], metavar="LABEL",
                   help="declare every removal during membership comparison with reused checks")
    p.add_argument("--join-patches", action="store_true",
                   help="join complementary router-only and debounce-only saved captures by site")
    p.add_argument("--refresh-targets", action="store_true",
                   help="replace only supplied site/patch observations in a complete saved two-patch baseline")
    p.add_argument("--require-refreshed", action="append", default=[], metavar="LABEL/PATCH",
                   help="fail a refresh if this observation is carried from the baseline, repeat as needed")
    p.add_argument("--refresh-sites", action="store_true",
                   help="replace complete sites from saved captures and carry the rest of the baseline forward")
    p.add_argument("--onboard-site", action="append", default=[], metavar="LABEL=PROFILE",
                   help="admit one new site during membership comparison with reused profiles")
    p.add_argument("--retry-blocked", action="store_true",
                   help="inspect only sites failing saved requirements, using the full checkout list")
    p.add_argument("--assemble", action="store_true",
                   help="build a first fleet report from saved observations")
    p.add_argument("--patch", choices=("both","debounce","router"), default="both")
    p.add_argument("--expect", choices=PROFILES)
    p.add_argument("--expect-site", action="append", default=[], metavar="LABEL=PROFILE",
                   help="set one checkout's expected profile (base, fifo, parallel); repeat for a mixed fleet")
    p.add_argument("--require-pinned", action="store_true")
    p.add_argument("--min-free-slots", type=int, choices=range(9))
    p.add_argument("--baseline", type=Path, help="previous JSON or JSONL report, same labels and selection")
    p.add_argument("--reuse-requirements", action="store_true",
                   help="reapply requirements from the baseline or compatible captures during assembly")
    p.add_argument("--rename-site", action="append", default=[], metavar="OLD=NEW",
                   help="match a removed baseline label to its new checkout label, repeat for distinct pairs")
    p.add_argument("--baseline-subset", action="store_true",
                   help="recheck only specified labels and patches from a complete saved fleet")
    p.add_argument("--compare-membership", action="store_true",
                   help="compare a changed set of checkout labels against a baseline with the same patch selection")
    p.add_argument("--site-summary", action="store_true",
                   help="group saved pairs by site under the active inspection checks")
    p.add_argument("--reserve-sensitivity", action="store_true",
                   help="compare site coverage and shortfalls at saved reserve levels 0 through 8")
    p.add_argument("--expect-label", action="append", default=[], metavar="LABEL",
                   help="repeat to check the exact set of sites in a saved assembly")
    p.add_argument("--recovery-order", action="store_true",
                   help="order sites blocked only by capacity by the total slots needed")
    p.add_argument("--capacity-plan", action="store_true",
                   help="calculate deficits against a positive explicit or reused free-slot minimum")
    p.add_argument("--inspection-changes", action="store_true",
                   help="compare inspection failures to a baseline using the same requirements")
    p.add_argument("--fail-on-drift", action="store_true")
    p.add_argument("--jobs", type=int, choices=range(1, 5),
                   help="inspect up to this many checkout targets at once (default: 1)")
    p.add_argument("--timeout", type=int, choices=range(1,61), default=15, metavar="SECONDS")
    p.add_argument("--format", choices=("table","json","jsonl"), default="table")
    a = p.parse_args(argv)
    if a.expect_label and (not a.assemble or len(a.expect_label) > 24
                           or len(set(a.expect_label)) != len(a.expect_label)
                           or any(not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", name) for name in a.expect_label)):
        p.error("use --expect-label with --assemble and up to 24 distinct site labels")
    if a.recovery_order and (not a.capacity_plan or not a.current_report or a.patch != "both"):
        p.error("--recovery-order requires --capacity-plan and saved reports with both patches")
    if (a.site_summary or a.reserve_sensitivity) and (not a.current_report or a.patch != "both"):
        p.error("site planning requires --current-report and both patches")
    if a.require_continuity and not a.checkpoint:
        p.error("--require-continuity requires at least one --checkpoint")
    if a.checkpoint and (len(a.checkpoint) > 4 or not a.baseline or not a.current_report or a.baseline_subset
                         or a.compare_membership or a.rename_site or a.refresh_sites):
        p.error("use up to four checkpoints with a baseline and matching current reports")
    if a.profile_fit and a.patch != "both":
        p.error("--profile-fit requires both patches")
    if a.check_requirements and (not a.baseline or not a.current_report or not a.reuse_requirements
                                 or a.compare_membership or a.baseline_subset or a.refresh_sites or a.rename_site):
        p.error("--check-requirements requires --baseline, --current-report and --reuse-requirements "
                "for the same complete selection")
    if a.extract_patch and (not a.assemble or a.patch == "both" or a.join_patches):
        p.error("--extract-patch requires --assemble and a single --patch without --join-patches")
    if a.retire_site and (not a.compare_membership or not a.reuse_requirements or a.retry_blocked):
        p.error("--retire-site requires --compare-membership and --reuse-requirements without a retry")
    if a.join_patches and (not a.current_report or a.patch != "both"):
        p.error("--join-patches requires --current-report and both patches")
    if a.retry_blocked and (not a.checkouts or not a.baseline or not a.reuse_requirements
                            or a.baseline_subset or a.rename_site):
        p.error("--retry-blocked requires the full checkout list, --baseline and --reuse-requirements")
    if a.current_report and a.jobs is not None:
        p.error("--jobs applies only to checkout paths")
    if a.assemble and (not a.current_report or a.baseline):
        p.error("--assemble requires --current-report and excludes --baseline")
    if a.current_report is not None:
        if a.checkouts or not (a.baseline or a.assemble):
            p.error("--current-report requires --baseline or --assemble and excludes checkout paths")
    elif not a.checkouts:
        p.error("provide at least one LABEL=PATH or --current-report with --baseline or --assemble")
    if len(a.checkouts) > 24 or (a.fail_on_drift and not a.baseline):
        p.error("use at most 24 checkouts; --fail-on-drift requires --baseline")
    if a.baseline_subset and (not a.baseline or a.compare_membership):
        p.error("--baseline-subset requires --baseline and excludes --compare-membership")
    if a.compare_membership and not a.baseline:
        p.error("--compare-membership requires --baseline")
    if a.inspection_changes and not a.baseline:
        p.error("--inspection-changes requires --baseline")
    if a.rename_site and not a.baseline:
        p.error("--rename-site requires --baseline")
    if a.refresh_targets and (not a.current_report or not a.baseline or not a.reuse_requirements
                              or a.patch != "both" or a.refresh_sites or a.compare_membership or a.rename_site
                              or a.baseline_subset or a.join_patches or a.check_requirements or a.checkpoint):
        p.error("--refresh-targets requires saved corrections and a fixed two-patch baseline with --reuse-requirements")
    if a.require_refreshed and not (a.refresh_sites or a.refresh_targets):
        p.error("--require-refreshed needs --refresh-sites or --refresh-targets")
    if a.refresh_sites and (not a.current_report or not a.baseline or not a.reuse_requirements
                            or a.rename_site or a.compare_membership or a.baseline_subset):
        p.error("--refresh-sites requires saved captures and a fixed baseline with --reuse-requirements")
    if a.onboard_site and (not a.reuse_requirements or not a.compare_membership or a.retry_blocked):
        p.error("--onboard-site requires --reuse-requirements and --compare-membership without a retry")
    if a.reuse_requirements:
        if not (a.baseline or a.assemble):
            p.error("--reuse-requirements requires --baseline or --assemble")
        if a.compare_membership and not (a.onboard_site or a.retire_site):
            p.error("use --onboard-site for additions or --retire-site for removals with saved checks")
        if a.expect or a.expect_site or a.require_pinned or a.min_free_slots is not None:
            p.error("--reuse-requirements cannot be combined with explicit requirements")
    if a.min_free_slots is None:
        a.min_free_slots = 0
    sites = {}
    for spec in a.checkouts:
        label, eq, path = spec.partition("=")
        if not eq or not path or not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", label) or label in sites:
            p.error("expected unique LABEL=PATH (letters, digits, dot, dash or underscore)")
        sites[label] = Path(path)
    selected = [t for t in TARGETS if a.patch in ("both", t[0])]
    captured = None
    parts = []
    if a.current_report is not None:
        limit = 48 if a.join_patches or a.refresh_targets else 24
        if len(a.current_report) > limit:
            p.error(f"use at most {limit} current reports")
        captured = {}
        for path in a.current_report:
            try:
                part, footer = read_baseline(path)
            except (OSError, ValueError, TypeError, RecursionError):
                p.error("cannot read a valid current fleet report")
            labels = {label for label, _ in part}
            required = TARGETS if a.extract_patch else selected
            expected = {(label, target[0]) for label in labels for target in required}
            if a.extract_patch and part.keys() != expected:
                p.error("--extract-patch requires both patches at every site")
            if (a.refresh_targets or a.require_refreshed) and footer and (
                    "target_refresh" in footer or "carried_sites" in footer):
                p.error("use individual saved inspections as corrections, not a combined refresh")
            if a.refresh_targets:
                if not footer or not labels or len(labels | sites.keys()) > 24 or captured.keys() & part.keys():
                    p.error("provide disjoint site/patch corrections with summaries across at most 24 sites")
            elif a.join_patches:
                if footer is None or not labels or len({patch for _, patch in part}) != 1:
                    p.error("each joined report must cover exactly one patch")
                if captured.keys() & part.keys() or len(labels | sites.keys()) > 24:
                    p.error("use at most 24 sites with no duplicate patch observations")
            else:
                if footer is None or not labels or part.keys() != expected:
                    p.error("current report must be complete and match the requested patch selection")
                if labels & sites.keys() or len(sites) + len(labels) > 24:
                    p.error("current reports must cover at most 24 sites with no repeated labels")
            sites.update(dict.fromkeys(labels))
            captured.update(part)
            parts.append((part, footer))
        if a.join_patches and len(captured) != 2 * len(sites):
            p.error("each joined site requires both patch observations")
    site_profiles = {}
    for spec in a.expect_site:
        label, _, profile = spec.partition("=")
        if label not in sites or label in site_profiles or profile not in PROFILES:
            p.error("--expect-site requires a unique checkout label and a known profile")
        site_profiles[label] = profile
    if site_profiles and not a.expect and sites.keys() != site_profiles.keys():
        p.error("specify --expect-site for every checkout or use --expect as the default")
    try:
        baseline, summary = read_baseline(a.baseline) if a.baseline else (None, None)
    except (OSError, ValueError, TypeError, RecursionError):
        p.error("cannot read a valid fleet baseline")
    if a.assemble and a.reuse_requirements:
        try:
            site_profiles, a.require_pinned, a.min_free_slots = combine_requirements(parts)
        except ValueError as error:
            p.error(f"cannot combine saved requirements: {error}")
    membership = None
    if a.rename_site:
        try:
            baseline, renames = map_labels(baseline, sites, a.rename_site)
        except ValueError as error:
            p.error(str(error))
    if baseline is not None:
        previous = {label for label, _ in baseline}
        if a.refresh_sites or a.refresh_targets or a.onboard_site:
            if not summary or summary.get("omitted_targets"):
                p.error("use a complete fleet baseline with saved checks")
        if a.refresh_targets or a.require_refreshed:
            expected = {(label, target[0]) for label in previous for target in selected}
            if len(previous) > 24 or baseline.keys() != expected or not captured.keys() <= baseline.keys():
                p.error("corrections must match existing targets in the complete baseline")
            supplied = {f"{label}/{name}" for label, name in captured}
            all_targets = {f"{label}/{name}" for label, name in baseline}
            needed = set(a.require_refreshed)
            if len(needed) != len(a.require_refreshed) or not needed <= all_targets:
                p.error("require distinct known targets as LABEL/PATCH")
            refresh = {"updated": sorted(supplied), "carried": sorted(all_targets - supplied),
                       "required": sorted(needed), "missing": sorted(needed - supplied)}
        if a.refresh_targets:
            sites.update(dict.fromkeys(previous))
            captured = {**baseline, **captured}
        if a.refresh_sites:
            if not sites.keys() <= previous or len(previous) > 24:
                p.error("refresh only known sites in a fleet of up to 24 sites")
            refreshed = sorted(sites)
            carried = sorted(previous - sites.keys())
            sites.update(dict.fromkeys(carried))
            captured = {**baseline, **captured}
        if a.baseline_subset:
            patches = {patch for _, patch in baseline}
            if summary is None or len(previous) > 24 or len(baseline) != len(previous) * len(patches):
                p.error("--baseline-subset requires a complete report with the same patches for every label")
            if not sites.keys() <= previous or any(t[0] not in patches for t in selected):
                p.error("every selected label and patch must exist in the baseline")
        elif a.compare_membership:
            expected = {(label, target[0]) for label in previous for target in selected}
            if not 1 <= len(previous) <= 24 or baseline.keys() != expected:
                p.error("baseline must contain the same patch selection for every previous label")
            added = sorted(sites.keys() - previous)
            removed = sorted(previous - sites.keys())
            if a.retire_site:
                if sorted(a.retire_site) != removed:
                    p.error("declare each removed site exactly once with --retire-site")
                if added and not a.onboard_site:
                    p.error("provide --onboard-site for every added site")
            membership = {"added": added, "removed": removed, "common": sorted(previous & sites.keys()),
                          "drift_gate_failed": bool(a.fail_on_drift and (added or removed))}
        elif set(baseline) != {(label, t[0]) for label in sites for t in selected}:
            p.error("baseline labels and patch selection must match exactly")
        if a.reuse_requirements:
            try:
                site_profiles, a.require_pinned, a.min_free_slots = saved_requirements(baseline, summary)
            except ValueError as error:
                p.error(f"cannot reuse baseline requirements: {error}")
    if a.check_requirements:
        if summary.get("omitted_targets") or any(footer.get("omitted_targets") for _, footer in parts):
            p.error("--check-requirements needs complete reports without omitted targets")
        try:
            policy_changes = requirement_changes((site_profiles, a.require_pinned, a.min_free_slots),
                                                  combine_requirements(parts))
        except ValueError as error:
            p.error(f"cannot compare saved requirements: {error}")
    if a.capacity_plan and not a.min_free_slots:
        p.error("--capacity-plan requires a positive --min-free-slots or a saved minimum")
    if a.onboard_site:
        if not site_profiles:
            p.error("--onboard-site requires a baseline with saved profiles")
        admitted = {}
        for spec in a.onboard_site:
            label, _, profile = spec.partition("=")
            if label not in added or label in admitted or profile not in PROFILES:
                p.error("each --onboard-site must name a unique new site and known profile")
            admitted[label] = profile
        if set(admitted) != set(added):
            p.error("provide --onboard-site for every added site")
        site_profiles.update(admitted)
    if a.retry_blocked:
        if summary.get("omitted_targets"):
            p.error("retry from the full baseline, not a previous subset")
        blocked = {label for (label, patch), row in baseline.items()
                   if inspection_reasons(row, patch, site_profiles.get(label), a.require_pinned, a.min_free_slots)}
        if not blocked:
            p.error("no sites failed the saved inspection requirements")
        sites = {label: sites[label] for label in sorted(blocked)}
    observations = captured if captured is not None else inspect_sites(sites, selected, a.timeout, a.jobs or 1)
    rows = []
    for label in sorted(sites):
        for target in selected:
            name = target[0]
            # Compare observations only. Old gates and deltas belong to the previous comparison.
            saved = observations[label, name]
            row = {key: saved[key] for key in ("state", "source", "sha256", "free_slots")}
            profile = site_profiles.get(label, a.expect)
            reasons = inspection_reasons(row, name, profile, a.require_pinned, a.min_free_slots)
            prior = baseline.get((label, name)) if baseline is not None else None
            changed = [] if prior is None else [field for field in row if row[field] != prior[field]]
            if a.inspection_changes:
                row["inspection_change"] = inspection_change(prior, reasons, name, profile,
                                                             a.require_pinned, a.min_free_slots)
            if a.refresh_targets or a.require_refreshed:
                key = f"{label}/{name}"
                row["observation_origin"] = "current-report" if key in supplied else "baseline"
                if key in refresh["missing"]:
                    reasons.append("not-refreshed")
            if changed and a.fail_on_drift:
                reasons.append("baseline-drift")
            rows.append(dict(label=label, patch=name, **row, changed=changed, reasons=reasons))
            if "state" in changed:
                rows[-1]["state_change"] = {"before": prior["state"], "after": row["state"]}
            if "sha256" in changed and prior["sha256"] and row["sha256"]:
                rows[-1]["sha256_change"] = {"before": prior["sha256"], "after": row["sha256"]}
            if "free_slots" in changed and prior["free_slots"] and row["free_slots"]:
                rows[-1]["free_slot_changes"] = {
                    family: {"before": prior["free_slots"][family], "after": row["free_slots"][family]}
                    for family in SLOTS if prior["free_slots"][family] != row["free_slots"][family]
                }
            if profile:
                rows[-1].update(expected_profile=profile, expected_state=PROFILES[profile][name])
    baseline_summary = summary
    summary = {"targets": len(rows), "blocked": sum(bool(r["reasons"]) for r in rows),
               "changed": sum(bool(r["changed"]) for r in rows),
               "states": dict(sorted(collections.Counter(r["state"] for r in rows).items()))}
    if a.checkpoint:
        if not baseline_summary or baseline_summary.get("omitted_targets") or any(
                not footer or footer.get("omitted_targets") for _, footer in parts):
            p.error("checkpoint comparisons require complete reports")
        try:
            failures = [] if a.require_continuity else None
            summary["history"] = checkpoint_history(baseline, a.checkpoint, captured, site_profiles,
                                                    a.expect, a.require_pinned, a.min_free_slots, failures=failures)
            if failures is not None:
                summary["continuity_failures"] = failures
        except (OSError, ValueError, TypeError, RecursionError, KeyError):
            p.error("expected readable checkpoint reports with matching target sets and complete summaries")
    if a.check_requirements:
        summary["requirement_changes"] = policy_changes
    if a.expect_label:
        required = set(a.expect_label)
        summary["coverage"] = {"missing": sorted(required - sites.keys()),
                               "unexpected": sorted(sites.keys() - required)}
    if a.site_summary:
        summary["site_summary"] = site_summary(rows, a.require_pinned, a.min_free_slots)
        if baseline is not None:
            # Compare shared pairs only, using the same profiles and limits on both sides.
            prior_rows = [dict(baseline[row["label"], row["patch"]], expected_profile=row.get("expected_profile"))
                          for row in rows if (row["label"], row["patch"]) in baseline]
            earlier = site_summary(prior_rows, a.require_pinned, a.min_free_slots)
            before = {label: status for status, labels in earlier.items() for label in labels}
            after = {label: status for status, labels in summary["site_summary"].items() for label in labels}
            summary["site_transitions"] = [
                dict(label=label, before=before[label], after=after[label])
                for label in sorted(before) if before[label] != after[label]
            ]
    if a.reserve_sensitivity:
        summary["reserve_sensitivity"] = reserve_sensitivity(rows, a.require_pinned)
    if a.profile_fit:
        summary["profile_fit"] = profile_fit(rows)
    if a.capacity_plan:
        summary["capacity_plan"] = capacity_plan(rows, a.min_free_slots)
        if a.recovery_order:
            summary["recovery_order"] = recovery_order(rows)
    if a.inspection_changes:
        counts = collections.Counter(r["inspection_change"]["status"] for r in rows if r["inspection_change"])
        summary["inspection_changes"] = {status: counts[status] for status in
                                         ("newly-blocked", "cleared", "still-blocked", "still-clear")}
    if a.require_pinned or a.min_free_slots:
        summary["inspection_requirements"] = {"require_pinned": a.require_pinned, "min_free_slots": a.min_free_slots}
    if captured is not None:
        summary["inspection_source"] = "saved-report"
    if a.rename_site:
        summary["renamed_sites"] = renames
    if a.refresh_targets or a.require_refreshed:
        summary["target_refresh"] = refresh
    if a.refresh_sites:
        summary.update(refreshed_sites=refreshed, carried_sites=carried)
    if a.retry_blocked:
        summary["retried_sites"] = sorted(sites)
    if a.baseline_subset or a.retry_blocked:
        summary["omitted_targets"] = len(baseline) - len(rows)
    if a.extract_patch:
        summary.update(extracted_patch=a.patch, excluded_patch_targets=len(captured) - len(rows))
    if a.retire_site:
        summary["retired_sites"] = removed
    if membership is not None:
        summary["membership"] = membership
    if a.format == "json":
        print(json.dumps({"format": FORMAT, "summary": summary, "targets": rows}, indent=2))
    elif a.format == "jsonl":
        for row in rows:
            print(json.dumps({"format": FORMAT, "target": row}))
        print(json.dumps({"format": FORMAT, "summary": summary}))
    else:
        if captured is not None:
            print("inspection_source=saved-report")
        for r in rows:
            below = [f"{family}:{free}" for family, free in r["free_slots"].items() if free < a.min_free_slots]
            print(r["label"], r["patch"], r["state"], r["source"], "changes=" + (",".join(r["changed"]) or "none"),
                  "gate=" + (",".join(r["reasons"]) or "pass"),
                  *([f"state={r['state_change']['before']}->{r['state']}"] if "state_change" in r else []),
                  *([f"sha256={r['sha256_change']['before']}->{r['sha256_change']['after']}"] if "sha256_change" in r else []),
                  *(f"{family}={counts['before']}->{counts['after']}"
                    for family, counts in r.get("free_slot_changes", {}).items()),
                  *(["below_minimum=" + ",".join(below)] if below else []),
                  *planning_columns(r),
                  *([f"expected={r['expected_profile']}/{r['expected_state']}"] if 'expected_profile' in r else []))
        print("targets={targets} blocked={blocked} changed={changed}".format(**summary))
        if a.check_requirements:
            print("requirement_gate=" + ("failed" if policy_changes else "passed"))
            for field in ("require_pinned", "min_free_slots"):
                if field in policy_changes:
                    print(field + "={before}->{after}".format(**policy_changes[field]))
            for label, change in policy_changes.get("profiles", {}).items():
                print(f"site={label} profile={change['before']}->{change['after']}")
        if a.checkpoint:
            for category in ("inspection_events", "digest_events", "gaps"):
                for event in summary["history"][category]:
                    print(category, *(f"{key}={value}" for key, value in event.items()))
        if a.require_continuity:
            print("continuity=" + ("failed" if summary["continuity_failures"] else "passed"))
            for item in summary["continuity_failures"]:
                print("step={step} site={label} patch={patch}".format(**item), "reasons=" + ",".join(item["reasons"]))
        if a.expect_label:
            for group, labels in summary["coverage"].items():
                print(group + "_sites=" + (",".join(labels) or "(none)"))
        if a.recovery_order:
            print("recovery_order=" + (",".join(f"{item['label']}:{item['slots']}"
                                              for item in summary["recovery_order"]) or "(none)"))
        if a.site_summary:
            for status, labels in summary["site_summary"].items():
                print("site_summary", status + "=" + (",".join(labels) or "(none)"))
            for transition in summary.get("site_transitions", []):
                print("site={label} status={before}->{after}".format(**transition))
        if a.reserve_sensitivity:
            for option in summary["reserve_sensitivity"]:
                total = option["total_shortfall"]
                print("minimum=" + str(option["minimum"]), "clear=" + (",".join(option["clear"]) or "(none)"),
                      "total_shortfall=" + ("unknown" if total is None else str(total)))
        if a.profile_fit:
            for label, fit in summary["profile_fit"].items():
                if fit is None:
                    print(f"site={label} closest=unknown")
                else:
                    print(f"site={label} closest=" + ",".join(fit["closest"]),
                          *(name + "=" + (",".join(diff) or "(none)") for name, diff in fit["differences"].items()))
        if a.extract_patch:
            print("extracted_patch={extracted_patch} excluded_patch_targets={excluded_patch_targets}".format(**summary))
        if a.retire_site:
            print("retired_sites=" + ",".join(removed))
        if a.capacity_plan:
            plan = summary["capacity_plan"]
            total = plan["total_shortfall"]
            print("known_shortfall=" + ",".join(f"{k}:{v}" for k, v in plan["known_shortfall"].items()),
                  f"unknown_targets={plan['unknown_targets']}",
                  "total_shortfall=" + ("unknown" if total is None else str(total)))
        if a.inspection_changes:
            print("inspection_changes=" + ",".join(f"{k}:{v}" for k, v in summary["inspection_changes"].items()))
        if a.rename_site:
            for old, new in renames.items():
                print(f"renamed_site={old}->{new}")
        if "target_refresh" in summary:
            for group, keys in summary["target_refresh"].items():
                print(group + "_targets=" + (",".join(keys) or "(none)"))
        if a.refresh_sites:
            print("refreshed_sites=" + ",".join(refreshed))
            print("carried_sites=" + (",".join(carried) or "(none)"))
        if a.retry_blocked:
            print("retried_sites=" + ",".join(summary["retried_sites"]))
        if a.baseline_subset or a.retry_blocked:
            print("omitted_targets={omitted_targets}".format(**summary))
        if "inspection_requirements" in summary:
            print(f"require_pinned={a.require_pinned} min_free_slots={a.min_free_slots}")
        if membership is not None:
            for group in ("added", "removed", "common"):
                print(f"{group}=" + (",".join(membership[group]) or "(none)"))
            print("membership_gate=" + ("baseline-drift" if membership["drift_gate_failed"] else "pass"))
    return int(bool(summary["blocked"] or summary.get("requirement_changes") or summary.get("continuity_failures")
                    or any(summary.get("coverage", {}).values())
                    or (membership and membership["drift_gate_failed"])))


if __name__ == "__main__":
    sys.exit(main())
