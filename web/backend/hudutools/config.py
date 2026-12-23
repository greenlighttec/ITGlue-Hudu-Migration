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
    """Connection to the Supabase database, directly or through its session pooler (which wants the project after the user name)."""
    mode = env("DB_SSLMODE", "verify-full")
    values = {"host": env("DB_HOST"), "port": env_int("DB_PORT", 5432), "dbname": env("DB_NAME", "postgres"), "user": user + env("DB_USER_SUFFIX", ""),
              "password": secret(password_secret), "sslmode": mode, "application_name": "hudutools"}
    if mode.startswith("verify"):
        certificate = Path(env("DB_SSLROOTCERT", os.path.join(os.environ.get("SECRETS_DIR", "/run/secrets"), "db_ca.crt")))
        if not certificate.is_file() or not certificate.stat().st_size:
            raise ConfigError(f"{certificate} is empty. Put the certificate of the Supabase database there (Database, Settings, SSL)")
        values["sslrootcert"] = str(certificate)
    return values
