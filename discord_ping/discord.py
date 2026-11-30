"""Discord notification client supporting Webhooks and Bot REST API."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime

from discord_ping.config import Settings
from discord_ping.feeds import DEFAULT_USER_AGENT, ReleaseEntry

DISCORD_API_BASE = "https://discord.com/api/v10"
GITHUB_RELEASE_COLOR = 0x238636


def _valid_iso_timestamp(raw: str) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()
    try:
        datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        return None
    return candidate


def build_release_embed(repo: str, entry: ReleaseEntry) -> dict[str, object]:
    """Build a Discord embed payload for a GitHub release."""
    embed: dict[str, object] = {
        "title": f"Release mới: {entry.title}"[:256],
        "url": entry.url,
        "color": GITHUB_RELEASE_COLOR,
        "author": {
            "name": repo[:256],
            "url": f"https://github.com/{repo}" if "/" in repo and "://" not in repo else entry.url,
        },
    }

    if entry.summary:
        embed["description"] = entry.summary[:4096]

    footer_text = f"GitHub Releases • {entry.author}" if entry.author else "GitHub Releases"
    embed["footer"] = {"text": footer_text[:2048]}

    timestamp = _valid_iso_timestamp(entry.updated)
    if timestamp:
        embed["timestamp"] = timestamp

    return embed


class DiscordNotifier:
    """Sends one-shot notifications to Discord via Webhook or Bot REST API."""

    def __init__(
        self,
        settings: Settings,
        api_base_url: str = DISCORD_API_BASE,
        max_retries: int = 3,
    ) -> None:
        self.settings = settings
        self.api_base_url = api_base_url.rstrip("/")
        self.max_retries = max_retries

    @property
    def uses_webhook(self) -> bool:
        return bool(self.settings.discord_webhook_url)

    def _endpoint_and_headers(self) -> tuple[str, dict[str, str]]:
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Content-Type": "application/json",
        }
        if self.uses_webhook:
            return self.settings.discord_webhook_url, headers

        url = f"{self.api_base_url}/channels/{self.settings.discord_channel_id}/messages"
        headers["Authorization"] = f"Bot {self.settings.discord_bot_token}"
        return url, headers

    def _decorate_payload(self, payload: dict[str, object]) -> dict[str, object]:
        result = dict(payload)
        if self.uses_webhook:
            if self.settings.discord_username:
                result["username"] = self.settings.discord_username
            if self.settings.discord_avatar_url:
                result["avatar_url"] = self.settings.discord_avatar_url
        return result

    def send_release(self, repo: str, entry: ReleaseEntry) -> None:
        """Send a single release embed notification to Discord."""
        embed = build_release_embed(repo, entry)
        self._post_json({"embeds": [embed]})

    def send_message(self, content: str) -> None:
        """Send a plain text message to Discord."""
        self._post_json({"content": content[:2000]})

    def _post_json(self, payload: dict[str, object]) -> None:
        url, headers = self._endpoint_and_headers()
        body = json.dumps(self._decorate_payload(payload)).encode("utf-8")

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.settings.request_timeout) as resp:
                    if 200 <= resp.status < 300:
                        return
                    raise RuntimeError(f"Discord trả về HTTP {resp.status}")
            except urllib.error.HTTPError as exc:
                raw_err = exc.read().decode("utf-8", errors="replace")
                if exc.code == 429 and attempt < self.max_retries:
                    retry_after = self._parse_retry_after(raw_err, exc.headers.get("Retry-After"))
                    time.sleep(retry_after)
                    continue
                raise RuntimeError(
                    f"Lỗi gửi Discord HTTP {exc.code}: {raw_err or exc.reason}"
                ) from exc

    @staticmethod
    def _parse_retry_after(raw_body: str, header_value: str | None) -> float:
        try:
            parsed = json.loads(raw_body)
            if isinstance(parsed, dict) and "retry_after" in parsed:
                return max(float(parsed["retry_after"]), 0.1)
        except (ValueError, TypeError):
            pass

        if header_value:
            try:
                return max(float(header_value), 0.1)
            except ValueError:
                pass
        return 1.0
