<p align="center"><img src=".github/assets/banner.svg" alt="hermes-parallel-followups. Two drop-in patches for the Nous Research Hermes gateway: follow-up messages sent to a busy session stay separate, and safe, self-contained follow-ups can run in parallel. Shown as one long busy turn on its own lane while separate follow-ups run beside it on two more lanes." width="100%"></p>

# hermes-parallel-followups

Two source patches for [Nous Research Hermes](https://github.com/NousResearch/hermes-agent). In queue mode, the first keeps follow-up messages from being joined into one turn. The optional second patch routes self-contained questions to a bounded background task while the queue drains.

**Check your revision first.** Only [Hermes `d7b36070`](https://github.com/NousResearch/hermes-agent/commit/d7b36070ef807841699ad32c5b6af547fee3ff64) is verified against the pinned fixture. Hermes v0.22.5 is known incompatible. An install check is not a live-gateway test. [Compatibility](#compatibility-before-installation) · [Offline fleet rehearsal](#offline-deployment-rehearsal-v2).

## Quick start

You need Python 3.10+, a Hermes source checkout with `gateway/`, and `display.busy_input_mode: queue`. These are operator-installed patches, not an LLM skill.

1. Inspect without writing:

```bash
git clone https://github.com/EauDoon/hermes-parallel-followups.git
cd hermes-parallel-followups
python3 tools/inspect_gateway.py /path/to/hermes --mode install-check
```

For a fresh installation, expect `APPLICABLE` for each target you intend to patch. Stop on a refusal. To preview the actual edit, run the corresponding installer with `--diff`.

2. Stop the gateway and other source writers. Apply the [FIFO patch](patches/apply_debounce_fifo_patch.py) first. Run the [router patch](patches/apply_busy_overflow_router_patch.py) only if you also need parallel follow-ups.

```bash
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py
# Optional:
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py
```

3. Restart the gateway. Each patched target reports `STATUS CURRENT`; if you skipped the optional router it reports `STATUS UNPATCHED`.

```bash
python3 tools/inspect_gateway.py /path/to/hermes
```

Prefer release downloads? Get the two installers and `SHA256SUMS` from [v1.0.0](https://github.com/EauDoon/hermes-parallel-followups/releases/tag/v1.0.0):

```bash
gh release download v1.0.0 --repo EauDoon/hermes-parallel-followups
sha256sum -c SHA256SUMS
python3 apply_debounce_fifo_patch.py --version
```

The release supports `--check`, `--reverse` and `--version`. Paired inspection, `--status` and `--diff` require the source checkout. On Windows, use `Get-FileHash -Algorithm SHA256` to compare the downloaded files with the listed values.

## The fix

FIFO preserves arrival order for separate flushed text bursts. It keeps Hermes’s debounce timing and uses existing fallbacks for media, unavailable runners and queue limits. See the [case study](docs/CASE_STUDY.md) and [offline routing map](docs/architecture.html) for worked examples.

The router defaults to **off**. After installing it, use these display keys for bounded background work:

```yaml
display:
  busy_overflow_background: independent  # off | independent | all
  busy_overflow_max_per_session: 2
  busy_overflow_max_total: 8
```

`independent` queues context-dependent follow-ups. `all` can route them without conversation history, so answers may miss context. Commands, media and explicit replies stay queued. Limits are 0–32 per session and 0–128 total; zero or an invalid limit disables dispatch. A task that never finishes cancellation cleanup can occupy a slot indefinitely.

## Compatibility before installation

| Hermes source | What is known |
| --- | --- |
| `d7b36070` | Fixture hashes, install/reverse lifecycle and selected real methods tested with synthetic events. No complete live-gateway test. |
| [`ed2d8210`](https://github.com/NousResearch/hermes-agent/commit/ed2d821021e073425994544dca292d36a12cf4a3) | Router refuses: expected hook absent. |
| `bf0203a7` (v0.22.5) | Both installers refuse the moved patch sites. |
| Other revisions | Unverified. A recognized source layout does not establish runtime compatibility. Never bypass an anchor failure. |

A successful preflight does not lock files or reserve storage. Inspectors return exit 2 for incompatible targets or arguments and 3 for staging, compile, recovery or target-change failures. [Exact installer commands and status tokens](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#quick-start).

## Reverse and recover

Stop the gateway and other writers. Inspect reverse preconditions, then reverse only the patches you installed:

```bash
python3 tools/inspect_gateway.py /path/to/hermes --mode reverse-check --json
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --reverse --check
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --reverse
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py --reverse
```

Restart the gateway. Backups are next to each source file (`*.bak-pre-debouncefifo` and `*.bak-pre-overflowrouter`). Each copy kind has eight slots. The installer reuses identical bytes but will not overwrite a different backup. If reversal refuses, inspect `--status` and compare hashes before recovering anything by hand. Never copy a backup over unrelated changes. [Backup and upgrade details](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#reverse-and-recover).

## Offline deployment rehearsal V2

To inspect up to 24 labeled checkouts without changing them:

```bash
python3 tools/fleet_preflight.py staging=/path/to/hermes --expect fifo --format json
```

For several local copies, add `--jobs 4` to inspect up to four targets at a time.
The default is one. Each target keeps its own `--timeout` in seconds. Keep
the copies stationary throughout the scan. Reports stay in label and patch
order even if a later target finishes first. An unavailable target still
appears in the report and fails the check. Omit `--jobs` for saved reports.

During a staged rollout, check the canary and the unpatched control together:

```sh
python3 tools/fleet_preflight.py canary=/copies/canary control=/copies/control --expect base --expect-site canary=fifo --format json
```

Each target reports its expected profile and state for both uniform and mixed fleets. A report with a pin or recovery-capacity requirement also records the applied threshold in its summary. Pass a saved `--format json` or `--format jsonl` capture to `--baseline` to compare checkout state. Keep the final summary line when saving JSONL. The reader checks each saved report’s declared target count before comparing fleet membership. A changed inspection state shows both ends of the transition, for example `state=UNAVAILABLE->UNPATCHED`. JSON and JSONL include `state_change` with `before` and `after` only when the same label and patch had different states. When both inspections report capacity, the table shows each changed family as `backup_slots=8->7` or similar. JSON and JSONL expose these counts as `free_slot_changes` with `before` and `after` for each changed family. Missing inspections have no numeric delta. A failed profile or capacity check exits 1. For a capacity failure, `below_minimum=backup_slots:7,upgrade_slots:7` lists only the families below the threshold and their current free counts. This also works without a baseline or when counts have stayed the same. Use `--fail-on-drift` to make a change alone exit 1. Invalid captures exit 2. To require an explicit profile for every checkout, omit the default and repeat `--expect-site` for every label.

Review complete pairs of saved inspections at site level. Use explicit
checks or reuse the saved requirements.

```sh
python3 tools/fleet_preflight.py --assemble --current-report fleet.json --reuse-requirements --site-summary --reserve-sensitivity --format json
```

`--site-summary` lists each site once. Both patches must clear the active
inspection checks. An unavailable inspection puts a site in `unknown`
even if the other patch is blocked. Drift and changed requirements keep
their separate gates. These lists describe the saved observations, including
any carried sites in a refresh. With a baseline, `site_transitions` lists
changes between clear, blocked and unknown for shared sites under today's
checks. Swapping which patch is blocked leaves the site blocked. Newly
added and retired labels stay in the membership report.

`--reserve-sensitivity` shows which sites would clear each free-slot minimum
from zero through eight with the same profile and pin checks. Shortfalls add
up across individual patch families. Missing inspections leave the total
unknown. Alternatives never change the active requirement or exit status.
Both options require saved reports with both patches selected.

Add up to four `--checkpoint` files in observation order to review
intermediate saved inspections of the same targets.

```sh
python3 tools/fleet_preflight.py --baseline first.json --checkpoint middle.jsonl --current-report last.json --reuse-requirements --format json
```

Step zero is the baseline. The current capture is the last step. The
supplied order does not establish capture times. `summary.history` records
inspection reasons introduced or resolved under the same active checks.
A separate list records adjacent digest changes and returns to the
baseline. An unavailable inspection interrupts that comparison. A missing
baseline digest makes return status unknown. Each capture needs a complete
summary and matching targets. History is informational by default.

Add `--require-continuity` to a checkpoint comparison to require every
saved observation, including step zero, to pass the active inspection
rules. A temporary shortage or missing inspection exits 1 even after
recovery. See `summary.continuity_failures` for each step, site, patch
and reason. This checks only supplied observations. File changes alone
are outside this check and other gates still apply.

To catch an omitted or substituted site during a saved assembly, give the
complete expected list. This example checks two sites without a previous report.

```sh
python3 tools/fleet_preflight.py --assemble --current-report fleet.json --expect-label east --expect-label west --format json
```

Missing and unexpected labels appear under `summary.coverage`. Either makes
the command exit 1, even when every supplied target passes. Repeat the option
once per label, up to 24. Coverage describes this assembly only.

Add `--recovery-order` to a capacity plan on saved reports with both patches
to review sites that only need more slots. The list starts with the smallest
total shortage across both patches and breaks ties by label. Sites with any
other target failure or unavailable inspection stay out of the list. The
ordering leaves all checks active and makes no changes to the sites.

For a recovery reserve, add `--capacity-plan --min-free-slots 3` or use a saved positive minimum with `--reuse-requirements`. Each target shows how many more slots it needs in each backup family. Spare slots on another target cannot offset a shortage. The summary gives the known deficits by family. A missing inspection leaves the overall total unknown. This is a planning count for the selected targets only. It changes no files and reserves no space.

To separate inspection regressions from file changes, run

```sh
python3 tools/fleet_preflight.py --baseline prior.json --current-report current.jsonl --reuse-requirements --inspection-changes
```

The comparison applies the same active requirements to both observations and lists introduced and resolved reasons. It separates newly blocked targets, cleared targets and those that stayed blocked or clear. An added target has no prior observation and stays outside the paired counts. With `--fail-on-drift`, a corrected target can still fail the drift gate. Neither report option changes the exit rules.

To see which profiles fit each pair of patch states, add `--profile-fit` to a two-patch scan. For an archived report, run

```sh
python3 tools/fleet_preflight.py --assemble --current-report fleet.json --profile-fit
```

For each site, `summary.profile_fit` lists the differing patches for every profile. The closest profiles have the fewest differences. A tie includes every equally close profile. If either inspection is unavailable, the result is `null`. This comparison only describes patch states. Your selected checks still decide whether the scan passes.

To catch a change in the checks themselves, run

```sh
python3 tools/fleet_preflight.py --baseline prior.json --current-report current.jsonl \
  --reuse-requirements --check-requirements
```

The scan still applies the baseline checks. A change to a saved site profile, source pin requirement or minimum free slot count also exits 1, even if every observation matches. See `summary.requirement_changes` for the previous and new values. The object is empty when the checks match. Use complete reports with saved checks for identical labels and patches. Split current reports must agree on fleet-wide requirements and profile coverage. Incomplete or incompatible inputs exit 2.

To repeat the same checks on fresh copies, save the original requirements with the inspection and add `--reuse-requirements` on the next run.

```sh
python3 tools/fleet_preflight.py control=/copies/control canary=/copies/canary \
  --expect base --expect-site canary=fifo --min-free-slots 7 --format json > fleet.json
python3 tools/fleet_preflight.py control=/fresh/control canary=/fresh/canary \
  --baseline fleet.json --reuse-requirements
```

This rechecks each saved profile, the source pin if requested and the minimum free slots against the current files. A persistent mismatch still exits 1 even when no files have changed. Plain `--baseline` only compares observations. Add `--fail-on-drift` separately if any change should fail.

By default, use a complete JSON or JSONL capture with recorded requirements, identical labels and the same `--patch` selection. Missing or conflicting profile entries, invalid thresholds and reports without any recorded requirements exit 2. To change the existing requirements, omit `--reuse-requirements` and supply the new checks explicitly.

To admit new checkouts while retaining the saved profiles, pin and slot threshold, declare
every addition once. For example, replace canary with east while retaining control.

```sh
python3 tools/fleet_preflight.py control=/fresh/control east=/fresh/east --baseline fleet.json --reuse-requirements --compare-membership --onboard-site east=fifo
```

Use a complete baseline with profiles. Review the membership list for removals. Add
`--fail-on-drift` to fail for membership changes as well. The onboarding option cannot
override a retained or renamed profile.

To remove a checkout without adding a replacement, name each removed site once.

```sh
python3 tools/fleet_preflight.py control=/fresh/control --baseline fleet.json --compare-membership --reuse-requirements --retire-site canary
```

With `--retire-site`, the declared removals must exactly match the missing
labels after any renames. New sites still require `--onboard-site`. Retained
sites keep their checks and `--fail-on-drift` still flags membership changes.
This only compares observations. It leaves the checkouts and baseline untouched.

To recheck all sites that failed their saved inspection requirements, reuse the
original list of paths and patch selection. For example, run
`python3 tools/fleet_preflight.py control=/fresh/control canary=/fresh/canary --baseline fleet.json --reuse-requirements --retry-blocked`.
The tool recomputes availability, profile, source and capacity failures from the
saved observations. It ignores old verdict text and drift between earlier reports.
Only affected sites are inspected, with every selected patch. See `retried_sites`
and `omitted_targets`. A pass covers just the retry. Keep the full baseline.
No sites to retry, an incomplete list or a previous subset exits 2.

To reassess the entire fleet after receiving a corrected report for just some sites, run
`python3 tools/fleet_preflight.py --baseline fleet.json --current-report retry.jsonl --reuse-requirements --refresh-sites --format json`.
Use the original full baseline and the same patch selection. Only complete known sites
may be replaced. Repeat `--current-report` for distinct sites. The command recomputes all
gates from the combined observations. Check `refreshed_sites` and `carried_sites` before
using the result. Carried observations come from the older baseline and say nothing
about subsequent changes on disk. Inspect every checkout again for a fresh decision.

When only one patch was reassessed, use `--refresh-targets` instead of `--refresh-sites` with a complete two-patch baseline. Each correction supplies a disjoint subset of known site/patch pairs. The comparison applies the baseline checks again to all rows. Its `target_refresh` summary lists updated and carried observations. Save the combined report as the next baseline.

Add `--require-refreshed canary/router` to either refresh mode to require that named target in the incoming reports this round. Repeat for other targets. A passing observation carried forward still fails this request with `not-refreshed`. Supply individual inspections as corrections. The check establishes which inputs supplied each observation, without verifying collection time or contacting any checkout.

To retry only the canary's router after a failed inspection, run
`python3 tools/fleet_preflight.py canary=/fresh/canary --patch router --baseline fleet.json --baseline-subset --reuse-requirements`.
Every selected label and patch must be present in a complete report. The summary counts skipped targets in `omitted_targets`. The exit code covers only the selected targets. Save the retry separately to keep the original full baseline. Use `--compare-membership` separately to inspect additions or removals.

If the checkouts are gone, compare two complete saved inspections directly.

```sh
python3 tools/fleet_preflight.py --baseline fleet.json --current-report later.jsonl --reuse-requirements
```

The table and JSON summaries mark the result with `inspection_source=saved-report`.
This compares recorded observations only. Supply the same `--patch` selection as the later capture.
The command recomputes differences and checks from the supplied options. It ignores verdicts and
previous differences stored in the later file. Omit `--reuse-requirements` to supply new checks.
Use checkout paths instead of `--current-report` for a fresh inspection.

For a first fleet baseline, collect separate captures without access to the original checkouts.

```sh
python3 tools/fleet_preflight.py --assemble --current-report control.json --current-report canary.jsonl --expect base --expect-site canary=fifo --format json > first.json
```

By default, supply fresh checks. To keep the checks recorded at each site instead, run
`--assemble --current-report control.json --current-report canary.jsonl --reuse-requirements`.
Each capture must record requirements. All must agree on the source pin and minimum free
slots. Profiles may differ by site but must cover every site or none. A conflict exits 2
without a report. In either mode the command recomputes verdicts from observations. A blocked target still appears in the output and causes exit 1.
Review the result before using it as `--baseline first.json --reuse-requirements` on the next run.
Assembly has no earlier state to compare. It rejects `--baseline` and drift options.

When operators send separate captures, repeat `--current-report` to check the combined fleet in one pass.

```sh
python3 tools/fleet_preflight.py --baseline fleet.json --current-report control.json --current-report canary.jsonl --reuse-requirements
```

Each file must contain complete results for the same patch selection. Use distinct site labels across
files, up to 24 sites in total. A duplicate site or incomplete report exits 2 without a partial result.

To review one patch after the original checkouts are gone, extract it from a
complete two-patch capture. The output can be used as a single-patch baseline.

```sh
python3 tools/fleet_preflight.py --assemble --current-report fleet.json --extract-patch --patch router --reuse-requirements --format json > router.json
```

Every site must contain both observations. Reused checks are validated across
the complete captures before selecting a patch. The summary records the patch
and number of excluded observations. Only the selected patch determines the
new inspection verdict. Repeat with `--patch debounce` for the other half.

If each operator collected a different patch for the same sites, join the two halves.

```sh
python3 tools/fleet_preflight.py --assemble --join-patches --current-report router.json --current-report debounce.jsonl --reuse-requirements --format json
```

Each file must contain exactly one patch, each site must have both patches
exactly once across the captures, and reused profiles must agree within a site.
Supply up to 48 files for 24 sites. The same option works with `--baseline`
instead of `--assemble`. Pair only observations from the same stationary copies.

When the file changes but the patch state stays the same, the table still shows `sha256=OLD->NEW` with both full digests. JSON and JSONL include `sha256_change` with `before` and `after` whenever both inspections supply different digests. An unavailable inspection has no file to compare. Saving the current capture as the next baseline resets the comparison.

If the same checkout has a new label, pair the old and new names explicitly.

```sh
python3 tools/fleet_preflight.py west=/fresh/west --baseline east.json --rename-site east=west --reuse-requirements --fail-on-drift
```

A rename carries the baseline observations and any reused profile to the new label. Changes
to files, states or free slots still count as drift. The rename itself does not. Review the
`renamed_sites` mapping in JSON or the `renamed_site` lines in the table. Repeat the option
for distinct pairs. Each old label must have disappeared and each new label must be new.
Use only for known continuations of the same checkout. No files or labels on disk change.

When checkout labels have changed, add `--compare-membership` to the baseline comparison. The table lists added, removed and common labels. An empty group displays `(none)`. A checkout named `none` appears as `none`. The JSON and JSONL summaries use an empty list for an empty group.

For a rollout, supply a manifest and stationary, offline copies of every checkout. Rehearsal runs installers on disposable copies, records source and backup hashes, and tests whether it can restore the previous bytes. It does not patch the supplied checkouts or start a gateway.

[Manifest example and complete commands](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#offline-deployment-rehearsal-v2) · [Admit a wave](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#admit-and-attest-one-wave) · [Forecast capacity](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#forecast-capacity-for-the-remaining-rollout) · [Rehearse rollback](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#rehearse-rollback-while-keeping-the-canary) · [Verify a receiving copy](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#verify-the-receiving-copy-against-a-saved-retreat) · [Handoff evidence](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#hand-wave-evidence-to-another-operator) · [Check a selected recovery step](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#recheck-one-selected-recovery-step) · [Assess its observed effect](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#assess-the-outcome-of-one-recovery-step).

Checksums bind observed bytes, not operator identity, custody, timing or runtime behavior. Save a trusted plan ID separately; use fresh copies for decisions about present state.

## Review a transcript sample offline

Use a local SQLite copy with `messages(role, content)`. The scanner opens it
read-only, streams user rows and reports aggregate counts. It never prints
the transcript text. Use synthetic samples for shared reports.

```sh
python3 tests/test_classifier.py --db current.db --min-usable 100 --report-json
python3 tests/test_classifier.py --db current.db --baseline-db prior.db --max-shift-points 5
```

A usable row contains nonblank text. Repeats count separately. The minimum
applies to each supplied capture. Counts distinguish blanks and nontext values.
The signed shift in percentage points is the current background share minus
the baseline share, computed from usable rows. The optional limit checks its
absolute value before rounding. A missing denominator gives an unknown shift
and fails a requested limit. A change in mix alone cannot measure accuracy.

Exit 1 preserves the report for a missed threshold or a classifier regression.
An invalid option or unreadable database exits 2. Omit the extra options for
the original single-file summary.

### Review saved reports from several sites

Save each scanner's `--report-json` output and combine disjoint captures offline.
Only the `current` counts in each file enter the totals. Give each site a stable
label. Omit both `--prior` options for a single snapshot.

```sh
python3 tools/transcript_report.py --site east east.json --site west west.json --prior west old-west.json --prior east old-east.json
```

If east became central, use `--prior east old-east.json --site central central.json --rename-site east central`.
Each rename pairs one missing label with one new label. Repeat for separate moves.
The `renamed_sites` map preserves the original names. All comparisons and failed
report lists use the new labels. A missing endpoint or an ambiguous move exits 2.

Add `--max-site-increase 5` to require every site's queued share of usable
messages to rise by at most five percentage points. A drop from ten queued
messages in 100 to nine in 30 still increases the rate by 20 points.
The command exits 1 and names sites in `site_increase.exceeded`. Unpaired
or empty sites also exit 1 and appear in `site_increase.unavailable`.
Comparisons use exact fractions and allow equality. A falling rate passes.

With `--standardize-queue`, the comparison holds each site's prior share of usable messages fixed. A new site contributes no prior weight. The report names missing or empty sites with positive prior weight and exits 1 if the comparison is unavailable. This separates a change in traffic mix from a change in queue rates.

Use `--queue-ceiling 70` to test the current pooled queue percentage over **all user rows**. The lower bound treats excluded rows as background and the upper bound treats them as queued. Six queued, two background and two excluded gives 60% to 80%, so a 70% ceiling is indeterminate. Only a proved upper bound at or below the ceiling passes. Empty captures are unknown. Decisions use exact counts before rounding. Both options preserve failed input statuses.

Use `--site-queue-ceiling 10` to check each current site independently. A site with ten queued rows out of ten breaches this limit even if another site with ninety background rows brings the pooled rate down to 10%. Read each site's bounds and decision in `site_queue_ceilings`. An exceeded, indeterminate or unknown result exits 1. Combine it with `--queue-ceiling` to require both checks.

To plan follow-up on an uncertain ceiling, check `background_needed_to_meet`
and `queued_needed_to_exceed`. Each is the smallest number of currently
unclassified rows that would need that disposition to settle the result
even if every remaining row went the other way. Zero means already proven.
A null value means the outcome cannot be guaranteed or there are no rows.
These counts do not reclassify any messages or change the exit status.

When the fleet changes, add `--matched-queue` alongside `--prior`.
The report compares queued messages divided by usable messages for sites
with usable rows in both periods, after any site renames. It uses each
period's actual volumes. Check `included` and `excluded` before interpreting
the change. No usable pairs gives an unknown shift and exit 1. The full
fleet counts and site checks still cover all supplied reports.

Within the matched sites, `rate_effect_points` holds the earlier traffic shares
fixed while changing site rates. `mix_effect_points` is the remaining change
as shares move to their current values. Both effects are in percentage points
and rounded separately. A true `direction_reversed` signals that the total
shift and the fixed-share change have opposite signs before rounding.

Use `--min-site-coverage 95` to require at least 95% of user rows at every
current site to be usable. Blank and nontext rows count in the denominator.
The check uses exact ratios before rounding the display. See `site_coverage`
for labels below the limit or unavailable because there are no user rows.
Either condition returns exit 1.

For a before-and-after comparison, add `--min-paired-coverage 80` with
`--prior`. A site with one usable row in 100 before and all 100 usable now
passes a current-only check but fails this comparison. Inspect
`paired_coverage.prior` and `paired_coverage.current` for the percentages
and labels that need another capture. Each side must meet the threshold
after renames. A missing site or a capture with no user rows appears under
`unavailable` on that side and gives exit 1, even at a zero threshold.

Use `--explain-queue-change` with `--prior` to reconcile the **number** of queued messages. For each site, `queue_change` first applies the current queue rate to the previous usable volume. The difference from the earlier count is the rate effect. The remaining difference to the new count is the volume effect. For example, a site moving from 8 queued out of 10 to 63 out of 90 has a rate effect of −1 and a volume effect of +56, for 55 more queued messages.

Added, removed and zero-usable sites contribute to `unpaired_change`, with null effects. Totals use exact fractions before rounding to six places. This describes the supplied captures and does not identify causes.

The pooled background percentage weights each usable message equally. For
sites present in both snapshots, `queue_changes` shows the signed change in
queued **count**. `increased` names sites with more queued messages.
`queue_shift_points` shows the change in queued **share** in percentage
points, or null for a missing denominator. Added and removed sites appear
separately. Compare like capture windows and classifier versions yourself.
The files cannot establish that samples are disjoint or explain a change.

A failed source check remains visible and sets exit 1. Unreadable reports,
inconsistent counts, repeated labels or repeated files within one snapshot
give exit 2 without a partial report.

## Checks

```bash
python3 tests/run_offline.py
python3 tests/fetch_pinned_source.py ./upstream-fixture --validate
```

The first command is dependency-free and offline. The second fetches the exact upstream fixture, verifies its hashes, then tests disposable copies. [Fixture hashes and separate fetch/validate commands](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#pinned-fixture-and-evidence) · [Tests requiring installed Hermes](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#checks).

## Versioning and license

Installer releases follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html); compatibility with Hermes is pinned separately. [Version and release procedure](https://github.com/EauDoon/hermes-parallel-followups/blob/c7d938a083a05c242c9d19d34e0f330fd25a3343/README.md#versioning-and-releases).

MIT. See [LICENSE](LICENSE). Hermes Agent is MIT licensed, Copyright (c) 2025 Nous Research. These patches are a derivative work and an independent contribution, not affiliated with or endorsed by Nous Research.
