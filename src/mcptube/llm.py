"""LLM integration via LiteLLM for BYOK CLI operations."""

import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, ClassVar

import litellm

from mcptube.config import settings
from mcptube.language import with_language
from mcptube.usage import completion, tracked

logger = logging.getLogger(__name__)

# Suppress LiteLLM's verbose logging
litellm.suppress_debug_info = True

COMMANDCODE_DEFAULT_API_BASE = "https://api.commandcode.ai/provider/v1"
COMMANDCODE_SESSION_HEADER = "CommandCode-Session-Id"


class LLMError(Exception):
    """Raised when an LLM operation fails."""


@dataclass(frozen=True)
class ProviderConfig:
    """Resolved provider settings for a LiteLLM completion call."""

    model: str
    api_base: str | None = None
    api_key: str | None = None
    custom_llm_provider: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)


def _env_value(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def resolve_provider_config(
    model: str | None = None,
    session_id: str | None = None,
) -> ProviderConfig:
    """Resolve model and provider connection settings from the environment."""
    commandcode_key = _env_value("COMMANDCODE_API_KEY")
    if commandcode_key:
        resolved_session = session_id or settings.llm_session_id or str(uuid.uuid4())
        return ProviderConfig(
            model=model or settings.commandcode_model,
            api_base=settings.llm_api_base or COMMANDCODE_DEFAULT_API_BASE,
            api_key=commandcode_key,
            custom_llm_provider="openai",
            extra_headers={COMMANDCODE_SESSION_HEADER: resolved_session},
        )

    if _env_value("ANTHROPIC_API_KEY"):
        return ProviderConfig(model=model or "anthropic/claude-sonnet-4-20250514")

    openai_key = _env_value("OPENAI_API_KEY")
    if openai_key and settings.llm_api_base:
        return ProviderConfig(
            model=model or settings.default_model,
            api_base=settings.llm_api_base,
            api_key=openai_key,
            custom_llm_provider="openai",
        )

    if openai_key:
        return ProviderConfig(model=model or "gpt-4o")

    if _env_value("GOOGLE_API_KEY"):
        return ProviderConfig(model=model or "gemini/gemini-2.0-flash")

    return ProviderConfig(model=model or settings.default_model)


def provider_completion_kwargs(
    model: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Build LiteLLM keyword arguments for the active provider."""
    config = resolve_provider_config(model=model, session_id=session_id)
    kwargs: dict[str, Any] = {}
    if config.api_base:
        kwargs["api_base"] = config.api_base
    if config.api_key:
        kwargs["api_key"] = config.api_key
    if config.custom_llm_provider:
        kwargs["custom_llm_provider"] = config.custom_llm_provider
    if config.extra_headers:
        kwargs["extra_headers"] = dict(config.extra_headers)
    return kwargs


class LLMClient:
    """Thin wrapper over LiteLLM for CLI-mode LLM operations.

    Auto-detects available API keys and uses the configured
    default model. Falls back gracefully if no key is available.
    """

    _KEY_TO_MODEL: ClassVar[dict[str, str]] = {
        "COMMANDCODE_API_KEY": "deepseek/deepseek-v4.1-flash",
        "ANTHROPIC_API_KEY": "anthropic/claude-sonnet-4-20250514",
        "OPENAI_API_KEY": "gpt-4o",
        "GOOGLE_API_KEY": "gemini/gemini-2.0-flash",
    }

    def __init__(self, model: str | None = None) -> None:
        """Initialize LLM client.

        Args:
            model: LiteLLM model string. If None, auto-detects from
                   available API keys or falls back to settings.default_model.
        """
        self._session_id = settings.llm_session_id or str(uuid.uuid4())
        self._model = resolve_provider_config(model=model, session_id=self._session_id).model

    @property
    def model(self) -> str:
        return self._model

    @property
    def available(self) -> bool:
        """Check if any LLM provider is configured."""
        return any(_env_value(key) for key in self._KEY_TO_MODEL)

    @tracked("classification")
    def classify(self, title: str, description: str, channel: str) -> list[str]:
        """Classify a video into tags based on metadata.

        Args:
            title: Video title.
            description: Video description.
            channel: Channel name.

        Returns:
            List of classification tags.

        Raises:
            LLMError: If classification fails.
        """
        prompt = (
            "You are a video classification system. Given the following YouTube video metadata, "
            "return a JSON array of relevant topic tags (3-8 tags). Tags should be concise, "
            "specific, and useful for filtering a video library.\n\n"
            f"Title: {title}\n"
            f"Channel: {channel}\n"
            f"Description: {description[:500]}\n\n"
            "Return ONLY a JSON array of strings, e.g. [\"AI\", \"LLM\", \"Tutorial\"]. "
            "No explanation, no markdown."
        )
        response = self._complete(with_language(prompt))
        return self._parse_tags(response)

    def answer_question(self, question: str, transcripts: list[dict]) -> str:
        """Answer a question based on video transcript(s).

        Args:
            question: User's question.
            transcripts: List of dicts with keys: video_id, title, channel, transcript_text.

        Returns:
            Answer string.

        Raises:
            LLMError: If answering fails.
        """
        video_blocks = "\n\n".join(
            f"=== VIDEO: {t['title']} ({t['video_id']}) by {t['channel']} ===\n{t['transcript_text']}"
            for t in transcripts
        )

        prompt = (
            "You are a video analyst. Answer the following question based ONLY on "
            "the provided video transcript(s). Cite timestamps [MM:SS] when referencing "
            "specific moments. If the answer cannot be found in the transcripts, say so.\n\n"
            f"TRANSCRIPTS:\n{video_blocks}\n\n"
            f"QUESTION: {question}\n\n"
            "Provide a clear, well-structured answer."
        )
        return self._complete(with_language(prompt))

    def _complete(self, prompt: str, max_tokens: int = 8192) -> str:
        """Send a completion request to the configured LLM."""
        if not self.available:
            raise LLMError(
                "No LLM API key found. Set one of: "
                + ", ".join(self._KEY_TO_MODEL.keys())
            )
        try:
            response = completion(
                model=self._model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
                max_tokens=max_tokens,
                **provider_completion_kwargs(model=self._model, session_id=self._session_id),
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            raise LLMError(f"LLM request failed ({self._model}): {e}") from e

    @staticmethod
    def _parse_tags(response: str) -> list[str]:
        """Parse a JSON array of tags from LLM response."""
        # Strip markdown fences if present
        text = response.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        try:
            tags = json.loads(text)
            if isinstance(tags, list) and all(isinstance(t, str) for t in tags):
                return tags
        except json.JSONDecodeError:
            pass
        raise LLMError(f"Failed to parse tags from LLM response: {response[:100]}")