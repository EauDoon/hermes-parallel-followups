# Source patches for older Hermes checkouts

Current Hermes does not need these. Use the [plugin](../README.md) on Hermes v1.0.0 or later.

Before v0.22.3, Hermes joined separate follow-ups into one turn. Two installers fix that by editing a Hermes source checkout. The first keeps follow-ups separate. The second, optional, sends self-contained ones to a background task. Both refuse any source they do not recognise, and only [Hermes `d7b36070`](https://github.com/NousResearch/hermes-agent/commit/d7b36070ef807841699ad32c5b6af547fee3ff64) is verified.

**Known limit of the second patch.** Its classifier is weaker than the plugin's, and its background task gets no conversation. On the 108 context-dependent messages in sets a and b of [`tests/data/followups.jsonl`](../tests/data/followups.jsonl), it sends 84 to an agent with no history. It is off by default. Leave it off, or update Hermes and use the plugin.

## Install

You need Python 3.10+, a Hermes source checkout with `gateway/`, and `display.busy_input_mode: queue`. These are operator-installed patches, not an LLM skill.

1. Inspect without writing:

```bash
git clone https://github.com/EauDoon/hermes-parallel-followups.git
cd hermes-parallel-followups
python3 tools/inspect_gateway.py /path/to/hermes --mode install-check
```

For a fresh installation, expect `APPLICABLE` for each target you intend to patch. Stop on a refusal. To preview the actual edit, run the corresponding installer with `--diff`.

2. Stop the gateway and other source writers. Apply the [FIFO patch](../patches/apply_debounce_fifo_patch.py) first. Run the [router patch](../patches/apply_busy_overflow_router_patch.py) only if you also need parallel follow-ups.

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

FIFO preserves arrival order for separate flushed text bursts. It keeps Hermes’s debounce timing and uses existing fallbacks for media, unavailable runners and queue limits. See the [case study](CASE_STUDY.md) and [offline routing map](architecture.html) for worked examples.

The router defaults to **off**. After installing it, use these display keys for bounded background work:

```yaml
display:
  busy_overflow_background: independent  # off | independent | all
  busy_overflow_max_per_session: 2
  busy_overflow_max_total: 8
```

`independent` queues context-dependent follow-ups. `all` can route them without conversation history, so answers may miss context. Commands, media and explicit replies stay queued. Limits are 0 to 32 per session and 0 to 128 total; zero or an invalid limit disables dispatch. A task that never finishes cancellation cleanup can occupy a slot indefinitely.

## Compatibility before installation

| Hermes source | What is known |
| --- | --- |
| `d7b36070` | Fixture hashes, install/reverse lifecycle and selected real methods tested with synthetic events. No complete live-gateway test. |
| [`ed2d8210`](https://github.com/NousResearch/hermes-agent/commit/ed2d821021e073425994544dca292d36a12cf4a3) | Router refuses: expected hook absent. |
| v0.22.3 and later | Both installers refuse the moved patch sites. The first patch is no longer needed: the gateway's own queue keeps follow-ups separate. |
| Other revisions | Unverified. A recognized source layout does not establish runtime compatibility. Never bypass an anchor failure. |

A successful preflight does not lock files or reserve storage. Inspectors return exit 2 for incompatible targets or arguments and 3 for staging, compile, recovery or target-change failures. [Exact installer commands and status tokens](https://github.com/EauDoon/hermes-parallel-followups/blob/1cc4cccc9478382499a12bddd9c250d8ecba34e2/README.md#quick-start).

## Reverse and recover

Stop the gateway and other writers. Inspect reverse preconditions, then reverse only the patches you installed:

```bash
python3 tools/inspect_gateway.py /path/to/hermes --mode reverse-check --json
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --reverse --check
python3 patches/apply_debounce_fifo_patch.py /path/to/hermes/gateway/platforms/base.py --reverse
python3 patches/apply_busy_overflow_router_patch.py /path/to/hermes/gateway/run.py --reverse
```

Restart the gateway. Backups are next to each source file (`*.bak-pre-debouncefifo` and `*.bak-pre-overflowrouter`). Each copy kind has eight slots. The installer reuses identical bytes but will not overwrite a different backup. If reversal refuses, inspect `--status` and compare hashes before recovering anything by hand. Never copy a backup over unrelated changes. [Backup and upgrade details](https://github.com/EauDoon/hermes-parallel-followups/blob/1cc4cccc9478382499a12bddd9c250d8ecba34e2/README.md#reverse-and-recover).
