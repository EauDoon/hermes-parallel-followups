# Changelog

All notable changes to the plugin, the source patches and the offline tools are recorded here. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html) as the README's "Versioning and releases" section applies it to the installer contract. Release headings use ISO dates (YYYY-MM-DD), as the format requires.

## [Unreleased]

### Added

- Check minimum usable samples at each site and bound queue growth across two saved snapshots with incomplete data.
- Evaluate labelled follow-ups from JSONL, locate classification mistakes by line and check separate limits on mistaken dispatches and avoidable waits. Files and pipes are read as UTF-8 on every system, with or without a byte order mark, and empty lines are skipped.
- `/parallel slots` shows running work, unclaimed reservations, their next expiry and free global slots.

### Fixed

- `/parallel why` now accounts for zero limits and full global capacity.

## [2.0.0] - 2026-12-23

The project is now a Hermes plugin. It works on current Hermes with one install command and edits no source. The two source patches stay for older checkouts.

### Added

- `plugin/`, a Hermes plugin that answers self-contained follow-ups while a turn is running. Install it with `hermes plugins install EauDoon/hermes-parallel-followups/plugin --enable`. It needs Hermes v1.0.0 or later.
- A parallel run now receives the recent chat, and the main chat receives the parallel answer at its next turn. The source patch gives the background task no history.
- `/parallel` shows what ran in parallel and why the rest waited. `/parallel why <message>` explains one message.
- A stricter classifier, measured on 479 labelled synthetic messages in `tests/data/followups.jsonl`.
- `tests/e2e_plugin.py`, which drives the plugin through a real Hermes gateway. CI runs it on Hermes v1.0.0 and v1.0.8, and every week on the latest release.
- `docs/index.html`, an interactive page that shows a chat with and without the plugin and classifies any message you type.
- The release workflow can be started from the Actions tab. Before, only a pushed tag could cut a release.

### Changed

- The README is about the plugin. The source patches moved to `docs/SOURCE_PATCHES.md`, the fleet and transcript tools to `docs/FLEET_TOOLS.md`.
- `LICENSE` is one MIT text with both copyright lines, so GitHub can detect it.

### Fixed

- `docs/CASE_STUDY.md` said Hermes v0.22.5 still merges follow-ups. A live gateway keeps them separate from v0.22.3 on.
- The source router's documentation now states its measured error: it sends 84 of 108 context-dependent test messages to a task with no history.

### Offline tools and source patches

#### Fixed

- Display empty membership groups as `(none)` so adding or removing a checkout named `none` is unambiguous.

- Download the pinned public fixture from GitHub raw content so shared Contents API rate limits no longer interrupt local and CI validation.

#### Security

- The pinned-source fetcher refuses conflicting or non-regular destinations and symlink output directories instead of overwriting or following them. Identical files are reused; missing files are created exclusively after all destination checks.

#### Added

- Separate traffic mix from queue rate changes and show how many unclassified rows could settle a ceiling.

- Check every saved checkpoint for inspection failures and compare site readiness across fleet reports.

- Compare pooled queue shares on continuing sites and check usable-row coverage for each current site.

- Check the expected sites in a saved fleet assembly and rank capacity-only repairs by slots needed.

- Match renamed sites across transcript snapshots and check each site's increase in queue share before rounding.

- Break down changes in queued message counts by observed rate, volume and unmatched sites.

- Check queue limits separately for each site in saved transcript reports.

- Review usable transcript coverage and compare aggregate background shares across two local captures.
- Detect changes to saved profiles, source pin requirements and recovery reserves even when observations match.
- Show each site's patch differences from every profile, including ties and unavailable inspections.
- Compare explicitly retired sites while preserving the remaining fleet checks.
- Extract a single patch report from archived two-patch captures for offline review.
- Calculate recovery slot shortfalls per family and target, with unknown totals for incomplete inspections.
- Compare inspection failures under the same requirements to identify newly blocked and cleared targets.
- Admit new checkouts with explicit profiles while preserving the existing fleet checks.
- Refresh selected sites from saved captures and recheck the full fleet with the carried observations identified.
- Join complementary single-patch captures by site with `--join-patches`.
- Reinspect only the checkouts that failed their saved inspection requirements with `--retry-blocked`.

- Carry saved site profiles and shared inspection requirements into an assembled report with `--reuse-requirements`.
- Compare a renamed checkout against its original state and profile with `--rename-site OLD=NEW`.

