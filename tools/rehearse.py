#!/usr/bin/env python3
"""Plan, interrupt, and verify a Hermes rollout using offline checkout snapshots."""
import argparse
import json
from pathlib import Path
import sys

from rehearsal_inputs import (Invalid, TARGET, bindings, changes, image, paths, read_json,
                              require, rollout, snapshot)
from rehearsal_plan import installer_digests, load_plan, plan, steps, summary


def entries(record, sequence, rollback=False):
    rows = []
    for label, name in sequence:
        row = record["targets"][label][name]
        entry = {"label": label, "patch": name, "action": row["action"],
                 "target": TARGET[name][0], "expected_sha256": row["after"]["target"]}
        if rollback:
            slot = row["rollback_slot"]
            entry.update(action="restore-saved-bytes", recovery_file=paths(Path(), name)[slot].as_posix(),
                         expected_sha256=row["before"]["target"], keep_recovery_copies=True)
        rows.append(entry)
    return rows


def drill(record, count):
    order = steps(record)
    require(0 <= count <= len(order), "interruption-outside-plan")
    return {"completed": entries(record, order[:count]), "remaining": entries(record, order[count:]),
            "rollback": entries(record, reversed(order[:count]), rollback=True)}


def observations(record, roots):
    observed = {}
    for label, rows in record["targets"].items():
        for name in rows:
            try:
                observed[label, name] = image(snapshot(roots[label], name))
            except Invalid as err:
                observed[label, name] = str(err)
    return observed


def compare_images(record, observed, phase):
    differences = []
    for (label, name), actual in sorted(observed.items()):
        expected = record["targets"][label][name][phase]
        if isinstance(actual, str) or expected is None:
            differences.append({"label": label, "patch": name, "reason": actual if isinstance(actual, str)
                                else "no-rehearsed-image"})
            continue
        for key in changes(expected, actual):
            differences.append({"label": label, "patch": name, "file": key, "expected": expected.get(key),
                                "observed": actual.get(key)})
    return differences


def recover(record, observed):
    order = steps(record)
    labels = {}
    invalid = []
    for key, actual in observed.items():
        label, name = key
        row = record["targets"][label][name]
        before, after = row["before"], row["after"]
        if actual == before:
            labels[key] = "initial"
        elif actual == after:
            labels[key] = "applied"
        elif actual == {**after, "target": before["target"]}:
            labels[key] = "restored"
        else:
            invalid.append({"label": label, "patch": name, "reason": actual if isinstance(actual, str)
                            else "unrecognized-image", "before_changes": changes(before, actual)
                            if isinstance(actual, dict) else [], "after_changes": changes(after, actual)
                            if isinstance(actual, dict) else []})
    if invalid:
        return {"state": "hold", "reason": "unknown-target-or-backup", "targets": invalid}
    # A valid interrupted rollout has an applied prefix, optionally followed
    # by restored targets and untouched targets. Reused backups can make a
    # restored target byte-identical to an untouched one.
    done = 0
    while done < len(order) and labels[order[done]] == "applied":
        done += 1
    if any(labels[key] == "applied" for key in order[done:]):
        return {"state": "hold", "reason": "non-prefix-rollout"}
    has_restored = any(labels[key] == "restored" for key in order)
    if has_restored:
        last = max(i for i, key in enumerate(order) if labels[key] == "restored")
        for key in order[done:last]:
            label, name = key
            row = record["targets"][label][name]
            if labels[key] == "initial" and row["rollback_slot"] not in row["before"]:
                return {"state": "hold", "reason": "non-prefix-rollback"}
        return {"state": "rolling-back" if done else "rolled-back", "completed": done,
                "rollback": entries(record, reversed(order[:done]), rollback=True), "replan_before_forward": True}
    state = "complete" if done == len(order) else "partial" if done else "initial"
    return {"state": state, "completed": done, "resume": entries(record, order[done:]),
            "rollback": entries(record, reversed(order[:done]), rollback=True)}


def compare(left, right):
    def inputs(record):
        return {(label, name): row["before"] for label, rows in record["targets"].items() for name, row in rows.items()}
    left_inputs, right_inputs = inputs(left), inputs(right)
    require(left_inputs == right_inputs and all(v is not None for v in left_inputs.values()) and
            left["installers"] == right["installers"], "scenarios-require-identical-sources-and-installers")
    sides = []
    for record in (left, right):
        assessment = summary(record)
        sides.append({"id": record["id"], "ready": assessment["ready"], "waves": assessment["waves"],
                      "transitions": assessment["transitions"], "new_slots": sum(r["new_slot"] for r in assessment["capacity"]),
                      "rollout_order": entries(record, steps(record))})
    return {"left": sides[0], "right": sides[1],
            "transition_delta": sides[1]["transitions"] - sides[0]["transitions"],
            "new_slot_delta": sides[1]["new_slots"] - sides[0]["new_slots"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="Hermes offline rehearsal 2.0.0")
    commands = parser.add_subparsers(required=True, dest="command")
    create = commands.add_parser("plan", help="rehearse a manifest and print a portable plan")
    create.add_argument("--manifest", required=True, type=Path)
    create.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    for name, help_text in (("show", "review waves, failures, transitions and recovery capacity"),
                            ("drill", "interrupt a rollout on paper at a chosen transition"),
                            ("drift", "compare sources and named recovery files to a checkpoint"),
                            ("recover", "reconstruct a resume or rollback plan from fresh observations"),
                            ("attest", "verify the final source and recovery-file image of every site")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("plan", type=Path)
        if name in {"drift", "recover", "attest"}:
            sub.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
        if name == "drift":
            sub.add_argument("--against", choices=("before", "after"), default="before")
        if name == "drill":
            sub.add_argument("--after", type=int, required=True, metavar="COUNT")
    comparison = commands.add_parser("compare", help="compare two rehearsals on identical inputs")
    comparison.add_argument("left", type=Path)
    comparison.add_argument("right", type=Path)
    args = parser.parse_args(argv)
    try:
        code = 0
        if args.command == "plan":
            sites = rollout(read_json(args.manifest))
            result = plan(sites, bindings(args.checkouts, sites))
            code = int(not summary(result)["ready"])
        elif args.command == "compare":
            result = compare(load_plan(args.left), load_plan(args.right))
        else:
            record = load_plan(args.plan)
            assessment = summary(record)
            if args.command == "show":
                result = assessment
                code = int(not assessment["ready"])
            elif not assessment["ready"] and args.command != "drift":
                result, code = {"state": "hold", "reason": "blocked-rehearsal", "waves": assessment["waves"]}, 1
            elif args.command in {"recover", "drill"} and record["installers"] != installer_digests():
                result, code = {"state": "hold", "reason": "installer-set-changed"}, 1
            elif args.command == "drill":
                result = drill(record, args.after)
            else:
                observed = observations(record, bindings(args.checkouts, record["manifest"]["sites"]))
                if args.command == "recover":
                    result = recover(record, observed)
                    code = int(result["state"] == "hold")
                else:
                    phase = "after" if args.command == "attest" else args.against
                    differences = compare_images(record, observed, phase)
                    result = {"against": phase, "matched": not differences, "targets_checked": len(observed),
                              "differences": differences}
                    if args.command == "attest":
                        result["attestation"] = "passed" if not differences else "failed"
                    code = int(bool(differences))
            result = {"plan_id": record["id"], **result}
        print(json.dumps(result, indent=2, sort_keys=True))
        return code
    except (Invalid, OSError, RecursionError, RuntimeError) as err:
        print(str(err) if isinstance(err, Invalid) else "unable-to-read-local-inputs", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
