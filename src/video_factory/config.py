from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FACTORY_", env_file=".env", extra="ignore")

    mode: Literal["demo", "live"] = "demo"
    database_url: str = "sqlite:///data/factory.db"
    data_dir: Path = Path("data")
    style_profile_path: Path | None = None
    timezone: str = "America/Argentina/Buenos_Aires"
    monthly_budget: Decimal = Field(default=Decimal("150"), gt=0)
    candidate_budget: Decimal = Field(default=Decimal("4"), gt=0)
    storage_provision: Decimal = Field(default=Decimal("5"), ge=0)
    monthly_originals: int = Field(default=20, ge=1, le=100)
    daily_references: int = Field(default=5, ge=1, le=100)
    max_creative_revisions: int = Field(default=2, ge=0, le=2)
    max_scene_regenerations: int = Field(default=2, ge=0, le=2)
    publishing_enabled: bool = False
    automation_enabled: bool = False
    publish_hour: int = Field(default=19, ge=0, le=23)
    gemini_api_key: SecretStr = SecretStr("")
    analysis_model: str = "gemini-3.5-flash-lite"
    creative_model: str = "gemini-4-hydrogen"
    image_model: str = "gemini-nano-banana-3"
    video_model: str = "gemini-omni-1.2-flash"
    instagram_token: SecretStr = SecretStr("")
    instagram_account_id: str = ""
    instagram_api_version: str = "v27.0"
    instagram_discovery_enabled: bool = False
    hashtags: list[str] = ["humorabsurdo", "videosia", "surrealhumor"]
    tiktok_access_token: SecretStr = SecretStr("")
    tiktok_account_id: str = ""
    tiktok_enabled: bool = False
    r2_endpoint: str = ""
    r2_access_key: SecretStr = SecretStr("")
    r2_secret_key: SecretStr = SecretStr("")
    r2_bucket: str = ""
    admin_token: SecretStr = SecretStr("")
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"

    def prepare(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for name in ("references", "runs", "exports", "backups"):
            (self.data_dir / name).mkdir(exist_ok=True)


def get_settings() -> Settings:
    return Settings()