- Inspect up to four offline fleet targets at once with `--jobs`. The default remains one.

- Build a first fleet baseline from separate JSON or JSONL captures with `--assemble`, even after the original checkouts are gone.

- Combine saved inspections from separate sites by repeating `--current-report` in fleet preflight.

- Compare two archived fleet inspections with `--baseline` and `--current-report` when the original checkouts are unavailable.

- Retry selected labels and patches against a complete saved fleet with `--baseline-subset`. The summary counts omitted targets.

- Fleet preflight can reapply saved per-checkout profiles, source pin and recovery slot requirements to fresh offline copies with `--baseline FILE --reuse-requirements`.

- Offline fleet comparisons now show both file digests when the target changes, even if the patch state stays the same.

- Offline fleet comparisons show the earlier and current inspection states together, including outages and recoveries.

- Fleet preflight names every recovery family below the requested minimum in the table, even without a capacity change.
- Fleet preflight reports the previous and current free counts for each changed recovery slot family when comparing saved inspections.

- Fleet preflight can replay a complete JSONL capture as its comparison baseline. JSON baselines with a recorded target count are checked for missing rows before membership drift is calculated.

- Fleet preflight can check different expected profiles for named checkouts in one report. Saved reports also identify uniform expected profiles and the pin and recovery-capacity requirements used for the decision.

- Rehearsal 2.10 reviews an archived successor plan against its predecessor, saved retreat and intended manifest. It identifies changed rollout policy or starting files and accepts independently retained report and successor IDs.

- Rehearsal 2.9 creates a ready V2 successor plan after a verified retreat. The successor accepts a revised manifest for the same sites and checks its own starting captures against the saved projection, including retained recovery files.

- Rehearsal 2.8 verifies a receiving fleet against a saved 2.7 or later retreat projection, including retained backups. It distinguishes exact completion, a matching intermediate restore, and unrelated drift, and can check an independently retained report ID.

- Rehearsal 2.7 tests selective rollback from fresh offline copies while keeping a chosen wave deployed. It verifies real recovery bytes on private copies and reports both the resulting inventory digest and any retained files that differ from the original wave boundary.

- Rehearsal 2.6 verifies on private temporary copies whether independent offline archives can restore missing recovery files at a selected wave boundary. It reports the source of each verified byte match and withholds coverage on collateral drift or incomplete evidence.

- Rehearsal 2.5 forecasts retained recovery capacity across the remaining waves from current offline copies and a per-volume budget. The report identifies the first failing wave, cumulative byte shortfalls, and slot reserve failures before the canary starts or after a verified partial rollout.

- Rehearsal 2.4 assesses the exact effect of a single saved recovery decision against fresh offline fleet copies, including the target, retained or created backup, and collateral file differences.

- Rehearsal 2.3 prepares a single resume or rollback step and rechecks the full observed fleet inventory before returning that step. Subsequent valid progress and changes to target or recovery bytes produce a localized hold.

- Rehearsal 2.2 packages contiguous wave evidence from 2.1 and later, verifies its scope and expected inventories against a trusted plan, compares handoffs, and rechecks the latest boundary on fresh offline copies.

- Rehearsal 2.1 admits one rollout wave from fresh offline observations and an explicit shared-volume recovery budget. Wave-boundary attestations cover completed and untouched sites in a portable receipt.

- The offline fleet rehearsal workflow 2.0.0 takes profile and wave manifests, exercises the installers on temporary copies, verifies exact rollback from recovery slots, compares rollout alternatives, and checks drift, restart recovery and final state against a portable V2 plan. The standalone installer contract is unchanged.

- Release verification and `--notes` preserve fenced examples verbatim. Sample headings or tag links inside backtick or tilde fences cannot create or validate a release.

- `--diff` on both installers: runs exactly what `--check` runs, prints the
  same first line, then the unified diff of the target against the bytes an
  install, upgrade or (with `--reverse`) uninstall would write. It writes
  nothing. A refusal prints what `--check` prints, with the same exit code.
  The diff is UTF-8 with LF line endings, so a CRLF target shows no carriage
  returns. Before, `--check` gave only a verdict, and a router upgrade could
  not be reviewed before it replaced the production file.
