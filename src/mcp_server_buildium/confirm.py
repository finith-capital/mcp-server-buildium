"""One yes/no to the user before a Buildium tool creates, changes or deletes something.

Added 2026-11-26. Reads (get_*, list_*) never ask. Every other tool asks once per call, showing what it is about to
do, then runs on yes and does nothing on no.

Three kinds of client are handled:
- newer clients (MCP protocol 2026-07-28 has no server-initiated questions): the tool answers "input required" with
  the question and a fingerprint of its arguments; the client asks the user and calls again with the answer. An
  answer only counts for the very same arguments;
- older clients: the question goes straight to the client (MCP elicitation);
- an older client that cannot ask at all: the agent is told to ask the user in chat and call again with
  confirmed=true. Newer clients cannot skip the question this way.
"""

import asyncio
import functools
import hashlib
import inspect
import json
from collections.abc import Callable
from typing import Annotated, Any

import mcp_types
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_context
from pydantic import Field

YES_NO_SCHEMA = {
    "type": "object",
    "properties": {"value": {"type": "boolean", "title": "Yes, go ahead"}},
    "required": ["value"],
}
_SHOWN_CHARS = 500


def is_read(name: str) -> bool:
    return name.startswith(("get_", "list_"))


def _question(name: str, description: str | None, args: dict[str, Any]) -> str:
    summary = (description or "").split("] ", 1)[-1].split(". ")[0][:160]
    shown = json.dumps(args, default=str, ensure_ascii=False)
    if len(shown) > _SHOWN_CHARS:
        shown = shown[:_SHOWN_CHARS] + " ... (cut)"
    return f"Run Buildium tool {name}? {summary}. With: {shown}"


def _verdict(action: Any, value: Any) -> None:
    if action == "accept" and value is True:
        return None
    raise ToolError("The user said no. Nothing was done.")


async def ask_user(question: str, kwargs: dict[str, Any], confirmed: bool) -> Any:
    """Returns None to go ahead, or a result the client must answer first. Raises ToolError on a no."""
    ctx = get_context()
    fingerprint = hashlib.sha256(json.dumps(kwargs, sort_keys=True, default=str).encode()).hexdigest()[:32]
    answers = ctx.input_responses
    if answers and "approve" in answers:
        if ctx.request_state != fingerprint:
            raise ToolError("The user's answer was for a different request. Ask again.")
        reply = answers["approve"]
        return _verdict(reply.action, (reply.content or {}).get("value"))
    try:
        answer = await ctx.elicit(question, response_type=bool)
    except Exception:  # noqa: BLE001 - no back-channel on this connection
        if getattr(ctx, "_is_modern_protocol", lambda: False)():
            return mcp_types.InputRequiredResult(
                input_requests={
                    "approve": mcp_types.ElicitRequest(
                        params=mcp_types.ElicitRequestFormParams(message=question, requested_schema=YES_NO_SCHEMA)
                    )
                },
                request_state=fingerprint,
            )
        if confirmed:
            return None
        raise ToolError(
            "This needs the user's yes first, and this client cannot ask them directly. Ask the user in chat: "
            f'"{question}" If they say yes, call this tool again with confirmed=true. If no, do nothing.'
        ) from None
    return _verdict(getattr(answer, "action", None), getattr(answer, "data", None))


def with_confirmation(fn: Callable[..., Any], name: str, description: str | None) -> Callable[..., Any]:
    """Wrap a write tool so the user is asked yes/no before it runs. The wrapper keeps the tool's own parameters
    and adds one optional `confirmed` flag (only for clients that cannot ask)."""
    is_async = inspect.iscoroutinefunction(fn)

    @functools.wraps(fn)
    async def wrapper(**kwargs: Any) -> Any:
        confirmed = bool(kwargs.pop("confirmed", False))
        pending = await ask_user(_question(name, description, kwargs), kwargs, confirmed)
        if pending is not None:
            return pending  # the client asks the user, then calls again
        if is_async:
            return await fn(**kwargs)
        return await asyncio.to_thread(fn, **kwargs)

    flag = Annotated[
        bool,
        Field(description="Only set true after the user said yes in chat, when the tool told you its client cannot ask"),
    ]
    sig = inspect.signature(fn)
    wrapper.__signature__ = sig.replace(  # type: ignore[attr-defined]
        parameters=[
            *sig.parameters.values(),
            inspect.Parameter("confirmed", inspect.Parameter.KEYWORD_ONLY, default=False, annotation=flag),
        ]
    )
    wrapper.__annotations__ = {**fn.__annotations__, "confirmed": flag}
    return wrapper
