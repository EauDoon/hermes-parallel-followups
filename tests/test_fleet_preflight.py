import hashlib
import json
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_installer_status import DEBOUNCE, ROUTER, ROOT, unpatched

class SavedSitePlanningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.report = Path(temp.name) / "sites.json"
        self.rows = [
            dict(label=site, patch=patch, state="CURRENT", sha256="a"*64, source="matched",
                 free_slots=dict(backup_slots=8, reverse_slots=8, upgrade_slots=8), reasons=[])
            for site in ("A", "B", "C") for patch in ("debounce", "router")
        ]
        self.rows[0]["free_slots"]["backup_slots"] = 2
        self.rows[2]["free_slots"]["reverse_slots"] = 4
        self.rows[4]["source"] = self.rows[5]["source"] = "different"

    def review(self, *args, code=1):
        data = dict(format="hermes.fleet-preflight/v1", summary={"targets": len(self.rows)}, targets=self.rows)
        self.report.write_text(json.dumps(data), encoding="utf-8")
        result = subprocess.run([sys.executable, str(ROOT / "tools/fleet_preflight.py"), "--assemble",
                                 "--current-report", str(self.report), "--expect", "parallel", "--require-pinned",
                                 "--min-free-slots", "3", "--format", "json", *args], capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        if code == 2:
            self.assertFalse(result.stdout)
            return
        return json.loads(result.stdout)

    def test_site_transitions_need_a_change_across_the_pair(self):
        self.review()
        baseline = self.report.with_name("old")
        baseline.write_bytes(self.report.read_bytes())

        def compare():
            self.review()
            cmd = [sys.executable, str(ROOT / "tools/fleet_preflight.py"), "--baseline", str(baseline),
                   "--current-report", str(self.report), "--site-summary", "--format", "json",
                   "--require-pinned", "--min-free-slots", "3"]
            result = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            return json.loads(result.stdout)["summary"]["site_transitions"]

        self.rows[0]["free_slots"]["backup_slots"] = 5
        self.rows[1]["free_slots"]["backup_slots"] = 2
        self.assertEqual(compare(), [])
        self.rows[1]["free_slots"]["backup_slots"] = 4
        self.rows[2].update(state="UNAVAILABLE", sha256=None, free_slots={})
        self.assertEqual(compare(), [dict(label="A", before="blocked", after="clear"),
                                     dict(label="B", before="clear", after="unknown")])

    def test_site_groups_are_distinct_from_target_counts(self):
        result = self.review("--site-summary")
        self.assertEqual(result["summary"]["blocked"], 3)
        self.assertEqual(result["summary"]["site_summary"], {"blocked": ["A", "C"], "clear": ["B"], "unknown": []})
        self.review("--site-summary", "--patch", "router", code=2)
        self.rows[1].update(state="UNAVAILABLE", free_slots={}, sha256=None)
        missing = self.review("--site-summary", "--reserve-sensitivity")["summary"]
        self.assertEqual(missing["site_summary"]["unknown"], ["A"])
        self.assertIsNone(missing["reserve_sensitivity"][3]["total_shortfall"])

    def test_assembly_detects_substitution_without_changing_observed_targets(self):
        self.rows = self.rows[2:4]
        accepted = self.review("--expect-label", "B", code=0)
        wrong = self.review("--expect-label", "A")
        self.assertEqual(wrong["targets"], accepted["targets"])
        self.assertEqual(wrong["summary"]["blocked"], 0)
        self.assertEqual(wrong["summary"]["coverage"], {"missing": ["A"], "unexpected": ["B"]})
        self.assertEqual(accepted["summary"]["coverage"], {"missing": [], "unexpected": []})
        self.review("--expect-label", "A", "--expect-label", "A", code=2)
        self.review("--expect-label", "a/b", code=2)

    def test_capacity_ranking_counts_both_patches_and_excludes_other_blockers(self):
        self.rows[1]["free_slots"]["reverse_slots"] = 1
        self.rows[2]["free_slots"]["upgrade_slots"] = 2
        self.rows[4]["free_slots"]["upgrade_slots"] = 2
        def order():
            return self.review("--capacity-plan", "--recovery-order")["summary"]["recovery_order"]
        self.assertEqual(order(), [{"label": "B", "slots": 1}, {"label": "A", "slots": 3}])
        self.rows[2]["free_slots"]["upgrade_slots"] = 0
        self.assertEqual(order(), [{"label": "A", "slots": 3}, {"label": "B", "slots": 3}])
        self.rows[3].update(state="UNAVAILABLE", free_slots={}, sha256=None)
        self.assertEqual(order(), [{"label": "A", "slots": 3}])
        self.review("--recovery-order", code=2)

    def test_alternative_reserves_preserve_active_checks_and_pinning(self):
        base = self.review("--capacity-plan")
        result = self.review("--capacity-plan", "--reserve-sensitivity")
        self.assertEqual(result["targets"], base["targets"])
        choices = result["summary"].pop("reserve_sensitivity")
        self.assertEqual(result, base)
        self.assertEqual(choices[2]["clear"], ["A", "B"])
        self.assertEqual(choices[3], {"minimum": 3, "clear": ["B"], "total_shortfall": 1})
        self.assertEqual(choices[5], {"minimum": 5, "clear": [], "total_shortfall": 4})
        self.rows[0]["state"] = "UNPATCHED"
        self.assertEqual(self.review("--reserve-sensitivity")["summary"]["reserve_sensitivity"][2]["clear"], ["B"])


class TargetRefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.save("base", [("router", 1), ("debounce", 5)])
        self.save("router", [("router", 5)])
        self.save("debounce", [("debounce", 6)])

    def save(self, name, values):
        rows = [dict(label="east", patch=patch, state="CURRENT", source="matched", sha256="a" * 64,
                     free_slots=dict(backup_slots=count, reverse_slots=8, upgrade_slots=8))
                for patch, count in values]
        summary = dict(targets=len(rows), inspection_requirements=dict(min_free_slots=3, require_pinned=True))
        data = dict(format="hermes.fleet-preflight/v1", summary=summary, targets=rows)
        (self.root / name).write_text(json.dumps(data), encoding="utf-8")

    def compare(self, *extra, baseline="base", capture="router", code=0):
        args = [sys.executable, str(ROOT / "tools/fleet_preflight.py"), "--baseline", baseline,
                "--current-report", capture, "--reuse-requirements", "--refresh-targets", "--format", "json"]
        r = subprocess.run([*args, *extra], capture_output=True, text=True, cwd=self.root)
        self.assertEqual(r.returncode, code, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        if code == 2:
            self.assertFalse(r.stdout)
            return
        return json.loads(r.stdout)

    def test_partial_replacement_rechecks_unsupplied_targets(self):
        incomplete = self.compare(capture="debounce", code=1)
        self.assertEqual(incomplete["summary"]["blocked"], 1)
        self.assertEqual(incomplete["summary"]["target_refresh"]["carried"], ["east/router"])
        complete = self.compare("--current-report", "debounce")
        self.assertEqual(complete["summary"]["blocked"], 0)
        self.compare("--current-report", "router", code=2)

    def test_required_observation_is_round_specific(self):
        first = self.compare("--require-refreshed", "east/router")
        (self.root / "combined").write_text(json.dumps(first), encoding="utf-8")
        again = self.compare("--require-refreshed", "east/router", baseline="combined", capture="debounce", code=1)
        self.assertEqual(again["summary"]["target_refresh"]["missing"], ["east/router"])
        self.assertEqual(next(r for r in again["targets"] if r["patch"] == "router")["reasons"], ["not-refreshed"])
        self.compare(capture="combined", code=2)
        self.compare("--require-refreshed", "missing/router", code=2)


class CheckpointReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.first = self.save("first")
        self.last = self.save("last")

    def save(self, name, count=4, identifier="a", omit=False):
        row = dict(label="east", patch="router", state="CURRENT", source="matched", sha256=identifier * 64,
                   free_slots=dict(backup_slots=count, reverse_slots=8, upgrade_slots=8))
        if identifier == "":
            row.update(state="UNAVAILABLE", sha256=None, free_slots={})
        summary = dict(targets=1, inspection_requirements=dict(min_free_slots=3, require_pinned=True))
        if omit:
            summary["omitted_targets"] = 1
        path = self.root / name
        path.write_text(json.dumps(dict(format="hermes.fleet-preflight/v1", summary=summary, targets=[row])),
                        encoding="utf-8")
        return path

    def review(self, *middle, code=0, continuous=False):
        args = [sys.executable, str(ROOT / "tools/fleet_preflight.py"), "--baseline", str(self.first),
                "--current-report", str(self.last), "--patch", "router", "--reuse-requirements", "--format", "json"]
        if continuous:
            args.append("--require-continuity")
        for path in middle:
            args.extend(["--checkpoint", str(path)])
        result = subprocess.run(args, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        if code == 2:
            self.assertFalse(result.stdout)
            return
        return json.loads(result.stdout)["summary"]

    def test_require_continuity_checks_every_saved_observation(self):
        self.review(continuous=True, code=2)
        self.assertEqual(self.review(self.last, continuous=True)["continuity_failures"], [])
        dip = self.save("dip", 2)
        self.assertEqual(self.review(dip, continuous=True, code=1)["continuity_failures"],
                         [dict(step=1, label="east", patch="router", reasons=["recovery-capacity"])])
        self.first = dip
        report = self.review(dip, self.save("gap", identifier=""), continuous=True, code=1)
        self.assertEqual([item["step"] for item in report["continuity_failures"]], [0, 1, 2])
        self.assertIn("inspection-unavailable", report["continuity_failures"][-1]["reasons"])
        self.assertEqual(report["blocked"], 0)

    def test_temporary_failure_and_independent_file_reversion(self):
        summary = self.review(self.save("dip", 2), self.save("new", 3, "b"))
        self.assertEqual((summary["changed"], summary["blocked"]), (0, 0))
        history = summary["history"]
        first, second = history["inspection_events"]
        self.assertEqual((first["step"], first["introduced"]), (1, ["recovery-capacity"]))
        self.assertEqual((second["step"], second["resolved"]), (2, ["recovery-capacity"]))
        self.assertEqual([(r["step"], r["returned_to_baseline"]) for r in history["digest_events"]],
                         [(2, False), (3, True)])

    def test_gap_breaks_pairing_and_incomplete_reports_are_refused(self):
        history = self.review(self.save("new", identifier="b"), self.save("gap", identifier=""))["history"]
        self.assertEqual(len(history["digest_events"]), 1)
        self.assertEqual(history["gaps"], [{"step": 2, "label": "east", "patch": "router"}])
        self.review(self.save("partial", omit=True), code=2)


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / 'gateway/platforms/base.py'
        self.base.parent.mkdir(parents=True)
        self.base.write_text(unpatched(DEBOUNCE), encoding='utf-8')
        (self.root / 'gateway/run.py').write_text(unpatched(ROUTER), encoding='utf-8')

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT/'tools/fleet_preflight.py'),
                               'alpha='+str(self.root), *args], capture_output=True, text=True)

    def test_parallel_inspection_preserves_order_and_partial_failure_against_baseline(self):
        saved = self.root / 'fleet.json'
        beta = 'beta=' + str(self.root)
        saved.write_text(self.run_cli(beta, '--format', 'json', '--expect', 'base').stdout, encoding='utf-8')
        original = self.base.read_bytes()
        args = ('beta=' + str(self.root / 'missing'), '--baseline', str(saved),
                '--reuse-requirements', '--fail-on-drift', '--format', 'jsonl')
        serial = self.run_cli(*args)
        parallel = self.run_cli(*args, '--jobs', '4')
        self.assertEqual((parallel.returncode, parallel.stdout), (1, serial.stdout), parallel.stderr)
        records = list(map(json.loads, parallel.stdout.splitlines()))
        self.assertEqual([(r['target']['label'], r['target']['patch']) for r in records[:-1]],
                         [('alpha', 'debounce'), ('alpha', 'router'), ('beta', 'debounce'), ('beta', 'router')])
        self.assertEqual(records[-1]['summary']['blocked'], 2)
        self.assertEqual(records[-1]['summary']['changed'], 2)
        self.assertEqual(self.run_cli('--jobs', '2', '--patch', 'router', '--expect', 'base').returncode, 0)
        self.assertEqual(self.base.read_bytes(), original)
        for jobs in ('0', '5', 'many'):
            result = self.run_cli('--jobs', jobs)
            self.assertEqual((result.returncode, result.stdout), (2, ''))
        archived = subprocess.run([sys.executable, str(ROOT / 'tools/fleet_preflight.py'), '--assemble',
                                   '--current-report', str(saved), '--jobs', '2'], capture_output=True, text=True)
        self.assertEqual((archived.returncode, archived.stdout), (2, ''))

    def test_profiles_scope_capacity_pin_and_redaction(self):
        r = self.run_cli('--expect','base','--format','json','--min-free-slots','8')
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        j = json.loads(r.stdout)
        self.assertEqual(j['summary']['states'], {'UNPATCHED':2})
        self.assertNotIn(str(self.root), r.stdout)
        self.assertEqual(self.run_cli('--expect','fifo','--require-pinned').returncode,1)
        r = self.run_cli('--patch','router','--expect','fifo','--format','jsonl')
        self.assertEqual(r.returncode,0)
        self.assertEqual(len(r.stdout.splitlines()),2)
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'copy')
        r = self.run_cli('--patch','debounce','--min-free-slots','8')
        self.assertEqual(r.returncode,1,r.stdout)

    def test_global_expectations_and_thresholds_survive_export_and_baseline_replay(self):
        args = ('--patch', 'router', '--format', 'json')
        baseline = self.root / 'before.json'
        for profile in ('base', 'fifo'):
            result = self.run_cli(*args, '--expect', profile, '--min-free-slots', '8')
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            row, = report['targets']
            self.assertEqual((row['expected_profile'], row['expected_state'], row['state']),
                             (profile, 'UNPATCHED', 'UNPATCHED'))
            self.assertEqual(report['summary']['inspection_requirements'],
                             {'require_pinned': False, 'min_free_slots': 8})
            baseline.write_text(result.stdout, encoding='utf-8')

        gated = ('--patch', 'router', '--expect', 'parallel', '--require-pinned',
                 '--baseline', str(baseline), '--fail-on-drift')
        result = self.run_cli(*gated, '--format', 'jsonl')
        self.assertEqual(result.returncode, 1, result.stderr)
        target, totals = map(json.loads, result.stdout.splitlines())
        self.assertEqual(target['target']['expected_state'], 'CURRENT')
        self.assertIn('profile-mismatch', target['target']['reasons'])
        self.assertEqual(totals['summary']['changed'], 0)
        self.assertTrue(totals['summary']['inspection_requirements']['require_pinned'])
        table = self.run_cli(*gated)
        self.assertIn('expected=parallel/CURRENT', table.stdout)
        self.assertIn('require_pinned=True min_free_slots=0', table.stdout)
        plain = json.loads(self.run_cli(*args).stdout)
        self.assertNotIn('expected_profile', plain['targets'][0])
        self.assertNotIn('inspection_requirements', plain['summary'])

    def test_mixed_rollout_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            canary = Path(directory) / 'canary'
            shutil.copytree(self.root, canary)
            subprocess.run([sys.executable, str(DEBOUNCE), str(canary / 'gateway/platforms/base.py')], check=True,
                           capture_output=True)
            sites = ('canary=' + str(canary), '--format', 'json')
            passed = self.run_cli(*sites, '--expect', 'base', '--expect-site', 'canary=fifo')
            self.assertEqual(passed.returncode, 0, passed.stderr)
            rows = json.loads(passed.stdout)['targets']
            self.assertEqual([(r['label'], r['patch'], r['expected_state'], r['state']) for r in rows], [
                ('alpha', 'debounce', 'UNPATCHED', 'UNPATCHED'), ('alpha', 'router', 'UNPATCHED', 'UNPATCHED'),
                ('canary', 'debounce', 'CURRENT', 'CURRENT'), ('canary', 'router', 'UNPATCHED', 'UNPATCHED')])
            failed = self.run_cli(*sites, '--expect-site', 'alpha=base', '--expect-site', 'canary=parallel')
            self.assertEqual(failed.returncode, 1, failed.stderr)
            self.assertEqual([(r['label'], r['patch']) for r in json.loads(failed.stdout)['targets'] if r['reasons']],
                             [('canary', 'router')])
            for options in (['alpha=base'], ['other=fifo'], ['canary=unknown'], ['alpha=base', 'alpha=fifo']):
                args = [arg for value in options for arg in ('--expect-site', value)]
                invalid = self.run_cli(*sites, *args)
                self.assertEqual((invalid.returncode, invalid.stdout), (2, ''))

    def test_reuse_checks_current_files_against_saved_mixed_profiles_and_capacity(self):
        canary = self.root / 'canary'
        shutil.copytree(self.root / 'gateway', canary / 'gateway')
        target = canary / 'gateway/platforms/base.py'
        subprocess.run([sys.executable, str(DEBOUNCE), str(target)], check=True, capture_output=True)
        args = ('canary=' + str(canary), '--format', 'json')
        checks = ('--expect', 'base', '--expect-site', 'canary=fifo', '--min-free-slots', '7')
        saved = self.run_cli(*args, *checks)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        path = self.root / 'fleet.json'
        path.write_text(saved.stdout, encoding='utf-8')
        compare = (*args, '--baseline', str(path))
        passed = self.run_cli(*compare, '--reuse-requirements')
        self.assertEqual((passed.returncode, passed.stdout), (0, saved.stdout))

        target.write_bytes(self.base.read_bytes())
        for suffix in ('', '.2'):
            self.base.with_name('base.py.bak-pre-debouncefifo' + suffix).write_bytes(b'previous')
        self.assertEqual(self.run_cli(*compare).returncode, 0)
        result = self.run_cli(*compare, '--reuse-requirements')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, self.run_cli(*compare, *checks).stdout)
        rows = json.loads(result.stdout)['targets']
        self.assertEqual([(r['label'], r['patch'], r['reasons']) for r in rows if r['reasons']],
                         [('alpha', 'debounce', ['recovery-capacity']),
                          ('canary', 'debounce', ['profile-mismatch'])])
        # Rotating a failed capture leaves both requirements active even with no new drift.
        path.write_text(result.stdout, encoding='utf-8')
        repeated = self.run_cli(*compare, '--reuse-requirements')
        self.assertEqual(repeated.returncode, 1)
        self.assertEqual(json.loads(repeated.stdout)['summary']['changed'], 0)

    def test_plan_shortfall_and_keep_missing_capacity_unknown(self):
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'old')
        args = ('--capacity-plan', '--min-free-slots', '8')
        result = self.run_cli(*args, '--format', 'json')
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        plan = report['summary']['capacity_plan']
        self.assertEqual(plan['known_shortfall'], dict(backup_slots=1, upgrade_slots=0, reverse_slots=0))
        self.assertEqual(plan['total_shortfall'], 1)
        self.assertEqual(report['targets'][0]['slot_shortfall'], plan['known_shortfall'])
        (self.root / 'gateway/run.py').rename(self.root / 'archived')
        partial = json.loads(self.run_cli(*args, '--format', 'json').stdout)
        self.assertIsNone(partial['targets'][1]['slot_shortfall'])
        self.assertEqual(partial['summary']['capacity_plan'], dict(plan, unknown_targets=1, total_shortfall=None))
        self.assertEqual(self.run_cli('--capacity-plan').returncode, 2)

    def test_inspection_changes_apply_current_minimum_and_ignore_drift_for_clearance(self):
        saved = self.root / 'prior.json'
        backup = self.base.with_name('base.py.bak-pre-debouncefifo')
        backup.write_bytes(b'old')
        saved.write_text(self.run_cli('--min-free-slots', '7', '--format', 'json').stdout, encoding='utf-8')
        backup.rename(self.root / 'archived')
        args = ('--inspection-changes', '--baseline', str(saved), '--min-free-slots', '8', '--fail-on-drift')
        result = self.run_cli(*args, '--format', 'jsonl')
        self.assertEqual(result.returncode, 1, result.stderr)
        first, second, footer = map(json.loads, result.stdout.splitlines())
        self.assertEqual(first['target']['inspection_change'],
                         dict(status='cleared', introduced=[], resolved=['recovery-capacity']))
        self.assertEqual(first['target']['reasons'], ['baseline-drift'])
        self.assertEqual(second['target']['inspection_change']['status'], 'still-clear')
        self.assertEqual(footer['summary']['inspection_changes']['cleared'], 1)
        self.assertIn('resolved=recovery-capacity', self.run_cli(*args).stdout)
        self.assertEqual(self.run_cli('--inspection-changes').returncode, 2)

    def test_compare_saved_reports_recomputes_gates_without_checkouts(self):
        previous, later = self.root / 'before.json', self.root / 'after.jsonl'
        previous.write_text(self.run_cli('--expect', 'base', '--min-free-slots', '8',
                                         '--format', 'json').stdout, encoding='utf-8')
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'old')
        capture = self.run_cli('--format', 'jsonl', '--expect', 'parallel')
        self.assertEqual(capture.returncode, 1)
        later.write_text(capture.stdout, encoding='utf-8')
        args = ('--baseline', str(previous), '--reuse-requirements', '--fail-on-drift')
        expected = self.run_cli(*args, '--format', 'json')
        (self.root / 'gateway').rename(self.root / 'archived')
        cmd = [sys.executable, str(ROOT/'tools/fleet_preflight.py'), '--current-report', str(later), *args]
        result = subprocess.run([*cmd, '--format', 'json'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['summary'].pop('inspection_source'), 'saved-report')
        self.assertEqual(report, json.loads(expected.stdout))
        self.assertEqual([r['reasons'] for r in report['targets']], [['recovery-capacity', 'baseline-drift'], []])
        table = subprocess.run(cmd, capture_output=True, text=True)
        self.assertIn('inspection_source=saved-report', table.stdout)
        self.assertIn('backup_slots=8->7', table.stdout)
        self.assertEqual(later.read_text(encoding='utf-8'), capture.stdout)
        self.assertEqual(self.run_cli('--current-report', str(later), *args).returncode, 2)

    def test_collect_saved_sites_matches_combined_inspection_and_rejects_overlap(self):
        other = self.root / 'other'
        shutil.copytree(self.root / 'gateway', other / 'gateway')
        beta = 'beta=' + str(other)
        baseline, a, b = (self.root / name for name in ('before.json', 'a.json', 'b.jsonl'))
        baseline.write_text(self.run_cli(beta, '--expect', 'base', '--min-free-slots', '8',
                                         '--format', 'json').stdout, encoding='utf-8')
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'old')
        cli = [sys.executable, str(ROOT / 'tools/fleet_preflight.py')]
        a.write_text(self.run_cli('--format', 'json').stdout, encoding='utf-8')
        b.write_text(subprocess.check_output([*cli, beta, '--format', 'jsonl'], text=True), encoding='utf-8')
        args = ['--baseline', str(baseline), '--reuse-requirements', '--fail-on-drift', '--format', 'json']
        live = json.loads(self.run_cli(beta, *args).stdout)
        self.assertEqual((live['summary']['targets'], live['summary']['blocked']), (4, 1))
        for left, right in ((a, b), (b, a), (a, a), (baseline, b)):
            result = subprocess.run([*cli, *args, '--current-report', str(left), '--current-report', str(right)],
                                    capture_output=True, text=True)
            if left == right or left == baseline:
                self.assertEqual((result.returncode, result.stdout), (2, ''))
                self.assertIn('repeated labels', result.stderr)
            else:
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report['summary'].pop('inspection_source'), 'saved-report')
                self.assertEqual(report, live)

    def test_assemble_first_baseline_from_disjoint_captures_and_replay_requirements(self):
        cli = [sys.executable, str(ROOT / 'tools/fleet_preflight.py')]
        def run(*args):
            return subprocess.run([*cli, *args], capture_output=True, text=True)

        beta = 'beta=' + str(self.root)
        a, b, first = (self.root / name for name in ('alpha.json', 'beta.jsonl', 'first.json'))
        a.write_text(self.run_cli('--format', 'json', '--expect', 'parallel').stdout, encoding='utf-8')
        b.write_text(run(beta, '--format', 'jsonl').stdout, encoding='utf-8')
        checks = ['--expect', 'base', '--expect-site', 'beta=fifo', '--min-free-slots', '8']
        live = self.run_cli(beta, *checks, '--format', 'json')
        (self.root / 'gateway').rename(self.root / 'archived')
        reports = ['--current-report', str(b), '--current-report', str(a)]
        result = run('--assemble', *reports, *checks, '--format', 'json')
        self.assertEqual(result.returncode, 1, result.stderr)
        first.write_text(result.stdout, encoding='utf-8')
        report = json.loads(result.stdout)
        self.assertEqual(report['summary'].pop('inspection_source'), 'saved-report')
        self.assertEqual(report, json.loads(live.stdout))
        self.assertEqual([(r['label'], r['patch']) for r in report['targets'] if r['reasons']],
                         [('beta', 'debounce')])
        replay = run(*reports, '--baseline', str(first), '--reuse-requirements', '--format', 'json')
        self.assertEqual((replay.returncode, replay.stdout), (1, result.stdout))
        clean = run('--assemble', *reports, '--expect', 'base', '--format', 'jsonl')
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual(json.loads(clean.stdout.splitlines()[-1])['summary']['targets'], 4)
        for extra in (['--baseline', str(first)], ['--current-report', str(a)], ['--fail-on-drift'],
                      ['--reuse-requirements'], ['--patch', 'router']):
            invalid = run('--assemble', *reports, *extra)
            self.assertEqual((invalid.returncode, invalid.stdout), (2, ''))
        self.assertEqual(run('--assemble', beta).returncode, 2)
        self.assertEqual(run(*reports).returncode, 2)

    def test_join_single_patch_captures_matches_the_original_fleet(self):
        prior = json.loads(self.run_cli('--expect', 'base', '--format', 'json').stdout)
        first, second = self.root / 'debounce.json', self.root / 'router.jsonl'
        left, right = prior['targets']
        first.write_text(json.dumps({**prior, 'targets': [left], 'summary': {'targets': 1}}), encoding='utf-8')
        def save(row):
            second.write_text(''.join(json.dumps({'format': prior['format'], key: value}) + '\n'
                                      for key, value in [('target', row), ('summary', {'targets': 1})]),
                              encoding='utf-8')
        save(right)
        cli = [sys.executable, str(ROOT / 'tools/fleet_preflight.py'), '--assemble', '--reuse-requirements',
               '--current-report', str(first), '--current-report', str(second), '--format', 'json']
        def run(*args):
            return subprocess.run([*cli, *args], text=True, capture_output=True)
        joined = run('--join-patches')
        self.assertEqual(joined.returncode, 0, joined.stderr)
        result = json.loads(joined.stdout)
        self.assertEqual(result['summary'].pop('inspection_source'), 'saved-report')
        self.assertEqual(result, prior)
        self.assertEqual(run().returncode, 2)
        for invalid in (left, {**right, 'label': 'missing'}, {**right, 'expected_profile': 'fifo'}):
            save(invalid)
            refused = run('--join-patches')
            self.assertEqual((refused.returncode, refused.stdout), (2, ''))

    def test_check_requirements_detects_policy_changes_even_when_observations_match(self):
        prior, current = self.root / 'prior.json', self.root / 'current.json'
        saved = self.run_cli('--expect', 'base', '--min-free-slots', '3', '--format', 'json')
        self.assertEqual(saved.returncode, 0, saved.stderr)
        prior.write_text(saved.stdout, encoding='utf-8')
        report = json.loads(saved.stdout)
        report['summary']['inspection_requirements']['min_free_slots'] = 1
        for row in report['targets']:
            row['expected_profile'] = 'fifo'
            if row['patch'] == 'debounce':
                row['expected_state'] = 'CURRENT'
        current.write_text(json.dumps(report), encoding='utf-8')
        args = [sys.executable, str(ROOT/'tools/fleet_preflight.py'), '--baseline', str(prior),
                '--current-report', str(current), '--reuse-requirements', '--format', 'json']
        self.assertEqual(subprocess.run(args, capture_output=True).returncode, 0)
        result = subprocess.run([*args, '--check-requirements'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        summary = json.loads(result.stdout)['summary']
        self.assertEqual((summary['changed'], summary['blocked']), (0, 0))
        self.assertEqual(summary['inspection_requirements']['min_free_slots'], 3)
        self.assertEqual(summary['requirement_changes'], {
            'min_free_slots': {'before': 3, 'after': 1},
            'profiles': {'alpha': {'before': 'base', 'after': 'fifo'}}})
        current.write_text(saved.stdout, encoding='utf-8')
        self.assertEqual(subprocess.run([*args, '--check-requirements'], capture_output=True).returncode, 0)

    def test_profile_fit_keeps_failures_and_skips_ranking_incomplete_inspections(self):
        result = self.run_cli('beta=' + str(self.root / 'missing'), '--profile-fit',
                              '--format', 'json', '--expect', 'parallel')
        self.assertEqual(result.returncode, 1, result.stderr)
        summary = json.loads(result.stdout)['summary']
        self.assertEqual(summary['blocked'], 4)
        self.assertEqual(summary['profile_fit']['alpha'], {
            'closest': ['base'], 'differences': {'base': [], 'fifo': ['debounce'],
                                                 'parallel': ['debounce', 'router']}})
        self.assertIsNone(summary['profile_fit']['beta'])
        self.assertEqual(self.run_cli('--profile-fit', '--patch', 'router').returncode, 2)

    def test_retire_declares_exact_removals_without_losing_the_drift_gate(self):
        prior = self.root / 'baseline.json'
        prior.write_text(self.run_cli('beta=' + str(self.root), '--expect', 'base', '--min-free-slots', '7',
                                      '--format', 'json').stdout, encoding='utf-8')
        args = ('--baseline', str(prior), '--reuse-requirements', '--compare-membership', '--format', 'json')
        result = self.run_cli(*args, '--retire-site', 'beta', '--fail-on-drift')
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['summary']['retired_sites'], ['beta'])
        self.assertEqual(data['summary']['inspection_requirements']['min_free_slots'], 7)
        self.assertTrue(data['summary']['membership']['drift_gate_failed'])
        self.assertEqual(data['summary']['blocked'], 0)
        for extra in ((), ('--retire-site', 'alpha'), ('--retire-site', 'beta', '--retire-site', 'beta')):
            refused = self.run_cli(*args, *extra)
            self.assertEqual((refused.returncode, refused.stdout), (2, ''))

    def test_extract_one_patch_validates_the_whole_source_before_reusing_checks(self):
        prior = self.root / 'both.json'
        data = json.loads(self.run_cli('--expect', 'fifo', '--format', 'json').stdout)
        prior.write_text(json.dumps(data), encoding='utf-8')
        def extract(patch):
            return subprocess.run([sys.executable, str(ROOT / 'tools/fleet_preflight.py'), '--assemble',
                                   '--current-report', str(prior), '--extract-patch', '--patch', patch,
                                   '--reuse-requirements', '--format', 'json'], text=True, capture_output=True)
        router = extract('router')
        self.assertEqual(router.returncode, 0, router.stderr)
        result = json.loads(router.stdout)
        self.assertEqual(result['targets'], data['targets'][1:])
        self.assertEqual(result['summary']['excluded_patch_targets'], 1)
        self.assertEqual(extract('debounce').returncode, 1)
        self.assertEqual(extract('both').returncode, 2)
        data['targets'][0].update(expected_profile='base', expected_state='UNPATCHED')
        prior.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(extract('router').returncode, 2)

    def test_onboard_requires_exact_additions_and_keeps_existing_checks(self):
        prior = self.root / 'baseline.json'
        prior.write_text(self.run_cli('--expect', 'base', '--min-free-slots', '7',
                                      '--format', 'json').stdout, encoding='utf-8')
        args = ('beta=' + str(self.root), '--baseline', str(prior), '--reuse-requirements',
                '--compare-membership', '--onboard-site', 'beta=fifo')
        result = self.run_cli(*args, '--format', 'json')
        self.assertEqual(result.returncode, 1, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['summary']['membership']['added'], ['beta'])
        self.assertEqual(data['summary']['inspection_requirements']['min_free_slots'], 7)
        self.assertEqual([r['reasons'] for r in data['targets']], [[], [], ['profile-mismatch'], []])
        for extra in (('--onboard-site', 'alpha=base'), ('--onboard-site', 'beta=fifo'),
                      ('gamma=' + str(self.root),), ('--retry-blocked',)):
            refused = self.run_cli(*args, *extra)
            self.assertEqual((refused.returncode, refused.stdout), (2, ''))

    def test_refresh_carries_blockers_and_replaces_selected_observations(self):
        prior, capture = self.root / 'prior.json', self.root / 'retry.jsonl'
        data = json.loads(self.run_cli('beta=' + str(self.root), '--min-free-slots', '8',
                                       '--format', 'json').stdout)
        for row in data['targets']:
            row['free_slots']['backup_slots'] = 1
        prior.write_text(json.dumps(data), encoding='utf-8')
        capture.write_text(self.run_cli('--format', 'jsonl').stdout, encoding='utf-8')
        args = [sys.executable, str(ROOT / 'tools/fleet_preflight.py'), '--refresh-sites',
                '--baseline', str(prior), '--current-report', str(capture),
                '--reuse-requirements', '--format', 'json']
        result = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['summary']['refreshed_sites'], ['alpha'])
        self.assertEqual(report['summary']['carried_sites'], ['beta'])
        self.assertEqual([r['reasons'] for r in report['targets']],
                         [[], [], ['recovery-capacity'], ['recovery-capacity']])
        data['summary']['omitted_targets'] = 2
        prior.write_text(json.dumps(data), encoding='utf-8')
        refused = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual((refused.returncode, refused.stdout), (2, ''))

    def test_retry_blocked_rechecks_whole_sites_using_observations(self):
        source = self.root / 'full.json'
        args = ('beta=' + str(self.root), '--baseline', str(source), '--reuse-requirements', '--retry-blocked')
        prior = json.loads(self.run_cli(args[0], '--min-free-slots', '8', '--format', 'json').stdout)
        prior['targets'][0]['reasons'] = ['baseline-drift']
        source.write_text(json.dumps(prior), encoding='utf-8')
        self.assertEqual(self.run_cli(*args).returncode, 2)
        prior['targets'][2]['free_slots']['backup_slots'] = 7
        source.write_text(json.dumps(prior), encoding='utf-8')
        result = self.run_cli(*args, '--jobs', '2', '--format', 'json')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['summary']['retried_sites'], ['beta'])
        self.assertEqual(report['summary']['omitted_targets'], 2)
        self.assertEqual([t['label'] for t in report['targets']], ['beta', 'beta'])
        self.assertEqual(report['targets'][0]['free_slot_changes']['backup_slots'], {'before': 7, 'after': 8})
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'copy')
        blocked = self.run_cli(*args)
        self.assertEqual(blocked.returncode, 1)
        self.assertIn('retried_sites=beta', blocked.stdout)
        self.assertIn('recovery-capacity', blocked.stdout)
        for extra in (('--baseline-subset',), ('--patch', 'router')):
            self.assertEqual(self.run_cli(*args, *extra).returncode, 2)
        self.assertEqual(self.run_cli(*args[1:]).returncode, 2)
        self.assertEqual(json.loads(source.read_text(encoding='utf-8')), prior)

    def test_assemble_inherits_compatible_requirements_and_recomputes_results(self):
        cli = [sys.executable, str(ROOT / 'tools/fleet_preflight.py')]
        def run(*args):
            return subprocess.run([*cli, *args], capture_output=True, text=True)

        a, b = self.root / 'a.json', self.root / 'b.jsonl'
        limits = ['--min-free-slots', '8']
        record = json.loads(self.run_cli(*limits, '--format', 'json', '--expect', 'base').stdout)
        record['targets'][0]['reasons'] = ['old-result']
        a.write_text(json.dumps(record), encoding='utf-8')
        b.write_text(run('beta=' + str(self.root), *limits, '--format', 'jsonl',
                         '--expect', 'fifo').stdout, encoding='utf-8')
        reports = ['--assemble', '--current-report', str(b), '--current-report', str(a), '--format', 'json']
        expected = run(*reports, *limits, '--expect', 'base', '--expect-site', 'beta=fifo')
        result = run(*reports, '--reuse-requirements')
        self.assertEqual((result.returncode, result.stdout), (1, expected.stdout), result.stderr)
        self.assertEqual(json.loads(result.stdout)['summary']['blocked'], 1)
        for extra in (['--expect', 'base'], ['--min-free-slots', '8'], ['--require-pinned']):
            bad = run(*reports, '--reuse-requirements', *extra)
            self.assertEqual((bad.returncode, bad.stdout), (2, ''))
        for checks in (['--min-free-slots', '7', '--expect', 'base'], [*limits, '--require-pinned', '--expect', 'base'],
                       limits, []):
            a.write_text(self.run_cli(*checks, '--format', 'json').stdout, encoding='utf-8')
            bad = run(*reports, '--reuse-requirements')
            self.assertEqual((bad.returncode, bad.stdout), (2, ''))

    def test_rename_preserves_observations_and_checks_without_mutating_prior_report(self):
        prior = self.root / 'old.json'
        cmd = [sys.executable, str(ROOT / 'tools/fleet_preflight.py')]
        capture = subprocess.run([*cmd, 'north=' + str(self.root), 'south=' + str(self.root),
                                  '--expect', 'base', '--expect-site', 'south=fifo',
                                  '--format', 'json'], text=True, capture_output=True)
        self.assertEqual(capture.returncode, 1, capture.stderr)
        old = capture.stdout
        prior.write_text(old, encoding='utf-8')
        sites = ('beta=' + str(self.root), '--baseline', str(prior), '--reuse-requirements', '--fail-on-drift')
        pairs = ('--rename-site', 'north=alpha', '--rename-site', 'south=beta')
        result = self.run_cli(*sites, *pairs, '--format', 'jsonl')
        self.assertEqual(result.returncode, 1, result.stderr)
        records = list(map(json.loads, result.stdout.splitlines()))
        summary = records[-1]['summary']
        self.assertEqual(summary['renamed_sites'], {'north': 'alpha', 'south': 'beta'})
        self.assertEqual((summary['blocked'], summary['changed']), (1, 0))
        self.assertEqual(records[2]['target']['reasons'], ['profile-mismatch'])
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'copy')
        table = self.run_cli(*sites, *pairs)
        self.assertIn('renamed_site=north->alpha', table.stdout)
        self.assertIn('backup_slots=8->7', table.stdout)
        self.assertIn('baseline-drift', table.stdout)
        for invalid in ('south=alpha', 'north=beta', 'unknown=beta', 'south=south'):
            bad = self.run_cli(*sites, '--rename-site', 'north=alpha', '--rename-site', invalid)
            self.assertEqual((bad.returncode, bad.stdout), (2, ''))
        self.assertEqual(prior.read_text(encoding='utf-8'), old)

    def test_saved_inspection_requires_complete_selected_targets_and_a_baseline(self):
        path = self.root / 'capture.json'
        path.write_text(self.run_cli('--patch', 'router', '--format', 'json').stdout, encoding='utf-8')
        cli = [sys.executable, str(ROOT/'tools/fleet_preflight.py')]
        current = ['--current-report', str(path)]
        both = [*current, '--baseline', str(path)]
        valid = [*both, '--patch', 'router']
        result = subprocess.run([*cli, *valid, '--format', 'jsonl'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1])['summary']['inspection_source'], 'saved-report')
        report = json.loads(path.read_text(encoding='utf-8'))
        del report['summary']
        incomplete = self.root / 'partial.json'
        incomplete.write_text(json.dumps(report), encoding='utf-8')
        for args in ([], current, both, ['--baseline', str(path), '--current-report', str(incomplete),
                                        '--patch', 'router']):
            invalid = subprocess.run([*cli, *args], capture_output=True, text=True)
            self.assertEqual((invalid.returncode, invalid.stdout), (2, ''))

    def test_subset_retries_one_target_with_saved_checks_and_counts_omissions(self):
        other = self.root / 'other'
        shutil.copytree(self.root / 'gateway', other / 'gateway')
        beta = 'beta=' + str(other)
        path = self.root / 'before.jsonl'
        capture = self.run_cli(beta, '--expect', 'base', '--expect-site', 'beta=parallel',
                               '--min-free-slots', '8', '--format', 'jsonl')
        self.assertEqual(capture.returncode, 1)
        path.write_text(capture.stdout, encoding='utf-8')
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'old')
        replay = ('--baseline', str(path), '--reuse-requirements')
        selected = (*replay, '--patch', 'debounce')
        self.assertEqual(self.run_cli(*selected).returncode, 2)
        full = self.run_cli(beta, *replay, '--format', 'json')
        expected = json.loads(full.stdout)['targets'][0]
        retry = (*selected, '--baseline-subset')
        result = self.run_cli(*retry, '--format', 'json')
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['targets'], [expected])
        self.assertEqual(expected['reasons'], ['recovery-capacity'])
        self.assertEqual(report['summary']['omitted_targets'], 3)
        self.assertIn('omitted_targets=3', self.run_cli(*retry).stdout)
        clean = self.run_cli(*replay, '--baseline-subset', '--patch', 'router', '--format', 'jsonl')
        self.assertEqual(clean.returncode, 0, clean.stderr)
        target, footer = map(json.loads, clean.stdout.splitlines())
        self.assertEqual(target['target']['expected_profile'], 'base')
        self.assertEqual(footer['summary']['omitted_targets'], 3)
        self.assertEqual(path.read_text(encoding='utf-8'), capture.stdout)

    def test_subset_requires_known_targets_and_a_complete_baseline(self):
        path = self.root / 'fleet.json'
        args = ('--baseline-subset', '--baseline', str(path))
        report = json.loads(self.run_cli('--patch', 'router', '--format', 'json').stdout)
        path.write_text(json.dumps(report), encoding='utf-8')
        for options in (('--baseline-subset',), args, (*args, '--compare-membership'),
                        (*args, '--patch', 'router', 'unknown=' + str(self.root))):
            result = self.run_cli(*options)
            self.assertEqual((result.returncode, result.stdout), (2, ''))
        report = json.loads(self.run_cli('beta=' + str(self.root), '--format', 'json').stdout)
        report['targets'].pop()
        report['summary']['targets'] = 3
        for item in (report, {'format': report['format'], 'targets': report['targets'][:2]}):
            path.write_text(json.dumps(item), encoding='utf-8')
            result = self.run_cli(*args, '--patch', 'router')
            self.assertEqual((result.returncode, result.stdout), (2, ''))

    def test_reuse_jsonl_single_patch_pin_and_independent_drift_gate(self):
        path = self.root / 'before.jsonl'
        patch = ('--patch', 'debounce')
        args = (*patch, '--baseline', str(path), '--reuse-requirements')
        path.write_text(self.run_cli(*patch, '--format', 'jsonl', '--require-pinned').stdout, encoding='utf-8')
        pinned = self.run_cli(*args)
        self.assertEqual(pinned.returncode, 1)
        self.assertIn('gate=source-not-pinned', pinned.stdout)
        self.assertIn('require_pinned=True min_free_slots=0', pinned.stdout)

        path.write_text(self.run_cli(*patch, '--format', 'jsonl', '--expect', 'base').stdout, encoding='utf-8')
        source = self.base.read_bytes()
        self.base.write_bytes(source + (b'\r\n' if b'\r\n' in source else b'\n'))
        self.assertEqual(self.run_cli(*args).returncode, 0)
        drift = self.run_cli(*args, '--fail-on-drift', '--format', 'jsonl')
        self.assertEqual(drift.returncode, 1)
        row = json.loads(drift.stdout.splitlines()[0])['target']
        self.assertEqual((row['expected_profile'], row['reasons']), ('base', ['baseline-drift']))

    def test_reuse_refuses_ambiguous_or_incomplete_requirements(self):
        path = self.root / 'saved.json'
        args = ('--baseline', str(path), '--reuse-requirements')
        original = self.run_cli('--expect', 'base', '--min-free-slots', '8', '--format', 'json').stdout
        path.write_text(original, encoding='utf-8')
        for extra in (('--expect', 'fifo'), ('--expect-site', 'alpha=base'), ('--require-pinned',),
                      ('--min-free-slots', '0'), ('--compare-membership',), ('--patch', 'router'),
                      ('extra=' + str(self.root),)):
            with self.subTest(extra=extra):
                result = self.run_cli(*args, *extra)
                self.assertEqual((result.returncode, result.stdout), (2, ''))
        self.assertEqual(self.run_cli('--reuse-requirements').returncode, 2)
        invalid = [
            lambda r: r.pop('summary'),
            lambda r: r['targets'][1].pop('expected_profile'),
            lambda r: r['targets'][1].update(expected_profile='fifo'),  # Same router state, different profile.
            lambda r: r['targets'][0].update(expected_state='CURRENT'),
            lambda r: r['summary'].update(inspection_requirements={}),
            lambda r: r['summary']['inspection_requirements'].update(require_pinned=1),
            lambda r: r['summary']['inspection_requirements'].update(min_free_slots=True),
            lambda r: r['summary']['inspection_requirements'].update(min_free_slots=9),
        ]
        for change in invalid:
            report = json.loads(original)
            change(report)
            path.write_text(json.dumps(report), encoding='utf-8')
            result = self.run_cli(*args)
            self.assertEqual((result.returncode, result.stdout), (2, ''))
            self.assertIn('cannot reuse baseline requirements', result.stderr)
        path.write_text(self.run_cli('--format', 'json').stdout, encoding='utf-8')
        self.assertIn('no inspection requirements', self.run_cli(*args).stderr)

    def test_jsonl_capture_replays_as_a_complete_baseline(self):
        path = self.root / 'baseline.jsonl'
        captured = self.run_cli('--format', 'jsonl', '--expect', 'base')
        self.assertEqual(captured.returncode, 0, captured.stderr)
        path.write_text(captured.stdout, encoding='utf-8')
        options = ('--baseline', str(path), '--fail-on-drift', '--format', 'json')
        unchanged = self.run_cli(*options)
        self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
        self.assertEqual(json.loads(unchanged.stdout)['summary']['changed'], 0)

        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'saved')
        drift = self.run_cli(*options)
        self.assertEqual(drift.returncode, 1, drift.stderr)
        debounce, router = json.loads(drift.stdout)['targets']
        self.assertEqual((debounce['changed'], debounce['reasons']), (['free_slots'], ['baseline-drift']))
        self.assertEqual(router['changed'], [])
        records = [json.loads(line) for line in captured.stdout.splitlines()]
        one, two, footer = records
        for incomplete in ([one, two], [one, footer], [one, one, footer], [footer, one, two],
                           [one, {**two, 'format': 'other'}, footer]):
            with self.subTest(records=incomplete):
                path.write_text('\n'.join(json.dumps(row) for row in incomplete), encoding='utf-8')
                refused = self.run_cli(*options)
                self.assertEqual((refused.returncode, refused.stdout), (2, ''))
                self.assertIn('cannot read a valid fleet baseline', refused.stderr)

    def test_state_transition_survives_capture_and_clears_after_rotation(self):
        capture = self.root / 'capture.jsonl'
        capture.write_text(self.run_cli('--format', 'jsonl').stdout, encoding='utf-8')
        args = ('--baseline', str(capture), '--fail-on-drift')
        router = self.root / 'gateway/run.py'
        original = router.read_bytes()
        router.unlink()
        failed = self.run_cli(*args, '--format', 'json')
        self.assertEqual(failed.returncode, 1)
        first, second = json.loads(failed.stdout)['targets']
        self.assertNotIn('state_change', first)
        self.assertEqual(second['state_change'], {'before': 'UNPATCHED', 'after': 'UNAVAILABLE'})
        self.assertNotIn('free_slot_changes', second)
        self.assertNotIn('sha256_change', second)
        self.assertIn('state=UNPATCHED->UNAVAILABLE', self.run_cli(*args).stdout)
        capture.write_text(failed.stdout, encoding='utf-8')
        router.write_bytes(original)
        recovered = self.run_cli(*args, '--format', 'jsonl')
        self.assertEqual(recovered.returncode, 1)
        row = json.loads(recovered.stdout.splitlines()[1])['target']
        self.assertEqual(row['state_change'], {'before': 'UNAVAILABLE', 'after': 'UNPATCHED'})
        self.assertNotIn('sha256_change', row)
        capture.write_text(recovered.stdout, encoding='utf-8')
        stable = self.run_cli(*args, '--format', 'json')
        self.assertEqual(stable.returncode, 0)
        self.assertNotIn('state_change', stable.stdout)

    def test_file_change_is_explainable_even_when_the_state_is_unchanged(self):
        args = ('--patch', 'debounce')
        capture = self.root / 'capture.jsonl'
        before = hashlib.sha256(self.base.read_bytes()).hexdigest()
        capture.write_text(self.run_cli(*args, '--format', 'jsonl').stdout, encoding='utf-8')
        self.base.write_text(self.base.read_text(encoding='utf-8') + '\n', encoding='utf-8')
        after = hashlib.sha256(self.base.read_bytes()).hexdigest()
        compare = (*args, '--baseline', str(capture), '--fail-on-drift')
        result = self.run_cli(*compare, '--format', 'json')
        self.assertEqual(result.returncode, 1, result.stderr)
        row, = json.loads(result.stdout)['targets']
        self.assertEqual(row['changed'], ['sha256'])
        self.assertEqual(row['sha256_change'], {'before': before, 'after': after})
        self.assertNotIn('state_change', row)
        table = self.run_cli(*compare)
        self.assertIn(f'sha256={before}->{after}', table.stdout)
        self.assertNotIn(str(self.root), table.stdout)
        lines = self.run_cli(*compare, '--format', 'jsonl').stdout
        self.assertEqual(json.loads(lines.splitlines()[0])['target'], row)
        capture.write_text(lines, encoding='utf-8')
        rotated = self.run_cli(*compare, '--format', 'json')
        self.assertEqual(rotated.returncode, 0, rotated.stderr)
        self.assertNotIn('sha256_change', rotated.stdout)

    def test_capacity_deltas_survive_transfer_and_reset_on_rotation(self):
        args = ('--patch', 'debounce')
        capture = self.root / 'before.jsonl'
        prefix = 'base.py.bak-pre-debouncefifo'
        backup = self.base.with_name(prefix)
        backup.write_bytes(b'old')
        capture.write_text(self.run_cli(*args, '--format', 'jsonl').stdout, encoding='utf-8')
        backup.unlink()
        self.base.with_name(prefix + '.upgrade').write_bytes(b'new')
        compare = (*args, '--baseline', str(capture), '--fail-on-drift')
        result = self.run_cli(*compare, '--format', 'json')
        self.assertEqual(result.returncode, 1, result.stderr)
        row, = json.loads(result.stdout)['targets']
        self.assertEqual(row['changed'], ['free_slots'])
        self.assertEqual(row['free_slot_changes'], {'backup_slots': {'before': 7, 'after': 8},
                                                     'upgrade_slots': {'before': 8, 'after': 7}})
        table = self.run_cli(*compare)
        self.assertIn('backup_slots=7->8 upgrade_slots=8->7', table.stdout)
        self.assertNotIn('reverse_slots=', table.stdout)
        self.assertNotIn(str(self.root), table.stdout)
        capture.write_text(result.stdout, encoding='utf-8')
        replay = self.run_cli(*compare, '--format', 'jsonl')
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertNotIn('free_slot_changes', json.loads(replay.stdout.splitlines()[0])['target'])
        self.base.unlink()
        unavailable = self.run_cli(*compare, '--format', 'jsonl')
        self.assertEqual(unavailable.returncode, 1, unavailable.stderr)
        row = json.loads(unavailable.stdout.splitlines()[0])['target']
        self.assertEqual(row['state'], 'UNAVAILABLE')
        self.assertNotIn('free_slot_changes', row)

    def test_table_names_only_below_minimum_families_even_without_drift(self):
        args = ('--patch', 'debounce', '--min-free-slots', '8')
        prefix = 'base.py.bak-pre-debouncefifo'
        self.base.with_name(prefix).write_bytes(b'old')
        baseline = self.root / 'before.jsonl'
        baseline.write_text(self.run_cli(*args, '--format', 'jsonl').stdout, encoding='utf-8')
        same = self.run_cli(*args, '--baseline', str(baseline))
        self.assertEqual(same.returncode, 1)
        self.assertIn('changes=none', same.stdout)
        self.assertIn('below_minimum=backup_slots:7', same.stdout)
        self.assertNotIn('below_minimum', self.run_cli('--patch', 'debounce', '--min-free-slots', '7').stdout)
        self.base.with_name(prefix + '.upgrade').write_bytes(b'new')
        changed = self.run_cli(*args, '--baseline', str(baseline))
        self.assertIn('upgrade_slots=8->7', changed.stdout)
        self.assertIn('below_minimum=backup_slots:7,upgrade_slots:7', changed.stdout)
        self.assertNotIn('reverse_slots', changed.stdout)
        self.assertNotIn(str(self.root), changed.stdout)
        self.base.unlink()
        self.assertNotIn('below_minimum', self.run_cli(*args).stdout)

    def test_unavailable_baseline_requires_explicit_null_digest(self):
        self.base.unlink()
        baseline = self.root / 'unavailable.json'
        report = json.loads(self.run_cli('--patch', 'debounce', '--format', 'json').stdout)
        args = ('--patch', 'debounce', '--baseline', str(baseline), '--format', 'json')
        self.assertIsNone(report['targets'][0]['sha256'])
        baseline.write_text(json.dumps(report), encoding='utf-8')
        replay = self.run_cli(*args)
        self.assertEqual(replay.returncode, 1)
        self.assertEqual(json.loads(replay.stdout)['summary']['changed'], 0)

        del report['targets'][0]['sha256']
        baseline.write_text(json.dumps(report), encoding='utf-8')
        refused = self.run_cli(*args)
        self.assertEqual(refused.returncode, 2)
        self.assertIn('cannot read a valid fleet baseline', refused.stderr)
        self.assertNotIn('Traceback', refused.stderr)

    def test_membership_comparison_and_baseline_rotation(self):
        baseline = self.root / 'before.json'
        saved = self.run_cli('retired=' + str(self.root), '--patch', 'router', '--format', 'json')
        self.assertEqual(saved.returncode, 0)
        baseline.write_text(saved.stdout, encoding='utf-8')
        compare = ('zulu=' + str(self.root), 'new=' + str(self.root), '--patch', 'router', '--baseline', str(baseline))
        self.assertEqual(self.run_cli(*compare).returncode, 2)
        result = self.run_cli(*compare, '--compare-membership', '--format', 'json')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        membership = {'added': ['new', 'zulu'], 'removed': ['retired'], 'common': ['alpha'],
                      'drift_gate_failed': False}
        self.assertEqual(report['summary']['membership'], membership)
        self.assertEqual([row['label'] for row in report['targets']], ['alpha', 'new', 'zulu'])
        self.assertEqual((report['summary']['blocked'], report['summary']['changed']), (0, 0))
        self.assertNotIn(str(self.root), result.stdout)
        gated = self.run_cli(*compare, '--compare-membership', '--fail-on-drift', '--format', 'jsonl')
        self.assertEqual(gated.returncode, 1)
        lines = [json.loads(line) for line in gated.stdout.splitlines()]
        self.assertEqual([line['target']['label'] for line in lines[:-1]], ['alpha', 'new', 'zulu'])
        self.assertEqual(lines[-1]['summary']['membership'], {**membership, 'drift_gate_failed': True})

        baseline.write_text(result.stdout, encoding='utf-8')
        strict = self.run_cli(*compare, '--fail-on-drift', '--format', 'json')
        self.assertEqual(strict.returncode, 0, strict.stderr)
        self.assertNotIn('membership', json.loads(strict.stdout)['summary'])

    def test_empty_membership_is_distinct_from_a_checkout_named_none(self):
        baseline = self.root / 'before.json'
        named = 'none=' + str(self.root)
        for before, after, added, removed in (
            ([named], [], '(none)', 'none'),
            ([], [named], 'none', '(none)'),
        ):
            baseline.write_text(self.run_cli(*before, '--format', 'json').stdout, encoding='utf-8')
            result = self.run_cli(*after, '--baseline', str(baseline), '--compare-membership', '--fail-on-drift')
            self.assertEqual(result.returncode, 1, result.stderr)
            lines = result.stdout.splitlines()
            self.assertIn('added=' + added, lines)
            self.assertIn('removed=' + removed, lines)
            self.assertIn('common=alpha', lines)

    def test_membership_distinguishes_failed_inspections_from_removals(self):
        baseline = self.root / 'before.json'
        baseline.write_text(self.run_cli('retired=' + str(self.root), '--format', 'json').stdout, encoding='utf-8')
        self.base.unlink()
        compare = ('unavailable=' + str(self.root / 'missing'), '--baseline', str(baseline), '--compare-membership')
        result = self.run_cli(*compare, '--fail-on-drift', '--format', 'json')
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report['summary']['membership'],
                         {'added': ['unavailable'], 'removed': ['retired'], 'common': ['alpha'],
                          'drift_gate_failed': True})
        rows = {(row['label'], row['patch']): row for row in report['targets']}
        self.assertEqual(rows['alpha', 'debounce']['reasons'], ['inspection-unavailable', 'baseline-drift'])
        self.assertEqual(rows['unavailable', 'router']['reasons'], ['inspection-unavailable'])
        self.assertEqual(rows['unavailable', 'router']['changed'], [])
        self.assertEqual(report['summary']['changed'], 1)
        self.assertEqual(report['summary']['blocked'], 3)
        table = self.run_cli(*compare)
        self.assertIn('removed=retired', table.stdout)
        self.assertIn('common=alpha', table.stdout)

    def test_partial_json_capture_cannot_turn_an_existing_site_into_an_addition(self):
        path = self.root / 'fleet.json'
        sites = ('beta=' + str(self.root), '--format', 'json')
        options = (*sites, '--baseline', str(path), '--compare-membership', '--fail-on-drift')
        capture = self.run_cli(*sites)
        self.assertEqual(capture.returncode, 0, capture.stderr)
        report = json.loads(capture.stdout)
        self.assertEqual(report['summary']['targets'], 4)
        path.write_text(capture.stdout, encoding='utf-8')
        replay = self.run_cli(*options)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(json.loads(replay.stdout)['summary']['membership']['added'], [])
        del report['targets'][2:]
        path.write_text(json.dumps(report), encoding='utf-8')
        refused = self.run_cli(*options)
        self.assertEqual((refused.returncode, refused.stdout), (2, ''))
        self.assertIn('cannot read a valid fleet baseline', refused.stderr)
        # Target-only baselines from earlier callers have no recorded count.
        del report['summary']
        path.write_text(json.dumps(report), encoding='utf-8')
        added = self.run_cli(*options)
        self.assertEqual(added.returncode, 1, added.stderr)
        self.assertEqual(json.loads(added.stdout)['summary']['membership']['added'], ['beta'])

    def test_membership_requires_complete_baseline_with_matching_patch_selection(self):
        baseline = self.root / 'before.json'
        saved = json.loads(self.run_cli('retired=' + str(self.root), '--format', 'json').stdout)
        self.assertEqual(self.run_cli('--compare-membership').returncode, 2)
        args = ('--compare-membership', '--baseline', str(baseline))
        baseline.write_text(json.dumps(saved), encoding='utf-8')
        self.assertEqual(self.run_cli(*args, '--patch', 'router').returncode, 2)
        for rows in ([], saved['targets'][:-1], [*saved['targets'], saved['targets'][0]]):
            with self.subTest(rows=len(rows)):
                baseline.write_text(json.dumps({**saved, 'targets': rows}), encoding='utf-8')
                result = self.run_cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)

    def test_changes_partial_failure_and_invalid_baseline(self):
        baseline = self.root/'baseline.json'
        baseline.write_text(self.run_cli('--format','json').stdout, encoding='utf-8')
        self.assertEqual(self.run_cli('--baseline',str(baseline),'--fail-on-drift').returncode,0)
        self.base.write_text(self.base.read_text(encoding='utf-8')+'\n', encoding='utf-8')
        r = self.run_cli('--baseline',str(baseline),'--fail-on-drift')
        self.assertEqual(r.returncode,1)
        self.assertIn('changes=sha256', r.stdout)
        self.base.unlink()
        r=self.run_cli('missing='+str(self.root/'nope'),'--format','json')
        self.assertEqual(json.loads(r.stdout)['summary']['blocked'],3)
        self.assertEqual(self.run_cli('--baseline',str(baseline),'--patch','router').returncode,2)
        self.assertEqual(self.run_cli('--fail-on-drift').returncode,2)
        self.assertEqual(self.run_cli('alpha=duplicate').returncode,2)
        baseline.write_text('{}', encoding='utf-8')
        self.assertEqual(self.run_cli('--baseline',str(baseline)).returncode,2)

if __name__ == '__main__':
    unittest.main()
