"""Translate existing wiki pages into the configured content language."""

import json
import logging
import math
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import NamedTuple

from mcptube.language import output_language, with_language
from mcptube.llm import LLMClient, LLMError
from mcptube.usage import tracked
from mcptube.wiki.models import EntityPage, VideoContribution, VideoPage, WikiPageBase
from mcptube.wiki.repository import WikiRepository

logger = logging.getLogger(__name__)

_WORKERS = 4

# Rough ranges per source character, input plus output. Reasoning models are at the
# upper end: about 1.7 tokens and 15 to 30 ms were measured with deepseek-v4.1-flash.
_TOKENS_PER_CHAR = (0.5, 2.0)
_SECONDS_PER_CHAR = (0.005, 0.04)


class _InvalidTranslationError(LLMError):
    """The LLM answered, but not with the requested translations."""


@dataclass
class TranslationPlan:
    """Pages pending translation and the approximate work they need."""

    pages: list[WikiPageBase] = field(default_factory=list)
    characters: int = 0
    requests: int = 0

    @property
    def tokens(self) -> tuple[int, int]:
        """Approximate range of tokens used, rounded up to thousands."""
        low, high = (math.ceil(self.characters * rate / 1000) * 1000 for rate in _TOKENS_PER_CHAR)
        return low, high

    @property
    def minutes(self) -> tuple[int, int]:
        """Approximate range of minutes needed."""
        low, high = (
            math.ceil(self.characters * rate / _WORKERS / 60) for rate in _SECONDS_PER_CHAR
        )
        return low, high


@dataclass
class TranslationResult:
    """Outcome of a translation run."""

    translated: list[WikiPageBase] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


class _Unit(NamedTuple):
    """One text of a page."""

    slug: str
    key: str
    text: str


def _contributions(page: WikiPageBase) -> list[VideoContribution]:
    if isinstance(page, EntityPage):
        return page.video_references
    return getattr(page, "contributions", [])


def _is_current(language: str) -> bool:
    return language.casefold() == output_language().casefold()


def _has_translatable_tags(page: WikiPageBase) -> bool:
    # Entity tags are fixed category values.
    return not isinstance(page, EntityPage)


