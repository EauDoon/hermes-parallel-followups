# Case study: fixing busy-queue message jumbling

**Historical.** This describes Hermes before v0.22.3 and the [source patches](SOURCE_PATCHES.md) for it. Current Hermes keeps follow-ups separate by itself. To answer them in parallel, use the [plugin](../README.md).

This case study explains one narrow debugging result: a busy Hermes session can turn several separate follow-ups into one unlabeled turn. It records the smallest effective fix, the safety fallbacks around it, and the local evidence that can be reproduced without an installed Hermes gateway.

**Evidence status:** section 5 records the offline run and section 6 the pinned-source gate run, both for the changes in this version. Live gateway checks were not run.

## 1. The symptom

Assume the agent is already processing a turn and `display.busy_input_mode` is `queue`. A user sends three separate questions:

```text
1. what are the health benefits of cold plunges
2. who founded Anthropic and when
3. why did the Ming dynasty ban maritime trade
```

The historical queue path can leave one pending event shaped like this:

```text
what are the health benefits of cold plunges
who founded Anthropic and when
why did the Ming dynasty ban maritime trade
```

The drain then runs one turn. The model receives a block without message boundaries, so the response can mix questions, answer in the wrong order, or pair an answer with the wrong prompt. The failure is message merging, not a model quality issue.

## 2. Root cause

The busy handler in `gateway/run.py` returns `False` for plain text in queue mode. That deliberately falls through to the platform adapter. The adapter's `_flush_text_debounce_now` historically called `merge_pending_message_event(..., merge_text=True)`, which appends each flushed burst to the single pending slot with a newline.

Hermes already has a FIFO entry point, `_queue_or_replace_pending_event`. The FIFO is used by other busy-input paths, including interrupt mode, steer fallback, and `/queue`. Queue-mode text returned before reaching it. The debounce window was useful for joining two quick taps that form one thought, but it did not put a bound on merging across a long active turn.

## 3. Minimal fix

The debounce patch changes the flush boundary so a flushed burst is offered to the runner's existing FIFO entry point. It reaches that runner through the bound `_busy_session_handler` already installed on the adapter. No new queue or event type is needed.

```text
flushed burst -> existing FIFO -> pending slot plus ordered overflow entries
```

The result is one queued turn per flushed burst, in arrival order. The 0.35 second rolling debounce and 1.0 second hard cap stay unchanged, so two taps inside the debounce window can still represent one thought.

The optional router is a separate choice. When at least one follow-up is already waiting, `independent` mode can send a self-contained text question to `_run_background_task` while context-dependent text remains in the main queue. `all` can also route contextual text and carries a higher cold-context risk. The router is disabled by default.

## 4. Fallback and cancellation tradeoffs

The boundary fix keeps delivery as the priority when the FIFO cannot safely accept an event:

| Situation | Behavior | Cost |
| --- | --- | --- |
| No runner, unresolved adapter, or different adapter owns the source | Use the historical pending-slot merge | The text is delivered, but boundaries can merge. |
| A different sender already holds the pending slot | Give the burst its own FIFO turn | Merging would put two people in one turn. If the FIFO cannot take the burst, it stays in the debounce store instead of being merged. |
| The pending slot or the burst is a photo, or already has media URLs | Preserve the historical caption merge | That is the in-place merge the FIFO would do, and it does not grow the queue. A video, voice, or document with no media URLs stays on the FIFO, because the historical merge would replace the slot and drop it. |
| The FIFO reaches its 32-event pending cap or declines silently | Use the historical merge | Delivery is preserved, but strict separation and ordering can be lost at capacity. |
| Two taps arrive inside the debounce window | Keep them in one burst | This intentionally treats a split thought as one turn. |

The router has its own conservative limits:

- `independent` routes only text that looks self-contained. `all` can route contextual text and therefore has a higher cold-context risk.
- A background agent starts without conversation history, and its answer is not written into the main transcript. In `independent` mode, ambiguous, corrective, artifact-mutating, quoted, media, command, internal, empty, and short messages stay queued. `all` relaxes the classifier for contextual text.
- The default cap is two overflow tasks per session and eight across the runner. Zero disables dispatch. A value outside 0 to 32 per session or 0 to 128 in total, or one that is not an integer, fails closed to queueing and logs one warning per distinct value, so the operator can see why nothing runs in parallel.
- The acknowledgment and generation share one owned task. After the five-second acknowledgment deadline the owner requests cancellation and starts generation. A slow adapter can still be cleaning up when the answer finishes. The owner retains its capacity slot until both operations finish. A send failure permits generation. Cancelling the owner while it waits for the acknowledgment prevents generation. An acknowledgment that ends cancelled while its owner was not cancelled counts as a send failure. Completed, failed, and canceled tasks release capacity. Failed generation is observed and is not retried.
- Background work uses the main model, so enabling it can add concurrent provider calls and rate-limit pressure.

The deadline tests hold a synthetic acknowledgment in cleanup after cancellation. They verify that generation can finish exactly once while cleanup is still blocked. They also finish the two operations in either order and check that the router can reuse the slot only after both finish. All callbacks run in process.

These choices make a false queue classification slower, while a false background classification can answer a context-dependent question without the conversation that explains it.

### Classifier detail

The classifier is shape-based and makes no extra model call. In `independent` mode it queues a message when it finds a back-reference such as `(2)`, `(b)`, `option 2`, `option B`, `as you said`, `what about`, `the former`, `the first answer`, `what did we decide`, or `also` (other than `also known as`, `also called`, `also named`, and `also referred to`); a continuation opener such as `ok`, `leave`, `implement`, or `instead`; a deictic token such as `it`, `this`, `that`, or `ones`; an artifact-mutating verb such as `amend`, `edit`, `update`, or `bold`; fewer than 25 characters; no interrogative opener; or fewer than two content words.

