"""Configuration management for mcptube."""

from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from pydantic import Field, field_validator, model_validator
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

    # Authentication
    auth_enabled: bool = Field(
        default=False,
        description="Enable authentication for the dashboard, API and MCP endpoint.",
    )
    public_url: str | None = Field(
        default=None,
        description=(
            "Externally reachable origin (for example https://mcptube.example.com) used for "
            "OIDC redirects, MCP OAuth metadata and Secure cookies behind a reverse proxy."
        ),
    )
    auth_session_ttl_hours: int = Field(
        default=168,
        description="Lifetime of a web login session in hours.",
    )
    auth_allow_registration: bool = Field(
        default=True,
        description=(
            "Initial default for local self-registration of new users. Administrators can "
            "override this at runtime from the account admin settings."
        ),
    )
    auth_local_enabled: bool = Field(
        default=True,
        description=(
            "Initial default for local username/password sign-in. Administrators can "
            "disable or re-enable it at runtime."
        ),
    )
    auth_cookie_secure: bool | None = Field(
        default=None,
        description=(
            "Override the Secure flag for the session cookie. Defaults to true when "
            "MCPTUBE_PUBLIC_URL uses https."
        ),
    )
    oidc_issuer_url: str | None = Field(
        default=None,
        description="OIDC issuer URL (for example an Authentik application issuer).",
    )
    oidc_client_id: str | None = Field(
        default=None,
        description="OIDC client ID.",
    )
    oidc_client_secret: str | None = Field(
        default=None,
        description="OIDC client secret.",
    )
    oidc_scopes: str = Field(
        default="openid profile email",
        description="Space-separated OIDC scopes requested during login.",
    )
    oidc_redirect_path: str = Field(
        default="/auth/callback",
        description="Callback path for the dashboard OIDC login/link flow.",
    )
    oidc_mcp_redirect_path: str = Field(
        default="/auth/mcp/callback",
        description="Callback path used by the MCP OAuth proxy (separate from web login).",
    )
    oidc_display_name: str = Field(
        default="Authentik",
        description="Label shown on the OIDC login button.",
    )
    auth_session_secret: str | None = Field(
        default=None,
        description=(
            "Optional secret used to sign MCP OAuth tokens. Defaults to the OIDC client secret."
        ),
    )

    language: str | None = Field(
        default=None,
        description=(
            "Language for all LLM-generated content (name or code, for example Spanish or "
            "es-ES). When unset, the model chooses, usually English."
        ),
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
    llm_price_input: float | None = Field(
        default=None,
        ge=0,
        description="LLM price in USD per million input tokens, for the cost report",
    )
    llm_price_cached_input: float | None = Field(
        default=None,
        ge=0,
        description="LLM price in USD per million cached input tokens (default: input price)",
    )
    llm_price_output: float | None = Field(
        default=None,
        ge=0,
        description="LLM price in USD per million output tokens, for the cost report",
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

    @field_validator("language")
    @classmethod
    def _validate_language(cls, value: str | None) -> str | None:
        """Normalize the language; it is inserted into prompts, so keep it short."""
        value = (value or "").strip()
        if not value:
            return None
        if len(value) > 50 or not value.isprintable():
            raise ValueError("language must be a language name or code (for example es-ES)")
        return value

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

    @property
    def oidc_fields(self) -> tuple[str | None, str | None, str | None]:
        """Return the OIDC credentials trio for configuration checks."""
        return self.oidc_issuer_url, self.oidc_client_id, self.oidc_client_secret

    @property
    def oidc_configured(self) -> bool:
        """Return whether all required OIDC settings are present."""
        issuer, client_id, client_secret = self.oidc_fields
        return bool(issuer and client_id and client_secret)

    @property
    def oidc_partially_configured(self) -> bool:
        """Return whether some, but not all, OIDC settings are present."""
        values = self.oidc_fields
        return any(values) and not all(values)

    def public_origin(self) -> str | None:
        """Return the normalized public origin, if configured."""
        if not self.public_url:
            return None
        return self.public_url.rstrip("/")

    def validate_auth(self) -> None:
        """Validate authentication settings, failing closed on unsafe combinations."""
        if self.oidc_partially_configured:
            missing = [
                name
                for name, value in (
                    ("MCPTUBE_OIDC_ISSUER_URL", self.oidc_issuer_url),
                    ("MCPTUBE_OIDC_CLIENT_ID", self.oidc_client_id),
                    ("MCPTUBE_OIDC_CLIENT_SECRET", self.oidc_client_secret),
                )
                if not value
            ]
            raise ValueError(
                "OIDC configuration is incomplete: " + ", ".join(missing) + " required."
            )
        if not self.auth_enabled:
            return
        if self.oidc_configured:
            origin = self.public_origin()
            if not origin:
                raise RuntimeError(
                    "MCPTUBE_PUBLIC_URL is required when authentication with OIDC is enabled."
                )
            if not origin.startswith(("https://", "http://")):
                raise RuntimeError(
                    "MCPTUBE_PUBLIC_URL must be an absolute http(s) URL."
                )
        elif self.public_url:
            origin = self.public_origin() or ""
            if not origin.startswith(("https://", "http://")):
                raise RuntimeError(
                    "MCPTUBE_PUBLIC_URL must be an absolute http(s) URL."
                )
        if self.auth_session_ttl_hours <= 0:
            raise ValueError("MCPTUBE_AUTH_SESSION_TTL_HOURS must be positive.")

    def ensure_dirs(self) -> None:
        """Create all required directories if they don't exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.frames_dir.mkdir(parents=True, exist_ok=True)


# Module-level singleton — import this throughout the app
settings = Settings()
