"""Configuration management for mcptube."""

from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings with environment variable overrides.

    All settings can be overridden via environment variables
    prefixed with MCPTUBE_ (e.g. MCPTUBE_DATA_DIR, MCPTUBE_HOST).
    """

    model_config = {"env_prefix": "MCPTUBE_"}

    # Storage
    data_dir: Path = Field(
        default_factory=lambda: Path.home() / ".mcptube",
        description="Root directory for all mcptube data",
    )
    frames_dir: Path | None = Field(
        default=None,
        description="Directory for cached extracted frames. Defaults to data_dir/frames.",
    )

    # Server
    host: str = "127.0.0.1"
    port: int = 9093

    # LLM (BYOK — used in CLI mode, wired up later)
    default_model: str = "gpt-4o"

    # Embeddings (optional local semantic search)
    embedding_enabled: bool = Field(
        default=False,
        description="Enable local embedding indexing and hybrid semantic search",
    )
    embedding_model: str = Field(
        default="google/embeddinggemma-2",
        description="Embedding model identifier or local model directory",
    )
    embedding_revision: str = Field(
        default="main",
        description="Model revision or branch to resolve and record",
    )
    embedding_dimensions: int = Field(
        default=256,
        description="Output embedding dimensions (Matryoshka: 128, 256, 512, 768)",
    )
    embedding_backend: str = Field(
        default="onnx",
        description="Local embedding backend",
    )
    embedding_cache_dir: Path | None = Field(
        default=None,
        description="Directory for cached model weights. Defaults to data_dir/models.",
    )

    @model_validator(mode="after")
    def _set_defaults(self) -> "Settings":
        """Set derived defaults that depend on other fields."""
        if self.frames_dir is None:
            self.frames_dir = self.data_dir / "frames"
        if self.embedding_cache_dir is None:
            self.embedding_cache_dir = self.data_dir / "models"
        if self.embedding_dimensions not in {128, 256, 512, 768}:
            raise ValueError("embedding_dimensions must be one of 128, 256, 512, 768")
        return self

    @property
    def db_path(self) -> Path:
        """SQLite database path."""
        return self.data_dir / "mcptube.db"

    @property
    def embedding_db_path(self) -> Path:
        """SQLite database path for the optional embedding index."""
        return self.data_dir / "embeddings.db"

    def ensure_dirs(self) -> None:
        """Create all required directories if they don't exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)


# Module-level singleton — import this throughout the app
settings = Settings()
