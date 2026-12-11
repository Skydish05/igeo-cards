from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """All config comes from env vars (or .env locally), never from code."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    # The commit this build runs, reported by /health. The deploy workflow's
    # smoke test compares it with the SHA it just deployed, which proves the new
    # code is serving rather than the old containers still answering.
    git_sha: str = "dev"
    # Default matches infra/docker-compose.yml's local-only credentials, so
    # uvicorn works without a .env; the server sets DATABASE_URL.
    database_url: str = "postgresql+psycopg://igeo:igeo@localhost:5432/igeo"

    # No default on purpose: a default secret would silently become the production
    # secret on some deploy. Missing or short (guessable) secrets fail at startup.
    # SecretStr keeps the value out of reprs, logs, and tracebacks.
    jwt_secret: SecretStr = Field(min_length=32)
    # One short-lived access token and no refresh tokens (out of scope), so this
    # is the window a leaked token stays usable.
    jwt_expire_minutes: int = Field(default=60, gt=0)

    model_service_url: str = "http://localhost:8001"
    # Below this top score the API doesn't make a card; it asks the user to pick
    # from the top guesses. SigLIP scores are independent sigmoids, so correct
    # guesses can be low (0.005-0.3 on the 10 eval photos) while off-list objects
    # score around 0.00003. 0.001 separates those 10 photos; it is a placeholder
    # until the "tune the confidence threshold" eval item measures it properly.
    recognition_min_score: float = Field(default=0.001, ge=0, le=1)
    # The hand-checked seed vocabulary; `python -m app.seed_words` copies it into
    # the words table, and card generation reads the vocabulary fields from it.
    vocab_path: Path = REPO_ROOT / "model_service" / "labels_ko.csv"

    # Photos per user per Seoul day. Each one costs model-service CPU and S3
    # space; users.daily_quota overrides it for one user.
    user_daily_uploads: int = Field(default=30, ge=1)
    # Gemini requests per Seoul day across all users, counted from llm_calls:
    # bounds the bill even with many fake accounts. At the cap, cards are made
    # without a sentence until midnight.
    gemini_daily_cap: int = Field(default=500, ge=0)
    # Gemini vision-fallback requests per user per Seoul day. Requests, not
    # photos: a validation retry is billed like a first try. One user can't
    # spend the global cap above on their own; past it they get the picker.
    user_daily_fallbacks: int = Field(default=10, ge=0)

    # Kill switches: stop abuse with one config change and a restart.
    gemini_enabled: bool = True
    registration_open: bool = True

    # The repository is public, so anyone can read every limit below. These
    # bound the total cost no matter how many accounts someone creates.
    # Set: signing up needs this code (the test period: only invited testers).
    # Unset (local dev): anyone can sign up. Production requires it.
    registration_invite_code: SecretStr | None = None
    # New accounts per Seoul day across everyone: caps mass sign-ups even if
    # the invite code leaks.
    global_daily_signups: int = Field(default=20, ge=0)
    # Photos per Seoul day across everyone: bounds model-service CPU and S3,
    # however many accounts exist. Each user also has USER_DAILY_UPLOADS.
    global_daily_uploads: int = Field(default=300, ge=0)

    # Required like the JWT secret: a wrong or missing bucket should stop the app
    # at startup, not fail a user's first upload. AWS credentials are not config:
    # boto3 finds them itself (the EC2 instance role in production, ~/.aws locally).
    s3_bucket: str
    # Seoul, where the testers are. The org's region SCP allows it explicitly
    # (docs/AWS_SETUP.md, step 4), so another region would be refused.
    aws_region: str = "ap-northeast-2"

    gemini_api_key: SecretStr
    # An env var, so a model retirement or a cheaper model is a config change.
    gemini_model: str = "gemini-3.5-flash-lite"


# Cached so env parsing happens once; tests can call get_settings.cache_clear().
@lru_cache
def get_settings() -> Settings:
    return Settings()
