"""Successor plans must start from every byte committed by the retreat projection."""
from contextlib import redirect_stdout
import hashlib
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

    def test_archive_review_finds_wrong_policy_and_lost_slot_without_checkouts(self):
        self.restore_receiver()
        intended = self.directory / "intended.json"
        intended.write_bytes(self.manifest.read_bytes())
        genuine = self.directory / "genuine.json"
        genuine.write_text(call(*self.args, *self.bind).stdout, encoding="utf-8")
        self.set_manifest([site("alpha", "fifo"), site("beta", "parallel", 2)])
        swapped = self.directory / "swapped.json"
        swapped.write_text(call(*self.args, *self.bind).stdout, encoding="utf-8")
        self.slot.unlink()
        both = self.directory / "both.json"
        both.write_text(call("plan", "--manifest", self.manifest, *self.bind).stdout, encoding="utf-8")
        self.set_manifest(self.sites)
        lost = self.directory / "lost.json"
        lost.write_text(call("plan", "--manifest", self.manifest, *self.bind).stdout, encoding="utf-8")

        for label, root in self.roots.items():
            root.rename(self.directory / ("withdrawn-" + label))
        args = ["review-successor", self.plan, self.report]
        accepted = decoded(call(*args, genuine, "--manifest", intended))
        self.assertEqual((accepted["state"], accepted["observation"]), ("consistent", "archived-files-only"))
        baseline = decoded(call(*args, lost, "--manifest", intended), 1)
        self.assertEqual(baseline["policy_differences"], [])
        self.assertEqual([(d["label"], d["patch"], d["file"], d["observed"]) for d in baseline["baseline_differences"]],
                         [("beta", "router", "install1", None)])
        policy = decoded(call(*args, swapped, "--manifest", intended), 1)
        self.assertEqual(policy["baseline_differences"], [])
        self.assertEqual([(d["label"], d["field"], d["expected"], d["recorded"]) for d in policy["policy_differences"]],
                         [("alpha", "wave", 2, 1), ("beta", "wave", 1, 2)])
        compound = decoded(call(*args, both, "--manifest", intended), 1)
        self.assertEqual(compound["policy_differences"], policy["policy_differences"])
        self.assertEqual(compound["baseline_differences"], baseline["baseline_differences"])
        # Reparse an archive restored under unrelated names and a reordered manifest.
        restored = self.directory / "restored"
        restored.mkdir()
        for source in (self.plan, self.report, genuine):
            value = json.loads(source.read_text(encoding="utf-8"))
            (restored / source.name).write_text(json.dumps(value), encoding="utf-8")
        self.set_manifest(list(reversed(self.sites)))
        again = decoded(call("review-successor", restored / self.plan.name, restored / self.report.name,
                             restored / genuine.name, "--manifest", self.manifest))
        self.assertEqual(again, accepted)

    def test_archive_review_distinguishes_consistency_from_pinned_identity(self):
        self.restore_receiver()
        candidate = decoded(call(*self.args, *self.bind))
        path = self.directory / "candidate.json"
        path.write_text(json.dumps(candidate), encoding="utf-8")
        args = ["review-successor", self.plan, self.report, path, "--manifest", self.manifest]
        def canonical(obj):
            data = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
            return hashlib.sha256(data).hexdigest()

        saved = json.loads(self.report.read_text(encoding="utf-8"))
        pinned = ["--expect-report-id", canonical(saved), "--expect-successor-id", candidate["id"]]
        self.assertEqual(decoded(call(*args, *pinned))["state"], "consistent")
        # Reviewing the archive alone cannot remeasure a historical byte count.
        saved["restores"][0]["bytes"] += 1
        self.report.write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(decoded(call(*args))["state"], "consistent")
        self.assertEqual(decoded(call(*args, *pinned), 1)["pin_mismatches"], ["report"])
        candidate["installers"]["router"] = "2" * 64
        candidate["id"] = canonical({k: v for k, v in candidate.items() if k != "id"})
        path.write_text(json.dumps(candidate), encoding="utf-8")
        self.assertEqual(decoded(call(*args, *pinned), 1)["pin_mismatches"], ["report", "successor"])
        candidate["id"] = "0" * 64
        path.write_text(json.dumps(candidate), encoding="utf-8")
        self.assertEqual(call(*args).returncode, 2)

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


class ArchiveWitnessTests(WaveFixture):
    def test_repeated_restored_digest_requires_one_length(self):
        shutil.copyfile(self.roots["alpha"] / BASE, self.roots["beta"] / BASE)
        self.create(profile="fifo")
        for label in self.roots:
            self.apply(label, DEBOUNCE, BASE)
        report = self.directory / "retreat.json"
        saved = decoded(call("rehearse-retreat", self.plan, "--keep-through", 0, *self.bind))
        first, second = saved["restores"]
        self.assertEqual(first["restored_sha256"], second["restored_sha256"])
        for root in self.roots.values():
            target = root / BASE
            shutil.copyfile(target.with_name(target.name + ".bak-pre-debouncefifo"), target)
        manifest = self.directory / "manifest.json"
        successor = self.directory / "successor.json"
        successor.write_text(call("plan", "--manifest", manifest, *self.bind).stdout, encoding="utf-8")
        args = ["review-successor", self.plan, report, successor, "--manifest", manifest]
        report.write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(decoded(call(*args))["state"], "consistent")
        second["bytes"] += 1
        report.write_text(json.dumps(saved), encoding="utf-8")
        result = call(*args)
        self.assertEqual(result.returncode, 2)
        self.assertIn("inconsistent-retreat-witness-length", result.stderr)
        first["bytes"] = second["bytes"] = 0
        report.write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(call(*args).returncode, 2)


if __name__ == "__main__":
    unittest.main()
