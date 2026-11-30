# discord-ping

Script Python 3.12 (`uv`) kiểm tra danh sách GitHub `releases.atom`, gửi thông báo release mới tới Discord rồi tự tắt.

## Cài đặt

```bash
uv sync
cp .env.example .env
cp feeds.example.txt feeds.txt
```

## Cấu hình `.env`

Chọn 1 trong 2 cách:

**Cách 1 — Discord Webhook (khuyên dùng):**

```env
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

**Cách 2 — Discord Bot Token:**

```env
DISCORD_WEBHOOK_URL=
DISCORD_BOT_TOKEN=your_bot_token
DISCORD_CHANNEL_ID=123456789012345678
```

## Thêm danh sách `feeds.txt`

Mỗi dòng 1 link repo GitHub bình thường (chương trình sẽ tự thêm `/releases.atom` khi chạy):

```text
https://github.com/astral-sh/uv
owner/repo
```

## Cách chạy

```bash
# Kiểm tra kết nối Discord
uv run main.py --test

# Chạy thử (không gửi Discord, không ghi state)
uv run main.py --dry-run

# Chạy kiểm tra và gửi thông báo
uv run main.py
# hoặc:
./run.sh
```

Tuỳ chọn thêm:
- `--init-notify`: gửi 1 release mới nhất cho repo mới thêm ngay ở lần chạy đầu.
- `--limit N`: giới hạn tối đa `N` release gửi mỗi repo trong 1 lần chạy.
