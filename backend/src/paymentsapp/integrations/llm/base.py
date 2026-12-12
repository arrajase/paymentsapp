"""The AI model interface the insights module depends on (plan 3.1, 7.5).

Business code asks for JSON that matches a schema and never sees which provider answered. Every input is data the
caller has already minimised and redacted; the provider adds nothing.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMError(Exception):
    """The model couldn't give a usable answer (unreachable, refused, or not the requested shape). Callers fall
    back to template text; an insight is never blocked on the model."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolTurn:
    """One step of an agent: the tools the model wants to call (usually one), or plain text."""

    tool_calls: list[ToolCall] = field(default_factory=list)
    text: str | None = None


class LLMProvider(Protocol):
    @property
    def model(self) -> str: ...

    async def complete_json(self, *, system: str, user: str, schema: dict[str, Any], name: str) -> dict[str, Any]:
        """One request; returns the model's JSON object, matching `schema`. Raises LLMError."""
        ...

    async def call_tools(self, *, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ToolTurn:
        """One agent step. `messages` use the Chat Completions shape (user, assistant with tool_calls, tool);
        `tools` are {name, description, parameters} with strict JSON schemas. The model must call a tool.
        Raises LLMError."""
        ...

    async def check(self) -> None:
        """Confirm the key works and the model exists. Raises LLMError."""
        ...