class WikiTranslator:
    """Translates generated text, leaving slugs, video titles and transcripts as they are.

    Only text not yet in the configured language is sent to the LLM, and each page
    is saved as soon as it is ready, so an interrupted run can simply be repeated.
    """

    _MAX_BATCH_CHARS = 4000
    _MAX_BATCH_TAGS = 100
    _MAX_CONSECUTIVE_FAILURES = 3

    _PROMPT = """You are a professional translator. Translate every value of the JSON object below.

- Translate faithfully and completely: do not summarise, add or omit information.
- Translate the same term the same way throughout.
- Values already in the target language must be returned unchanged.
- Return ONLY a valid JSON object with exactly the same keys. No markdown.

{payload}"""

    def __init__(self, repo: WikiRepository, llm: LLMClient) -> None:
        self._repo = repo
        self._llm = llm

    def plan(self, slug: str | None = None, limit: int | None = None) -> TranslationPlan:
        """Find the pages that still have text in another language."""
        if not output_language():
            raise ValueError("Set MCPTUBE_LANGUAGE to the language to translate the wiki into.")
        if slug:
            page = self._repo.get_page(slug)
            if page is None:
                raise ValueError(f"Wiki page not found: {slug}")
            pages = [page]
        else:
            pages = self._repo.list_pages()
        pages = [page for page in pages if self._is_pending(page)][:limit]
        tags = self._pending_tags(pages)
        batches = list(self._batches(pages))
        return TranslationPlan(
            pages=pages,
            characters=sum(len(unit.text) for batch in batches for unit in batch)
            + sum(map(len, tags)),
            requests=len(batches) + math.ceil(len(tags) / self._MAX_BATCH_TAGS),
        )

    def translate(
        self,
        plan: TranslationPlan,
        on_page: Callable[[WikiPageBase], None] | None = None,
    ) -> TranslationResult:
        """Translate and save the planned pages.

        Raises:
            LLMError: If tags cannot be translated or the LLM keeps failing.
        """
        result = TranslationResult()
        if not plan.pages:
            return result
        if not self._llm.available:
            raise LLMError("Translating the wiki requires an LLM. Set an API key.")

        # Tags are filters shared by many pages, so each one gets a single translation.
        logger.info("Translating the tags of %d pages", len(plan.pages))
        glossary = self._translate_tags(self._pending_tags(plan.pages))
        logger.info("Translating %d pages", len(plan.pages))
        pending = {page.slug: page for page in plan.pages}
        remaining = {page.slug: len(self._texts(page)) for page in plan.pages}
        texts: dict[str, dict[str, str]] = {page.slug: {} for page in plan.pages}

        def finish(slug: str) -> None:
            page = pending.pop(slug)
            if self._apply(page, texts[slug], glossary):
                result.translated.append(page)
                if on_page:
                    on_page(page)
            else:
                result.failed.append(slug)

        for slug in [slug for slug, count in remaining.items() if not count]:
            finish(slug)

        failures = 0
        pool = ThreadPoolExecutor(max_workers=_WORKERS)
        try:
            futures = {
                pool.submit(self._translate_units, batch): batch
                for batch in self._batches(plan.pages)
            }
            for future in as_completed(futures):
                translated, error = future.result()
                for unit, text in translated:
                    texts[unit.slug][unit.key] = text
                    remaining[unit.slug] -= 1
                    if not remaining[unit.slug]:
                        finish(unit.slug)
                failures = failures + 1 if error and not translated else 0
                if failures >= self._MAX_CONSECUTIVE_FAILURES:
                    raise error
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        result.failed.extend(pending)
        return result

    # --- Selecting text ---

    @staticmethod
    def _is_pending(page: WikiPageBase) -> bool:
        return not _is_current(page.language) or any(
            not _is_current(item.language) for item in _contributions(page)
        )

    @staticmethod
    def _pending_tags(pages: list[WikiPageBase]) -> list[str]:
        return sorted({tag for page in pages if _has_translatable_tags(page) for tag in page.tags})

    @staticmethod
    def _texts(page: WikiPageBase) -> dict[str, str]:
        """Collect the text to translate, keyed by its position in the page."""
        texts: dict[str, str] = {}
        if not _is_current(page.language):
            if isinstance(page, VideoPage):
                texts["summary"] = page.summary
                for timestamp, text in page.key_timestamps.items():
                    texts[f"timestamp/{timestamp}"] = text
                for index, frame in enumerate(page.key_frames):
                    texts[f"frame/{index}"] = frame.description
            else:
                texts["title"] = page.title
                name = "overview" if isinstance(page, EntityPage) else "synthesis"
                texts[name] = getattr(page, name)
        for index, item in enumerate(_contributions(page)):
            if not _is_current(item.language):
                texts[f"contribution/{index}"] = item.content
        return {key: text for key, text in texts.items() if text.strip()}

    def _batches(self, pages: list[WikiPageBase]) -> Iterator[list[_Unit]]:
        """Group texts into requests; a long page can span several of them."""
        batch: list[_Unit] = []
        size = 0
        for page in pages:
            for key, text in self._texts(page).items():
                if batch and size + len(text) > self._MAX_BATCH_CHARS:
                    yield batch
                    batch, size = [], 0
                batch.append(_Unit(page.slug, key, text))
                size += len(text)
        if batch:
            yield batch

    # --- Translating ---

    @tracked("translation")
    def _translate_texts(self, texts: list[str]) -> list[str]:
        if not texts:
            return []
        source = {str(index): text for index, text in enumerate(texts)}
        payload = json.dumps(source, ensure_ascii=False, indent=1)
        raw = self._llm._complete(
            with_language(self._PROMPT.format(payload=payload)), max_tokens=32768
        ).strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0]
        try:
            data = json.loads(raw, strict=False)
        except json.JSONDecodeError as e:
            raise _InvalidTranslationError(f"Failed to parse translation JSON: {e}") from e
        if (
            not isinstance(data, dict)
            or data.keys() != source.keys()
            or not all(isinstance(text, str) and text.strip() for text in data.values())
        ):
            raise _InvalidTranslationError("The translation does not match the requested texts")
        return [data[key].strip() for key in source]

    def _translate_tags(self, tags: list[str]) -> dict[str, str]:
        glossary: dict[str, str] = {}
        for start in range(0, len(tags), self._MAX_BATCH_TAGS):
            chunk = tags[start : start + self._MAX_BATCH_TAGS]
            glossary.update(zip(chunk, self._translate_texts(chunk), strict=True))
        return glossary

    def _translate_units(
        self, units: list[_Unit]
    ) -> tuple[list[tuple[_Unit, str]], LLMError | None]:
        """Translate the units, retrying in halves when the answer is not usable."""
        try:
            translated = self._translate_texts([unit.text for unit in units])
            return list(zip(units, translated, strict=True)), None
        except LLMError as e:
            logger.warning("Translation of %d text(s) failed: %s", len(units), e)
            if len(units) == 1 or not isinstance(e, _InvalidTranslationError):
                return [], e
        middle = len(units) // 2
        first, first_error = self._translate_units(units[:middle])
        second, second_error = self._translate_units(units[middle:])
        return first + second, first_error or second_error

    def _apply(self, page: WikiPageBase, texts: dict[str, str], glossary: dict[str, str]) -> bool:
        """Write translated texts into the page and save it."""
        current = self._repo.get_page(page.slug)
        if current is None or current.updated_at != page.updated_at:
            logger.warning("Page changed while it was being translated, skipping: %s", page.slug)
            return False

        for key, text in texts.items():
            kind, _, position = key.partition("/")
            if kind == "timestamp":
                page.key_timestamps[position] = text
            elif kind == "frame":
                page.key_frames[int(position)].description = text
            elif kind == "contribution":
                _contributions(page)[int(position)].content = text
            else:
                setattr(page, kind, text)
        if _has_translatable_tags(page):
            page.tags = list(dict.fromkeys(glossary.get(tag, tag) for tag in page.tags))
        page.language = output_language()
        for item in _contributions(page):
            item.language = output_language()
        self._repo.save_page(page)
        return True


