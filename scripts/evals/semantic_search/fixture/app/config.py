"""Application settings: built-in defaults, then the settings file, then environment variables."""
import json
import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    api_url: str = "https://api.taskhub.example/v1"
    account_url: str = "https://accounts.taskhub.example"
    sync_interval_s: float = 120
    cache_capacity: int = 256
    smtp_host: str = "localhost"
    smtp_port: int = 25
    reminder_sender: str = "noreply@taskhub.example"
    feature_flags: dict = field(default_factory=dict)


_ENV_PREFIX = "TASKHUB_"


def _coerce(value: str, current):
    if isinstance(current, bool):
        return value.lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    return value


def load_config(path: str | None = None) -> Settings:
    """先读配置文件，再用 TASKHUB_ 开头的环境变量覆盖同名配置项（如 TASKHUB_SMTP_PORT）。"""
    settings = Settings()
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for key, value in json.load(f).items():
                if hasattr(settings, key):
                    setattr(settings, key, value)
    for name, value in os.environ.items():
        if not name.startswith(_ENV_PREFIX):
            continue
        key = name[len(_ENV_PREFIX):].lower()
        if hasattr(settings, key):
            setattr(settings, key, _coerce(value, getattr(settings, key)))
    return settings
