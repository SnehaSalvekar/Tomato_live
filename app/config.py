
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://tomato:tomato@db:5432/tomato_live"
    redis_url: str = "redis://redis:6379/0"

    secret_key: str = "development-only-change-me"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60

    webhook_secret: str = "whsec_aiopen_r2_test"
    enable_eval_actors: bool = False

    dispatch_radius_km: float = 5.0
    offer_timeout_seconds: int = 30
    location_ttl_seconds: int = 60

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )

settings = Settings()
