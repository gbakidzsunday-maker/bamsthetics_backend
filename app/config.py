"""Settings loaded from environment variables (or a .env file)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"  # development | test | production
    # Comma-separated list of origins allowed by CORS, e.g. the Vercel domain.
    frontend_urls: str = "http://localhost:5173"
    database_url: str = "postgresql://bams:bams@localhost:5432/bams_dev"
    db_pool_max: int = 10

    supabase_url: str = ""
    supabase_service_role_key: str = ""
    supabase_bucket_store: str = "store-images"
    supabase_bucket_complaints: str = "complaint-photos"

    flutterwave_secret_key: str = ""
    # Webhook secret: Flutterwave sends it back in the verif-hash header.
    flutterwave_secret_hash: str = ""
    flutterwave_base_url: str = "https://api.flutterwave.com/v3"

    # Google Apps Script web app that sends the email (see apps_script/Code.gs)
    apps_script_url: str = ""
    apps_script_secret: str = ""
    # apps_script = send through Google; log = print to console only
    email_mode: str = "log"
    store_notify_email: str = ""  # admin inbox for new orders and complaints

    # Secret used to hash tokens and codes before storing them.
    token_secret: str = "dev-only-change-me"
    session_ttl_days: int = 30
    admin_2fa_ttl_minutes: int = 10
    email_verify_ttl_hours: int = 24
    password_reset_ttl_minutes: int = 60
    max_upload_mb: int = 5
    cookie_secure: bool = True
    cookie_samesite: str = "none"
    rate_limit_enabled: bool = True

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.frontend_urls.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
