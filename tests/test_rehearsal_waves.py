"""Operator-level wave admission, attestation and uncertain recovery boundaries."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_installer_status import DEBOUNCE, ROUTER, unpatched
from test_rehearsal import BASE, RUN, call, decoded, inventory, site


class WaveFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.roots = {name: self.directory / name for name in ("alpha", "beta")}
        self.bind = [label + "=" + str(path) for label, path in self.roots.items()]
        for label, root in self.roots.items():
            (root / BASE).parent.mkdir(parents=True)
            for file, script in ((BASE, DEBOUNCE), (RUN, ROUTER)):
                text = unpatched(script) + "\n# " + label + "\nraise RuntimeError('inert fixture')\n"
                (root / file).write_bytes(text.encode("utf-8"))
        self.plan = self.directory / "plan.json"
        self.budget = self.directory / "budget.json"
        self.set_budget()

    def create(self, *, same_wave=False, profile="parallel", pinned=False, expected=0):
        path = self.directory / "manifest.json"
        sites = [site("alpha", profile, pinned=pinned), site("beta", profile, 1 if same_wave else 2)]
        path.write_text(json.dumps({"format": "hermes.rollout/v2", "sites": sites}), encoding="utf-8")
        result = call("plan", "--manifest", path, *self.bind)
        record = decoded(result, expected)
        self.plan.write_text(result.stdout, encoding="utf-8")
        return record

    def set_budget(self, available=1000000, reserve=0, slots=0, members=("alpha", "beta")):
        volume = {"id": "shared", "sites": list(members), "available_bytes": available,
                  "reserve_bytes": reserve, "min_free_slots": slots}
        self.budget.write_text(json.dumps({"format": "hermes.recovery-budget/v1", "volumes": [volume]}),
                               encoding="utf-8")

    def wave(self, number=1, expect=0):
        return decoded(call("wave", self.plan, "--wave", number, "--budget", self.budget, *self.bind), expect)

    def attest(self, n, expect=0):
        return decoded(call("attest", self.plan, "--through-wave", n, *self.bind), expect)

    def apply(self, label, script, target):
        result = subprocess.run([sys.executable, "-I", "-B", str(script), str(self.roots[label] / target)],
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout)


class WaveTests(WaveFixture):
    def test_canary_boundary_receipt_rechecks_backup_and_future_sites(self):
        self.create()
        first = self.wave()
        self.assertEqual(first["state"], "admitted")
        self.assertEqual([r["label"] for r in first["eligible"]], ["alpha", "alpha"])
        self.assertEqual(self.wave(2, 1)["reason"], "outside-wave-drift")
        self.assertNotIn("receipt", self.attest(1, 1))
        self.apply("alpha", DEBOUNCE, BASE)
        partial = self.wave()
        self.assertEqual([r["patch"] for r in partial["eligible"]], ["router"])
        self.apply("alpha", ROUTER, RUN)
        receipt = self.attest(1)
        self.assertEqual(receipt["checkpoints"], {"alpha": "after", "beta": "before"})
        self.assertEqual(receipt["receipt"], self.attest(1)["receipt"])
        self.assertEqual(self.wave()["attestation"]["receipt"], receipt["receipt"])
        self.assertEqual([r["label"] for r in self.wave(2)["eligible"]], ["beta", "beta"])
        backup = self.roots["alpha"] / "gateway/platforms/base.py.bak-pre-debouncefifo"
        backup.write_bytes(b"replacement at the same occupied slot")
        hold = self.wave(2, 1)
        self.assertEqual(hold["eligible"], [])
        self.assertEqual(hold["differences"][0]["file"], "install1")
        self.assertEqual(self.attest(1, 1)["attestation"], "failed")
        self.apply("beta", DEBOUNCE, BASE)
        differences = self.attest(1, 1)["differences"]
        self.assertEqual({r["checkpoint"] for r in differences}, {"before", "after"})

    def test_shared_recovery_volume_byte_boundary_and_reuse(self):
        alpha = self.roots["alpha"] / BASE
        backup = alpha.with_name(alpha.name + ".bak-pre-debouncefifo")
        shutil.copyfile(alpha, backup)
        self.create(same_wave=True, profile="fifo")
        before = {label: inventory(root) for label, root in self.roots.items()}
        required = (self.roots["beta"] / BASE).stat().st_size
        self.set_budget(available=required + 100, reserve=100)
        v = self.wave()["volumes"][0]
        self.assertEqual((v["additional_backup_bytes"], v["available_after_bytes"]), (required, 100))
        self.assertEqual([t["additional_backup_bytes"] for t in v["targets"]], [0, required])
        self.set_budget(available=required + 99, reserve=100)
        result = self.wave(expect=1)
        self.assertEqual(result["eligible"], [])
        self.assertEqual(result["volumes"][0]["failures"], [{"reason": "byte-reserve", "shortfall_bytes": 1}])
        self.assertEqual({label: inventory(root) for label, root in self.roots.items()}, before)
        backup.unlink()
        self.create(same_wave=True, profile="fifo")
        both = required + alpha.stat().st_size
        self.set_budget(available=both)
        self.assertEqual(self.wave()["volumes"][0]["additional_backup_bytes"], both)
        self.apply("alpha", DEBOUNCE, BASE)
        self.set_budget(available=required)
        self.assertEqual(self.wave()["volumes"][0]["additional_backup_bytes"], required)

    def forecast(self, expect=0):
        return decoded(call("forecast", self.plan, "--budget", self.budget, *self.bind), expect)

    def test_forecast_replays_shared_volume_across_waves_and_restart(self):
        self.create(profile="fifo")
        a, b = [(root / BASE).stat().st_size for root in self.roots.values()]
        self.set_budget(available=a + b + 17, reserve=17)
        self.assertEqual(self.forecast()["state"], "fits")
        self.set_budget(available=a + b + 16, reserve=17)
        report = self.forecast(1)
        self.assertEqual([w["state"] for w in report["waves"]], ["fits", "shortfall"])
        self.assertEqual(report["first_failing_wave"], 2)
        self.assertEqual(report["volumes"][0]["minimum_extra_bytes"], 1)
        self.assertEqual(report["volumes"][0]["additional_backup_bytes"], a + b)
        self.assertEqual(self.wave()["state"], "admitted")
        self.apply("alpha", DEBOUNCE, BASE)
        backup = self.roots["alpha"] / BASE.with_name("base.py.bak-pre-debouncefifo")
        self.assertEqual(backup.stat().st_size, a)
        self.set_budget(available=a + b + 16 - backup.stat().st_size, reserve=17)
        fresh = self.forecast(1)
        self.assertEqual(fresh["completed_transitions"], 1)
        self.assertEqual(fresh["volumes"][0]["additional_backup_bytes"], b)
        self.assertEqual(fresh["waves"][0]["state"], "no-pending-transitions")
        self.assertEqual(fresh["waves"][1]["volumes"], self.wave(2, 1)["volumes"])
        self.set_budget(available=b + 17, reserve=17)
        self.assertEqual(self.forecast()["state"], "fits")
        self.assertEqual(self.wave(2)["state"], "admitted")
        self.apply("beta", DEBOUNCE, BASE)
        self.set_budget(available=0, reserve=17)
        done = self.forecast()
        self.assertEqual((done["remaining_transitions"], done["volumes"][0]["minimum_extra_bytes"]), (0, 0))

    def test_forecast_slots_reuse_and_conditional_volume_costs(self):
        alpha = self.roots["alpha"] / BASE
        # Eight occupied slots, including one reusable copy, leave zero free.
        for i in range(1, 9):
            suffix = "" if i == 1 else "." + str(i)
            alpha.with_name(alpha.name + ".bak-pre-debouncefifo" + suffix).write_bytes(
                alpha.read_bytes() if i == 7 else b"different")
        self.create(profile="fifo")
        def set_split(min_slots):
            volumes = [dict(id="a", sites=["alpha"], available_bytes=100000,
                            reserve_bytes=0, min_free_slots=min_slots),
                       dict(id="b", sites=["beta"], available_bytes=0,
                            reserve_bytes=0, min_free_slots=0)]
            self.budget.write_text(json.dumps({"format": "hermes.recovery-budget/v1", "volumes": volumes}),
                                   encoding="utf-8")
        set_split(1)
        report = self.forecast(1)
        self.assertEqual(report["first_failing_wave"], 1)
        first, later = report["waves"]
        self.assertEqual(first["volumes"], self.wave(expect=1)["volumes"])
        self.assertEqual(first["volumes"][0]["additional_backup_bytes"], 0)
        self.assertEqual(first["volumes"][0]["failures"][0]["reason"], "slot-reserve")
        self.assertEqual((later["state"], later["conditional_on_resolving_wave"]), ("conditional", 1))
        self.assertEqual(report["volumes"][0]["minimum_extra_bytes"], 0)
        needed = (self.roots["beta"] / BASE).stat().st_size
        self.assertEqual(report["volumes"][1]["minimum_extra_bytes"], needed)
        set_split(0)
        self.assertEqual(self.forecast(1)["first_failing_wave"], 2)

    def test_forecast_holds_until_offline_copies_form_a_forward_prefix(self):
        self.create(profile="fifo")
        saved = self.forecast()
        f = self.roots["beta"] / RUN
        original = f.read_bytes()
        f.write_bytes(original + b"# drift")
        hold = self.forecast(1)
        self.assertEqual(hold["targets"][0]["label"], "beta")
        self.assertNotIn("volumes", hold)
        self.assertNotIn("waves", hold)
        f.write_bytes(original)
        self.assertEqual(self.forecast(), saved)
        self.apply("beta", DEBOUNCE, BASE)
        self.assertEqual(self.forecast(1)["reason"], "non-prefix-rollout")
        self.create(pinned=True, expected=1)
        self.assertEqual(self.forecast(1)["reason"], "blocked-rehearsal")

    def retreat(self, wave, *flags, expected=0, bindings=None):
        return decoded(call("rehearse-retreat", self.plan, "--keep-through", wave,
                            *flags, *(self.bind if bindings is None else bindings)), expected)

    def test_retreat_keeps_canary_and_matches_independently_restored_inventory(self):
        self.create()
        for site_label in self.roots:
            self.apply(site_label, DEBOUNCE, BASE)
            self.apply(site_label, ROUTER, RUN)
        before = {label: inventory(root) for label, root in self.roots.items()}
        keep = self.retreat(1)
        self.assertEqual([(r["label"], r["patch"]) for r in keep["restores"]], [("beta", "router"), ("beta", "debounce")])
        self.assertEqual(keep["state"], "rehearsed")
        self.assertFalse(keep["strict_boundary_match"])
        self.assertEqual({label: inventory(root) for label, root in self.roots.items()}, before)

        separate = self.directory / "independent"
        separate.mkdir()
        for label, root in self.roots.items():
            shutil.copytree(root, separate / label)
        fresh = [label + "=" + str(separate / label) for label in self.roots]
        roles = [("router", RUN, ".bak-pre-overflowrouter"), ("debounce", BASE, ".bak-pre-debouncefifo")]
        for patch, rel, suffix in roles:
            target = separate / "beta" / rel
            backup = target.with_name(target.name + suffix)
            row = next(r for r in keep["restores"] if r["patch"] == patch)
            self.assertEqual((row["slot"], row["restored_sha256"], row["bytes"]),
                             ("install1", hashlib.sha256(backup.read_bytes()).hexdigest(), backup.stat().st_size))
            shutil.copyfile(backup, target)
            if patch == "router":
                ambiguous = self.retreat(1, expected=1, bindings=fresh)
                self.assertEqual(ambiguous["reason"], "backup-written-or-target-restored")
                partial = self.retreat(1, "--rollback-started", bindings=fresh)
                self.assertEqual([r["patch"] for r in partial["restores"]], ["debounce"])
                self.assertEqual(partial["projected_inventory_sha256"], keep["projected_inventory_sha256"])
        actual = {}
        for label in self.roots:
            actual[label] = {}
            for patch, rel, suffix in roles:
                target = separate / label / rel
                backup = target.with_name(target.name + suffix)
                actual[label][patch] = {role: hashlib.sha256(path.read_bytes()).hexdigest()
                                        for role, path in (("target", target), ("install1", backup))}
        canonical = json.dumps(actual, sort_keys=True, separators=(",", ":")).encode("ascii")
        self.assertEqual(hashlib.sha256(canonical).hexdigest(), keep["projected_inventory_sha256"])
        checked = decoded(call("attest", self.plan, "--through-wave", 1, *fresh), 1)
        self.assertEqual(checked["differences"], keep["boundary_differences"])
        again = self.retreat(1, bindings=fresh)
        self.assertEqual((again["state"], again["restores"]), ("already-at-source-boundary", []))
        self.assertEqual(again["projected_inventory_sha256"], keep["projected_inventory_sha256"])

    def test_retreat_reused_slot_initial_boundary_and_unavailable_inputs(self):
        target = self.roots["alpha"] / BASE
        slot = target.with_name(target.name + ".bak-pre-debouncefifo")
        shutil.copyfile(target, slot)
        self.create(profile="fifo")
        self.assertEqual(self.retreat(1, expected=1)["reason"], "boundary-ahead-of-applied-prefix")
        self.apply("alpha", DEBOUNCE, BASE)
        before = self.retreat(0)
        self.assertTrue(before["strict_boundary_match"])
        self.assertEqual(len(before["restores"]), 1)
        self.assertEqual(self.retreat(1)["state"], "already-at-source-boundary")
        old = slot.read_bytes()
        slot.write_bytes(bytes([old[0] ^ 1]) + old[1:])
        hold = self.retreat(0, expected=1)
        self.assertEqual((hold["reason"], hold["restores"]), ("unknown-target-or-backup", []))
        self.assertNotIn("projected_inventory_sha256", hold)
        slot.write_bytes(old)
        self.assertEqual(self.retreat(0), before)
        for wave in (-1, 3):
            self.assertEqual(call("rehearse-retreat", self.plan, "--keep-through", wave, *self.bind).returncode, 2)

    def test_verify_saved_retreat_on_a_separately_restored_receiver(self):
        self.create()
        for label in self.roots:
            self.apply(label, DEBOUNCE, BASE)
            self.apply(label, ROUTER, RUN)
        saved = self.retreat(1)
        path = self.directory / "retreat.json"
        path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
        report_id = hashlib.sha256(json.dumps(saved, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        receiver = self.directory / "receiver"
        shutil.copytree(self.roots["beta"], receiver)
        args = ["verify-retreat", self.plan, path, "--expect-id", report_id, self.bind[0], "beta=" + str(receiver)]
        untouched = inventory(self.roots["beta"])
        checks = []
        for file, suffix in ((RUN, ".bak-pre-overflowrouter"), (BASE, ".bak-pre-debouncefifo")):
            report = decoded(call(*args), 1)
            checks.append((report["state"], report["matching_prefix"]))
            target = receiver / file
            shutil.copyfile(target.with_name(target.name + suffix), target)
        self.assertEqual(checks, [("pending", 0), ("partial", 1)])
        good = decoded(call(*args))
        self.assertEqual((good["state"], good["report_id"], good["matching_prefix"]), ("verified", report_id, 2))
        self.assertEqual(good["observed_inventory_sha256"], saved["projected_inventory_sha256"])
        self.assertEqual(good["differences_from_projection"], [])
        backups = [(receiver / file).with_name(file.name + suffix) for file, suffix in
                   ((RUN, ".bak-pre-overflowrouter"), (BASE, ".bak-pre-debouncefifo"))]
        contents = [slot.read_bytes() for slot in backups]
        for slot in backups:
            slot.unlink()
        # Ordinary wave attestation passes precisely because the retained files disappeared.
        self.assertEqual(decoded(call("attest", self.plan, "--through-wave", 1, *args[-2:]))["attestation"], "passed")
        lost = decoded(call(*args), 1)
        self.assertEqual(lost["state"], "diverged")
        self.assertEqual([(d["patch"], d["file"], d["observed"]) for d in lost["differences_from_projection"]],
                         [("debounce", "install1", None), ("router", "install1", None)])
        for slot, original in zip(backups, contents):
            slot.write_bytes(original)
        self.assertEqual(decoded(call(*args)), good)
        self.assertEqual(inventory(self.roots["beta"]), untouched)
        (receiver / RUN).unlink()
        unavailable = decoded(call(*args), 1)
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertNotIn("observed_inventory_sha256", unavailable)

    def test_verify_retreat_validates_history_and_accepts_zero_steps(self):
        self.create(profile="fifo")
        path = self.directory / "saved.json"
        args = ["verify-retreat", self.plan, path]
        path.write_text(json.dumps(self.retreat(0)), encoding="utf-8")
        self.assertEqual(decoded(call(*args, *self.bind))["matching_prefix"], 0)
        self.apply("alpha", DEBOUNCE, BASE)
        saved = self.retreat(0)
        path.write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(decoded(call(*args, "--expect-id", "0" * 64, *self.bind), 1)["state"], "hold")
        for field, bad in (("slot", "reverse1"), ("bytes", saved["restores"][0]["bytes"] + 1),
                           ("from_sha256", "0" * 64)):
            altered = dict(saved, restores=[dict(saved["restores"][0], **{field: bad})])
            path.write_text(json.dumps(altered), encoding="utf-8")
            self.assertEqual(call(*args, *self.bind).returncode, 2)
        # An unrelated unavailable target cannot hide a disproved byte count.
        (self.roots["beta"] / RUN).unlink()
        wrong_size = dict(saved["restores"][0], bytes=saved["restores"][0]["bytes"] + 1)
        path.write_text(json.dumps(dict(saved, restores=[wrong_size])), encoding="utf-8")
        rejected = call(*args, *self.bind)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("retreat-byte-count-mismatch", rejected.stderr)
        for field, bad in (("applied_transitions", True), ("plan_id", "f" * 64),
                           ("projected_inventory_sha256", "0" * 64), ("boundary_differences", [])):
            path.write_text(json.dumps(dict(saved, **{field: bad})), encoding="utf-8")
            self.assertEqual(call(*args, *self.bind).returncode, 2)

    def backup_report(self, archives=(), expected=0):
        return decoded(call("rehearse-backups", self.plan, "--through-wave", 1, *archives, *self.bind), expected)

    def test_rebuild_missing_backup_from_old_source_then_independently_attest(self):
        self.create()
        current = self.roots["alpha"]
        archive = self.directory / "old-alpha"
        shutil.copytree(current, archive)
        copies = []
        for script, file, suffix in ((DEBOUNCE, BASE, ".bak-pre-debouncefifo"),
                                     (ROUTER, RUN, ".bak-pre-overflowrouter")):
            self.apply("alpha", script, file)
            copies.append(current / file.with_name(file.name + suffix))
        receipt = self.attest(1)["receipt"]
        self.assertEqual(self.backup_report()["state"], "intact")
        for slot in copies:
            slot.unlink()
        self.assertEqual(len(self.attest(1, 1)["differences"]), 2)
        baseline = inventory(current), inventory(archive)
        report = self.backup_report(["--archive", "alpha=" + str(archive)])
        self.assertEqual((report["state"], report["targets_read"]), ("covered", 4))
        self.assertEqual([(r["patch"], r["file"], r["archive_file"]) for r in report["files"]],
                         [("debounce", "install1", "target"), ("router", "install1", "target")])
        self.assertEqual((inventory(current), inventory(archive)), baseline)
        self.assertNotIn("receipt", report)
        # Independently fill the slots on a third checkout and use the existing boundary verifier.
        rebuilt = self.directory / "rebuilt"
        shutil.copytree(current, rebuilt)
        for role, slot, row in zip((BASE, RUN), copies, report["files"]):
            old = (archive / role).read_bytes()
            self.assertEqual((row["bytes"], row["sha256"]), (len(old), hashlib.sha256(old).hexdigest()))
            (rebuilt / slot.relative_to(current)).write_bytes(old)
        fresh = ["alpha=" + str(rebuilt), self.bind[1]]
        checked = decoded(call("attest", self.plan, "--through-wave", 1, *fresh))
        self.assertEqual(checked["receipt"], receipt)

    def test_archive_scope_drift_and_gap_boundaries(self):
        self.create(profile="fifo")
        current = self.roots["alpha"]
        archive = self.directory / "old-alpha"
        shutil.copytree(current, archive)
        donor = archive / BASE
        good = donor.read_bytes()
        self.apply("alpha", DEBOUNCE, BASE)
        slot = (current / BASE).with_name("base.py.bak-pre-debouncefifo")
        slot.unlink()
        archive_args = ["--archive", "alpha=" + str(archive)]
        self.assertEqual(self.backup_report(expected=1)["issues"][0]["reason"], "archive-not-supplied")
        donor.write_bytes(bytes([good[0] ^ 1]) + good[1:])
        # The right bytes in another patch or label do not cover this slot.
        (archive / RUN).write_bytes(good)
        self.assertEqual(self.backup_report(archive_args, 1)["issues"][0]["reason"], "archive-bytes-missing")
        self.assertEqual(self.backup_report(["--archive", "beta=" + str(archive)], 1)["files"], [])
        other = donor.with_name(donor.name + ".bak-pre-debouncefifo.upgrade.2")
        other.write_bytes(good)
        self.assertEqual(self.backup_report(archive_args)["files"][0]["archive_file"], "upgrade2")
        extra = slot.with_name(slot.name + ".2")
        extra.write_bytes(good)
        self.assertEqual(self.backup_report(archive_args, 1)["issues"][0]["file"], "install2")
        extra.unlink()
        slot.write_bytes(bytes([good[0] ^ 1]) + good[1:])
        self.assertEqual(self.backup_report(archive_args, 1)["issues"][0]["reason"], "unexpected-or-changed-file")
        slot.unlink()
        worker = self.roots["beta"] / RUN
        old = worker.read_bytes()
        worker.write_bytes(old + b"# changed")
        held = self.backup_report(archive_args, 1)
        self.assertEqual((held["issues"][0]["label"], held["files"]), ("beta", []))
        worker.write_bytes(old)
        self.assertEqual(self.backup_report(archive_args)["state"], "covered")
        invalid = call("rehearse-backups", self.plan, "--through-wave", 1, "--archive", self.bind[0], *self.bind)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("archive-overlaps-current-checkout", invalid.stderr)

    def test_zero_slot_reserve_and_budget_validation(self):
        alpha = self.roots["alpha"] / BASE
        for i in range(1, 8):
            slot = alpha.with_name(alpha.name + ".bak-pre-debouncefifo" + ("." + str(i) if i > 1 else ""))
            slot.write_bytes(b"distinct")
        self.create(profile="fifo")
        self.set_budget(slots=1)
        blocked = self.wave(expect=1)
        self.assertEqual(blocked["volumes"][0]["failures"][0]["reason"], "slot-reserve")
        self.set_budget(slots=0)
        self.assertEqual(self.wave()["volumes"][0]["targets"][0]["free_slots_after"], 0)
        for budget in ({"available": True}, {"reserve": -1}, {"members": ["alpha", "alpha"]},
                       {"members": ["beta"]}, {"slots": 9}):
            self.set_budget(**budget)
            result = call("wave", self.plan, "--wave", 1, "--budget", self.budget, *self.bind)
            self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(call("attest", self.plan, "--through-wave", 9, *self.bind).returncode, 2)

    def test_uncertain_backup_before_rename_requires_operator_rollback_intent(self):
        self.create()
        self.apply("alpha", DEBOUNCE, BASE)
        router = self.roots["alpha"] / RUN
        copy = router.with_name("run.py.bak-pre-overflowrouter")
        # Exact crash image after the installer's exclusive backup, before replace.
        shutil.copyfile(router, copy)
        result = decoded(call("recover", self.plan, *self.bind), 1)
        self.assertEqual((result["completed"], result["reason"]), (1, "backup-written-or-target-restored"))
        self.assertNotIn("rollback", result)
        self.assertEqual(self.wave(expect=1)["reason"], result["reason"])
        known = decoded(call("recover", self.plan, "--rollback-started", *self.bind))
        self.assertEqual(known["state"], "rolling-back")
        self.assertEqual([r["patch"] for r in known["rollback"]], ["debounce"])
        self.assertNotIn("resume", known)
        copy.write_bytes(b"unrecognized")
        held = decoded(call("recover", self.plan, "--rollback-started", *self.bind), 1)
        self.assertEqual(held["reason"], "unknown-target-or-backup")

    def test_held_scenario_exposes_no_forward_instructions(self):
        self.create()
        good = self.directory / "ready.json"
        shutil.copyfile(self.plan, good)
        self.create(pinned=True, expected=1)
        self.assertEqual(self.wave(expect=1)["eligible"], [])
        report = decoded(call("compare", good, self.plan))
        bad = report["right"]
        self.assertFalse(bad["ready"])
        self.assertEqual(bad["rollout_order"], [])
        self.assertEqual(bad["withheld_transitions"], 2)
        self.assertEqual(len(report["left"]["rollout_order"]), 4)


if __name__ == "__main__":
    unittest.main()
