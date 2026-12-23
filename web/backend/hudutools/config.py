"""Settings from the environment. Secrets come from files (Docker secrets), never from environment values."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path


class ConfigError(RuntimeError):
    pass


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise ConfigError(f"{name} is not set")
    return value


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)


@lru_cache
def secret(name: str, required: bool = True) -> str:
    path = Path(os.environ.get("SECRETS_DIR", "/run/secrets")) / name
    if path.is_file():
        return path.read_text().strip()
    if required:
        raise ConfigError(f"secret file {path} is missing")
    return ""


def is_production() -> bool:
    return env("APP_ENV", "production") != "development"


def dsn(user: str, password_secret: str) -> dict:
    return {
        "host": env("DB_HOST", "db"), "port": env_int("DB_PORT", 5432), "dbname": env("DB_NAME", "hudutools"),
        "user": user, "password": secret(password_secret),
    }
