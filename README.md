<p align="center"><img src=".github/assets/banner.svg" alt="hermes-parallel-followups. Two drop-in patches for the Nous Research Hermes gateway: follow-up messages sent to a busy session stay separate, and safe, self-contained follow-ups can run in parallel. Shown as one long busy turn on its own lane while separate follow-ups run beside it on two more lanes." width="100%"></p>

# hermes-parallel-followups

Two drop-in patches for [Nous Research Hermes](https://github.com/NousResearch/hermes-agent) that keep busy-session follow-ups separate and can run safe, self-contained questions in parallel.

## Who needs this

You run a Hermes gateway from a source checkout, you set `display.busy_input_mode: queue`, and people send several messages while the agent is still answering. Unpatched, those follow-ups are joined into one turn, so the model answers three questions as one block. With the first patch each follow-up gets its own turn in arrival order. The second patch is optional and off by default: it can answer a self-contained follow-up in a background task while the queue drains.

The patches are verified against one Hermes revision, `d7b36070`. The installers refuse any layout they do not recognize and change nothing, so the check in step 1 is safe on any checkout. Hermes v0.22.5 is known to be refused. See [Compatibility before installation](#compatibility-before-installation).

For fleets, see [Offline deployment rehearsal V2](#offline-deployment-rehearsal-v2) to rehearse changes and obtain a rollback plan on copies first.

## Install in three steps

You need Python 3.10 or newer and no other dependency. Replace `/path/to/hermes` with the Hermes source directory that contains `gateway/`.

1. Get the installers and check both targets. This step writes nothing.

   ```bash
   git clone https://github.com/EauDoon/hermes-parallel-followups.git
   cd hermes-parallel-followups
   python3 tools/inspect_gateway.py /path/to/hermes --mode install-check
   ```

   Continue only when both targets print `APPLICABLE` and the command exits 0.

2. Stop the gateway, then apply. Each installer prints `PATCHED_OK` and keeps a backup beside the file it changed.

   ```bash
   python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py
   python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py
   ```

   The second command is needed only for background routing, which also needs the `display.busy_overflow_background` key described under [The fix](#the-fix).

3. Restart the gateway and confirm that each target you patched reports `STATUS CURRENT`. The router target reports `STATUS UNPATCHED` if you skipped the second command.

   ```bash
   python3 tools/inspect_gateway.py /path/to/hermes
   ```

To uninstall, run the same installer with `--reverse` and restart the gateway. [Quick start](#quick-start) covers release downloads, `--diff` previews and every result token. [Reverse and recover](#reverse-and-recover) covers the backups.

## Inspect the routing map

Open [the routing map](docs/architecture.html) from a local checkout in a browser. The component index links to source and tests, and the four worked scenarios follow admitted overflow, first-follow-up queueing, caption fallback, and a slow acknowledgment. Use the scenario selector, component picker, or the arrow buttons. The component index and scenarios also work with JavaScript disabled. The graph data panel shows a fixed, browser-local query and response.

## Inspect both patch targets

From this checkout, give the inspection command a Hermes source directory containing `gateway/`. It runs both standalone installers in read-only modes and reports each result, even if the first target refuses inspection.

```bash
python3 tools/inspect_gateway.py /path/to/hermes
python3 tools/inspect_gateway.py /path/to/hermes --mode install-check
python3 tools/inspect_gateway.py /path/to/hermes --mode reverse-check --json
```

The default `status` mode reports the layout, source verdict, and recovery slots. A successful status inspection can describe an unsupported layout. Choose `install-check` or `reverse-check` to check the corresponding preconditions. JSON schema version 1 includes both relative target paths, their first result line, subsequent detail lines and individual exit codes. The command returns the highest installer exit code for ordinary completions. All three modes leave the targets untouched.

## The problem

With `display.busy_input_mode: queue`, the gateway returns `False` for plain text received during an active turn. The adapter then flushes follow-ups into one pending slot and newline-joins them:

```text
busy TEXT -> early return -> debounce -> one pending slot -> newline merge
```

Three questions become one turn. The model sees an unlabeled block, so question and answer pairing becomes unreliable. The debugging evidence and synthetic reproduction are in [docs/CASE_STUDY.md](docs/CASE_STUDY.md).

## The fix

| Patch | Change | Use |
| --- | --- | --- |
| [`apply_debounce_fifo_patch.py`](patches/apply_debounce_fifo_patch.py) | Routes each flushed busy-text burst through Hermes's existing FIFO entry point. Each burst gets its own turn in arrival order. The 0.35 second rolling debounce and 1.0 second hard cap remain in place. | Start here. It fixes message boundaries on its own. |
| [`apply_busy_overflow_router_patch.py`](patches/apply_busy_overflow_router_patch.py) | When something is already waiting, sends a self-contained text follow-up to a bounded background task. In `independent` mode, context-dependent text stays queued. | Optional parallelism. It is off by default. |

The FIFO patch falls back to the historical pending-slot merge when no runner is attached, a different adapter owns the source, the pending slot or the burst is a photo or already has media URLs, or the FIFO declines at its cap. This preserves delivery while accepting merged text at those boundaries. A video, voice, or document with no media URLs is not that case: the historical merge would replace the slot and drop it, so the flush hands it to the FIFO instead. A burst from a different sender is also handed to the FIFO, so it becomes its own turn instead of staying in the debounce store after the timer has been cancelled. The historical merge is not used for that burst, because it would mix the two senders into one slot.

The router supports `off`, `independent`, and `all` through a custom display key:

```yaml
display:
  busy_overflow_background: independent  # off | independent | all
  busy_overflow_max_per_session: 2
  busy_overflow_max_total: 8
```

| Key | Accepted values | Default |
| --- | --- | --- |
| `busy_overflow_background` | `off`, `independent`, or `all`. `true`, `yes`, and `on`, including the YAML booleans they load as, mean `independent`. Anything else means `off`. | `off` |
| `busy_overflow_max_per_session` | An integer from 0 to 32 | 2 |
| `busy_overflow_max_total` | An integer from 0 to 128 | 8 |

A limit that is out of range or not an integer disables dispatch, and the gateway log gets one warning for each distinct invalid value. Zero is a valid limit that disables dispatch without a warning.

`independent` routes only self-contained questions. An ordinal before a calendar or legal noun (`the 18th century`, `the 14th amendment`) and `also known as` count as self-contained; a list pick such as `the 2nd one`, a rank, an edition, `earlier`, and a leading `also` stay queued. `all` also routes contextual text and carries more correctness risk because a background agent starts without conversation history. Commands, media, internal events, empty text, and explicit reply events remain queued. Invalid limits fail closed, zero disables dispatch, and completed, failed, or canceled tasks release capacity. The router waits up to five seconds for the acknowledgment. On timeout it requests cancellation and starts generation immediately. The task keeps its capacity slot until generation and acknowledgment cleanup both finish. An adapter that suppresses cancellation indefinitely can hold that slot indefinitely. Cancellation does not send the same event through both lanes.

The router key is custom. `hermes config set` may warn that it is not recognized; the patch reads it directly.

## Compatibility before installation

| Source revision | Status |
| --- | --- |
| `d7b36070ef807841699ad32c5b6af547fee3ff64` | Supported pinned source fixture; CI checks its exact hashes and the patch lifecycle. |
| `ed2d821021e073425994544dca292d36a12cf4a3` | Known incompatible router structure; its hook is absent. |
| `bf0203a794a07aac3ff764972ab9087baa4e4f4e` (v0.22.5) | Known incompatible, checked 31-10-2026. The busy handler and the FIFO moved to `gateway/run_busy.py`, so the router refuses with `expected exactly 1 hook site, found 0` and the debounce installer with `expected exactly 1 flush site, found 0`. `--status` reports `UNRECOGNIZED`, with a source that differs from the pinned revision. |
| Any other revision | Unverified. An `APPLICABLE` result checks source anchors and preconditions, not runtime compatibility. |

Do not bypass an anchor failure or assume a newer Hermes release is supported.
The fixture gate runs selected methods with synthetic events, not a complete
Hermes gateway or a live model. The exact hashes and local command are below.

## Quick start

`--version` prints which installer generation you hold, and `--help` lists the result tokens and exit codes. Neither touches a target.

To install from a release instead of a checkout, download both scripts and `SHA256SUMS` from the [v1.0.0 release](https://github.com/EauDoon/hermes-parallel-followups/releases/tag/v1.0.0) into one directory and verify them before use:

```bash
gh release download v1.0.0 --repo EauDoon/hermes-parallel-followups
sha256sum -c SHA256SUMS
python3 apply_debounce_fifo_patch.py --version
```

The v1.0.0 assets support `--check`, `--reverse`, and `--version`. The `--status`, `--diff`, and paired inspection examples in this guide require the current source checkout. Its installers still report 1.0.0 until the next tagged release. For commands supported by the downloaded scripts, omit the checkout’s `patches/` prefix.

Inspect the exact target before creating a backup:

```bash
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --check
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py --check
```

`--status` reports what the installer sees and writes nothing, not even bytecode:

```bash
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py --status
```

Its first line is `STATUS <state>`: `UNPATCHED`, `CURRENT`, `PREVIOUS` (an earlier release the installer upgrades or reverses exactly), `EDITED` (a router block that never shipped), `MALFORMED` (a layout every write refuses), or `UNRECOGNIZED` (no patch and not the supported layout). `key: value` lines follow: the installer and its version, the target's sha256, the installed generation, whether the unpatched file the installer would restore is byte for byte the supported pinned revision, how many of the eight slots of each recovery copy kind are used, and one `copy:` line per recovery copy with its sha256 and whether it equals the target. The source line is a content verdict, read with CRLF as LF: `differs from pinned revision d7b36070` on a newer Hermes says the file is not the supported revision, not that the patch would fail, and `unknown` means the unpatched file cannot be reconstructed. The target guards still apply: a missing, non-regular, non-UTF-8, or mixed line-ending target gets the same `ABORT` line and exit code 2, and a `base.py` that does not parse gets exit code 3. `--status` cannot be combined with `--check`, `--reverse`, or `--diff`.

`--diff` previews the exact edit before anything is written. It runs the same checks as `--check` and prints the same first line, then a unified diff (three lines of context, `a/` and `b/` labels with the target's file name) of the target against the bytes the write would produce. It works for an install, an upgrade, and, with `--reverse`, an uninstall. The diff is written as UTF-8 with LF line endings, and a CRLF target is compared line by line, so it shows no carriage returns. `ALREADY_PATCHED` and `ALREADY_UNPATCHED` print only the token, and a refusal prints exactly what `--check` prints, with the same exit code. Like `--check`, it creates no backup, bytecode, or temporary file:

```bash
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py --diff
```

Stop the gateway and other source writers, then apply one or both patches:

```bash
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py
```

Restart the gateway after applying. With no path, both scripts use the standard `/opt/hermes` targets. If the deployment recreates its container, reapply the patches from the image-update hook.

The installers refuse symlinks and non-regular files, require exact anchors, stage and compile the replacement before touching the target, detect target drift, and atomically replace the file. A staging or compile failure leaves the target unchanged. The debounce installer also requires the replaced block to sit inside `_flush_text_debounce_now`, so a file that merely contains the same ten lines in some other method is refused rather than rewritten. An upgrade of an older flush body uses that same rule. Each installer also refuses a target that does not bind the names its injected code calls at runtime (`logger` and `MessageType` in `base.py`; `logger`, the `re`, `time`, and `asyncio` imports, `_load_gateway_runtime_config`, and `cfg_get` in `run.py`), because a missing name would raise at the first busy follow-up instead of at install time. The offline suite derives those lists from the injected code, so they cannot drift from what the patch actually calls. Reverse does not apply that check: it removes those calls, so an already installed patch can still be uninstalled when the names are missing. `--check` creates no backup, bytecode, or temporary file, and it evaluates the read-only preconditions for the inspected state: it syntax-checks the exact bytes an apply would write, it resolves the recovery copy that write would need, refusing with exit code 3 and the same reason when no slot of that kind is free or reusable, or a slot is not a regular file, and it refuses when the target directory fails the access check for staging. This is a point-in-time preflight, not a guarantee that a later write succeeds: disk space, ownership changes, filesystem errors, or another writer can still make apply abort. Apply repeats its target guards and handles actual staging and replacement failures. Successful checks print `APPLICABLE`, `UPGRADE_APPLICABLE` for a router or debounce flush-body upgrade, or `ALREADY_PATCHED`; reverse checks print `REVERSIBLE`, or `ALREADY_UNPATCHED` when no patch remains. Exit code 2 means an incompatible target or argument. Exit code 3 means a staging, compile, recovery, or target-change failure. Replacement is not a transaction with an unrelated concurrent writer, so stop other writers first.

## Reverse and recover

Reverse the current patch, or a router block from an earlier release:

```bash
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --reverse --check
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --reverse
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py --reverse
```

Backups are adjacent to the originals as `*.bak-pre-debouncefifo` and `*.bak-pre-overflowrouter`, and existing backups are never overwritten. Each kind of copy has eight slots: its name, then `.2` up to `.8`. A copy that already holds exactly the bytes a write would store is reused. A different one is kept and the write takes the next slot, so apply, reverse, update Hermes, and apply again works without moving files by hand, and so does a second reverse. A write that finds all eight slots of its kind taken aborts with `no free recovery slot` and exit code 3, and changes nothing until the operator preserves or relocates those copies. A slot that is not a regular file, such as a symlink or a directory, aborts the same way. Router upgrades preserve the prior installed source in `.upgrade`, and later upgrades in `.upgrade.2` up to `.upgrade.8`, so each of up to eight upgrade generations stays recoverable. A ninth upgrade aborts with `no free upgrade recovery slot` and changes nothing until the operator preserves or relocates those copies. A debounce flush-body upgrade uses those same slot names beside `*.bak-pre-debouncefifo`, and leaves the original recovery copy untouched. Reversal preserves the patched source in `.reverse`, then `.reverse.2` up to `.reverse.8`. Reversal changes only the exact current patch, or a router block that shipped in an earlier release (v1.0.0, or a build installed from main before tagging began), so unrelated source edits remain. A released older block is removed exactly, and code that sits between it and the busy handler is kept; an edited or unknown router block aborts. An upgrade never deletes code that is not part of the router either. A released block is replaced by the current one and whatever follows it stays. An unknown region (an edited block, or a build that never shipped) is replaced only when every statement in it defines a router member; when it holds anything else, such as an operator's method or a decorator on the busy handler, the upgrade aborts with exit code 2, names the first such statement and its line, and changes nothing. Before manual recovery, run `--status`, which lists every recovery copy with its sha256, then compare the installed file with the original backup, its numbered slots, and each `.upgrade` and `.reverse` generation, record their hashes, and identify which generation contains the intended pre-change source. Never copy a backup over unrelated edits blindly; prefer exact `--reverse` when it is applicable. Restart the gateway after reversal. See the [case study](docs/CASE_STUDY.md) for the fallback and cancellation tradeoffs.

## Pinned fixture and evidence

The supported source snapshot is [d7b36070ef807841699ad32c5b6af547fee3ff64](https://github.com/NousResearch/hermes-agent/commit/d7b36070ef807841699ad32c5b6af547fee3ff64), selected on 20-07-2026. The pinned validator requires these exact source hashes before it uses disposable copies:

```text
gateway/platforms/base.py  6bfdf20de31ae01fbd088457b91252d2430f9bc45d0a84ba132590be54fc909f
gateway/run.py             36429599eefc193ba6b33c077d0f92b3933f1173c8577b9ac61c3767dddbda89
gateway/authz_mixin.py     bfe908efbe0504d3803571195cee92ac6717d9c5a0eda81e79549f8bff61b11f
```

`tests/validate_upstream.py` first checks, statically and without executing anything, every upstream member the patches call: the `_send_with_retry` keywords the router acknowledgment passes, the bound busy handler that `set_busy_session_handler` stores and that every call in `run.py` passes, the `_text_debounce` and `_background_tasks` stores, the signatures of the runner methods the router and the flush call, and `_adapter_for_source`, which `GatewayRunner` inherits from `gateway/authz_mixin.py`. It then checks apply, check, reverse, and reapply, checks that a v1.0.0 router install on the real `run.py` reverses to the pinned bytes and upgrades to the bytes of a fresh install, and exercises selected real FIFO and debounce methods with synthetic events. It never downloads source, imports an installed gateway, or edits the supplied fixture.

A separate `pinned-source` CI job runs `tests/fetch_pinned_source.py`. It downloads only these files from that exact public revision without credentials, verifies every hash before it writes or executes anything, and then runs this validator on disposable copies. It does not fetch mutable main or use deployed source.

To reproduce the job locally, fetch and verify the fixture, then validate it:

```bash
python3 tests/fetch_pinned_source.py ./upstream-fixture
python3 tests/validate_upstream.py ./upstream-fixture
```

`python3 tests/fetch_pinned_source.py ./upstream-fixture --validate` does both in one step, as CI does. The fetcher reuses byte-identical fixture files without rewriting them and refuses differing files, non-regular destinations, or a symlink output directory. Use a new directory when a destination conflicts. It checks all destinations before creating missing files and uses exclusive creation to avoid overwriting a file inserted during the fetch. Filesystem failures can still leave a partial set of verified files; rerunning completes the set. To use files obtained another way, supply a directory containing the pinned `base.py`, `run.py`, and `authz_mixin.py` directly (without the `gateway/` subdirectories). The validator refuses any file whose hash differs.

Revision [ed2d821021e073425994544dca292d36a12cf4a3](https://github.com/NousResearch/hermes-agent/commit/ed2d821021e073425994544dca292d36a12cf4a3), checked on 09-09-2026, has a different runner structure. The router installer refuses it because the required hook is absent. Compatibility with that revision and newer releases is unsupported. Do not bypass an anchor failure.

## Checks

Run the dependency-free suite with Python 3.10 or newer:

```bash
python3 tests/run_offline.py
```

It covers the classifier, router gates, concurrent admission and cancellation, invalid-limit warnings, installer failure and lifecycle paths, installer parity and derived preconditions, recovery slot reuse and exhaustion, the `--status` report for every state and the `--diff` output against the real write, upgrades and reverses of every router block that shipped (the list is checked against the first-parent history of main when the clone has full history, and skipped with the reason printed in a shallow clone), the pinned-source download and static contract checks, the installed-Hermes refusal, version agreement, and read-only transcript scanning. It does not import an installed Hermes. The runner fails if a `tests/test_*.py` file is neither listed in `CHECKS` nor named as needing an installed Hermes, so a new test cannot be added and then silently never run. CI runs once for each pull request update and once for each push to main. Python 3.10, 3.11, 3.12, 3.13, 3.14, and 3.15 on Linux and Windows are blocking jobs. Dependabot proposes updates to the pinned workflow actions weekly. The real-source checks `tests/test_debounce_fifo.py` and `tests/test_burst_fullpath.py` are separate from the offline suite and need a Hermes checkout with the patches applied. They import it from `HERMES_ROOT`, which defaults to `/opt/hermes`, for example `HERMES_ROOT=/path/to/hermes python3 tests/test_debounce_fifo.py`. Without one they exit 2 with `REQUIRES_HERMES`; the offline suite checks that refusal, never a gateway. For a read-only aggregate split of your own transcript, run `python3 tests/test_classifier.py --db /path/to/state.db`; it prints counts only. See [docs/CASE_STUDY.md](docs/CASE_STUDY.md) for the recorded local result and evidence boundary.

## Versioning and releases

The installers follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Their public contract is the command line (`--check`, `--reverse`, `--diff`, `--status`, `--version`), the result tokens (including the `STATUS` line and its states), the exit codes, the recovery copy names (each with its numbered `.2` to `.8` slots), and the `display.busy_overflow_*` config keys with their defaults and ranges.

- MAJOR: a flag, result token, exit code, recovery copy name, or config key changes or goes away, or the supported source pin is dropped.
- MINOR: a new supported source pin, a new option, or a change to classifier or routing behavior.
- PATCH: a fix that keeps the contract.

Compatibility with Hermes itself is pinned separately; see the compatibility table above. `VERSION` is the single source of the version. Each installer carries a copy as `__version__` so that it stays one standalone file, and `tests/check_version.py` fails the offline suite when the copies, `VERSION`, and `CHANGELOG.md` disagree. A release is an annotated `vX.Y.Z` tag on main. Pushing it runs `.github/workflows/release.yml`, which checks the tag against `VERSION` and the changelog, reruns the offline suite and the pinned-source gate, and then publishes both installers and a `SHA256SUMS` file as a GitHub Release, with the changelog section as the notes.

The next release gate checks headings and tag links outside fenced Markdown examples. `python3 tests/check_version.py --notes` preserves those examples in the selected release notes without treating their contents as release metadata.

To verify downloaded release assets, run `sha256sum -c SHA256SUMS` in the download directory. On Windows, compare the output of `Get-FileHash -Algorithm SHA256 <file>` with the listed value.

A release that changes the router's injected block is an upgrade for every existing router install, and each upgrade uses one of the eight recovery slots described in "Reverse and recover". Classifier changes are therefore batched into releases rather than shipped one at a time.

## License and provenance

MIT. See [LICENSE](LICENSE).

Hermes Agent is MIT licensed, Copyright (c) 2025 Nous Research. These patches are a derivative work and quote small portions of that source for context. They are an independent contribution and are not affiliated with or endorsed by Nous Research.

### Preflight multiple checkouts without changing them

Run `python3 tools/fleet_preflight.py staging=/path/to/hermes --expect fifo --format json`.
This local operator checks up to 24 labeled roots. Select just the optional router
with `--patch router`; compare an installation against the base, FIFO-only, or
parallel profile with `--expect`. Use `--require-pinned` for reconstructed
source identity and `--min-free-slots 1` for recovery headroom in each slot
family. Target hashes identify changes independently of the layout name. Save
JSON stdout, then pass it back with `--baseline FILE` to identify changed
fields per target; `--fail-on-drift` makes any change fail the gate. Baselines
must cover the same names and patches. A changed digest does not establish
malicious modification or runtime behavior. Use table output for a summary
or `--format jsonl` for one path-redacted record per target plus totals.
The default timeout is 15 seconds per installer; an unavailable target fails
the gate without hiding its peers. Exit 0 means the requested checks passed,
1 means a target failed, 2 means invalid arguments or baseline. Labels are
included verbatim: choose non-sensitive ones. No patches, gateway or live
messages are run by the preflight.


When the list of sites changes, keep the previous JSON report and compare the
new list with the same patch selection. For example, if yesterday's report
inspected the routers at `alpha` and `beta`, run:

```sh
python3 tools/fleet_preflight.py alpha=./alpha gamma=./gamma --patch router --baseline yesterday.json --compare-membership --format json
```

The report lists `gamma` under `summary.membership.added`, `beta` under
`removed`, and `alpha` under `common`. An included checkout that cannot
be inspected appears as `UNAVAILABLE` and blocks its target. A removed
label simply means it was absent from this invocation. Only current targets
appear under `targets`, so this report can become the next baseline. Field
changes and inspection gates keep their per-target counts. Add
`--fail-on-drift` to exit 1 if labels changed even when all inspected targets
passed. The membership summary then sets `drift_gate_failed` to true.

## Offline deployment rehearsal V2

Previously, `fleet_preflight.py` could compare the current patch layout with a profile. Operators still had to establish which files an upgrade would produce, which backups it would consume, and where to resume after an interruption. The V2 workflow takes a rollout manifest and offline copies of the checkouts, rehearses both installers, and saves the before, after, and recovery-file hashes. It runs no gateway and has no command for changing the supplied checkout.

Create a manifest like this and keep it outside your input copies. Each label is bound explicitly on the command line, so the same plan can move between machines.

```json
{
  "format": "hermes.rollout/v2",
  "sites": [
    {"label": "canary", "profile": "fifo", "wave": 1, "require_pinned": true},
    {"label": "worker", "profile": "parallel", "wave": 2, "require_pinned": true}
  ]
}
```

```bash
python3 tools/rehearse.py plan --manifest rollout.json canary=/copies/a worker=/copies/b > first.json
python3 tools/rehearse.py show first.json
python3 tools/rehearse.py drill first.json --after 1
python3 tools/rehearse.py drift first.json canary=/copies/a worker=/copies/b
python3 tools/rehearse.py recover first.json canary=/fresh/a worker=/fresh/b
python3 tools/rehearse.py attest first.json canary=/fresh/a worker=/fresh/b
```

**Rehearsal and review**

1. Assign each site a target profile (`base`, `fifo`, or `parallel`), a consecutive wave starting at 1, and a pinned-source policy. The manifest accepts up to 24 distinct labels. Clearing `require_pinned` allows a recognized layout to be rehearsed against different source bytes.
2. `plan` copies only the two known target files and their named recovery slots into a private temporary directory. It runs this repository's installers on the copies, checks the resulting layout, and records the exact file hashes. Source files are compiled and inspected without importing them. Host permissions, service availability and runtime behavior need separate checks.
3. For each change, the planner restores its pre-change target from the actual recovery file on the temporary copy, compares bytes, and inspects the original generation again. This covers upgrades of previously released injections as well as installs and removals.
4. `show` lists the chosen recovery slot, whether the installer creates or reuses it, and the free space remaining in that eight-slot family. An upgrade whose initial backup is missing can occupy the ordinary backup slot. Exhaustion blocks the site.
5. Wave gates show where rollout would stop. A failed site blocks its wave and holds later waves. Members of each wave are ordered by label. For a parallel profile, FIFO precedes the router. When the router is being removed, it precedes the FIFO transition. Every wave must rehearse successfully before the tool returns forward or rollback guidance.

**Interruption, recovery, and comparison**

6. `drill --after N` models interruption after N rehearsed target changes. It lists completed and remaining work and the exact recovery file and expected hash for each inverse step in reverse order. The earlier rehearsal proved these restore operations on disposable inputs.
7. `drift` compares a fresh offline copy with the initial image. `--against after` selects the final image. Differences identify individual target or recovery-slot hashes, including a replaced backup at the same occupied slot.
8. `recover` works in a fresh process using the saved plan and a new set of operator-supplied copies. A matching rollout prefix gives forward and rollback steps. An unknown image or out-of-order change holds the rollout. After a recognizable partial rollback, it lists only outstanding restores and requires a new forward plan. A restored target with a reused backup can be byte-identical to its initial image. The report describes observable state.
9. `attest` checks every expected post-rollout source and recovery file. A passing report binds those observations to the plan ID. Source drift, missing targets, or changed backups produce a failed attestation.
10. Rehearse a different manifest on the original copies into `second.json`, then run `python3 tools/rehearse.py compare first.json second.json`. The comparison shows both wave gates and ordered transitions and the difference in new recovery slots. Both plans must use identical source images, recovery inventories, and installer hashes.

**Migration and evidence**

Existing single-target installer commands and `hermes.fleet-preflight/v1` reports remain available. To migrate a fleet, reuse its checkout labels in a new rollout manifest and capture fresh input copies. A V1 report contains aggregate slot counts and cannot reconstruct the bytes needed to rehearse recovery. The standalone installers follow their existing version contract. `tools/rehearse.py --version` identifies the current workflow as 2.10.0. Its portable plan uses `hermes.rehearsal/v2`.

Save plans from a trusted checkout and keep their IDs separately if they will be transferred. The content checksum detects corruption. Anyone who can replace a plan can also recompute the checksum. Restart and drill check that the local installer bytes match the recorded versions. A plan contains labels, hashes, and layout information. Choose labels appropriate for its audience.

Inputs must be stationary regular files, with real directories beneath the selected checkout. Each file is limited to 2 MiB and each target plus its recovery slots to 16 MiB. Use a temporary directory outside every input checkout. The planner never follows a recovery symlink, executes supplied source or manifest instructions, or invokes a live service. A process killed during rehearsal can leave its private temporary directory behind. Rerunning from the same inputs reproduces the plan. Exit 0 indicates success, 1 a blocked rehearsal or unmet observation, and 2 invalid input.

**When an offline copy is being refreshed.** A plan or fresh observation reads the named targets and recovery slots across the fleet, then reads each previously readable target and its slots a second time. If a target becomes unreadable, a named slot appears or disappears, or the sampled hashes differ, the tool marks that patch `input-changed`. Affected plan rows discard their rehearsal hashes. Recovery, wave admission, and attestation withhold steps or receipts that depend on those observations. Wait for the copy to finish and run the same command again. Commands that only read saved records, such as `show` and `compare-handoffs`, cannot establish current file state.

Both sweeps use the same file and target size limits. Agreement means that each named target and its slot inventory matched at its two reads. The reads take place in sequence across sites, so they cannot establish a single instant of fleet-wide consistency. A writer can restore identical bytes between reads or change a file after the last read. Untracked files are outside the check.

Run `python3 tests/test_rehearsal_decisions.py` to reproduce a copy refresh during recovery assessment. The fixture starts with only the canary router matching, changes the canary, then brings the worker router into agreement. Earlier versions combined the two matching reads into a successful assessment. With 2.4.1 the assessment exits 1 with `unavailable` and names the canary router. A retry after publication reports the settled difference. Restoring the expected canary bytes brings the assessment back to `matched-effect`.

The offline runner includes `tests/test_rehearsal.py`. It exercises all ten tasks using CLI subprocesses, CRLF fixtures, a previous router generation, a restore with and without the original backup, stale installers, altered plans, and recovery-slot failures. Hosted CI runs the suite across the existing Linux/Windows Python matrix.

### Admit and attest one wave

Rehearsal 2.1 reads saved 2.0 plans. A plan's static wave verdict means the transitions worked on disposable copies. To decide what a particular wave can do **now**, take fresh offline copies of every site and supply the recovery budget for their real volumes. This includes sites outside the wave so the gate can catch a changed canary or an early start elsewhere.

Create `budget.json` with the operator-observed bytes available for retained backups, the bytes to keep in reserve, and the minimum number of free slots to leave in each affected patch's recovery family. Sites that draw on one volume belong together. Each plan label appears exactly once.

```json
{
  "format": "hermes.recovery-budget/v1",
  "volumes": [
    {"id": "gateway-disk", "sites": ["canary", "worker"],
     "available_bytes": 10485760, "reserve_bytes": 1048576, "min_free_slots": 1}
  ]
}
```

```bash
python3 tools/rehearse.py wave first.json --wave 1 --budget budget.json canary=/fresh/a worker=/fresh/b
python3 tools/rehearse.py attest first.json --through-wave 1 canary=/new/a worker=/new/b
python3 tools/rehearse.py wave first.json --wave 2 --budget budget.json canary=/new/a worker=/new/b
```

An admitted result lists only unfinished changes in the selected wave. A completed wave returns a boundary attestation. A hold returns an empty `eligible` list. The gate verifies earlier waves against their post-change hashes, future waves against their original hashes, and the current wave against an ordered prefix. It forecasts backup space for unfinished changes on each shared volume. Already created or reused backups cost zero additional bytes. A volume can fail its byte reserve or an individual patch can fail its slot reserve. The budget covers retained recovery copies. Temporary installer files, filesystem overhead and other writers require separate allowances. Refresh the available-byte inputs after work or other disk usage.

`attest --through-wave N` returns a portable receipt only when all targets and named recovery slots through N match their final images and every later site still matches its initial image. Its ID binds the plan, wave, and observed inventory hashes. Keep the receipt with the operator record. The next wave checks fresh snapshots again, even when the previous receipt passed.

After an interrupted installer, a new backup beside an unchanged source can mean that the installer stopped just before its atomic replacement. An operator who already restored that target produces identical bytes. For this image, `recover` holds with `backup-written-or-target-restored`. If the operator knows rollback started, `recover first.json --rollback-started LABEL=PATH ...` checks the complete inventory and lists only outstanding restores. Unknown source or recovery hashes still hold. A blocked plan in `compare` reports its rehearsed transition count as withheld and returns an empty `rollout_order`.

### Forecast capacity for the remaining rollout

Before starting the canary, or after an interruption, an operator can check whether the current recovery budget covers every remaining wave. Run the forecast with the saved V2 plan, current per-volume budget and fresh offline copies of all sites.

```bash
python3 tools/rehearse.py forecast first.json --budget budget.json canary=/fresh/a worker=/fresh/b
```

The command first verifies that the fleet matches a forward rollout prefix. For each unfinished wave it projects the same retained backup and slot requirements as `wave`, then carries each volume's closing byte balance into its next wave. Already created backups and planned reuse cost zero additional bytes. Refresh the budget at a restart so its starting balances already account for completed writes. A wave with pending work checks every volume participating in that wave. Waves with no pending transitions skip prospective budget checks.

If a canary and worker will retain 817 and 816 bytes respectively on a shared volume, 1,632 available bytes and a zero reserve give `state: insufficient`, `first_failing_wave: 2`, and `minimum_extra_bytes: 1` for that volume. With 1,633 bytes the forecast fits. Separate volumes keep separate balances. For each affected target, the wave report gives the forecast free slot count and any slot reserve failure. Adding bytes alone cannot create a free slot. All later wave rows are marked `conditional` after the first failure. Their figures assume every preceding wave eventually proceeds with the same plan and costs.

A fit exits 0. A shortfall or an unrecognized fleet image exits 1. Unknown, unstable, or out-of-order observations withhold the projection. Recheck actual available bytes and use `wave` to admit each wave. The forecast relies on the supplied volume mapping and budget. Temporary files, other writers, drive allocation overhead, and changes after the observation are outside the estimate. Run `python3 tests/test_rehearsal_waves.py` to reproduce the one-byte boundary, reforecast after a real fixture install, and compare the result with the next wave's admission.

### Rehearse a missing backup from an offline archive

If `attest --through-wave` identifies a missing recovery slot, an operator can check whether an older archive still contains the bytes needed for that boundary. Use the saved V2 plan and current offline copies of **every** site. Supply an independent archived checkout for each site with missing slots. An archive may predate the install.

```bash
python3 tools/rehearse.py rehearse-backups first.json --through-wave 1 \
  --archive canary=/archives/earlier/canary canary=/incident/canary worker=/incident/worker
```

The command checks all earlier and selected wave sites against their final images, and later sites against their initial images. For each absent named recovery file it looks for the exact planned SHA-256 in that site's archived copy of the same patch. The archived target itself can be the donor, for example the original FIFO source before installation. The matching named slot takes priority when several archive files have identical bytes. The tool copies each affected patch's entire named inventory to a private temporary directory, fills the missing files, and reopens and hashes the result. It discards that directory and checks current and used archive images a second time.

| Result | Operator interpretation |
|---|---|
| `intact` (exit 0) | The supplied current copies already match the requested boundary. |
| `covered` (exit 0) | The scratch reconstruction matched. Each row in `files` identifies the site, patch, missing role, archive role, byte count, and SHA-256. The original slot remains missing. |
| `hold` (exit 1) | At least one site failed verification. Inspect `issues` for the affected site and patch. A changed source, unexpected or altered occupied slot, missing donor bytes, or a detected refresh withholds the entire coverage list. |

Use regular offline checkouts. Each archive binding must be distinct from the current checkouts. The two reads have the same sampling and size limits as other fresh observations. This rehearsal verifies named file bytes against the supplied plan. It establishes neither archive provenance nor filesystem metadata, and it issues no wave receipt. To verify a separately reconstructed copy, point the existing `attest --through-wave` command at that copy. Run `python3 tests/test_rehearsal_waves.py` to reproduce a two-backup loss, rebuild on a third copy, and compare its receipt with the receipt captured before the loss.

### Rehearse rollback while keeping the canary

When the canary should stay deployed, use a saved V2 plan and fresh offline copies to test the rollback of later waves. Set `--keep-through N` to keep the sources deployed through wave N. Set it to 0 for the original source versions. The command checks that the requested source boundary is reachable by reversing the currently applied prefix.

```bash
python3 tools/rehearse.py rehearse-retreat first.json --keep-through 1 canary=/incident/canary worker=/incident/worker
```

For a fully applied two-wave parallel rollout, the report rehearses the worker router restore followed by the worker FIFO restore. It keeps the canary as observed. For each restore it reads the entire named patch inventory, copies it to a private directory, restores the source from the actual staged recovery file, and rereads the source and every recovery slot. Each `restores` entry records the site, patch, slot, byte count, and source hashes before and after restoration. A final sweep checks the input images again after scratch work.

`rehearsed` means all selected reversals succeeded in scratch. `already-at-source-boundary` means no source restore was needed. The `projected_inventory_sha256` covers every site's named patch sources and recovery slots. Restoring the worker can leave two recovery files that were absent at the original wave-1 boundary. In that case `strict_boundary_match` is false and `boundary_differences` lists those retained files. Reuse of preexisting backups can yield an exact match. Run `attest --through-wave N` on separate copies to check their actual wave boundary, or `drift --against before` for wave 0. A projected hash alone cannot attest the current fleet.

A recognized interruption rehearses only outstanding restores. A new backup beside an unchanged target can mean a pre-replacement stop or an operator restore. Supply `--rollback-started` only when the operator knows restoration began. An unreached source boundary, out-of-order change, damaged backup, or detected input refresh produces a hold and an empty restore list. The dry run covers named file contents on the supplied copies. Permissions, running gateway behavior, other files and changes after the sampled reads are outside its scope.

Run `python3 tests/test_rehearsal_waves.py` to reproduce the two-wave retreat, manually restore a separate worker, and compare its full file digest and ordinary attestation differences with the rehearsal.

### Verify the receiving copy against a saved retreat

Save the successful JSON from `rehearse-retreat` before sending offline copies to a reviewer. `verify-retreat` accepts successful reports from 2.7 onward, including reports that needed zero restores. Give it the same trusted V2 plan, the saved report, and fresh copies of all sites on the receiving side.

```bash
python3 tools/rehearse.py verify-retreat first.json retreat.json canary=/received/a worker=/received/b
```

The reviewer reconstructs the projected inventory from the plan and the report's retained files, checks its digest, and validates the original prefix, ordered restore witnesses, and projected boundary. It reads each receiver source and named slot twice. When a recovery file matches a recorded hash, its actual length must also match the saved byte count.

| State | What the receiver's named files show |
|---|---|
| `verified` | All source and recovery hashes match the saved projection. This is the only exit-0 result. |
| `pending` or `partial` | The entire inventory matches the saved starting point or an intermediate restore in its original order. `matching_prefix` counts matching restores. |
| `diverged` | The stable receiver differs from every admitted point. `differences_from_projection` names each mismatch against the final projection. |
| `unavailable` | At least one named target could not be sampled reliably. A complete observed digest is unavailable. |

For example, restoring a worker source and losing its newly retained backup can return the fleet to an earlier wave's exact inventory. Ordinary wave attestation then passes, but the receiving copy diverges from the saved retreat because its backup is missing. `python3 tests/test_rehearsal_waves.py` reproduces this case and verifies a separately restored receiver.

To bind the handoff to a specific report, retain its `report_id` independently and pass it with `--expect-id`. The ID is SHA-256 over the parsed report serialized as compact, key-sorted ASCII JSON. A sender can obtain it by running the same check against its copy, including when the result is pending. This ID covers the report's boundary and rollback premise as well as the file projection. A mismatch returns a hold. Invalid reports exit 2. A verified result establishes sampled byte agreement with the supplied evidence. File history, authorship, metadata and subsequent writes remain outside that check.

### Start a successor rollout after a verified retreat

After rollback, `recover` can require a new forward plan. Use `replan-retreat` when the next rollout must start from the exact named sources and retained backups in a saved successful retreat. Supply the predecessor plan, saved retreat report, successor manifest, and current offline copies of all predecessor sites. The new manifest can change profiles, wave order, and pinned-source policy. It must keep the same site labels.

```bash
python3 tools/rehearse.py replan-retreat first.json retreat.json --manifest next-rollout.json \
  canary=/received/a worker=/received/b > successor.json
```

The command verifies the receiver against the saved report, rehearses the successor manifest using the local installers, and compares each site's captured starting inventory with the agreed projection. For example, an unchanged worker source may have retained an identical backup during rollback. Losing that backup between verification and planning would change the next install from slot reuse to a new write. That mismatch withholds the successor and names the affected file.

On exit 0, stdout is the same standard V2 plan that ordinary `plan` would produce on those exact inputs. Pass it directly to `show`, `forecast`, or `wave`, including with the 2.8 CLI. Keep the predecessor plan and retreat report alongside it to retain the handoff history. The successor's ID covers its own new manifest, installers, and file inventories. For a handoff with an independently retained retreat report ID, pass `--expect-id` as in `verify-retreat`.

A hold exits 1 and emits diagnostic JSON instead of a plan. Check the exit status before consuming redirected output. The diagnostic distinguishes an unverified receiver, a changed or unreadable planner capture, and a successor rehearsal blocked by its new policy or patch requirements. Invalid inputs, including a changed label set, exit 2. Passing establishes agreement for the sampled named files. Use fresh observations for subsequent wave admission. Run `python3 tests/test_rehearsal_replan.py` to reproduce loss of a recovery slot between the two reads and a successful retry after its bytes are restored.

### Review a saved successor after the checkouts are gone

Keep the predecessor plan, its successful retreat report, the proposed successor plan, and a separately retained copy of the intended successor manifest. A recipient can review these four JSON files offline, including plans produced by 2.9. For example, two ready successors can contain the same number of changes yet assign a different canary. A ready plan built after a backup disappeared can also start from a different inventory.

```bash
python3 tools/rehearse.py review-successor first.json retreat.json successor.json --manifest next-rollout.json
```

A `consistent` result (exit 0) means the saved plans are ready, the retreat projection agrees with the predecessor, and the successor matches both the intended policy and the projected starting files. The reviewer compares labels, profiles, waves, pinned-source policy, and each recorded source and recovery slot. A `hold` (exit 1) identifies missing or extra sites, changed policy fields, specific file hashes, rehearsal failures, or ID mismatches. Invalid plans or retreat records exit 2, including two restore witnesses that assign different lengths to the same file digest. The report identifies its evidence as `archived-files-only`.

If the recipient has independently retained IDs, supply `--expect-report-id` and `--expect-successor-id` to check the exact artifacts. The report ID also covers historical witness lengths. The successor ID also covers installer and projected after-file hashes. Without these pins, a different internally consistent artifact can pass. Archive review cannot remeasure an original backup, establish authorship or execution, or report the state of a checkout today. Use `verify-retreat` on current offline copies to check the receiving files.

Run `python3 tests/test_rehearsal_replan.py` to reproduce a changed canary and a missing retained backup, then review the correct archive restored under new paths.

### Hand wave evidence to another operator

Rehearsal 2.2 can package the receipts written by 2.1 and later. The recipient needs the same trusted plan. The bundle contains receipt hashes and wave numbers, and omits checkout paths, source text, operator identity, timestamps, and recovery budgets.

Save each boundary report as it occurs. After the final wave in a handoff, package the files in wave order, starting at wave 1:

```bash
python3 tools/rehearse.py attest first.json --through-wave 1 canary=/copies1/a worker=/copies1/b > wave1.json
python3 tools/rehearse.py attest first.json --through-wave 2 canary=/copies2/a worker=/copies2/b > wave2.json
python3 tools/rehearse.py handoff first.json wave1.json > first-handoff.json
python3 tools/rehearse.py handoff first.json wave1.json wave2.json > second-handoff.json
```

The packer accepts a raw `hermes.wave-attestation/v1` receipt, a passing `attest --through-wave` report, or a completed `wave` report. Every included wave must appear once in consecutive order. Each evidence input is limited to 128 KiB and each handoff to the plan's 24-wave maximum. Inspection validates the plan binding, wave scope, individual receipt checksums, and expected inventory hashes as well as the enclosing bundle ID. A valid wave with zero changed files still has its own receipt.

```bash
python3 tools/rehearse.py inspect-handoff first.json second-handoff.json --require-through 2
python3 tools/rehearse.py compare-handoffs first.json first-handoff.json second-handoff.json
python3 tools/rehearse.py verify-handoff first.json second-handoff.json --require-through 2 canary=/fresh/a worker=/fresh/b
```

`compare-handoffs` identifies an advance, rewind, or the same boundary. It reports which sites changed checkpoint and the expected source or recovery-file differences between those checkpoints. It can show a wave advance with no byte changes. `verify-handoff` additionally reads every named target and recovery file in freshly supplied copies at the last included boundary. A mismatch gives file-level differences and a hold, without issuing a replacement receipt. Earlier receipts are checked against their expected plan states.

**Trust and freshness.** The plan and wave determine the valid inventory and receipt hashes. Anyone holding the plan can reconstruct them without witnessing a rollout. Historical inspection proves consistency with that plan. Producer identity, the date of observation and chain of custody require independent evidence. To detect substitution, pass `--expect-id` with an ID retained or conveyed through a trusted channel. To detect an otherwise valid shorter history, pass `--require-through N`. Fresh verification establishes agreement only for the offline copies supplied during that read. Budget figures in a completed-wave report are discarded when packaging the receipt. The handoff attests source and recovery-file images.

A complete observed wave now returns its boundary receipt even if a refreshed budget has fallen below reserve. The response retains the reserve findings, sets `reserve_met` to false, and lists zero eligible actions. The same budget on an unfinished wave can still block further work. Invalid or corrupted handoff input exits 2. Policy holds and fresh mismatches exit 1. Successful historical inspection or fresh verification exits 0.

### Recheck one selected recovery step

Rehearsal 2.3 addresses a shift handoff between inspecting an interruption and preparing to act. A saved `recover` report describes the whole choice at the time of inspection. On the two-wave regression fixture, after FIFO changes and before the router changes, the first inverse restores FIFO. After a later router change, the correct first inverse restores the router. The original report still names FIFO. The commands below save one selected step and check whether that particular choice still fits fresh offline copies.

```bash
python3 tools/rehearse.py prepare-recovery first.json --direction rollback canary=/initial/a worker=/initial/b > restore.json
python3 tools/rehearse.py check-recovery first.json restore.json --direction rollback canary=/fresh/a worker=/fresh/b
```

Preparation selects the first remaining step in the chosen `resume` or `rollback` direction. The decision records the plan ID, direction, rollback premise, recognized progress, and the hashes of every named source and recovery slot in the fleet. The `next` record includes the expected current source hash and the resulting target hash. A rollback also names the exact recovery file and its required hash. Existing portable V2 plans work without conversion.

A successful recheck rebuilds the saved decision from the plan, checks the local installer digests, and reads the operator-bound copies again. The only proposed action in its output is the same single step. A changed target, missing or replaced recovery copy, or later valid rollout step returns a hold with file-level differences and no substitute action. Choose a new decision explicitly after reviewing the changed state. If an observed backup can represent either an interrupted install or an actual restoration, both commands default to a hold. Use `--rollback-started` on both commands only when the operator knows rollback began. This choice permits rollback guidance only.

A decision is limited to 192 KiB. Use `check-recovery --expect-id HASH` with a decision ID retained through a trusted channel to detect substitution. A checksum identifies the contents; anyone with the plan and matching inventory can reproduce it. Confirmation covers observed file contents on the supplied copies. It cannot identify an intervening change that restored identical bytes, lock a target, or reserve disk space. For forward changes, use the separate `wave` command to check the current canary and recovery budget. Neither recovery command applies the step.

Run `python3 tests/test_rehearsal_decisions.py` to reproduce the positive and negative cases. The test reads the FIFO recovery copy independently and compares it with the original fixture bytes, confirms the selected restore after relocating the copies, then advances the router with the real installer on a disposable copy. The old decision must hold. Other cases replace a backup with different bytes of the same length, remove it, or add an unrelated worker backup; each change must withhold the step and identify the affected file. Exit 0 means a decision was prepared or confirmed, 1 indicates a hold, and 2 indicates invalid input.

### Assess the outcome of one recovery step

Rehearsal 2.4 adds a read-only post-step check. Use the saved recovery decision you prepared before the operation. Once the operator has taken fresh offline copies, compare the entire fleet with the exact effect that decision predicted:

```bash
python3 tools/rehearse.py assess-recovery first.json restore.json canary=/after/a worker=/after/b
```

The assessor rebuilds the saved decision and checks its plan and installer identities. For a resume, the expected source and recovery slot come from the installer's rehearsed after-image. For a rollback, the expected target is the hash of the recorded recovery file, and the recovery file itself must remain intact. All other named sources and recovery slots must exactly match the inventory saved in the decision. The report lists the selected patch, expected file changes, recovery-copy hash, and any differences on the selected target or elsewhere in the fleet. It issues no action instructions. An independently retained decision ID can be supplied with `--expect-id HASH`.

| Outcome | What the fresh copies establish |
| --- | --- |
| `matched-effect` | The complete observed inventory equals the one-step prediction. |
| `unchanged` | The observed inventory equals the saved pre-step inventory. An intervening operation that restored identical bytes is indistinguishable. |
| `backup-only` | The selected forward step's new recovery slot is present and the target still has its old bytes. An interrupted write or a later restoration can leave this image. |
| `diverged` | The complete readable inventory has a different combination of file hashes. A correct target with a missing backup, a subsequent valid worker transition, or collateral drift prevents a one-step match. |
| `unavailable` | At least one target could not be read safely. The report identifies the affected site and patch. |
| `hold` | A plan, installer, or supplied decision-ID gate stopped the assessment. |

Exit 0 means `matched-effect`. Other observed outcomes and policy holds exit 1. Invalid inputs exit 2. The observation covers the named files in the supplied copies. Matching bytes establish neither an actor nor a time of execution. Gateway behavior, available storage, filesystem permissions and changes outside those files require separate evidence.

**Reproduce the decision boundary.** Run `python3 tests/test_rehearsal_decisions.py`. It starts with one FIFO install, confirms the next router decision, and runs the actual router installer on a disposable target. The observed target and new backup match the independent byte hashes. Removing that backup makes the assessment diverge even though the target hash remains correct. In a second branch of the test, applying the next worker change produces a valid later fleet state and still fails the exact-one-step check. The restore test compares the result with the independently retained original bytes and requires the saved backup to survive. The earlier `check-recovery` command continues to answer whether the preconditions for acting still hold.
