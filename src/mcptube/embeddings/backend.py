"""Local embedding backends with lazy model loading."""

import json
import logging
import math
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

from mcptube.config import Settings
from mcptube.embeddings.models import (
    EMBEDDING_FORMAT_VERSION,
    VALID_EMBEDDING_DIMENSIONS,
    EmbeddingError,
    EmbeddingUnavailableError,
    IndexMetadata,
)

logger = logging.getLogger(__name__)

_QUERY_PREFIX = "task: search result | query: {text}"
_DOCUMENT_PREFIX = "title: {title} | text: {text}"


def format_query(text: str) -> str:
    """Apply the EmbeddingGemma 2 retrieval query prefix."""
    return _QUERY_PREFIX.format(text=text)


def format_document(text: str, title: str | None = None) -> str:
    """Apply the EmbeddingGemma 2 document prefix with optional title."""
    return _DOCUMENT_PREFIX.format(title=title or "none", text=text)


def normalize_embedding(values: Sequence[float], dimensions: int) -> list[float]:
    """Validate, MRL-truncate, and L2-normalize a raw embedding vector."""
    if dimensions not in VALID_EMBEDDING_DIMENSIONS:
        raise EmbeddingError(f"Unsupported embedding dimensions: {dimensions}")
    vector = [float(value) for value in values]
    if len(vector) < dimensions:
        raise EmbeddingError(
            f"Embedding has {len(vector)} dimensions, expected at least {dimensions}"
        )
    vector = vector[:dimensions]
    if any(not math.isfinite(value) for value in vector):
        raise EmbeddingError("Embedding contains non-finite values; check model precision")
    norm = math.sqrt(sum(value * value for value in vector))
    if not math.isfinite(norm) or norm <= 0.0:
        raise EmbeddingError("Embedding has zero or invalid norm")
    return [value / norm for value in vector]


class EmbeddingBackend(ABC):
    """Abstract interface for a local text embedding backend."""

    @property
    @abstractmethod
    def metadata(self) -> IndexMetadata:
        """Metadata describing the active model and vector format."""

    @abstractmethod
    def embed_query(self, text: str) -> list[float]:
        """Embed a search query."""

    @abstractmethod
    def embed_documents(
        self,
        texts: Sequence[str],
        titles: Sequence[str | None] | None = None,
    ) -> list[list[float]]:
        """Embed searchable documents, optionally with titles."""


