"""Unit and integration tests for discord_ping."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from discord_ping.cli import main as cli_main
from discord_ping.config import Settings, load_dotenv, load_settings
from discord_ping.discord import DiscordNotifier
from discord_ping.feeds import (
    ReleaseEntry,
    html_to_text,
    load_feed_urls,
    normalize_feed_url,
    parse_atom_feed,
)
from discord_ping.state import StateStore

ENV_KEYS = (
    "DISCORD_WEBHOOK_URL",
    "DISCORD_BOT_TOKEN",
    "DISCORD_CHANNEL_ID",
    "DISCORD_USERNAME",
    "DISCORD_AVATAR_URL",
    "FEEDS_FILE",
    "STATE_FILE",
    "NOTIFY_ON_FIRST_RUN",
    "NOTIFY_WHEN_EMPTY",
    "MAX_RELEASES_PER_FEED",
    "REQUEST_TIMEOUT",
)


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ENV_KEYS}
    if extra:
        env.update(extra)
    return env


def _make_atom_xml(repo_title: str, entries: list[dict[str, str]]) -> bytes:
    items_xml = []
    for item in entries:
        items_xml.append(
            f"""
  <entry>
    <id>{item['id']}</id>
    <updated>{item['updated']}</updated>
    <link rel="alternate" type="text/html" href="{item['url']}"/>
    <title>{item['title']}</title>
    <content type="html">{item['content']}</content>
    <author><name>{item['author']}</name></author>
  </entry>"""
        )
    xml_str = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>tag:github.com,2008:https://github.com/{repo_title}/releases</id>
  <title>Release notes from {repo_title}</title>
  <updated>2026-11-30T00:00:00Z</updated>
  {"".join(items_xml)}
</feed>
"""
    return xml_str.encode("utf-8")


class _MockServerState:
    def __init__(self) -> None:
        self.atom_xml: bytes = b""
        self.discord_requests: list[dict[str, object]] = []
        self.rate_limit_once: bool = False


def _start_mock_server() -> tuple[ThreadingHTTPServer, _MockServerState, str]:
    state = _MockServerState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A003
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.endswith(".atom"):
                self.send_response(200)
                self.send_header("Content-Type", "application/atom+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(state.atom_xml)))
                self.end_headers()
                self.wfile.write(state.atom_xml)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            payload = json.loads(raw_body.decode("utf-8"))

            if state.rate_limit_once:
                state.rate_limit_once = False
                resp = json.dumps({"message": "rate limited", "retry_after": 0.05}).encode("utf-8")
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return

            state.discord_requests.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "payload": payload,
                }
            )
            resp = b'{"id": "1"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, state, f"http://{host}:{port}"


class ConfigTests(unittest.TestCase):
    def test_load_dotenv_parsing_and_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment",
                        "DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/1/abc # inline comment",
                        'export DISCORD_USERNAME="My Bot"',
                        "DISCORD_CHANNEL_ID='999888'",
                        "NOTIFY_ON_FIRST_RUN=true",
                        "EXISTING_VAR=from_file",
                    ]
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, _clean_env({"EXISTING_VAR": "from_shell"}), clear=True):
                load_dotenv(env_path)
                self.assertEqual(
                    os.environ["DISCORD_WEBHOOK_URL"],
                    "https://discord.com/api/webhooks/1/abc",
                )
                self.assertEqual(os.environ["DISCORD_USERNAME"], "My Bot")
                self.assertEqual(os.environ["DISCORD_CHANNEL_ID"], "999888")
                self.assertEqual(os.environ["EXISTING_VAR"], "from_shell")
                settings = load_settings(env_path)
                self.assertTrue(settings.notify_on_first_run)


