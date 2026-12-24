"""Hermes plugin: answer self-contained follow-ups while a turn is running."""
from .router import Router


def register(ctx):
    router = Router(getattr(ctx, "get_config", None))
    ctx.register_hook("pre_gateway_dispatch", router.on_message)
    ctx.register_hook("pre_llm_call", router.before_model)
    ctx.register_hook("post_llm_call", router.after_model)
    ctx.register_hook("on_session_end", router.on_turn_end)
    ctx.register_hook("on_human_input_request", router.on_prompt)
    ctx.register_hook("on_human_input_resolved", router.on_prompt_done)
    options = {"description": "Show which follow-ups ran in parallel, and why",
               "args_hint": "[status | slots | why <message>]"}
    try:
        ctx.register_command("parallel", router.command, busy_policy="dispatch", **options)
    except TypeError:  # Hermes before busy_policy
        ctx.register_command("parallel", router.command, **options)
