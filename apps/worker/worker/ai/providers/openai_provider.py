"""Optional OpenAI provider.

Only used when OPENAI_API_KEY is set AND the `openai` package is installed.
The model router falls back to MockModelProvider otherwise, so local runs and
tests never require this provider or a real key.
"""

import time

from worker.ai.pricing import price_for
from worker.ai.providers.base import Message, ModelProvider, ModelResponse



class OpenAIProvider(ModelProvider):
    kind = "openai"

    def __init__(self, api_key: str) -> None:
        # Imported lazily so the package is only required when this provider is used.
        from openai import OpenAI

        self._client = OpenAI(api_key=api_key)

    def generate(
        self,
        *,
        model: str,
        messages: list[Message],
        temperature: float = 0.2,
        max_tokens: int = 512,
    ) -> ModelResponse:
        start = time.monotonic()
        completion = self._client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        latency_ms = int((time.monotonic() - start) * 1000)
        text = completion.choices[0].message.content or ""
        usage = completion.usage
        input_tokens = getattr(usage, "prompt_tokens", 0) if usage else 0
        output_tokens = getattr(usage, "completion_tokens", 0) if usage else 0
        price = price_for(self.kind, model)
        return ModelResponse(
            text=text,
            model_name=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=price.cost(input_tokens, output_tokens),
            latency_ms=latency_ms,
            raw_response=None,
            usage_reported=usage is not None,
            cost_source=price.source,
        )