Regression cases cover existential `there`, apostrophe normalization in `what's`, and the time idiom `these days`. Format characters and the other controls (backspace, DEL) queue, because they can hide a contextual token; newline, carriage return, and tab do not. A combining mark that NFKC does not fold into a letter queues for the same reason; a mark that recomposes does not: the NFD test input, "Sa" followed by U+0303 and "o", becomes "São" under NFKC and stays routable. First-person back-references are matched together with their verb, so `what did we decide`, `which model did we pick`, `why don't we`, `should we`, and `what should we do` queue while an ordinary question that merely mentions the US, or asks to be told about a fact, stays routable. `did you recommend`, `did you decide`, and `did you say` queue as well: the pattern used to match only `you recommended`, which is not how the question is asked, so the grammatical form was backgrounded. A fresh request such as `can you recommend` stays routable. The user's own earlier words and the assistant's earlier output are matched the same way: `what did I say`, `did I mention`, `I said`, `the figure you quoted`, and `the dataset you loaded` queue. Present-tense how-to questions such as `how do I choose a laptop` and impersonal hypotheticals such as `what happens if you used bleach` stay routable, because they ask about the world rather than the conversation. References to the assistant's own output queue too: `your` followed by answer, reply, response, summary, output, table, chart, figure or figures, numbers, list, calculation, math, draft, or script, and `the`, `my`, or `our` followed by script, spreadsheet, attachment, screenshot, diff, dataset, email, table, chart, summary, output, log or logs, proposal, or spec. The second form has a preposition guard: a noun followed by of, for, from, in, on, to, at, with, between, or about usually names a general thing (`the output of a solar panel`, `the chart of accounts`, `the spec for usb power delivery`), so it stays routable. `your opinion` and `your recommendation` ask for a new answer and stay routable as well. `what's our` and `what's my` are expanded to `what is our` and `what is my` before that scan, because the contraction was an interrogative opener and still missed the first-person pattern; `what's the difference` stays routable. Several safe residuals remain, and each is queued rather than answered cold. `why is it there` stays queued because parsing is needed to distinguish its pronoun from a back-reference, and `the former champions of the Tour de France` stays queued because a phrase match cannot tell the pronoun from the adjective. An artifact noun inside a compound (`the email protocol smtp`, `the output voltage of a usb port`) queues because the guard looks only at the next word. An ordinal before a calendar or legal noun (century, centuries, millennium, amendment, anniversary, birthday, dynasty, or president, as in `the 18th century`, `the 14th amendment`, or `a 50th wedding anniversary`) and `also known as` or `also called` (`what is also known as the morning star`) route, because they name something anyone can look up. Other ordinals (`the 3rd place`, `the 2nd edition`, `the 2nd one`), `earlier` (`what happened earlier in the history of the roman empire`), and `also` as an opener queue for the same kind of reason as the residuals above: `the 2nd edition` usually means a copy already in the conversation, and `earlier than` can compare against something the user said. These cost parallelism, not correctness. The optional transcript command reads SQLite in read-only mode and prints aggregate counts only.

## 5. Reproduce the offline case

The existing tests execute the exact injected classifier and router blocks, then exercise installer lifecycle and failure paths with disposable files. They do not import an installed Hermes gateway.

From the repository root, run:

```bash
python3 tests/run_offline.py
```

Recorded run on 31-10-2026: Windows 11 (build 26200), Python 3.12.10 (`py --version`), in a clone with full history. CI runs the same command on Linux and Windows with Python 3.10 to 3.15.

```text
test_classifier.py: 133 cases, ALL PASS
test_router.py: 13 cases, 0 failures
test_router_lifecycle.py: 24 tests, OK
test_patch_installers.py: 26 tests, OK (skipped=5)
test_patch_workflows.py: 9 tests, OK
test_transcript_scan.py: 4 tests, OK
test_validate_upstream.py: 9 tests, OK
test_debounce_flush.py: 8 tests, OK
test_installer_parity.py: 8 tests, OK
test_installed_hermes_guard.py: 1 test, OK
test_versioning.py: 6 tests, OK
test_recovery_slots.py: 6 tests, OK
test_installer_generations.py: 9 tests, OK (PREVIOUS_BLOCKS_HISTORY_OK n=20)
test_installer_status.py: 8 tests, OK
test_installer_diff.py: 5 tests, OK
OFFLINE_CHECKS_OK
```

The five skips are host-dependent. Four are Windows symlink subtests that need symlink privilege (a symlinked target and a symlinked recovery copy, once per installer). One is the POSIX directory-mode test, which does not apply on Windows. Linux CI runs all five. `test_installer_generations.py` compares the installer's list of released router blocks with the first-parent history of main; in a shallow clone it skips that one check and prints why, so the CI matrix checks out full history. The offline result is synthetic evidence for the injected logic and installer behavior. It is not evidence of gateway startup, message delivery, model calls, throughput, or a production deployment.

## 6. Source compatibility boundary

The supported source snapshot is [d7b36070ef807841699ad32c5b6af547fee3ff64](https://github.com/NousResearch/hermes-agent/commit/d7b36070ef807841699ad32c5b6af547fee3ff64), selected on 20-07-2026. `tests/validate_upstream.py` is the source gate. It requires these exact hashes, then statically checks every upstream member the patches call, including `_adapter_for_source`, which `GatewayRunner` inherits from `gateway/authz_mixin.py`, the bound busy handler the debounce flush reaches the runner through, and the router's post-dispatch calls. It then applies both patches to disposable copies, checks reverse and reapply, and runs selected real FIFO and debounce methods with synthetic events:

```text
gateway/platforms/base.py  6bfdf20de31ae01fbd088457b91252d2430f9bc45d0a84ba132590be54fc909f
gateway/run.py             36429599eefc193ba6b33c077d0f92b3933f1173c8577b9ac61c3767dddbda89
gateway/authz_mixin.py     bfe908efbe0504d3803571195cee92ac6717d9c5a0eda81e79549f8bff61b11f
```

The pinned-source CI job and a local reproduction use the same script. `python3 tests/fetch_pinned_source.py ./upstream-fixture` downloads the files from the public revision without credentials and verifies every hash before writing anything; `python3 tests/validate_upstream.py ./upstream-fixture` then runs the gate. CI passes `--validate` to do both in one step.

The offline suite runs the gate's refusal paths and its static contract checks on synthetic sources, which need no upstream source, as `test_validate_upstream.py`; the local run in section 5 did not download the fixture. The happy path is recorded from CI. In pull request run [37933190805](https://github.com/EauDoon/hermes-parallel-followups/actions/runs/37933190805) on 09-10-2026, for commit 6324908, the pinned-source job downloaded the three files, matched all three hashes, and printed `PINNED_CONTRACT_OK`, `PINNED_FIFO_OK`, and `PINNED_LIFECYCLE_OK d7b36070ef807841699ad32c5b6af547fee3ff64`. A later change needs its own successful run before it counts as evidence. The separate `tests/test_debounce_fifo.py` and `tests/test_burst_fullpath.py` checks need a patched Hermes from `HERMES_ROOT` and were not run against one; the offline suite checks only that they refuse cleanly without it.

Revision [ed2d821021e073425994544dca292d36a12cf4a3](https://github.com/NousResearch/hermes-agent/commit/ed2d821021e073425994544dca292d36a12cf4a3), checked on 09-09-2026, has a different runner structure. The router installer refuses it because its required hook is absent. Release v0.22.5 ([bf0203a794a07aac3ff764972ab9087baa4e4f4e](https://github.com/NousResearch/hermes-agent/commit/bf0203a794a07aac3ff764972ab9087baa4e4f4e)), checked on 31-10-2026, moved the busy handler and the FIFO into `gateway/run_busy.py`; both installers refuse it with `found 0`. The flush in its `base.py` still has a newline merge, but the running gateway no longer takes that path: a live-gateway probe on 23-12-2026 kept three follow-ups separate and in order on v0.22.3, v0.22.5, v1.0.8 and the first v1.1.0 release candidate. An earlier version of this page said the defect was still present in v0.22.5. That was read from the source and was wrong. Compatibility with those revisions and newer releases is unsupported. An anchor failure must not be bypassed.

## 7. Install and recovery guardrails

Both installers are standalone and idempotent. They require exact source anchors, refuse symlinks and non-regular targets, stage and compile before replacement, detect target changes, and use atomic replacement. `--check` is read-only, `--diff` prints the exact edit a write would make after the same checks, and `--status` is read-only too: it names the installed generation, says whether the unpatched file is the pinned revision's, and lists every recovery copy with its hash. A failed staging, compile, recovery, or target-change check leaves the target unchanged.

Before applying or reversing, stop the gateway and other writers of the target files. Backups stay beside the originals as `*.bak-pre-debouncefifo` and `*.bak-pre-overflowrouter`; existing backups are not overwritten. A matching recovery copy can be reused after reverse and reapply. A different one is kept and the next slot, `.2` up to `.8`, is used for the original backup and for `.reverse` alike, so an apply, reverse, update, apply cycle does not dead-end on its own copy; a ninth differing copy aborts. Router upgrades retain the prior installed source in `.upgrade`, and a debounce flush-body upgrade does the same beside its own backup. Up to eight upgrade generations are kept (`.upgrade`, then `.upgrade.2` to `.upgrade.8`); a ninth upgrade aborts until those copies are preserved or relocated. Reversal retains the patched source in `.reverse`, then `.reverse.2` to `.reverse.8`. Reverse removes the exact current patch, or a router block from an earlier release, and the gateway must be restarted afterwards. The router installer lists every block that shipped on main by length and hash. An upgrade or reverse of one of them replaces exactly that block and keeps whatever follows it, such as an operator's method above the busy handler. The upgrade used to replace everything from the block marker to the busy handler, so such a method was deleted while the installer printed `PATCHED_OK`. An unlisted region is upgraded only when every statement in it defines a router member, and is refused otherwise; it cannot be reversed in one step.

The full commands and exit-code meanings are in [Source patches](SOURCE_PATCHES.md). The source and installer behavior remain version-specific by design.

## License and provenance

MIT. See [LICENSE](../LICENSE).

Hermes Agent is MIT licensed, Copyright (c) 2025 Nous Research. This repository is a derivative work that quotes small portions of Hermes source for context. It is an independent contribution and is not affiliated with or endorsed by Nous Research.
