"""A scripted stand-in for anthropic.Anthropic().messages.stream(...).

Each script step is either a message (SimpleNamespace) or a callable taking
the request kwargs and returning one — so a test can assert on what the agent
sent (tool_choice, thinking, the nudge) at each turn.
"""
from __future__ import annotations

import copy
import itertools
from types import SimpleNamespace as NS

_ids = itertools.count(1)


def tool_use(name: str, tool_input: dict, id_: str | None = None) -> NS:
    return NS(type="tool_use", id=id_ or f"toolu_{next(_ids)}", name=name, input=tool_input)


def text(value: str) -> NS:
    return NS(type="text", text=value)


def message(*blocks, stop_reason: str | None = None, usage: dict | None = None) -> NS:
    if stop_reason is None:
        stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    u = {"input_tokens": 100, "output_tokens": 50, "cache_read_input_tokens": 80,
         "cache_creation_input_tokens": 0}
    u.update(usage or {})
    return NS(content=list(blocks), stop_reason=stop_reason, usage=NS(**u))


class _Stream:
    def __init__(self, msg: NS) -> None:
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for block in self.msg.content:
            if block.type == "text":
                yield NS(type="text", text=block.text)
            elif block.type == "tool_use":
                yield NS(type="content_block_start", content_block=block)

    def get_final_message(self) -> NS:
        return self.msg


class FakeMessages:
    def __init__(self, script) -> None:
        self.script = list(script)
        self.requests: list[dict] = []

    def stream(self, **kwargs):
        snapshot = {k: v for k, v in kwargs.items() if k != "messages"}
        snapshot["messages"] = copy.deepcopy(kwargs["messages"])
        self.requests.append(snapshot)
        if not self.script:
            raise AssertionError("agent made more model calls than scripted")
        step = self.script.pop(0)
        return _Stream(step(kwargs) if callable(step) else step)


class FakeClient:
    def __init__(self, script) -> None:
        self.messages = FakeMessages(script)
