import os

from pydantic import BaseModel, Field, SecretStr


class GeminiSettings(BaseModel):
    api_key: SecretStr = Field(min_length=1)
    model: str = Field(min_length=1)
    timeout_seconds: float = Field(default=30, gt=0, allow_inf_nan=False)


def get_settings() -> GeminiSettings:
    return GeminiSettings(
        api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        model=os.environ.get("GEMINI_MODEL", "").strip(),
        timeout_seconds=os.environ.get("GEMINI_TIMEOUT_SECONDS", "30"),
    )
