from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Export backend/.env into os.environ: Pydantic AI providers read their credentials from there
# (OPENAI_API_KEY, OPENAI_BASE_URL, ANTHROPIC_API_KEY, ...). Real environment variables win.
load_dotenv(".env", override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Any Pydantic AI model string, e.g. "openai:gpt-5.2" (requires OPENAI_API_KEY).
    # "demo" uses a fake streaming model so the app runs without any API key.
    agent_model: str = "demo"
    agent_instructions: str = "You are a helpful, concise assistant. Format answers with Markdown."

    database_url: str = "sqlite+aiosqlite:///./chat.db"
    cors_origins: list[str] = ["http://localhost:4200"]

    # Streaming / fan-out tuning
    sse_ping_seconds: int = 15
    subscriber_max_queue: int = 5000  # a subscriber lagging further behind is evicted (it reconnects + resyncs)


settings = Settings()