- `--status` on both installers: a read-only report that starts with
  `STATUS <state>` (`UNPATCHED`, `CURRENT`, `PREVIOUS`, `EDITED` for the
  router, `MALFORMED` or `UNRECOGNIZED`), then `key: value` lines naming the
  installer version, the target's sha256, the installed generation, whether
  the unpatched file it would restore is the pinned revision d7b36070's, the
  use of each recovery slot family, and every recovery copy with its sha256.
  It writes nothing. Before, operators compared and hashed recovery copies by
  hand, learned that slots were full only when a write aborted, and saw only
  `found 0` on a newer Hermes.
- `--reverse` on the router installer removes a block from an earlier release
  (v1.0.0, or a build installed from main before tagging began) in one step,
  together with the patched hook, and keeps any code between that block and
  the busy handler. It used to refuse every block but the current one, so an
  older install had to be upgraded before it could be uninstalled. An edited
  or unknown block still aborts.

#### Changed

- The README opens with who needs the patches and a three-step install that
  checks both targets before anything is written. Step 3 says what the
  status check prints when only the first patch is installed.
- In `independent` mode the router now runs two self-contained question
  shapes in parallel that it used to queue: an ordinal before a calendar or
  legal noun (`the 18th century`, `the 14th amendment`, `the 16th president`,
  `a 50th wedding anniversary`) and `also known as`, `also called`,
  `also named` or `also referred to`. A list pick (`the 2nd one`), a rank
  (`3rd place`), an edition, `earlier`, and a leading `also` stay queued.
  `off` and `all` are unchanged.
- The router's injected block changed, so an existing router install reports
  `UPGRADE_APPLICABLE` once and keeps the block it replaces in one `.upgrade`
  recovery slot. This batches the acknowledgment fixes below and the
  classifier change above into a single upgrade.
- The README compatibility table lists upstream v0.22.5
  (bf0203a794a07aac3ff764972ab9087baa4e4f4e) as known incompatible: the busy
  handler and the FIFO moved to `gateway/run_busy.py`, and both installers
  refuse it with `found 0`. Support stays pinned to d7b36070.
- The offline CI matrix checks out full history, so the list of released
  router blocks is checked against the first-parent history of main.
- Python 3.15 is a blocking CI job on Linux and Windows. Its final release
  is out, which is when the workflow said the non-blocking job would be
  promoted.

#### Fixed

- Rehearsal 2.4.1 checks the source and named recovery slots again after reading the fleet. A detected copy refresh now blocks the affected plan or fresh assessment and reports `input-changed`. A sequential canary and worker refresh could previously yield a passing assessment from file states that never coexisted.

- A completed wave keeps its observed boundary receipt even when the recovery budget is now below reserve. Capacity findings remain visible and still block unfinished work.

- Rehearsal recovery holds when a retained backup could mean either an interrupted installer or a restored source. Operators can explicitly confirm rollback and obtain remaining restore steps. Scenario comparison withholds execution order for a blocked fleet.

- Both installers and `tools/inspect_gateway.py` no longer end in a traceback
  with exit code 1 when the console encoding cannot represent a character in
  the target path, for example a non-Latin directory name on a cp1252 or
  ASCII console. The `ABORT` detail line and the `--status` copy lines name
  the path, so the print raised `UnicodeEncodeError` before the documented
  exit code was returned. Such characters are now written as backslash
  escapes and the result line and exit code are unchanged.
- `python3 tests/run_offline.py` no longer fails when run as root, which is
  the usual user inside a Hermes container. The check that `--check` refuses
  an unwritable directory needs a directory the user cannot write to, and
  root can write to a 0555 directory. The check is now skipped with that
  reason when the directory stays writable, and still runs for every other
  user.
- The router starts generation when the five-second acknowledgment wait expires,
  even if the adapter takes longer to process cancellation. The owner retains
  its capacity slot until generation and acknowledgment cleanup both finish.
