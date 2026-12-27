"""Vision model integration — describe video frames using multimodal LLM."""

import base64
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from pathlib import Path
from typing import ClassVar

from mcptube.config import settings
from mcptube.language import with_language
from mcptube.llm import (
    LLMClient,
    LLMError,
    provider_completion_kwargs,
)
from mcptube.usage import completion, tracked
from mcptube.wiki.models import FrameDescription

logger = logging.getLogger(__name__)


class VisionDescriber:
    """Describes video frames using a multimodal LLM.

    Takes extracted scene-change frames and produces text descriptions
    via a vision-capable model (GPT-4o, Claude, Gemini).
    """

    _VISION_MODELS: ClassVar[dict[str, str]] = {
        "COMMANDCODE_API_KEY": "deepseek/deepseek-v4.1-flash",
        "ANTHROPIC_API_KEY": "anthropic/claude-sonnet-4-20250514",
        "OPENAI_API_KEY": "gpt-4o",
        "GOOGLE_API_KEY": "gemini/gemini-2.0-flash",
    }

    # Providers limit the images or the size of a request: 32 frames were accepted and
    # 50 rejected in practice. Small batches also make a failure cheaper to retry.
    _BATCH_SIZE = 10
    _WORKERS = 3

    _FRAME_PROMPT = """Describe this video frame concisely in 1-3 sentences.
Focus on what is visually significant:
- Slides or text on screen: transcribe key text
- Code: describe the language and what it does
- Diagrams: describe the structure and labels
- People: describe what they are doing (presenting, demoing, etc.)
- UI/demos: describe the application or tool shown

Be factual and specific. No speculation."""

    _BATCH_PROMPT = """You are analyzing frames from a YouTube video. For each frame,
provide a concise 1-3 sentence description focusing on visually significant content
(slides, code, diagrams, demos, people presenting).

Respond with a JSON array with exactly one description per frame, in the same order.
Example: ["Frame shows a title slide reading 'Introduction to LLMs'", "Presenter at whiteboard drawing transformer architecture"]

Return ONLY the JSON array. No markdown, no explanation."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm
        self._model = self._detect_vision_model()
        session_id = getattr(llm, "_session_id", None)
        self._session_id = session_id if isinstance(session_id, str) else None

    @tracked("vision")
    def describe_frames(
        self, frames: list[dict], on_progress: Callable[[int, int], None] | None = None
    ) -> list[FrameDescription]:
        """Describe a list of scene-change frames using vision model.

        Args:
            frames: List of dicts with keys: "path" (Path), "timestamp" (float), "index" (int)
            on_progress: Called with the number of frames described and the total.

        Returns:
            List of FrameDescription models.

        Raises:
            LLMError: If vision model call fails.
        """
        if not self._llm.available:
            raise LLMError("Vision analysis requires an LLM. Set an API key.")

        if not frames:
            return []

        # For small batches, describe individually for better quality
        # For larger batches, use batch mode to save cost
        if len(frames) <= 5:
            return self._describe_individually(frames)
        batches = [
            frames[start : start + self._BATCH_SIZE]
            for start in range(0, len(frames), self._BATCH_SIZE)
        ]
        done = 0
        with ThreadPoolExecutor(max_workers=self._WORKERS) as pool:
            # Each task needs its own copy of the context, which tells what the tokens are for.
            futures = {
                pool.submit(copy_context().run, self._describe_batch, batch): index
                for index, batch in enumerate(batches)
            }
            described: dict[int, list[FrameDescription]] = {}
            for future in as_completed(futures):
                described[futures[future]] = future.result()
                done += len(batches[futures[future]])
                if on_progress:
                    on_progress(done, len(frames))
        return [item for index in range(len(batches)) for item in described[index]]

    def _describe_individually(self, frames: list[dict]) -> list[FrameDescription]:
        """Describe each frame with a separate vision call."""
        descriptions = []
        for frame in frames:
            try:
                desc = self._describe_single_frame(frame["path"])
                descriptions.append(FrameDescription(
                    filename=frame["path"].name,
                    timestamp=frame["timestamp"],
                    description=desc,
                ))
            except LLMError as e:
                logger.warning("Failed to describe frame %s: %s", frame["path"].name, e)
                descriptions.append(FrameDescription(
                    filename=frame["path"].name,
                    timestamp=frame["timestamp"],
                    description="(description unavailable)",
                ))
        return descriptions

    def _describe_single_frame(self, image_path: Path) -> str:
        """Describe a single frame using vision model."""
        b64 = base64.b64encode(image_path.read_bytes()).decode()
        mime = "image/jpeg"

        try:
            response = completion(
                model=self._model,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": with_language(self._FRAME_PROMPT)},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime};base64,{b64}",
                            },
                        },
                    ],
                }],
                temperature=0.2,
                max_tokens=1024,
                **provider_completion_kwargs(model=self._model, session_id=self._session_id),
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            raise LLMError(f"Vision model failed: {e}") from e

    def _describe_batch(self, frames: list[dict]) -> list[FrameDescription]:
        """Describe multiple frames in a single vision call."""
        import json

        # Build content array with all images
        content = [{"type": "text", "text": with_language(self._BATCH_PROMPT)}]
        for number, frame in enumerate(frames, 1):
            content.append({"type": "text", "text": f"Frame {number} of {len(frames)}:"})
            b64 = base64.b64encode(frame["path"].read_bytes()).decode()
            content.append({
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/jpeg;base64,{b64}",
                },
            })

        try:
            response = completion(
                model=self._model,
                messages=[{"role": "user", "content": content}],
                temperature=0.2,
                max_tokens=4096,
                **provider_completion_kwargs(model=self._model, session_id=self._session_id),
            )
            raw = response.choices[0].message.content.strip()

            # Parse JSON array
            text = raw
            if text.startswith("```"):
                text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            descs = json.loads(text)
            if not isinstance(descs, list) or len(descs) != len(frames):
                # Which frame is missing is unknown, so none can be matched safely.
                raise ValueError("the number of descriptions does not match the frames")

            descriptions = []
            for frame, desc in zip(frames, descs, strict=True):
                descriptions.append(FrameDescription(
                    filename=frame["path"].name,
                    timestamp=frame["timestamp"],
                    description=desc,
                ))
            return descriptions

        except Exception as e:
            logger.warning("Batch vision failed, falling back to individual: %s", e)
            return self._describe_individually(frames)

    def _detect_vision_model(self) -> str:
        """Auto-detect the best available vision-capable model."""
        import os

        for key, model in self._VISION_MODELS.items():
            if os.environ.get(key):
                if key == "COMMANDCODE_API_KEY":
                    model = settings.commandcode_model
                logger.info("Vision model: %s → %s", key, model)
                return model
        return "gpt-4o"
