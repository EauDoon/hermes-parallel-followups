# parallel-followups

Answers self-contained follow-ups while Hermes is still working on the last message. Needs Hermes v1.0.0 or later and `display.busy_input_mode: queue`.

```bash
hermes plugins install EauDoon/hermes-parallel-followups/plugin --enable
```

Settings: `hermes plugins config parallel-followups`. Status in a chat: `/parallel`. The full guide is the [project README](https://github.com/EauDoon/hermes-parallel-followups#readme).

| File | Purpose |
| --- | --- |
| `classifier.py` | Decides whether a message stands on its own. Also a command: `python3 classifier.py "your message"` |
| `router.py` | Checks the chat, rewrites the message to `/bg`, carries context both ways |
| `__init__.py` | Registers the hooks and the `/parallel` command |
