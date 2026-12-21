"""Tests for optional embedding configuration and local backend helpers."""


import pytest

from mcptube.config import Settings
from mcptube.embeddings import (
    EmbeddingError,
    EmbeddingGemmaOnnxBackend,
    EmbeddingUnavailableError,
    IndexMetadata,
    create_embedding_backend,
    format_document,
    format_query,
    normalize_embedding,
)


class TestEmbeddingSettings:
    def test_embedding_defaults_disabled(self, tmp_path, monkeypatch):
        for name in (
            "MCPTUBE_EMBEDDING_ENABLED",
            "MCPTUBE_EMBEDDING_MODEL",
            "MCPTUBE_EMBEDDING_DIMENSIONS",
            "MCPTUBE_EMBEDDING_CACHE_DIR",
        ):
            monkeypatch.delenv(name, raising=False)
        settings = Settings(data_dir=tmp_path)
        assert settings.embedding_enabled is False
        assert settings.embedding_model == "google/embeddinggemma-2"
        assert settings.embedding_revision == "main"
        assert settings.embedding_dimensions == 256
        assert settings.embedding_backend == "onnx"
        assert settings.embedding_cache_dir == tmp_path / "models"
        assert settings.embedding_db_path == tmp_path / "embeddings.db"

    def test_embedding_environment_overrides(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MCPTUBE_EMBEDDING_ENABLED", "true")
        monkeypatch.setenv("MCPTUBE_EMBEDDING_MODEL", "local/model")
        monkeypatch.setenv("MCPTUBE_EMBEDDING_REVISION", "rev-42")
        monkeypatch.setenv("MCPTUBE_EMBEDDING_DIMENSIONS", "512")
        monkeypatch.setenv("MCPTUBE_EMBEDDING_CACHE_DIR", str(tmp_path / "cache"))
        settings = Settings(data_dir=tmp_path)
        assert settings.embedding_enabled is True
        assert settings.embedding_model == "local/model"
        assert settings.embedding_revision == "rev-42"
        assert settings.embedding_dimensions == 512
        assert settings.embedding_cache_dir == tmp_path / "cache"

    def test_invalid_dimensions_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            Settings(data_dir=tmp_path, embedding_dimensions=999)

    def test_factory_disabled_returns_none(self, tmp_path):
        settings = Settings(data_dir=tmp_path, embedding_enabled=False)
        assert create_embedding_backend(settings) is None

    def test_factory_creates_onnx_backend(self, tmp_path):
        settings = Settings(data_dir=tmp_path, embedding_enabled=True)
        backend = create_embedding_backend(settings)
        assert isinstance(backend, EmbeddingGemmaOnnxBackend)
        assert backend.metadata == IndexMetadata(
            model="google/embeddinggemma-2",
            revision="main",
            dimensions=256,
            format_version=1,
        )

    def test_factory_rejects_unknown_backend(self, tmp_path):
        settings = Settings(
            data_dir=tmp_path,
            embedding_enabled=True,
            embedding_backend="unknown",
        )
        with pytest.raises(EmbeddingError):
            create_embedding_backend(settings)


class TestEmbeddingHelpers:
    def test_task_prefixes(self):
        assert format_query("What is attention?") == (
            "task: search result | query: What is attention?"
        )
        assert format_document("Self-attention details", "Transformers") == (
            "title: Transformers | text: Self-attention details"
        )
        assert format_document("No title") == "title: none | text: No title"

    def test_normalize_truncates_and_normalizes(self):
        vector = [3.0, 4.0] + [0.0] * 126
        result = normalize_embedding(vector, 128)
        assert len(result) == 128
        assert abs(sum(value * value for value in result) - 1.0) < 1e-6
        assert result[:2] == pytest.approx([0.6, 0.8])
        assert all(value == 0.0 for value in result[2:])

    def test_normalize_rejects_non_finite(self):
        with pytest.raises(EmbeddingError):
            normalize_embedding([float("nan")] + [0.0] * 127, 128)
        with pytest.raises(EmbeddingError):
            normalize_embedding([float("inf")] + [0.0] * 127, 128)

    def test_normalize_rejects_zero_and_short_vectors(self):
        with pytest.raises(EmbeddingError):
            normalize_embedding([0.0] * 128, 128)
        with pytest.raises(EmbeddingError):
            normalize_embedding([1.0] * 64, 128)
        with pytest.raises(EmbeddingError):
            normalize_embedding([1.0] * 128, 999)

    def test_postprocess_pools_and_truncates(self):
        backend = EmbeddingGemmaOnnxBackend(dimensions=128)
        import numpy as np

        backend._np = np
        hidden = np.asarray(
            [[[1.0, 0.0], [3.0, 0.0]], [[0.0, 1.0], [0.0, 1.0]]],
            dtype=np.float32,
        )
        mask = np.asarray([[1, 1], [1, 0]], dtype=np.int64)
        # Expand hidden to 768 dims to exercise truncation as well.
        expanded = np.zeros((2, 2, 768), dtype=np.float32)
        expanded[:, :, :2] = hidden
        result = backend._postprocess(np, expanded, mask)
        assert len(result) == 2
        assert all(len(row) == 128 for row in result)
        assert all(np.isfinite(row).all() for row in result)
        assert abs(float(np.linalg.norm(result[0])) - 1.0) < 1e-6

    def test_backend_applies_prefixes_and_batches(self):
        backend = EmbeddingGemmaOnnxBackend(dimensions=128, batch_size=2)
        captured: list[list[str]] = []

        def fake_embed(prefixed_texts):
            captured.append(list(prefixed_texts))
            return [[1.0] + [0.0] * 127 for _ in prefixed_texts]

        backend._embed_prefixed = fake_embed
        query_vector = backend.embed_query("How do transformers work?")
        assert len(query_vector) == 128
        assert captured[0] == [
            "task: search result | query: How do transformers work?"
        ]
        doc_vectors = backend.embed_documents(
            ["Attention mechanism", "Training loop", "Tokenization"],
            ["Videos", None, "Guide"],
        )
        assert len(doc_vectors) == 3
        flattened = [text for batch in captured[1:] for text in batch]
        assert flattened == [
            "title: Videos | text: Attention mechanism",
            "title: none | text: Training loop",
            "title: Guide | text: Tokenization",
        ]
        assert [len(batch) for batch in captured[1:]] == [2, 1]

    def test_missing_optional_dependencies_raise_unavailable(self, tmp_path, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name in {"onnxruntime", "tokenizers", "numpy"}:
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        backend = EmbeddingGemmaOnnxBackend(cache_dir=tmp_path, dimensions=128)
        with pytest.raises(EmbeddingUnavailableError):
            backend._ensure_loaded()
