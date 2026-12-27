"""Output language for LLM-generated content."""

from mcptube.config import settings


def output_language() -> str:
    """Return the configured content language, or an empty string when unset."""
    return settings.language or ""


def language_instruction() -> str:
    """Return the prompt text that sets the output language, or an empty string."""
    language = output_language()
    if not language:
        return ""
    return (
        f'OUTPUT LANGUAGE: {language} (a language name or language code). Write ALL generated '
        "text in this language, whatever the language of the source material, including titles, "
        "headings, descriptions and tags. Keep names of people, companies and products, quoted "
        "code, identifiers and timestamps unchanged. If JSON is requested, keep its keys and any "
        "listed fixed values exactly as specified."
    )


def with_language(text: str, *extra: str) -> str:
    """Append the output language instruction (and related rules) when configured."""
    instruction = language_instruction()
    if not instruction:
        return text
    return "\n".join([f"{text}\n\n{instruction}", *extra])
