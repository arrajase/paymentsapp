"""The openai plugin: OpenAI's Chat Completions API with Structured Outputs (a strict JSON schema)."""

import json
import logging
from typing import Any

import openai

from paymentsapp.integrations.llm.base import LLMError

log = logging.getLogger(__name__)


class OpenAIProvider:
    def __init__(self, api_key: str, model: str, *, timeout: float = 30.0):
        self._model = model
        self._client = openai.AsyncOpenAI(api_key=api_key, timeout=timeout, max_retries=2)

    @property
    def model(self) -> str:
        return self._model

    async def complete_json(self, *, system: str, user: str, schema: dict[str, Any], name: str) -> dict[str, Any]:
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": name, "schema": schema, "strict": True},
                },
            )
        except openai.OpenAIError as exc:
            # Logged by type only: the exception text can echo request content.
            log.warning("OpenAI request failed", extra={"error": type(exc).__name__})
            raise LLMError(type(exc).__name__) from None
        choice = response.choices[0] if response.choices else None
        if choice is None or choice.message.refusal or not choice.message.content:
            raise LLMError("no usable answer")
        if choice.finish_reason != "stop":
            raise LLMError(f"answer cut short ({choice.finish_reason})")
        try:
            parsed = json.loads(choice.message.content)
        except ValueError:
            raise LLMError("answer was not JSON") from None
        if not isinstance(parsed, dict):
            raise LLMError("answer was not a JSON object")
        return parsed

    async def check(self) -> None:
        try:
            await self._client.models.retrieve(self._model)
        except openai.OpenAIError as exc:
            raise LLMError(type(exc).__name__) from None

    async def aclose(self) -> None:
        await self._client.close()
