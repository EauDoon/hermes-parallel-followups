"""Successor plans must start from every byte committed by the retreat projection."""
from contextlib import redirect_stdout
import io
import json
import shutil
import sys
import unittest
from unittest.mock import patch

from test_installer_status import ROOT
from test_rehearsal import BASE, RUN, call, decoded, inventory, site
from test_rehearsal_waves import DEBOUNCE, ROUTER, WaveFixture


class ReplanTests(WaveFixture):
    def setUp(self):
        super().setUp()
        self.create()
        for label in self.roots:
            self.apply(label, DEBOUNCE, BASE)
            self.apply(label, ROUTER, RUN)
        self.report = self.directory / "retreat.json"
        self.report.write_text(call("rehearse-retreat", self.plan, "--keep-through", 1, *self.bind).stdout,
                               encoding="utf-8")
        self.manifest = self.directory / "next.json"
        self.sites = [site("alpha", "fifo", 2), site("beta", "parallel", 1)]
        self.set_manifest(self.sites)
        self.router = self.roots["beta"] / RUN
        self.slot = self.router.with_name(self.router.name + ".bak-pre-overflowrouter")
        self.args = ["replan-retreat", self.plan, self.report, "--manifest", self.manifest]

    def set_manifest(self, sites):
        self.manifest.write_text(json.dumps({"format": "hermes.rollout/v2", "sites": sites}), encoding="utf-8")

    def restore_receiver(self):
        fifo = self.roots["beta"] / BASE
        shutil.copyfile(self.slot, self.router)
        shutil.copyfile(fifo.with_name(fifo.name + ".bak-pre-debouncefifo"), fifo)

    def test_successor_reuses_evidence_and_is_a_standalone_v2_plan(self):
        self.restore_receiver()
        proof = decoded(call("verify-retreat", self.plan, self.report, *self.bind))
        baseline = {k: inventory(v) for k, v in self.roots.items()}
        result = call(*self.args, "--expect-id", proof["report_id"], *self.bind)
        successor = decoded(result)
        ordinary = call("plan", "--manifest", self.manifest, *self.bind)
        self.assertEqual(result.stdout, ordinary.stdout)
        self.assertEqual(successor["targets"]["beta"]["router"]["before"]["install1"],
                         successor["targets"]["beta"]["router"]["before"]["target"])
        out = self.directory / "successor.json"
        out.write_text(result.stdout, encoding="utf-8")
        self.assertTrue(decoded(call("show", out))["ready"])
        wave = decoded(call("wave", out, "--wave", 1, "--budget", self.budget, *self.bind))
        self.assertEqual((wave["state"], wave["volumes"][0]["additional_backup_bytes"]), ("admitted", 0))
        self.assertEqual(baseline, {k: inventory(v) for k, v in self.roots.items()})

    def test_pending_partial_pin_cohort_and_policy_failures_withhold_plan(self):
        for expected in ("pending", "partial"):
            result = decoded(call(*self.args, *self.bind), 1)
            self.assertEqual(result["receiver"]["state"], expected)
            self.assertNotIn("format", result)
            shutil.copyfile(self.slot, self.router)
        self.restore_receiver()
        bad_pin = decoded(call(*self.args, "--expect-id", "0" * 64, *self.bind), 1)
        self.assertEqual(bad_pin["receiver"]["reason"], "expected-report-id-mismatch")
        self.set_manifest([site("alpha", "fifo")])
        self.assertIn("successor-sites-must-match-predecessor", call(*self.args, *self.bind).stderr)
        self.set_manifest([site("alpha", "fifo", pinned=True), site("beta", "parallel", 2)])
        blocked = decoded(call(*self.args, *self.bind), 1)
        self.assertEqual(blocked["reason"], "successor-rehearsal-blocked")
        self.assertNotIn("targets", blocked)

    def test_planner_read_after_receiver_refresh_cannot_start_a_new_lineage(self):
        self.restore_receiver()
        trusted = decoded(call(*self.args, *self.bind))
        original_bytes = self.slot.read_bytes()
        with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
            import rehearse
            import rehearsal_replan
        ordinary = rehearsal_replan.plan

        def publish_then_plan(sites, roots):
            self.slot.unlink()
            return ordinary(sites, roots)

        output = io.StringIO()
        with patch.object(rehearsal_replan, "plan", publish_then_plan), redirect_stdout(output):
            code = rehearse.main(list(map(str, [*self.args, *self.bind])))
        held = json.loads(output.getvalue())
        self.assertEqual((code, held["reason"]), (1, "successor-baseline-changed"))
        self.assertEqual([(d["label"], d["patch"], d["file"], d["observed"]) for d in held["differences"]],
                         [("beta", "router", "install1", None)])
        self.assertNotIn("targets", held)
        wrong = decoded(call("plan", "--manifest", self.manifest, *self.bind))
        self.assertNotEqual(wrong["id"], trusted["id"])
        lost = decoded(call(*self.args, *self.bind), 1)
        self.assertEqual(lost["receiver"]["state"], "diverged")
        self.slot.write_bytes(original_bytes)
        self.assertEqual(decoded(call(*self.args, *self.bind)), trusted)


if __name__ == "__main__":
    unittest.main()