class EmbeddingGemmaOnnxBackend(EmbeddingBackend):
    """Local EmbeddingGemma 2 text encoder running through ONNX Runtime.

    The text model is loaded lazily on first use. Weights are downloaded on
    demand into the configured cache directory and never bundled in the
    package or Docker image.
    """

    DEFAULT_ONNX_REPO = "onnx-community/embeddinggemma-2-ONNX"
    MODEL_FILE = "onnx/model.onnx"
    EXTERNAL_DATA_FILE = "onnx/model.onnx_data"
    TOKENIZER_FILE = "tokenizer.json"
    CONFIG_FILE = "config.json"
    MAX_SEQUENCE_LENGTH = 8192
    BATCH_SIZE = 16

    def __init__(
        self,
        *,
        model: str = "google/embeddinggemma-2",
        revision: str = "main",
        dimensions: int = 256,
        cache_dir: Path | str | None = None,
        batch_size: int = BATCH_SIZE,
    ) -> None:
        if dimensions not in VALID_EMBEDDING_DIMENSIONS:
            raise EmbeddingError(f"Unsupported embedding dimensions: {dimensions}")
        self.model = model
        self.revision = revision or "main"
        self.dimensions = dimensions
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir else Path.home() / ".mcptube" / "models"
        self.batch_size = batch_size
        self._metadata = IndexMetadata(
            model=self.model,
            revision=self.revision,
            dimensions=self.dimensions,
            format_version=EMBEDDING_FORMAT_VERSION,
        )
        self._tokenizer = None
        self._session = None
        self._pad_id = 0
        self._pad_token = "<pad>"
        self._np = None

    @property
    def metadata(self) -> IndexMetadata:
        return self._metadata

    # --- Embedding API ---

    def embed_query(self, text: str) -> list[float]:
        embeddings = self._embed_prefixed([format_query(text)])
        if len(embeddings) != 1:
            raise EmbeddingError("Embedding backend returned an unexpected result count")
        return embeddings[0]

    def embed_documents(
        self,
        texts: Sequence[str],
        titles: Sequence[str | None] | None = None,
    ) -> list[list[float]]:
        if not texts:
            return []
        document_titles = list(titles) if titles is not None else [None] * len(texts)
        if len(document_titles) != len(texts):
            raise EmbeddingError("Document titles must match the number of texts")
        prefixed = [
            format_document(text, title)
            for text, title in zip(texts, document_titles)
        ]
        results: list[list[float]] = []
        for start in range(0, len(prefixed), self.batch_size):
            batch = prefixed[start:start + self.batch_size]
            results.extend(self._embed_prefixed(batch))
        return results

    # --- Model loading ---

    def _ensure_loaded(self) -> None:
        if self._session is not None and self._tokenizer is not None:
            return
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise EmbeddingUnavailableError(
                "Embedding dependencies are not installed. Install the optional "
                "extra with: pip install 'mcptube[embeddings]'"
            ) from exc

        if "fp16" in self.MODEL_FILE.lower():
            raise EmbeddingError("FP16 embedding models are not supported; use FP32 or BF16")

        model_path, tokenizer_path, config_path = self._resolve_paths()
        self._np = np
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self._tokenizer.enable_truncation(max_length=self.MAX_SEQUENCE_LENGTH)

        config = {}
        if config_path.exists():
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                config = {}
        pad_id = config.get("pad_token_id")
        if pad_id is None:
            pad_id = self._tokenizer.token_to_id("<pad>")
        if pad_id is None:
            pad_id = 0
        self._pad_id = int(pad_id)
        self._pad_token = self._tokenizer.id_to_token(self._pad_id) or "<pad>"
        self._tokenizer.enable_padding(pad_id=self._pad_id, pad_token=self._pad_token)

        self._session = ort.InferenceSession(
            str(model_path),
            providers=["CPUExecutionProvider"],
        )

    def _resolve_paths(self) -> tuple[Path, Path, Path]:
        local = Path(self.model).expanduser()
        if local.exists():
            if local.is_file():
                model_path = local
                base_dir = local.parent
            else:
                base_dir = local
                model_path = base_dir / self.MODEL_FILE
                if not model_path.exists():
                    model_path = base_dir / "model.onnx"
            tokenizer_path = base_dir / self.TOKENIZER_FILE
            if not tokenizer_path.exists():
                tokenizer_path = base_dir / "onnx" / self.TOKENIZER_FILE
            config_path = base_dir / self.CONFIG_FILE
            if not model_path.exists():
                raise EmbeddingError(f"Model file not found under: {base_dir}")
            if not tokenizer_path.exists():
                raise EmbeddingError(f"Tokenizer file not found under: {base_dir}")
            return model_path, tokenizer_path, config_path

        repo = self.model
        if repo == "google/embeddinggemma-2":
            repo = self.DEFAULT_ONNX_REPO
        model_dir = self.cache_dir / repo.replace("/", "__") / self.revision.replace("/", "__")
        tokenizer_path = self._download_if_missing(repo, self.TOKENIZER_FILE, model_dir / self.TOKENIZER_FILE)
        config_path = self._download_optional(repo, self.CONFIG_FILE, model_dir / self.CONFIG_FILE)
        model_path = self._download_if_missing(repo, self.MODEL_FILE, model_dir / self.MODEL_FILE)
        self._download_optional(
            repo,
            self.EXTERNAL_DATA_FILE,
            model_dir / self.EXTERNAL_DATA_FILE,
        )
        return model_path, tokenizer_path, config_path

    def _download_if_missing(self, repo: str, filename: str, destination: Path) -> Path:
        if destination.exists():
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://huggingface.co/{repo}/resolve/{self.revision}/{filename}"
        logger.info("Downloading embedding model file: %s", url)
        partial = destination.with_name(destination.name + ".part")
        try:
            with urllib.request.urlopen(url, timeout=120) as response, partial.open("wb") as handle:
                while chunk := response.read(1024 * 1024):
                    handle.write(chunk)
            partial.replace(destination)
        except (OSError, urllib.error.URLError) as exc:
            partial.unlink(missing_ok=True)
            raise EmbeddingUnavailableError(
                f"Failed to download embedding model file {filename}: {exc}"
            ) from exc
        return destination

    def _download_optional(self, repo: str, filename: str, destination: Path) -> Path:
        if destination.exists():
            return destination
        try:
            return self._download_if_missing(repo, filename, destination)
        except EmbeddingUnavailableError:
            return destination

    # --- Inference ---

    def _embed_prefixed(self, prefixed_texts: Sequence[str]) -> list[list[float]]:
        """Embed already-prefixed texts. Public for unit tests to stub."""
        if not prefixed_texts:
            return []
        self._ensure_loaded()
        np = self._np
        encodings = self._tokenizer.encode_batch(list(prefixed_texts))
        input_ids = np.asarray([encoding.ids for encoding in encodings], dtype=np.int64)
        attention_mask = np.asarray(
            [encoding.attention_mask for encoding in encodings],
            dtype=np.int64,
        )
        feed = {}
        for model_input in self._session.get_inputs():
            name = model_input.name
            if name == "input_ids":
                feed[name] = input_ids
            elif name == "attention_mask":
                feed[name] = attention_mask
            elif name == "position_ids":
                feed[name] = np.tile(
                    np.arange(input_ids.shape[1], dtype=np.int64),
                    (input_ids.shape[0], 1),
                )
            elif name == "token_type_ids":
                feed[name] = np.zeros_like(input_ids)
            elif name in {"image_features", "video_features", "audio_features"}:
                # Text-only inputs pass empty modality feature tensors to
                # the unified ONNX graph without loading their encoders.
                feature_dim = model_input.shape[-1] if model_input.shape else 512
                feed[name] = np.zeros((0, int(feature_dim)), dtype=np.float32)
            else:
                raise EmbeddingError(f"Unsupported ONNX model input: {name}")

        output_values = self._session.run(None, feed)
        output_names = [output.name for output in self._session.get_outputs()]
        output_map = dict(zip(output_names, output_values))
        if "sentence_embedding" in output_map:
            raw = output_map["sentence_embedding"]
        elif "last_hidden_state" in output_map:
            raw = output_map["last_hidden_state"]
        else:
            raw = output_values[-1]
        embeddings = self._postprocess(np, raw, attention_mask)
        return embeddings

    def _postprocess(self, np, raw, attention_mask) -> list[list[float]]:
        array = np.asarray(raw, dtype=np.float32)
        if array.ndim == 1:
            array = array.reshape(1, -1)
        if array.ndim == 3:
            mask = np.asarray(attention_mask, dtype=np.float32)[..., None]
            summed = (array * mask).sum(axis=1)
            counts = np.clip(mask.sum(axis=1), 1e-9, None)
            array = summed / counts
        if array.ndim != 2:
            raise EmbeddingError(f"Unexpected embedding output shape: {array.shape}")
        return [normalize_embedding(row.tolist(), self.dimensions) for row in array]


def create_embedding_backend(settings: Settings) -> EmbeddingBackend | None:
    """Create the configured local backend, or return None when disabled."""
    if not settings.embedding_enabled:
        return None
    backend_name = settings.embedding_backend.lower().strip()
    if backend_name != "onnx":
        raise EmbeddingError(f"Unsupported embedding backend: {settings.embedding_backend}")
    return EmbeddingGemmaOnnxBackend(
        model=settings.embedding_model,
        revision=settings.embedding_revision,
        dimensions=settings.embedding_dimensions,
        cache_dir=settings.embedding_cache_dir,
    )