class FeedTests(unittest.TestCase):
    def test_normalize_and_load_feed_urls(self) -> None:
        self.assertEqual(
            normalize_feed_url("astral-sh/uv"),
            "https://github.com/astral-sh/uv/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/python/cpython"),
            "https://github.com/python/cpython/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/python/cpython/"),
            "https://github.com/python/cpython/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/python/cpython/releases"),
            "https://github.com/python/cpython/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/owner/repo/releases/latest"),
            "https://github.com/owner/repo/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/owner/repo/releases/tag/v1.0.0"),
            "https://github.com/owner/repo/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/owner/repo?tab=readme-ov-file"),
            "https://github.com/owner/repo/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("github.com/owner/repo"),
            "https://github.com/owner/repo/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/owner/repo.git"),
            "https://github.com/owner/repo/releases.atom",
        )
        self.assertEqual(
            normalize_feed_url("https://github.com/owner/repo/tags.atom"),
            "https://github.com/owner/repo/tags.atom",
        )

        with tempfile.TemporaryDirectory() as tmp:
            feeds_file = Path(tmp) / "feeds.txt"
            feeds_file.write_text(
                "\n".join(
                    [
                        "# comment",
                        "astral-sh/uv",
                        "https://github.com/astral-sh/uv/releases.atom # duplicate",
                        "https://github.com/python/cpython/releases",
                    ]
                ),
                encoding="utf-8",
            )
            urls = load_feed_urls(feeds_file)
            self.assertEqual(
                urls,
                [
                    "https://github.com/astral-sh/uv/releases.atom",
                    "https://github.com/python/cpython/releases.atom",
                ],
            )

    def test_html_to_text_and_parse_atom(self) -> None:
        raw_html = "<h2>What's Changed</h2><ul><li>Fix bug #1</li><li>Add &amp; feature</li></ul>"
        text = html_to_text(raw_html, max_length=35)
        self.assertTrue(text.endswith("..."))
        self.assertLessEqual(len(text), 35)

        xml_bytes = _make_atom_xml(
            "astral-sh/uv",
            [
                {
                    "id": "tag:github.com,2008:Repository/1/0.5.1",
                    "updated": "2026-11-30T10:00:00Z",
                    "url": "https://github.com/astral-sh/uv/releases/tag/0.5.1",
                    "title": "0.5.1",
                    "content": "&lt;p&gt;Bug fix release&lt;/p&gt;",
                    "author": "astral-bot",
                }
            ],
        )
        repo, entries = parse_atom_feed(
            xml_bytes, "https://github.com/astral-sh/uv/releases.atom"
        )
        self.assertEqual(repo, "astral-sh/uv")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].title, "0.5.1")
        self.assertEqual(entries[0].author, "astral-bot")
        self.assertEqual(entries[0].summary, "Bug fix release")


class StateTests(unittest.TestCase):
    def test_state_store_persistence_and_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "data" / "state.json"
            store = StateStore(state_path)
            feed_url = "https://github.com/astral-sh/uv/releases.atom"
            self.assertFalse(store.is_tracked(feed_url))

            entries = [
                ReleaseEntry(
                    entry_id=f"id-{i}",
                    title=f"v{i}",
                    url=f"https://example.com/{i}",
                    updated="2026-11-30T10:00:00Z",
                    author="bot",
                    summary="notes",
                )
                for i in range(5)
            ]
            store.record_entries(feed_url, "astral-sh/uv", entries, max_keep=3)
            store.save()

            reloaded = StateStore(state_path)
            self.assertTrue(reloaded.is_tracked(feed_url))
            self.assertEqual(reloaded.get_seen_ids(feed_url), {"id-0", "id-1", "id-2"})


class DiscordAndCliIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.mock_state, self.base_url = _start_mock_server()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_webhook_and_429_retry(self) -> None:
        self.mock_state.rate_limit_once = True
        settings = Settings(
            discord_webhook_url=f"{self.base_url}/webhook/123",
            discord_bot_token="",
            discord_channel_id="",
            discord_username="Release Watcher",
            discord_avatar_url="https://example.com/avatar.png",
            feeds_file=Path("feeds.txt"),
            state_file=Path("data/state.json"),
            notify_on_first_run=False,
            notify_when_empty=False,
            max_releases_per_feed=5,
            request_timeout=5,
        )
        notifier = DiscordNotifier(settings)
        entry = ReleaseEntry(
            entry_id="id-1",
            title="v1.0.0",
            url="https://github.com/owner/repo/releases/tag/v1.0.0",
            updated="2026-11-30T10:00:00Z",
            author="octocat",
            summary="Initial release",
        )
        notifier.send_release("owner/repo", entry)

        self.assertEqual(len(self.mock_state.discord_requests), 1)
        req = self.mock_state.discord_requests[0]
        self.assertEqual(req["path"], "/webhook/123")
        headers = req["headers"]
        self.assertIsInstance(headers, dict)
        self.assertIn("DiscordBot", headers["user-agent"])
        payload = req["payload"]
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["username"], "Release Watcher")
        self.assertEqual(payload["avatar_url"], "https://example.com/avatar.png")
        self.assertEqual(payload["embeds"][0]["title"], "Release mới: v1.0.0")

    def test_bot_token_rest_api_payload(self) -> None:
        settings = Settings(
            discord_webhook_url="",
            discord_bot_token="secret-bot-token",
            discord_channel_id="555666777",
            discord_username="IgnoredForBot",
            discord_avatar_url="https://example.com/ignored.png",
            feeds_file=Path("feeds.txt"),
            state_file=Path("data/state.json"),
            notify_on_first_run=False,
            notify_when_empty=False,
            max_releases_per_feed=5,
            request_timeout=5,
        )
        notifier = DiscordNotifier(settings, api_base_url=self.base_url)
        notifier.send_message("hello bot api")

        self.assertEqual(len(self.mock_state.discord_requests), 1)
        req = self.mock_state.discord_requests[0]
        self.assertEqual(req["path"], "/channels/555666777/messages")
        self.assertEqual(req["headers"]["authorization"], "Bot secret-bot-token")
        self.assertNotIn("username", req["payload"])
        self.assertNotIn("avatar_url", req["payload"])
        self.assertEqual(req["payload"]["content"], "hello bot api")

    def test_cli_end_to_end_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_path = root / ".env"
            feeds_path = root / "feeds.txt"
            state_path = root / "data" / "state.json"

            env_path.write_text(
                f"DISCORD_WEBHOOK_URL={self.base_url}/webhook/test\n",
                encoding="utf-8",
            )
            feeds_path.write_text(
                f"{self.base_url}/owner/repo/releases.atom\n",
                encoding="utf-8",
            )

            # 0) --test sends 1 message
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                rc = cli_main(["--env-file", str(env_path), "--test"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.mock_state.discord_requests), 1)
            self.mock_state.discord_requests.clear()

            # 1) First run baseline: saves state without spamming
            self.mock_state.atom_xml = _make_atom_xml(
                "owner/repo",
                [
                    {
                        "id": "rel-1",
                        "updated": "2026-11-28T10:00:00Z",
                        "url": "https://example.com/rel-1",
                        "title": "v1.0.0",
                        "content": "First",
                        "author": "dev",
                    }
                ],
            )
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                rc = cli_main(
                    [
                        "--env-file",
                        str(env_path),
                        "--feeds-file",
                        str(feeds_path),
                        "--state-file",
                        str(state_path),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.mock_state.discord_requests), 0)
            self.assertTrue(state_path.is_file())

            # 2) Second run with no new release -> 0 messages
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                rc = cli_main(
                    [
                        "--env-file",
                        str(env_path),
                        "--feeds-file",
                        str(feeds_path),
                        "--state-file",
                        str(state_path),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.mock_state.discord_requests), 0)

            # 3) Two new releases appear -> dry-run sends 0 and leaves state untouched
            self.mock_state.atom_xml = _make_atom_xml(
                "owner/repo",
                [
                    {
                        "id": "rel-3",
                        "updated": "2026-11-30T10:00:00Z",
                        "url": "https://example.com/rel-3",
                        "title": "v1.2.0",
                        "content": "Third",
                        "author": "dev",
                    },
                    {
                        "id": "rel-2",
                        "updated": "2026-11-29T10:00:00Z",
                        "url": "https://example.com/rel-2",
                        "title": "v1.1.0",
                        "content": "Second",
                        "author": "dev",
                    },
                    {
                        "id": "rel-1",
                        "updated": "2026-11-28T10:00:00Z",
                        "url": "https://example.com/rel-1",
                        "title": "v1.0.0",
                        "content": "First",
                        "author": "dev",
                    },
                ],
            )
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                rc = cli_main(
                    [
                        "--env-file",
                        str(env_path),
                        "--feeds-file",
                        str(feeds_path),
                        "--state-file",
                        str(state_path),
                        "--dry-run",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.mock_state.discord_requests), 0)

            # 4) Actual run sends v1.1.0 then v1.2.0 in chronological order
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                rc = cli_main(
                    [
                        "--env-file",
                        str(env_path),
                        "--feeds-file",
                        str(feeds_path),
                        "--state-file",
                        str(state_path),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.mock_state.discord_requests), 2)
            titles = [
                req["payload"]["embeds"][0]["title"]
                for req in self.mock_state.discord_requests
            ]
            self.assertEqual(titles, ["Release mới: v1.1.0", "Release mới: v1.2.0"])

            # 5) --init-notify sends only the latest 1 release on a fresh state file
            self.mock_state.discord_requests.clear()
            fresh_state = root / "data" / "fresh_state.json"
            with mock.patch.dict(os.environ, _clean_env(), clear=True):
                rc = cli_main(
                    [
                        "--env-file",
                        str(env_path),
                        "--feeds-file",
                        str(feeds_path),
                        "--state-file",
                        str(fresh_state),
                        "--init-notify",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.mock_state.discord_requests), 1)
            self.assertEqual(
                self.mock_state.discord_requests[0]["payload"]["embeds"][0]["title"],
                "Release mới: v1.2.0",
            )


if __name__ == "__main__":
    unittest.main()