class TranslationJob:
    """Runs one translation at a time in the background and reports its progress."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict = {"status": "idle"}

    @property
    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    @property
    def running(self) -> bool:
        return self.state["status"] == "running"

    def start(
        self,
        plan: TranslationPlan,
        translate: Callable[..., TranslationResult],
    ) -> bool:
        """Start translating the plan. Returns False if a job is already running."""
        with self._lock:
            if self._state["status"] == "running":
                return False
            self._state = {"status": "running", "done": 0, "failed": 0, "total": len(plan.pages)}
        threading.Thread(
            target=self._run, args=(plan, translate), name="wiki-translation", daemon=True
        ).start()
        return True

    def _run(self, plan: TranslationPlan, translate: Callable[..., TranslationResult]) -> None:
        def page_done(_page: WikiPageBase) -> None:
            with self._lock:
                self._state["done"] += 1
                done = self._state["done"]
            if done % 10 == 0:
                logger.info("Translated %d of %d pages", done, len(plan.pages))

        try:
            result = translate(plan, on_page=page_done)
            outcome = {"status": "done", "failed": len(result.failed)}
        except LLMError as e:
            outcome = {"status": "error", "error": str(e)}
        except Exception:
            logger.exception("Wiki translation failed")
            outcome = {"status": "error", "error": "Unexpected error; see the server log."}
        with self._lock:
            self._state.update(outcome)
        logger.info("Wiki translation finished: %s", outcome)
