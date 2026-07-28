"""Optional secondary validator.

Used only for cross-checking: when enabled, a second, independent model re-adjudicates
high-severity claims. Agreement raises confidence slightly; **disagreement forces the
verdict to NEEDS_HUMAN_REVIEW** rather than picking a winner. Two models that disagree
about whether evidence supports a claim is precisely the situation a specialist should
see, not one an averaging rule should paper over.

Disabled unless `ATE_SECONDARY_VALIDATION_ENABLED=true` and an API key is present.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from app.core.errors import AdjudicationError, LLMProviderError
from app.modules.llm.base import LLMResponse

logger = logging.getLogger(__name__)


class OpenAIProvider:
    """Secondary adjudicator. Never the sole basis for a verdict."""

    name = "openai"

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model: str = "gpt-4o",
        timeout_seconds: int = 120,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._client: Any = None

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise LLMProviderError("OPENAI_API_KEY is not set; secondary validation is off.")
        try:
            from openai import OpenAI  # type: ignore
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise LLMProviderError(
                "Secondary validation requires the OpenAI SDK. Install with: pip install openai",
                details={"missing_package": "openai"},
            ) from exc
        self._client = OpenAI(api_key=self._api_key, timeout=float(self._timeout))
        return self._client

    def structured(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any],
        max_tokens: int = 4096,
        effort: Optional[str] = None,  # noqa: ARG002 - part of the shared contract
    ) -> LLMResponse:
        client = self._get_client()
        try:
            response = client.chat.completions.create(
                model=self._model,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "adjudication",
                        "strict": True,
                        "schema": schema,
                    },
                },
            )
        except Exception as exc:  # noqa: BLE001
            raise LLMProviderError(f"OpenAI request failed: {exc}") from exc

        choice = response.choices[0]
        content = choice.message.content or ""
        if choice.finish_reason == "content_filter":
            logger.warning("OpenAI declined the secondary validation request.")
            return LLMResponse({}, model=self._model, stop_reason="refusal", refused=True)

        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise AdjudicationError(
                "Secondary validator returned invalid JSON.",
                details={"snippet": content[:400]},
            ) from exc

        usage = getattr(response, "usage", None)
        return LLMResponse(
            data,
            model=self._model,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            stop_reason=choice.finish_reason,
        )