- A router upgrade no longer deletes code it does not own. It replaced
  everything from the injected block marker to the busy-handler anchor, so a
  method between an older router block and `_handle_active_session_busy_message`
  (an operator's, another patch's, or an upstream merge's) was removed while
  the installer printed `PATCHED_OK`; only the `.upgrade` copy kept it. Every
  block that shipped on main is now listed by length and hash, replaced
  exactly, and whatever follows it is kept. An unknown region is still
  upgraded when all of it is router code. When it holds anything else, the
  upgrade aborts with exit 2, names the first such statement and its line,
  and changes nothing.
- Repeat install and uninstall cycles no longer dead-end on a recovery copy.
  Applying, reversing, updating Hermes (or editing the file) and applying
  again aborted with exit 3, `existing recovery backup differs`, and so did a
  second reverse after a reapply. The original backup and `.reverse` copies
  now take slots the way upgrade copies already did: the name, then `.2` up to
  `.8`. An identical copy is reused, a different one is kept, and a write that
  finds all eight slots taken aborts with `no free recovery slot`, exit 3.
  Nothing is ever overwritten, and a slot that is not a regular file still
  aborts. `--check` resolves the same slot as the write.
- `--help` no longer says every result is one line on stdout. The result
  token starts the first line; an `ABORT` may add a detail line, and `--diff`
  and `--status` print more lines after it.
- A failed diagnostic log after an acknowledgment error or timeout no longer
  drops an already accepted parallel follow-up. The background run still starts
  exactly once.
- An acknowledgment that ends cancelled when its owning task was not
  cancelled (the adapter's send raised `CancelledError`, or another task
  cancelled it) is now treated as a failed send, so the accepted parallel
  follow-up still runs once. It used to end the owning task as cancelled,
  which dropped the follow-up without a warning. Cancelling the owning task
  while it waits for the acknowledgment still prevents the run.

## [1.0.0] - 2026-10-09

First tagged release. Earlier work, up to pull request #52, shipped untagged from main. This release declares the installer contract the README documents (flags, result tokens, exit codes, recovery copy names, and the `display.busy_overflow_*` config keys) as the public API. Compatibility with Hermes stays pinned to revision d7b36070.

### Added

- `--version` on both installers, and a `--help` that lists every result token and the exit codes instead of reflowing the module docstring.
- A release workflow. A pushed `vX.Y.Z` tag is verified (tag, `VERSION`, installers and changelog agree; offline suite; pinned-source gate) and then published as a GitHub Release with both installers and `SHA256SUMS`. The job that holds the write token runs no upstream code.
- `VERSION` as the single version source, and `tests/check_version.py`, which keeps it, both installers and this changelog in agreement.
- `tests/fetch_pinned_source.py`, which downloads and verifies the pinned upstream fixture, for CI and for local reproduction.
- A static upstream contract check in the pinned-source gate. It covers `gateway/authz_mixin.py`, where `GatewayRunner` inherits `_adapter_for_source`, the bound busy handler the debounce flush reaches the runner through, the `_text_debounce` store, and the signatures of the calls the router makes after dispatch.
- One warning per distinct invalid `busy_overflow_max_per_session` or `busy_overflow_max_total` value, and documented ranges, defaults and mode aliases for all three router keys.
- `HERMES_ROOT` for the installed-Hermes checks, which now exit 2 with `REQUIRES_HERMES` instead of an import traceback when no Hermes is found.
- Installer parity and derived-precondition tests, so the two standalone installers cannot drift apart and their required names follow the injected code.
- Dependabot updates for the pinned workflow actions, a non-blocking Python 3.15 CI job, and `.gitattributes` to keep LF line endings.

### Changed

- The classifier now queues first-person back-references (`what did I say`, `did I mention`), the assistant's past actions (`the figure you quoted`, `the dataset you loaded`), and references to the assistant's own output (`your answer`, `the script`, `the table`), which were answered cold before. Existing router installs report `UPGRADE_APPLICABLE` once and keep the previous block in one `.upgrade` recovery slot.
- The router installer no longer requires `import os` in `run.py`, and accepts a name bound by a tuple assignment, as the debounce installer already did.
- CI runs once per change, on pull requests and on pushes to main, and no longer on tag pushes.
- The pinned fixture is three files: `base.py`, `run.py` and `authz_mixin.py`.

### Fixed

- A target that starts with a UTF-8 byte order mark no longer bypasses the runtime-symbol checks. Such a file that does not bind a required name is now refused instead of patched.
- Tests read and write text as UTF-8 instead of the locale encoding, and the offline runner fails on new text I/O without an explicit encoding.
- A class missing from the pinned fixture is reported as `VALIDATION_FAILED` naming the pin, not as a traceback.
- The case study's stale and contradictory evidence, and the README's claim of unlimited upgrade generations: there are eight.

[Unreleased]: https://github.com/EauDoon/hermes-parallel-followups/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/EauDoon/hermes-parallel-followups/releases/tag/v2.0.0
[1.0.0]: https://github.com/EauDoon/hermes-parallel-followups/releases/tag/v1.0.0
