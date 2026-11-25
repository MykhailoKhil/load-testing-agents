import json
import os
import re
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLM(Protocol):
    def structured_output(self, prompt: str, schema: type[T]) -> T: ...


def _prompt_with_schema(prompt: str, schema: type[BaseModel]) -> str:
    return (
        f"{prompt}\n\nReply with ONLY one JSON object valid for this JSON Schema, no prose, "
        f"no markdown fences:\n{json.dumps(schema.model_json_schema())}"
    )


def _parse(text: str, schema: type[T]) -> T:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    return schema.model_validate_json(text)


class _JSONLLM:
    """Provider-agnostic structured output: JSON in the prompt, validated with Pydantic, one retry.

    Works with any chat model (OpenAI, Claude, gateways) without relying on a provider's
    native structured-output feature.
    """

    def _complete(self, prompt: str) -> str:
        raise NotImplementedError

    def structured_output(self, prompt: str, schema: type[T]) -> T:
        full = _prompt_with_schema(prompt, schema)
        try:
            return _parse(self._complete(full), schema)
        except (ValidationError, ValueError) as e:
            retry = f"{full}\n\nYour previous reply was invalid ({str(e)[:500]}). Reply again with valid JSON only."
            return _parse(self._complete(retry), schema)


class OpenAILLM(_JSONLLM):
    """OpenAI or any OpenAI-compatible gateway (OmniRoute): set OPENAI_BASE_URL and OPENAI_API_KEY."""

    def __init__(self, model: str | None = None):
        from openai import OpenAI  # lazy: tests need no key

        self._client = OpenAI()  # reads OPENAI_API_KEY and OPENAI_BASE_URL
        self._model = model or os.getenv("OPENAI_MODEL", "gpt-4o")

    def _complete(self, prompt: str) -> str:
        resp = self._client.chat.completions.create(
            model=self._model, messages=[{"role": "user", "content": prompt}]
        )
        return resp.choices[0].message.content or ""


class AnthropicLLM(_JSONLLM):
    def __init__(self, model: str | None = None):
        from anthropic import Anthropic

        self._client = Anthropic()  # reads ANTHROPIC_API_KEY
        self._model = model or os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")

    def _complete(self, prompt: str) -> str:
        resp = self._client.messages.create(
            model=self._model, max_tokens=4096, messages=[{"role": "user", "content": prompt}]
        )
        return "".join(b.text for b in resp.content if b.type == "text")


def make_llm(provider: str) -> LLM:
    if provider == "openai":  # also OmniRoute and other OpenAI-compatible gateways
        return OpenAILLM()
    if provider == "anthropic":
        return AnthropicLLM()
    raise ValueError(f"unknown LLM_PROVIDER: {provider}")
