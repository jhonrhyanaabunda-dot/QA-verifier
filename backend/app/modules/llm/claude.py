"""Claude provider — the primary adjudicator.

Uses the Anthropic Messages API with:

* **Structured outputs** (`output_config.format`) so responses are schema-valid JSON
  rather than prose that has to be parsed hopefully.
* **Adaptive thinking**, which is on by default on Claude Opus 5. Adjudicating a
  claim against several evidence excerpts is exactly the kind of multi-step reasoning
  that benefits.
* **Effort control** via `output_config.effort` rather than a token budget.
* **Streaming**, because a large `max_tokens` on a non-streaming request risks an
  HTTP timeout.
* **Server-side refusal fallbacks**, so a safety-classifier decline is re-served by a
  fallback model inside the same call instead of stalling a verification run.

Every response is checked for `stop_reason == "refusal"` before its content is read.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from app.core.errors import AdjudicationError, LLMProviderError
from app.modules.llm.base import LLMResponse

logger = logging.getLogger(__name__)

#: Beta flag for the `fallbacks: "default"` scalar form.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeProvider:
    """Anthropic Claude, used for claim extraction and evidence adjudication."""

    name = "claude"

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model: str = "claude-opus-5",
        effort: str = "high",
        max_tokens: int = 16000,
        timeout_seconds: int = 180,
        enable_fallbacks: bool = True,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._timeout = timeout_seconds
        self._enable_fallbacks = enable_fallbacks
        self._client: Any = None
        self._fallbacks_rejected = False

    # -- lifecycle ---------------------------------------------------------

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise LLMProviderError(
                "ANTHROPIC_API_KEY is not set; the Claude adjudicator is unavailable."
            )
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise LLMProviderError(
                "The Claude adjudicator requires the Anthropic SDK. "
                "Install it with: pip install anthropic",
                details={"missing_package": "anthropic"},
            ) from exc

        self._client = anthropic.Anthropic(
            api_key=self._api_key, timeout=float(self._timeout)
        )
        return self._client

    # -- inference ---------------------------------------------------------

    def structured(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any],
        max_tokens: Optional[int] = None,
        effort: Optional[str] = None,
    ) -> LLMResponse:
        """Send one adjudication request and return schema-valid JSON."""
        client = self._get_client()
        request = self._build_request(
            system=system,
            user=user,
            schema=schema,
            max_tokens=max_tokens or self._max_tokens,
            effort=effort or self._effort,
        )

        message = self._send(client, request)

        if getattr(message, "stop_reason", None) == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            logger.warning("Claude declined the request (category=%s)", category)
            return LLMResponse(
                {},
                model=getattr(message, "model", self._model),
                stop_reason="refusal",
                refused=True,
            )

        text = self._first_text(message)
        if not text:
            raise AdjudicationError(
                "Claude returned no text content.",
                details={"stop_reason": getattr(message, "stop_reason", None)},
            )

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AdjudicationError(
                "Claude returned content that is not valid JSON despite a JSON schema "
                "being enforced.",
                details={"snippet": text[:400]},
            ) from exc

        usage = getattr(message, "usage", None)
        return LLMResponse(
            data,
            model=getattr(message, "model", self._model),
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            stop_reason=getattr(message, "stop_reason", None),
        )

    # -- internals ---------------------------------------------------------

    def _build_request(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any],
        max_tokens: int,
        effort: str,
    ) -> dict[str, Any]:
        return {
            "model": self._model,
            "max_tokens": max_tokens,
            # The system prompt is stable across every claim in a run, so caching it
            # turns a per-claim cost into a once-per-run cost.
            "system": [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [{"role": "user", "content": user}],
            "output_config": {
                "effort": effort,
                "format": {"type": "json_schema", "schema": schema},
            },
        }

    def _send(self, client: Any, request: dict[str, Any]) -> Any:
        """Stream the request, preferring the fallback-enabled beta endpoint.

        If the account or SDK rejects the fallback beta, the flag is disabled for the
        rest of the process and the request is retried on the standard endpoint —
        a refusal-resilience feature must never become a hard dependency.
        """
        if self._enable_fallbacks and not self._fallbacks_rejected:
            try:
                with client.beta.messages.stream(
                    **request, betas=[_FALLBACK_BETA], fallbacks="default"
                ) as stream:
                    return stream.get_final_message()
            except Exception as exc:  # noqa: BLE001 - deliberately broad, see below
                if not self._is_beta_rejection(exc):
                    raise self._wrap(exc)
                logger.info(
                    "Server-side refusal fallbacks unavailable (%s); continuing without them.",
                    exc.__class__.__name__,
                )
                self._fallbacks_rejected = True

        try:
            with client.messages.stream(**request) as stream:
                return stream.get_final_message()
        except Exception as exc:  # noqa: BLE001
            raise self._wrap(exc)

    @staticmethod
    def _is_beta_rejection(exc: Exception) -> bool:
        text = str(exc).lower()
        markers = ("beta", "fallback", "unexpected keyword", "unsupported", "not permitted")
        return any(m in text for m in markers)

    @staticmethod
    def _wrap(exc: Exception) -> LLMProviderError:
        return LLMProviderError(f"Claude request failed: {exc}", details={"cause": str(exc)})

    @staticmethod
    def _first_text(message: Any) -> str:
        for block in getattr(message, "content", []) or []:
            if getattr(block, "type", None) == "text":
                return getattr(block, "text", "") or ""
        return ""
