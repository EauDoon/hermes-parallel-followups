#!/usr/bin/env python3
"""Plan, interrupt, and verify a Hermes rollout using offline checkout snapshots."""
import argparse
import json
from pathlib import Path
import sys

import rehearsal_backups
import rehearsal_decision
import rehearsal_handoff
import rehearsal_retreat
import rehearsal_replan
import rehearsal_succession
import rehearsal_verify_retreat
from rehearsal_inputs import Invalid, bindings, read_json, require, rollout
from rehearsal_observe import compare_images, entries, observations, recover
from rehearsal_wave import admission, attest_wave, budget_for, forecast, wave_sites
from rehearsal_plan import installer_digests, load_plan, plan, steps, summary


def drill(record, count):
    order = steps(record)
    require(0 <= count <= len(order), "interruption-outside-plan")
    return {"completed": entries(record, order[:count]), "remaining": entries(record, order[count:]),
            "rollback": entries(record, reversed(order[:count]), rollback=True)}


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
                      "rollout_order": entries(record, steps(record)) if assessment["ready"] else [],
                      "withheld_transitions": assessment["transitions"] if not assessment["ready"] else 0})
    return {"left": sides[0], "right": sides[1],
            "transition_delta": sides[1]["transitions"] - sides[0]["transitions"],
            "new_slot_delta": sides[1]["new_slots"] - sides[0]["new_slots"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="Hermes offline rehearsal 2.10.0")
    commands = parser.add_subparsers(required=True, dest="command")
    create = commands.add_parser("plan", help="rehearse a manifest and print a portable plan")
    create.add_argument("--manifest", required=True, type=Path)
    create.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    for name, help_text in (("show", "review waves, failures, transitions and recovery capacity"),
                            ("drill", "interrupt a rollout on paper at a chosen transition"),
                            ("drift", "compare sources and named recovery files to a checkpoint"),
                            ("recover", "reconstruct a resume or rollback plan from fresh observations"),
                            ("wave", "decide whether one wave may proceed against a recovery budget"),
                            ("forecast", "project retained recovery capacity across the remaining rollout"),
                            ("attest", "verify a wave boundary or the final fleet image")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("plan", type=Path)
        if name in {"drift", "recover", "attest", "wave", "forecast"}:
            sub.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
        if name == "wave":
            sub.add_argument("--wave", type=int, required=True)
        if name in {"wave", "forecast"}:
            sub.add_argument("--budget", type=Path, required=True)
        if name == "attest":
            sub.add_argument("--through-wave", type=int)
        if name == "recover":
            sub.add_argument("--rollback-started", action="store_true",
                             help="operator confirms rollback began; show only remaining restores")
        if name == "drift":
            sub.add_argument("--against", choices=("before", "after"), default="before")
        if name == "drill":
            sub.add_argument("--after", type=int, required=True, metavar="COUNT")
    for name, description in (("prepare-recovery", "select one resume or rollback step from offline copies"),
                              ("check-recovery", "recheck a previously selected step on fresh offline copies")):
        sub = commands.add_parser(name, help=description)
        sub.add_argument("plan", type=Path)
        if name == "check-recovery":
            sub.add_argument("saved", type=Path, metavar="DECISION")
            sub.add_argument("--expect-id", help="trusted recovery decision ID obtained separately")
        sub.add_argument("--direction", choices=("resume", "rollback"), required=True)
        sub.add_argument("--rollback-started", action="store_true", help="operator confirms rollback began")
        sub.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    assess = commands.add_parser("assess-recovery", help="observe whether exactly one selected step took effect")
    assess.add_argument("plan", type=Path)
    assess.add_argument("saved", type=Path, metavar="DECISION")
    assess.add_argument("--expect-id", help="trusted recovery decision ID obtained separately")
    assess.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    retreat = commands.add_parser("rehearse-retreat", help="test restoring only the applied steps beyond a wave")
    retreat.add_argument("plan", type=Path)
    retreat.add_argument("--keep-through", type=int, required=True, metavar="WAVE")
    retreat.add_argument("--rollback-started", action="store_true", help="operator confirms rollback began")
    retreat.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    verify_retreat = commands.add_parser("verify-retreat", help="check a receiver against a saved rollback rehearsal")
    verify_retreat.add_argument("plan", type=Path)
    verify_retreat.add_argument("saved", type=Path, metavar="REPORT")
    verify_retreat.add_argument("--expect-id", help="independently retained canonical report SHA-256")
    verify_retreat.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    replan = commands.add_parser("replan-retreat", help="rehearse a successor plan from a verified retreat")
    replan.add_argument("plan", type=Path)
    replan.add_argument("saved", type=Path, metavar="REPORT")
    replan.add_argument("--manifest", required=True, type=Path)
    replan.add_argument("--expect-id", help="independently retained canonical report SHA-256")
    replan.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    review = commands.add_parser("review-successor", help="check a saved successor against archived retreat and policy")
    review.add_argument("plan", type=Path, metavar="PREDECESSOR")
    review.add_argument("saved", type=Path, metavar="REPORT")
    review.add_argument("successor", type=Path, metavar="SUCCESSOR")
    review.add_argument("--manifest", required=True, type=Path)
    review.add_argument("--expect-report-id", help="independently retained canonical retreat report ID")
    review.add_argument("--expect-successor-id", help="independently retained successor plan ID")
    backups = commands.add_parser("rehearse-backups", help="test missing backup coverage from offline archives")
    backups.add_argument("plan", type=Path)
    backups.add_argument("--through-wave", required=True, type=int)
    backups.add_argument("--archive", action="append", default=[], metavar="LABEL=PATH")
    backups.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    pack = commands.add_parser("handoff", help="package consecutive wave receipts for an offline reviewer")
    pack.add_argument("plan", type=Path)
    pack.add_argument("receipts", type=Path, nargs="+", metavar="RECEIPT")
    for name in ("inspect-handoff", "verify-handoff"):
        sub = commands.add_parser(name, help=("check historical agreement with the plan" if name == "inspect-handoff"
                                              else "check agreement and reobserve the latest included boundary"))
        sub.add_argument("plan", type=Path)
        sub.add_argument("bundle", type=Path)
        sub.add_argument("--expect-id", help="trusted SHA-256 handoff ID obtained separately")
        sub.add_argument("--require-through", type=int, help="minimum wave the handoff must cover")
        if name == "verify-handoff":
            sub.add_argument("checkouts", nargs="+", metavar="LABEL=PATH")
    compare_evidence = commands.add_parser("compare-handoffs", help="compare two archived boundaries of one plan")
    compare_evidence.add_argument("plan", type=Path)
    compare_evidence.add_argument("left", type=Path)
    compare_evidence.add_argument("right", type=Path)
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
        elif args.command == "review-successor":
            result = rehearsal_succession.review(load_plan(args.plan), args.saved, load_plan(args.successor),
                                                 rollout(read_json(args.manifest)), args.expect_report_id,
                                                 args.expect_successor_id)
            code = int(result["state"] != "consistent")
        elif args.command == "replan-retreat":
            record = load_plan(args.plan)
            sites = rollout(read_json(args.manifest))
            result = rehearsal_replan.successor(record, args.saved, sites, args.checkouts, args.expect_id)
            code = int(result.get("state") == "hold")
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
            elif args.command in {"recover", "drill", "wave", "forecast", "rehearse-retreat", "prepare-recovery", "check-recovery", "assess-recovery"} and record["installers"] != installer_digests():
                result, code = {"state": "hold", "reason": "installer-set-changed"}, 1
            elif args.command == "assess-recovery":
                result = rehearsal_decision.assess(record, args.saved, args.checkouts, args.expect_id)
                code = int(result["outcome"] != "matched-effect")
            elif args.command in {"prepare-recovery", "check-recovery"}:
                result = rehearsal_decision.evaluate(record, args.checkouts, args.direction, args.rollback_started,
                                                     getattr(args, "saved", None), getattr(args, "expect_id", None))
                code = int(result.get("decision") == "hold")
            elif args.command == "verify-retreat":
                result = rehearsal_verify_retreat.verify(record, args.saved, args.checkouts, args.expect_id)
                code = int(result["state"] != "verified")
            elif args.command == "rehearse-retreat":
                roots = bindings(args.checkouts, record["manifest"]["sites"])
                result = rehearsal_retreat.rehearse(record, args.keep_through, roots, args.rollback_started)
                code = int(result["state"] == "hold")
            elif args.command == "rehearse-backups":
                roots = bindings(args.checkouts, record["manifest"]["sites"])
                result = rehearsal_backups.rehearse(record, args.through_wave, roots, args.archive)
                code = int(result["state"] == "hold")
            elif args.command == "handoff":
                result = rehearsal_handoff.bundle(record, args.receipts)
            elif args.command == "compare-handoffs":
                left = rehearsal_handoff.load_bundle(record, args.left)
                right = rehearsal_handoff.load_bundle(record, args.right)
                result = rehearsal_handoff.compare_handoffs(record, left, right)
            elif args.command in ("inspect-handoff", "verify-handoff"):
                handoff = rehearsal_handoff.load_bundle(record, args.bundle)
                result = rehearsal_handoff.inspect(record, handoff, args.expect_id, args.require_through)
                if args.command == "verify-handoff" and result["decision"] != "hold":
                    roots = bindings(args.checkouts, record["manifest"]["sites"])
                    result = rehearsal_handoff.verify(record, result, roots)
                code = int(result["decision"] == "hold")
            elif args.command == "drill":
                result = drill(record, args.after)
            else:
                sites = record["manifest"]["sites"]
                if args.command == "wave":
                    wave_sites(record, args.wave)
                if args.command in {"wave", "forecast"}:
                    budget = budget_for(read_json(args.budget), sites)
                observed, sizes = observations(record, bindings(args.checkouts, sites))
                if args.command == "recover":
                    result = recover(record, observed, args.rollback_started)
                    code = int(result["state"] == "hold")
                elif args.command == "forecast":
                    result = forecast(record, observed, sizes, budget)
                    code = int(result["state"] != "fits")
                elif args.command == "wave":
                    result = admission(record, observed, sizes, args.wave, budget)
                    code = int(result["state"] == "hold")
                elif args.command == "attest" and args.through_wave is not None:
                    result = attest_wave(record, observed, args.through_wave)
                    code = int(result["attestation"] == "failed")
                else:
                    phase = "after" if args.command == "attest" else args.against
                    differences = compare_images(record, observed, {s["label"]: phase for s in sites})
                    result = {"against": phase, "matched": not differences, "targets_checked": len(observed),
                              "differences": differences}
                    if args.command == "attest":
                        result["attestation"] = "passed" if not differences else "failed"
                    code = int(bool(differences))
            if args.command == "rehearse-retreat":
                result.setdefault("keep_through", args.keep_through)
                result.setdefault("restores", [])
            if args.command == "assess-recovery" and result.get("state") == "hold":
                result["outcome"] = "hold"
            if args.command in {"prepare-recovery", "check-recovery"} and result.get("state") == "hold":
                result.setdefault("decision", "hold")
            if args.command == "wave":
                result.setdefault("wave", args.wave)
                result.setdefault("eligible", [])
            result = {"plan_id": record["id"], **result}
        print(json.dumps(result, indent=2, sort_keys=True))
        return code
    except (Invalid, OSError, RecursionError, RuntimeError) as err:
        print(str(err) if isinstance(err, Invalid) else "unable-to-read-local-inputs", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
