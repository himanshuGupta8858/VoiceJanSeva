"""Application configuration and live/demo subsystem capability flags."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = Path(__file__).resolve().parent
DATA_DIR = BACKEND_DIR / "data"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VoiceJanSeva"

    # LLM NLU (Gemini primary + Groq fallback)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"

    # Indic Speech Layer (Sarvam AI)
    sarvam_api_key: str = ""
    sarvam_stt_model: str = "saaras:v4"
    sarvam_tts_model: str = "bulbul:v4-flash"

    # SewaSetu MCP Endpoints
    sewasetu_citizen_mcp_url: str = ""
    sewasetu_officer_mcp_url: str = ""
    sewasetu_mcp_url: str = ""  # Optional alias fallback for citizen MCP

    # Persistence & Utilities
    sqlite_db_path: str = "backend/data/voicejanseva.db"
    allowed_origins: str = "http://localhost:3000,http://localhost:5173"
    cors_origins: str = ""
    razorpay_ifsc_enabled: bool = True

    @property
    def effective_citizen_mcp_url(self) -> str:
        """Return configured Citizen MCP SSE URL (or legacy alias)."""
        return self.sewasetu_citizen_mcp_url.strip() or self.sewasetu_mcp_url.strip()

    @property
    def effective_officer_mcp_url(self) -> str:
        """Return configured Officer MCP SSE URL."""
        return self.sewasetu_officer_mcp_url.strip()

    @property
    def gemini_live(self) -> bool:
        """True when Gemini API key is configured."""
        return bool(self.gemini_api_key.strip())

    @property
    def groq_live(self) -> bool:
        """True when Groq fallback API key is configured."""
        return bool(self.groq_api_key.strip())

    @property
    def llm_live(self) -> bool:
        """True when Gemini or Groq NLU API key is configured."""
        return self.gemini_live or self.groq_live

    @property
    def voice_live(self) -> bool:
        """True when Sarvam AI API key is configured."""
        return bool(self.sarvam_api_key.strip())

    @property
    def mcp_live(self) -> bool:
        """True when SewaSetu Citizen MCP URL is configured."""
        return bool(self.effective_citizen_mcp_url)

    @property
    def officer_mcp_live(self) -> bool:
        """True when SewaSetu Officer MCP URL is configured."""
        return bool(self.effective_officer_mcp_url)

    @property
    def demo_mode(self) -> bool:
        """True if any core subsystem falls back to local deterministic mode."""
        return not (self.llm_live and self.voice_live and self.mcp_live)

    @property
    def mode_label(self) -> str:
        """UI badge mode string."""
        return "DEMO MODE" if self.demo_mode else "LIVE"

    @property
    def resolved_db_path(self) -> Path:
        """Resolve SQLite path cleanly regardless of current working directory."""
        candidate = Path(self.sqlite_db_path)
        if candidate.is_absolute():
            return candidate
        return (PROJECT_ROOT / candidate).resolve()

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins (supporting CORS_ORIGINS or ALLOWED_ORIGINS)."""
        raw = self.cors_origins.strip() or self.allowed_origins
        return [o.strip() for o in raw.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
