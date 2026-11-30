"""Operator-level wave admission, attestation and uncertain recovery boundaries."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_installer_status import DEBOUNCE, ROUTER, unpatched
from test_rehearsal import BASE, RUN, call, decoded, inventory, site


class WaveTests(unittest.TestCase):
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
