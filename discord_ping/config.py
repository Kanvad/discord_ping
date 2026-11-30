"""Configuration and lightweight .env loader."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _parse_env_value(raw_value: str) -> str:
    """Parse a single .env value, supporting single/double quotes and inline comments."""
    value = raw_value.strip()
    if not value:
        return ""

    if value[0] in ('"', "'"):
        quote = value[0]
        escaped = False
        chars: list[str] = []
        for idx in range(1, len(value)):
            ch = value[idx]
            if escaped:
                chars.append("\n" if ch == "n" else ch)
                escaped = False
                continue
            if ch == "\\" and quote == '"':
                escaped = True
                continue
            if ch == quote:
                return "".join(chars)
            chars.append(ch)
        return value[1:].strip()

    # Unquoted value: strip inline comment when preceded by whitespace
    for idx, ch in enumerate(value):
        if ch == "#" and idx > 0 and value[idx - 1].isspace():
            return value[:idx].rstrip()
    return value


def load_dotenv(path: Path) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars."""
    if not path.is_file():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue

        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue

        value = _parse_env_value(raw_value)
        os.environ.setdefault(key, value)


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError:
        return default
    return max(parsed, minimum)


@dataclass(frozen=True)
class Settings:
    """Application runtime configuration."""

    discord_webhook_url: str
    discord_bot_token: str
    discord_channel_id: str
    discord_username: str
    discord_avatar_url: str
    feeds_file: Path
    state_file: Path
    notify_on_first_run: bool
    notify_when_empty: bool
    max_releases_per_feed: int
    request_timeout: int

    def validate_discord(self) -> None:
        """Validate that either a Webhook URL or Bot Token + Channel ID is configured."""
        if self.discord_webhook_url:
            if not self.discord_webhook_url.startswith(("https://", "http://")):
                raise ValueError(
                    "DISCORD_WEBHOOK_URL không hợp lệ (cần bắt đầu bằng https://)."
                )
            return

        if self.discord_bot_token and self.discord_channel_id:
            return

        if self.discord_bot_token and not self.discord_channel_id:
            raise ValueError(
                "Đã cấu hình DISCORD_BOT_TOKEN nhưng thiếu DISCORD_CHANNEL_ID trong file .env."
            )
        if self.discord_channel_id and not self.discord_bot_token:
            raise ValueError(
                "Đã cấu hình DISCORD_CHANNEL_ID nhưng thiếu DISCORD_BOT_TOKEN trong file .env."
            )

        raise ValueError(
            "Chưa cấu hình Discord trong file .env. Hãy điền DISCORD_WEBHOOK_URL "
            "(hoặc cặp DISCORD_BOT_TOKEN + DISCORD_CHANNEL_ID)."
        )


def load_settings(env_path: Path = Path(".env")) -> Settings:
    """Load .env (if present) and construct Settings from environment variables."""
    load_dotenv(env_path)

    return Settings(
        discord_webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", "").strip(),
        discord_bot_token=os.environ.get("DISCORD_BOT_TOKEN", "").strip(),
        discord_channel_id=os.environ.get("DISCORD_CHANNEL_ID", "").strip(),
        discord_username=os.environ.get("DISCORD_USERNAME", "GitHub Releases Bot").strip()
        or "GitHub Releases Bot",
        discord_avatar_url=os.environ.get("DISCORD_AVATAR_URL", "").strip(),
        feeds_file=Path(os.environ.get("FEEDS_FILE", "feeds.txt").strip() or "feeds.txt"),
        state_file=Path(
            os.environ.get("STATE_FILE", "data/state.json").strip() or "data/state.json"
        ),
        notify_on_first_run=_parse_bool(os.environ.get("NOTIFY_ON_FIRST_RUN"), False),
        notify_when_empty=_parse_bool(os.environ.get("NOTIFY_WHEN_EMPTY"), False),
        max_releases_per_feed=_parse_int(os.environ.get("MAX_RELEASES_PER_FEED"), 5),
        request_timeout=_parse_int(os.environ.get("REQUEST_TIMEOUT"), 15),
    )
