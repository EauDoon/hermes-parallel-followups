<p align="center"><img src=".github/assets/banner.svg" alt="hermes-parallel-followups. A plugin for the Nous Research Hermes gateway that answers self-contained follow-ups while the first task is still running." width="100%"></p>

# hermes-parallel-followups

You ask [Hermes](https://github.com/NousResearch/hermes-agent) for something long. Then you think of a quick question. In queue mode, Hermes answers it only when the long task ends.

This plugin answers it now, if the question stands on its own. If it needs the running task, it waits its turn as before.

```bash
hermes plugins install EauDoon/hermes-parallel-followups/plugin --enable
```

Then restart the gateway.

<p align="center"><img src=".github/assets/demo.png" alt="A chat with three follow-ups sent during a two-minute task. Two stand on their own and are answered while the task runs. The third asks for a change to the task's result and waits." width="880"></p>

The picture is from [`docs/index.html`](docs/index.html), a page that runs the plugin's rules on messages you type. Download it and open it in a browser. It loads nothing from the network.

## What you need

- Hermes v1.0.0 or later, used through its messaging gateway (Telegram, Discord, Slack and others).
- Queue mode, in your Hermes `config.yaml`:

```yaml
display:
  busy_input_mode: queue
```

- Plugins running inside Hermes, which is the default. With `plugins.isolation: host` the plugin cannot see the gateway. It then leaves every message in the queue, and `/parallel` says why. The same happens on a Hermes version that is too old.

## What happens to a follow-up

| You send, during a long task | What happens |
| --- | --- |
| "How do noise cancelling headphones work?" | Answered now, beside the task |
| "Make the second summary shorter" | Waits: it asks for a change |
| "Is it finished yet?" | Waits: it is about the task |
| A command, file, voice note, reply, or a mention that carries channel messages | Hermes handles it as usual |
| Anything, while Hermes waits for your answer to its own question | Waits: it may be that answer |

A follow-up that runs now goes through Hermes's own `/bg` command. Hermes checks the sender and starts the run, exactly as if you had typed `/bg` yourself. The plugin adds what `/bg` lacks:

- **The parallel run can read the recent chat.** It gets your and Hermes's last 12 messages and the text of the running task. It also gets the channel prompt, if the channel has one. It does not get tool output or system text.
- **The main chat learns the answer.** At its next turn it sees the question and the answer, so "tell me more about that" works.

## In the chat

`/parallel` shows what ran and why the rest waited. It shows counts, never message text.

```text
Parallel follow-ups: on (limit 2 for each chat, 8 in total)
Running now: 1
Since start: 3 in parallel, 1 queued
  1 x not a plain question
```

`/parallel why <message>` explains one message without sending it. It checks zero limits and global capacity. The command cannot see how many slots the current chat uses.

`/parallel slots` separates runs that started from reservations still waiting for the gateway. It shows available global slots and when the first unclaimed reservation will expire if it never starts. It lists no chat names or message text.

## Check your own labelled follow-ups

Give each line of a UTF-8 JSONL file a `set`, a `label` of `dependent` or `independent`, and a `text` string. Use synthetic examples. The evaluator runs the word rules locally. It reports counts per set and the line number and reason for each mistake, omitting the messages.

```sh
python3 plugin/classifier.py --evaluate tests/data/followups.jsonl
python3 plugin/classifier.py --evaluate tests/data/followups.jsonl --set d --max-wrong-parallel 8 --max-missed-parallel 7
```

Use `--evaluate -` to read from a pipe. A wrong parallel answer needed the chat. A missed parallel answer could have run immediately. Each optional limit applies to the selected rows in total. An exact tie passes. Exit 1 means a limit was exceeded. Exit 2 means invalid input, an empty selection or no examples of the class being checked. This measures the classifier alone, without gateway capacity or routing overrides.

## Settings

```bash
hermes plugins config parallel-followups
```

| Setting | Default | What it does |
| --- | --- | --- |
| `mode` | `independent` | `independent`, `all` (every plain follow-up runs now) or `off` |
| `max_per_session` | `2` | Parallel runs in one chat, 0 to 32 |
| `max_total` | `8` | Parallel runs across all chats, 0 to 128 |
| `context_messages` | `12` | Recent messages a parallel run can read, 0 to 50. `0` sends none |
| `hand_back` | `true` | Give the main chat each parallel answer |

An invalid value turns routing off and writes one warning to the log.

## How often it is wrong

The plugin decides with word rules. It makes no model call. The rules were tuned on 409 labelled messages, then tested once on 70 new ones:

| On the 70 new messages | This plugin | The older [source patch](docs/SOURCE_PATCHES.md) |
| --- | --- | --- |
| Needed the chat, but ran in parallel | 8 of 40 | 31 of 40 |
| Stood alone, and ran in parallel | 23 of 30 | 27 of 30 |

The first row is the risky one, and it is why a parallel run gets the recent chat. The messages are synthetic, in English, and [in this repository](tests/data/followups.jsonl). Your chats will differ. Messages in other languages always wait.

## Good to know

- **Cost.** A parallel run is a full Hermes run on your main model. It adds a request that runs at the same time.
- **Tools.** A parallel run has the same tools as `/bg`. Messages that ask Hermes to act are meant to wait, but in `all` mode they run beside the task. Two runs can then change the same file.
- **Privacy.** The plugin sends nothing anywhere itself. The recent chat goes to the model that the chat already uses.
- **Groups.** Hermes decides who shares a session. If a group shares one, a parallel run can read that shared chat.
- **Memory.** Counts and pending answers are kept in memory and are lost at a restart. An answer is also not handed back if the chat gets a new session first, for example after `/new` or with `compression.in_place: false`.

If follow-ups still wait, send `/parallel`. It names the reason.

To remove the plugin:

```bash
hermes plugins remove parallel-followups
```

## Hermes before v0.22.3

Old versions joined separate follow-ups into one turn. This project began as two source patches for that. They are still here, with their limits, in [Source patches](docs/SOURCE_PATCHES.md). The bug and its fix are in the [case study](docs/CASE_STUDY.md). Offline tools for people who run the patches on many checkouts are in [Fleet tools](docs/FLEET_TOOLS.md).

For saved aggregate reports, coverage alone can hide a tiny sample. Require a minimum number of usable messages per site and check how much the pooled queue share could have grown, including unclassified rows in either period.

```sh
python3 tools/transcript_report.py --prior east old-east.json --site east east.json --min-site-usable 50 --max-queue-increase 5
```

Read `sample_shortfalls` for the missing counts at each reported site in each snapshot. The queue change is in percentage points over all user rows, including added and removed sites. Only an upper bound at or below the limit passes. An empty snapshot gives an unknown result.

## Tests

```bash
python3 tests/run_offline.py        # needs only Python 3.10 or later
python3 tests/e2e_plugin.py         # needs an installed Hermes
```

The second command starts a real Hermes gateway with its Discord adapter and a stand-in model on your machine, and checks 21 behaviours. No live chat service or paid model is part of the tests. CI runs it on Hermes v1.0.0 and v1.0.8 for each change, and every Monday on the latest release.

## License

[MIT](LICENSE). The source patches derive from Hermes Agent, Copyright (c) 2025 Nous Research, also MIT. This is an independent project, not affiliated with or endorsed by Nous Research.
