"""Configuration management for mcptube."""

from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings

# Load local .env files (e.g. COMMANDCODE_API_KEY, OPENAI_API_KEY, MCPTUBE_*).
load_dotenv(find_dotenv(usecwd=True))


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

    # Authentication (scaffold only — not enforced yet)
    auth_enabled: bool = Field(
        default=False,
        description="Enable authentication. Disabled by default; providers are not implemented yet.",
    )
    auth_provider: str = Field(
        default="none",
        description="Authentication provider: none or oidc (scaffold only).",
    )
    oidc_issuer_url: str | None = Field(
        default=None,
        description="OIDC issuer URL for future login integration.",
    )
    oidc_client_id: str | None = Field(
        default=None,
        description="OIDC client ID for future login integration.",
    )
    oidc_client_secret: str | None = Field(
        default=None,
        description="OIDC client secret for future login integration.",
    )
    oidc_scopes: str = Field(
        default="openid profile email",
        description="Space-separated OIDC scopes requested during login.",
    )
    oidc_redirect_path: str = Field(
        default="/auth/callback",
        description="Callback path reserved for the future OIDC flow.",
    )
    auth_session_secret: str | None = Field(
        default=None,
        description="Secret reserved for signing future session cookies.",
    )

    # LLM (BYOK — used in CLI mode, wired up later)
    default_model: str = "gpt-4o"
    llm_api_base: str | None = Field(
        default=None,
        description="Optional OpenAI-compatible API base URL for LLM requests",
    )
    commandcode_model: str = Field(
        default="deepseek/deepseek-v4.1-flash",
        description="Default model used when COMMANDCODE_API_KEY is configured",
    )
    llm_session_id: str | None = Field(
        default=None,
        description="Optional fixed session ID for providers that require session affinity",
    )
    ytdlp_cookies: Path | None = Field(
        default=None,
        description="Optional Netscape cookies file for yt-dlp (defaults to ./cookies.txt when non-empty)",
    )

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

    @property
    def ytdlp_cookiefile(self) -> str | None:
        """Return the cookies file path only when present and non-empty."""
        candidates: list[Path] = []
        if self.ytdlp_cookies:
            candidates.append(self.ytdlp_cookies.expanduser())
        candidates.extend([
            self.data_dir / "cookies.txt",
            Path("cookies.txt"),
        ])
        for candidate in candidates:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return str(candidate)
        return None

    def ensure_dirs(self) -> None:
        """Create all required directories if they don't exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)


# Module-level singleton — import this throughout the app
settings = Settings()
