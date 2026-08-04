"""Provider-agnostic chat: lmstudio | openai | anthropic | azure.

One interface, four backends — switching is two lines in .env. The returned
ChatResult always carries the token usage when the provider reports it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from .config import settings


@dataclass
class ChatResult:
    text: str
    provider: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass
class ContentFiltered(Exception):
    """The *provider's* own safety system refused, before or after generation.

    This is a refusal, not a fault, and it deserves its own type. Azure OpenAI
    answers a blocked prompt with an HTTP 400 whose body names the categories it
    tripped; letting that reach the generic handler produced a 502 with a raw SDK
    dump and a Microsoft support URL in it — which reads as a broken application
    rather than as a safety system doing its job.

    It is also the second half of a story worth telling: this app's own guardrails
    stop a jailbreak locally, for free, before the request leaves the process, and
    Azure stops the same jailbreak at the platform if it gets that far. Two
    independent layers, and only one of them can explain itself.
    """

    provider: str = ""
    categories: list[str] = field(default_factory=list)
    detail: str = ""

    def __str__(self) -> str:
        which = ", ".join(self.categories) if self.categories else "content policy"
        return (f"{self.provider} refused this prompt through its own content filter "
                f"({which}).")


# "jailbreak": {"detected": true, "filtered": true} — and the severity-scored
# categories, which report `"filtered": true` the same way.
_FLAGGED = re.compile(r'"(\w+)"\s*:\s*\{[^{}]*"filtered"\s*:\s*true', re.I)


def _content_filter_categories(message: str) -> list[str]:
    return sorted({m.group(1) for m in _FLAGGED.finditer(message)})


def _as_content_filter(error: Exception, provider: str) -> ContentFiltered | None:
    """Recognise a provider content-policy refusal, whatever shape it arrives in."""
    text = str(error)
    if not re.search(r"content_filter|ResponsibleAIPolicyViolation|content management policy",
                     text, re.I):
        return None
    return ContentFiltered(provider=provider,
                           categories=_content_filter_categories(text),
                           detail=text[:500])


class LLM:
    def __init__(self, provider: str, model: str, client) -> None:
        self.provider = provider
        self.model = model
        self._client = client

    def chat(self, system: str, user: str, temperature: float, max_tokens: int,
             extras: dict | None = None) -> ChatResult:
        extras = extras or {}
        if self.provider in ("lmstudio", "openai"):
            kwargs: dict = {
                "model": self.model,
                "temperature": temperature,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            # OpenAI's gpt-5.x family renamed the cap; LM Studio still speaks the classic name
            if self.provider == "openai":
                kwargs["max_completion_tokens"] = max_tokens
            else:
                kwargs["max_tokens"] = max_tokens
            kwargs.update(extras)
            try:
                r = self._client.chat.completions.create(**kwargs)
            except Exception as e:
                if filtered := _as_content_filter(e, self.provider):
                    raise filtered from e
                raise
            u = getattr(r, "usage", None)
            return ChatResult(
                text=r.choices[0].message.content or "",
                provider=self.provider,
                model=self.model,
                prompt_tokens=getattr(u, "prompt_tokens", None),
                completion_tokens=getattr(u, "completion_tokens", None),
            )

        if self.provider == "anthropic":
            r = self._client.messages.create(
                model=self.model,
                system=system,
                max_tokens=max_tokens,
                temperature=temperature,
                messages=[{"role": "user", "content": user}],
            )
            return ChatResult(
                text="".join(block.text for block in r.content if block.type == "text"),
                provider=self.provider,
                model=self.model,
                prompt_tokens=r.usage.input_tokens,
                completion_tokens=r.usage.output_tokens,
            )

        # azure — azure-ai-inference ChatCompletionsClient
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            r = self._client.complete(
                model=self.model, temperature=temperature,
                max_tokens=max_tokens, messages=messages,
                **({"model_extras": extras} if extras else {}),
            )
        except Exception as e:
            # A content-policy refusal is not a transport failure and must not be
            # retried or dressed up as one — re-raise it as itself.
            if filtered := _as_content_filter(e, "Azure OpenAI"):
                raise filtered from e
            # The gpt-5 family renamed the output cap. Retry with the new name
            # rather than making every caller know which generation they are on.
            if "max_completion_tokens" not in str(e):
                raise
            try:
                r = self._client.complete(
                    model=self.model, messages=messages,
                    model_extras={"max_completion_tokens": max_tokens, **extras},
                )
            except Exception as retry_error:
                if filtered := _as_content_filter(retry_error, "Azure OpenAI"):
                    raise filtered from retry_error
                raise
        u = getattr(r, "usage", None)
        return ChatResult(
            text=r.choices[0].message.content or "",
            provider=self.provider,
            model=self.model,
            prompt_tokens=getattr(u, "prompt_tokens", None),
            completion_tokens=getattr(u, "completion_tokens", None),
        )

    def describe(self) -> dict:
        return {"provider": self.provider, "model": self.model}


@lru_cache(maxsize=1)
def get_llm() -> LLM:
    provider = settings.llm_provider.lower()

    if provider == "lmstudio":
        from openai import OpenAI

        return LLM(provider, settings.lmstudio_model,
                   OpenAI(base_url=settings.lmstudio_base_url, api_key="lm-studio"))

    if provider == "openai":
        from openai import OpenAI

        return LLM(provider, settings.openai_model, OpenAI(api_key=settings.openai_api_key))

    if provider == "anthropic":
        from anthropic import Anthropic

        return LLM(provider, settings.anthropic_model,
                   Anthropic(api_key=settings.anthropic_api_key))

    if provider == "azure":
        if not settings.azure_ai_endpoint:
            raise ValueError(
                "AZURE_AI_ENDPOINT is not set — put your Foundry endpoint in .env "
                "(README § Credentials · Azure Foundry)"
            )
        from azure.ai.inference import ChatCompletionsClient

        client = ChatCompletionsClient(
            endpoint=settings.azure_ai_endpoint,
            credential=_azure_credential(),
            credential_scopes=["https://cognitiveservices.azure.com/.default"],
        )
        return LLM(provider, settings.azure_ai_chat_deployment, client)

    raise ValueError(
        f"LLM_PROVIDER='{provider}' is not supported — use lmstudio, openai, anthropic or azure"
    )


def _azure_credential():
    if settings.azure_ai_auth.lower() == "key":
        from azure.core.credentials import AzureKeyCredential

        return AzureKeyCredential(settings.azure_ai_api_key)
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential()
