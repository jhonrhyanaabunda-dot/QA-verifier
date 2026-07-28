"""LLM provider contract.

The engine talks to language models through exactly one narrow interface:
`structured(...)` — send a system prompt plus a user payload, get back JSON validated
against a schema. There is no free-text completion method, deliberately. Every model
call in this platform produces a structured judgement over supplied evidence; nothing
in the pipeline is allowed to consume model prose as fact.

Providers are swappable (`ClaudeProvider`, `OpenAIProvider`, `NullProvider`) and the
verification engine treats a missing provider as a degradation to be reported, never
as a reason to guess.
"""

from __future__ import annotations

from typing import Any, Optional, Protocol, runtime_checkable


class LLMResponse:
    """A validated structured response plus the metadata the audit log needs."""

    __slots__ = ("data", "model", "input_tokens", "output_tokens", "stop_reason", "refused")

    def __init__(
        self,
        data: dict[str, Any],
        *,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        stop_reason: Optional[str] = None,
        refused: bool = False,
    ) -> None:
        self.data = data
        self.model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.stop_reason = stop_reason
        self.refused = refused

    @property
    def usage(self) -> dict[str, int]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


@runtime_checkable
class LLMProvider(Protocol):
    """A model that can return schema-validated JSON."""

    name: str

    @property
    def available(self) -> bool:
        """Whether this provider is configured and usable right now."""
        ...

    def structured(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any],
        max_tokens: int = 4096,
        effort: Optional[str] = None,
    ) -> LLMResponse: ...


class NullProvider:
    """Stand-in used when no API key is configured.

    Raising rather than returning an empty result is the point: a silent no-op would
    let the pipeline emit verdicts that look adjudicated but never were.
    """

    name = "null"

    @property
    def available(self) -> bool:
        return False

    def structured(self, **_: Any) -> LLMResponse:
        from app.core.errors import LLMProviderError

        raise LLMProviderError(
            "No adjudicator is configured. This provider is only reachable in an "
            "environment that declared ATE_STRICT_DEPENDENCIES=false; production "
            "deployments require ANTHROPIC_API_KEY and refuse to start without it."
        )
