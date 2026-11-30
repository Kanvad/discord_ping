"""Command-line entrypoint for one-shot GitHub releases.atom checking."""

from __future__ import annotations

import argparse
import sys
import time
import urllib.error
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

from discord_ping.config import Settings, load_settings
from discord_ping.discord import DISCORD_API_BASE, DiscordNotifier
from discord_ping.feeds import fetch_feed, load_feed_urls
from discord_ping.state import StateStore


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="discord-ping",
        description="Kiểm tra danh sách GitHub releases.atom và gửi thông báo về Discord rồi tự thoát.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="Đường dẫn tới file .env (mặc định: .env)",
    )
    parser.add_argument(
        "--feeds-file",
        type=Path,
        default=None,
        help="Ghi đè đường dẫn file danh sách feeds (mặc định lấy từ FEEDS_FILE hoặc feeds.txt)",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=None,
        help="Ghi đè đường dẫn file lưu trạng thái (mặc định lấy từ STATE_FILE hoặc data/state.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chỉ kiểm tra và in kết quả ra terminal, không gửi Discord và không ghi state.json",
    )
    parser.add_argument(
        "--init-notify",
        action="store_true",
        help="Ở lần chạy đầu của repo mới, gửi thông báo release mới nhất thay vì chỉ lưu mốc",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Gửi 1 tin nhắn thử nghiệm tới Discord để kiểm tra cấu hình .env rồi thoát",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Số release tối đa gửi mỗi repo trong 1 lần chạy (ghi đè MAX_RELEASES_PER_FEED)",
    )
    return parser


def _apply_overrides(settings: Settings, args: argparse.Namespace) -> Settings:
    updated = settings
    if args.feeds_file is not None:
        updated = replace(updated, feeds_file=args.feeds_file)
    if args.state_file is not None:
        updated = replace(updated, state_file=args.state_file)
    if args.limit is not None:
        updated = replace(updated, max_releases_per_feed=max(args.limit, 1))
    return updated


def main(argv: list[str] | None = None, *, api_base_url: str = DISCORD_API_BASE) -> int:
    """Run one check cycle across configured feeds and return an exit status code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    settings = _apply_overrides(load_settings(args.env_file), args)
    notifier = DiscordNotifier(settings, api_base_url=api_base_url)

    if args.test:
        try:
            settings.validate_discord()
            notifier.send_message(
                "Ping thành công! Bot kiểm tra GitHub Releases đã kết nối Discord OK."
            )
        except Exception as exc:
            print(f"[ERROR] Kiểm tra Discord thất bại: {exc}", file=sys.stderr)
            return 1
        print("[OK] Đã gửi tin nhắn thử nghiệm tới Discord thành công.")
        return 0

    try:
        feed_urls = load_feed_urls(settings.feeds_file)
    except ValueError as exc:
        print(f"[ERROR] Lỗi đọc file feeds ({settings.feeds_file}): {exc}", file=sys.stderr)
        return 1

    if not feed_urls:
        print(
            f"[INFO] Không tìm thấy link feed nào trong '{settings.feeds_file}'. "
            "Hãy thêm ít nhất 1 link GitHub releases.atom rồi chạy lại."
        )
        return 0

    if not args.dry_run:
        try:
            settings.validate_discord()
        except ValueError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1

    state = StateStore(settings.state_file)
    init_notify = args.init_notify or settings.notify_on_first_run

    total_sent = 0
    total_errors = 0

    print(f"[START] Đang kiểm tra {len(feed_urls)} feed(s)...")

    for feed_url in feed_urls:
        try:
            repo_name, entries = fetch_feed(feed_url, timeout=settings.request_timeout)
        except (urllib.error.URLError, urllib.error.HTTPError, ET.ParseError, OSError) as exc:
            total_errors += 1
            print(f"[ERROR] Không thể đọc feed {feed_url}: {exc}", file=sys.stderr)
            continue

        if not entries:
            print(f"[EMPTY] {repo_name}: feed chưa có release nào.")
            if not args.dry_run:
                state.record_entries(feed_url, repo_name, entries)
                state.save()
            continue

        if not state.is_tracked(feed_url):
            if init_notify:
                latest = entries[0]
                if args.dry_run:
                    print(f"[DRY-RUN][INIT] {repo_name}: sẽ gửi release mới nhất '{latest.title}'")
                    total_sent += 1
                else:
                    try:
                        notifier.send_release(repo_name, latest)
                        total_sent += 1
                        print(f"[INIT][SENT] {repo_name}: đã gửi '{latest.title}'")
                        state.record_entries(feed_url, repo_name, entries)
                        state.save()
                    except Exception as exc:
                        total_errors += 1
                        print(
                            f"[ERROR] Lỗi gửi Discord cho {repo_name} ({latest.title}): {exc}",
                            file=sys.stderr,
                        )
            else:
                print(
                    f"[INIT] {repo_name}: đã ghi nhận {len(entries)} release làm mốc ban đầu "
                    f"(mới nhất: '{entries[0].title}')."
                )
                if not args.dry_run:
                    state.record_entries(feed_url, repo_name, entries)
                    state.save()
            continue

        seen_ids = state.get_seen_ids(feed_url)
        unseen = [entry for entry in entries if entry.entry_id not in seen_ids]

        if not unseen:
            print(f"[OK] {repo_name}: không có release mới.")
            if not args.dry_run:
                state.record_entries(feed_url, repo_name, entries)
                state.save()
            continue

        # Take newest unseen entries capped by limit, then send oldest-new -> newest-new
        to_send = list(reversed(unseen[: settings.max_releases_per_feed]))
        if args.dry_run:
            for entry in to_send:
                print(f"[DRY-RUN][NEW] {repo_name}: sẽ gửi '{entry.title}' ({entry.url})")
                total_sent += 1
            continue

        send_failed = False
        sent_entries = []
        for idx, entry in enumerate(to_send):
            try:
                notifier.send_release(repo_name, entry)
                total_sent += 1
                sent_entries.append(entry)
                print(f"[SENT] {repo_name}: {entry.title}")
                if idx < len(to_send) - 1:
                    time.sleep(0.5)
            except Exception as exc:
                send_failed = True
                total_errors += 1
                print(
                    f"[ERROR] Lỗi gửi Discord cho {repo_name} ({entry.title}): {exc}",
                    file=sys.stderr,
                )
                break

        if not send_failed:
            state.record_entries(feed_url, repo_name, entries)
            state.save()
        elif sent_entries:
            state.record_entries(feed_url, repo_name, sent_entries)
            state.save()

    if settings.notify_when_empty and total_sent == 0 and total_errors == 0 and not args.dry_run:
        try:
            notifier.send_message(
                f"Đã kiểm tra {len(feed_urls)} GitHub release feed: hôm nay không có release mới."
            )
        except Exception as exc:
            total_errors += 1
            print(f"[ERROR] Lỗi gửi thông báo tổng kết tới Discord: {exc}", file=sys.stderr)

    mode_label = " (dry-run)" if args.dry_run else ""
    print(
        f"Hoàn tất{mode_label}: đã kiểm tra {len(feed_urls)} feed, "
        f"gửi {total_sent} thông báo, {total_errors} lỗi."
    )
    return 1 if total_errors > 0 else 0
